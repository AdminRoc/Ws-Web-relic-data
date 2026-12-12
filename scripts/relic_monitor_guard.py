#!/usr/bin/env python3
"""Run the lifecycle monitor only after the parent relic producer really ran."""

from __future__ import annotations

import os
import re
import sys
from urllib.parse import quote
from urllib.request import Request

if __package__:
    from .github_read import ReadFailure, bounded_read, json_once, monotonic_deadline
else:
    from github_read import ReadFailure, bounded_read, json_once, monotonic_deadline


RELIC_BUILD_STEP = "Build Relic Database (A)"
RETRY_DELAYS = (2, 5, 10, 20)
REQUEST_TIMEOUT = 8


class InvalidEvidence(ValueError):
    """A safe diagnostic for a parent result that cannot authorize rebuilding."""


class PendingEvidence(InvalidEvidence):
    """The Jobs API may still be populating the completed attempt."""


def should_run(event_name: str, jobs: object = None) -> bool:
    """Chained runs require the parent to have actually built the relic catalog."""
    if event_name != "workflow_run":
        return True
    if not isinstance(jobs, list):
        raise PendingEvidence("Jobs API returned an invalid job list")

    producer_jobs = [
        job for job in jobs
        if isinstance(job, dict) and job.get("name") == "update-data"
    ]
    if not producer_jobs:
        raise PendingEvidence("parent update-data job missing")
    if len(producer_jobs) > 1:
        raise InvalidEvidence("parent update-data job is ambiguous")
    producer = producer_jobs[0]
    if not producer.get("conclusion"):
        raise PendingEvidence("parent update-data job conclusion missing")
    if producer.get("conclusion") != "success":
        return False

    steps = producer.get("steps")
    if not isinstance(steps, list):
        raise PendingEvidence("parent build step results missing")
    builds = [step for step in steps if isinstance(step, dict) and step.get("name") == RELIC_BUILD_STEP]
    if not builds:
        raise PendingEvidence("parent build step missing")
    if len(builds) > 1:
        raise InvalidEvidence("parent build step is ambiguous")
    if not builds[0].get("conclusion"):
        raise PendingEvidence("parent build step conclusion missing")
    return builds[0].get("conclusion") == "success"


def _get_parent_jobs(repository: str, token: str, run_id: str, attempt: str, timeout: float) -> list[dict]:
    if not re.fullmatch(r"[1-9][0-9]*", run_id) or not re.fullmatch(r"[1-9][0-9]*", attempt):
        raise InvalidEvidence("parent workflow run ID or attempt is invalid")
    url = (
        "https://api.github.com/repos/"
        f"{quote(repository, safe='/')}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"
    )
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "Ws-Web-relic-data-monitor-guard",
        },
    )
    payload = json_once(request, timeout)

    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        raise PendingEvidence("Jobs API returned an invalid job list")
    return jobs


def _verify_parent_build(repository: str, token: str, run_id: str, attempt: str) -> bool:
    def check(timeout):
        try:
            return should_run("workflow_run", _get_parent_jobs(repository, token, run_id, attempt, timeout))
        except PendingEvidence as error:
            raise ReadFailure("pending-evidence", detail=error) from None

    # All reads stay on the exact triggering attempt and share the 100 s budget.
    return bounded_read(check, "Relic parent attempt jobs", monotonic_deadline(100),
                        timeout=REQUEST_TIMEOUT, delays=RETRY_DELAYS)


def _write_output(value: bool) -> None:
    output_path = os.environ["GITHUB_OUTPUT"]
    with open(output_path, "a", encoding="utf-8") as output:
        output.write(f"should_run={'true' if value else 'false'}\n")


def main() -> int:
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    try:
        if event_name == "workflow_run":
            run_monitor = _verify_parent_build(
                os.environ["GITHUB_REPOSITORY"],
                os.environ["GH_TOKEN"],
                os.environ["PARENT_RUN_ID"],
                os.environ["PARENT_RUN_ATTEMPT"],
            )
        else:
            run_monitor = should_run(event_name)

        _write_output(run_monitor)
        if run_monitor:
            print("Lifecycle monitor allowed: parent built the relic catalog, or this is a direct trigger.")
        else:
            print("Lifecycle monitor skipped: parent did not build the relic catalog successfully.")
        return 0
    except (InvalidEvidence, RuntimeError) as error:
        print(f"::error::Could not verify the parent producer job ({error}); refusing lifecycle rebuild.", file=sys.stderr)
        return 1
    except Exception:
        # Fail closed: do not rebuild or publish lifecycle state if the parent
        # producer outcome cannot be established from the read-only API.
        print("::error::Could not verify the parent producer job; refusing lifecycle rebuild.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
