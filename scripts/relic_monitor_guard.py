#!/usr/bin/env python3
"""Run the lifecycle monitor only after the parent relic producer really ran."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen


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


def _get_parent_jobs(repository: str, token: str, run_id: str, attempt: str) -> list[dict]:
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
    with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        payload = json.load(response)

    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        raise PendingEvidence("Jobs API returned an invalid job list")
    return jobs


def _retry_after_seconds(header: str) -> float:
    if header.isascii() and header.isdecimal():
        return float(header)
    try:
        retry_at = parsedate_to_datetime(header)
        return max(0, retry_at.replace(tzinfo=retry_at.tzinfo or timezone.utc).timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


def _verify_parent_build(repository: str, token: str, run_id: str, attempt: str) -> bool:
    # Every GET stays pinned to the triggering run attempt. Never fall back to latest jobs.
    for index, backoff in enumerate((*RETRY_DELAYS, None), start=1):
        server_delay = 0
        try:
            return should_run("workflow_run", _get_parent_jobs(repository, token, run_id, attempt))
        except HTTPError as error:
            reason = f"Jobs API HTTP {error.code}"
            if error.code not in (408, 425, 429) and not 500 <= error.code <= 599:
                raise InvalidEvidence(reason) from None
            if error.headers:
                server_delay = _retry_after_seconds(error.headers.get("Retry-After", ""))
        except PendingEvidence as error:
            reason = str(error)
        except (json.JSONDecodeError, UnicodeError):
            reason = "Jobs API returned unreadable JSON"
        except (OSError, HTTPException):
            reason = "Jobs API transport failure or timeout"

        if backoff is None:
            raise InvalidEvidence(f"{reason}; exhausted {index} attempts")
        if server_delay > RETRY_DELAYS[-1]:
            raise InvalidEvidence(f"{reason}; Retry-After exceeds the guard wait limit")
        delay = max(backoff, server_delay)
        print(f"Jobs check {index} failed ({reason}); retrying in {delay:g}s.", flush=True)
        time.sleep(delay)
    raise AssertionError("parent build verification exhausted without a result")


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
    except InvalidEvidence as error:
        print(f"::error::Could not verify the parent producer job ({error}); refusing lifecycle rebuild.", file=sys.stderr)
        return 1
    except Exception:
        # Fail closed: do not rebuild or publish lifecycle state if the parent
        # producer outcome cannot be established from the read-only API.
        print("::error::Could not verify the parent producer job; refusing lifecycle rebuild.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
