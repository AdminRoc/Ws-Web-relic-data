import io
import json
import unittest
from unittest.mock import call, patch
from urllib.error import HTTPError, URLError

from scripts.relic_monitor_guard import RELIC_BUILD_STEP, main, should_run


def jobs_response(*steps):
    return io.BytesIO(json.dumps({"jobs": [{
        "name": "update-data", "conclusion": "success", "steps": list(steps),
    }]}).encode())


def http_error(status, headers=None):
    return HTTPError("https://api.github.com/private", status, "private request details", headers, None)


class RelicMonitorGuardTests(unittest.TestCase):
    def test_manual_and_schedule_triggers_run_without_parent_jobs(self):
        self.assertTrue(should_run("workflow_dispatch"))
        self.assertTrue(should_run("schedule"))

    def test_successful_parent_producer_runs_monitor(self):
        jobs = [{"name": "update-data", "conclusion": "success", "steps": [
            {"name": RELIC_BUILD_STEP, "conclusion": "success"},
        ]}]
        self.assertTrue(should_run("workflow_run", jobs))

    def test_publish_only_parent_skips_monitor_despite_successful_pointer_write(self):
        jobs = [{"name": "update-data", "conclusion": "success", "steps": [
            {"name": RELIC_BUILD_STEP, "conclusion": "skipped"},
            {"name": "Verify and publish relic raw release pointer", "conclusion": "success"},
        ]}]
        self.assertFalse(should_run("workflow_run", jobs))

    def test_missing_or_ambiguous_build_result_fails_closed(self):
        step = {"name": RELIC_BUILD_STEP, "conclusion": "success"}
        for steps in (None, [], [step, step]):
            with self.subTest(steps=steps), self.assertRaises(ValueError):
                should_run("workflow_run", [{"name": "update-data", "conclusion": "success", "steps": steps}])

    def test_skipped_parent_producer_does_not_run_monitor(self):
        jobs = [{"name": "update-data", "conclusion": "skipped"}]
        self.assertFalse(should_run("workflow_run", jobs))

    def test_failed_parent_producer_does_not_run_monitor(self):
        jobs = [{"name": "update-data", "conclusion": "failure"}]
        self.assertFalse(should_run("workflow_run", jobs))

    def test_invalid_or_ambiguous_parent_job_list_fails_closed(self):
        for jobs in (None, [], [{"name": "other", "conclusion": "success"}], [
            {"name": "update-data", "conclusion": "success"},
            {"name": "update-data", "conclusion": "success"},
        ]):
            with self.subTest(jobs=jobs), self.assertRaises(ValueError):
                should_run("workflow_run", jobs)

    def run_guard(self, responses, event="workflow_run", attempt="2"):
        prefix = "scripts.relic_monitor_guard"
        env = {"GITHUB_EVENT_NAME": event, "GITHUB_REPOSITORY": "AdminRoc/Ws-Web-relic-data",
               "GH_TOKEN": "fixture-secret", "PARENT_RUN_ID": "123", "PARENT_RUN_ATTEMPT": attempt}
        with (patch.dict("os.environ", env, clear=True),
              patch("scripts.github_read.urlopen", side_effect=responses) as request,
              patch("time.sleep") as delay,
              patch(prefix + "._write_output") as output,
              patch("sys.stdout", new_callable=io.StringIO) as stdout,
              patch("sys.stderr", new_callable=io.StringIO) as stderr):
            result = main()
        logs = stdout.getvalue() + stderr.getvalue()
        self.assertNotIn("fixture-secret", logs)
        self.assertNotIn("private request details", logs)
        for req in request.call_args_list:
            self.assertIn(f"/runs/123/attempts/{attempt}/jobs", req.args[0].full_url)
        return result, output, request, delay, logs

    def test_actions_502_and_missing_steps_recover_on_same_attempt(self):
        build = {"name": RELIC_BUILD_STEP, "conclusion": "success"}
        result, output, request, delay, logs = self.run_guard([
            http_error(502), jobs_response(), jobs_response(build),
        ])
        self.assertEqual(result, 0)
        output.assert_called_once_with(True)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(delay.call_args_list, [call(2), call(5)])
        self.assertIn("server-error http=502", logs)
        self.assertIn("build step missing", logs)

    def test_publish_only_after_transient_failure_still_skips(self):
        result, output, request, _, _ = self.run_guard([
            URLError("private request details"), jobs_response({"name": RELIC_BUILD_STEP, "conclusion": "skipped"}),
        ])
        self.assertEqual(result, 0)
        self.assertEqual(request.call_count, 2)
        output.assert_called_once_with(False)

    def test_budget_exhausted_fails_without_permission_to_rebuild(self):
        result, output, request, delay, logs = self.run_guard([jobs_response() for _ in range(5)])
        self.assertEqual(result, 1)
        output.assert_not_called()
        self.assertEqual(request.call_count, 5)
        self.assertEqual(delay.call_args_list, [call(2), call(5), call(10), call(20)])
        self.assertIn("build step missing", logs)

    def test_terminal_cases_do_not_retry(self):
        duplicate = {"name": RELIC_BUILD_STEP, "conclusion": "success"}
        for response, reason in [(http_error(403), "permission http=403"), (jobs_response(duplicate, duplicate), "ambiguous")]:
            with self.subTest(reason=reason):
                result, output, request, delay, logs = self.run_guard([response])
                self.assertEqual(result, 1)
                output.assert_not_called()
                request.assert_called_once()
                delay.assert_not_called()
                self.assertIn(reason, logs)

    def test_rate_limit_delay_is_honored_or_retry_is_abandoned(self):
        build = {"name": RELIC_BUILD_STEP, "conclusion": "success"}
        result, output, request, delay, _ = self.run_guard([http_error(429, {"Retry-After": "7"}), jobs_response(build)])
        self.assertEqual(result, 0)
        output.assert_called_once_with(True)
        self.assertEqual(request.call_count, 2)
        delay.assert_called_once_with(7)
        result, output, request, delay, logs = self.run_guard([http_error(429, {"Retry-After": "120"})])
        self.assertEqual(result, 1)
        output.assert_not_called()
        request.assert_called_once()
        delay.assert_not_called()
        self.assertIn("time-budget no retry", logs)

    def test_incomplete_api_metadata_and_http_date_retry_after(self):
        build = {"name": RELIC_BUILD_STEP, "conclusion": "success"}
        partial = {"name": RELIC_BUILD_STEP, "conclusion": None}
        with patch("time.time", return_value=0):
            result, output, request, delay, logs = self.run_guard([
                http_error(503, {"Retry-After": "Thu, 01 Jan 1970 00:00:06 GMT"}),
                io.BytesIO(b'{'), jobs_response(partial), jobs_response(build),
            ])
        self.assertEqual(result, 0)
        output.assert_called_once_with(True)
        self.assertEqual(request.call_count, 4)
        self.assertEqual(delay.call_args_list, [call(6), call(5), call(10)])
        self.assertIn("invalid-json", logs)
        self.assertIn("build step conclusion missing", logs)

    def test_primary_limit_uses_reset_and_retry_after_for_the_same_attempt(self):
        build = {"name": RELIC_BUILD_STEP, "conclusion": "success"}
        with patch("time.time", return_value=100):
            result, output, request, delay, logs = self.run_guard([
                http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "112", "Retry-After": "7"}),
                jobs_response(build),
            ])
        self.assertEqual(result, 0)
        self.assertEqual(request.call_count, 2)
        delay.assert_called_once_with(12)
        output.assert_called_once_with(True)
        self.assertIn("primary-rate-limit", logs)

    def test_secondary_403_without_headers_waits_at_least_one_minute(self):
        build = {"name": RELIC_BUILD_STEP, "conclusion": "success"}
        error = HTTPError("https://api.github.com", 403, "forbidden", None,
                          io.BytesIO(b'{"message":"You have exceeded a secondary rate limit."}'))
        result, output, request, delay, logs = self.run_guard([error, jobs_response(build)])
        self.assertEqual(result, 0)
        self.assertEqual(request.call_count, 2)
        delay.assert_called_once_with(60)
        output.assert_called_once_with(True)
        self.assertIn("secondary-rate-limit", logs)

    def test_transport_timeout_retries_without_changing_the_attempt(self):
        build = {"name": RELIC_BUILD_STEP, "conclusion": "success"}
        result, output, request, delay, logs = self.run_guard([TimeoutError("private request details"), jobs_response(build)])
        self.assertEqual(result, 0)
        self.assertEqual(request.call_count, 2)
        delay.assert_called_once_with(2)
        output.assert_called_once_with(True)
        self.assertIn("timeout", logs)

    def test_manual_trigger_and_invalid_attempt_make_no_api_requests(self):
        result, output, request, delay, _ = self.run_guard([], event="workflow_dispatch")
        self.assertEqual(result, 0)
        output.assert_called_once_with(True)
        request.assert_not_called()
        delay.assert_not_called()
        result, output, request, delay, _ = self.run_guard([], attempt="")
        self.assertEqual(result, 1)
        output.assert_not_called()
        request.assert_not_called()
        delay.assert_not_called()


if __name__ == "__main__":
    unittest.main()
