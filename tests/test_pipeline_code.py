import io
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pipeline_code


class PipelineCodeTests(unittest.TestCase):
    def test_same_code_preparation_inputs_are_accepted_once(self):
        with mock.patch.object(pipeline_code, "api", return_value={"head_sha": "a" * 40}) as api:
            self.assertEqual(pipeline_code.verify("owner/repo", "a" * 40, ["12", "", "12", "34"]),
                             ["12", "34"])
        self.assertEqual(api.call_args_list,
                         [mock.call("repos/owner/repo/actions/runs/12"),
                          mock.call("repos/owner/repo/actions/runs/34")])

    def test_moving_main_refuses_stage_input_before_admission(self):
        with mock.patch.object(pipeline_code, "api", return_value={"head_sha": "b" * 40}):
            with self.assertRaisesRegex(pipeline_code.PipelineCodeError, "Start a full freeze"):
                pipeline_code.verify("owner/repo", "a" * 40, ["12"])

    def test_missing_upstream_identity_is_not_accepted(self):
        with mock.patch.object(pipeline_code, "api", return_value={}):
            with self.assertRaises(pipeline_code.PipelineCodeError):
                pipeline_code.verify("owner/repo", "a" * 40, ["12"])

    def test_invalid_identity_or_run_makes_no_api_request(self):
        for sha, runs in [("main", ["12"]), ("a" * 40, [""]), ("a" * 40, ["12", "bad"])]:
            with self.subTest(sha=sha, runs=runs), mock.patch.object(pipeline_code, "api") as api:
                with self.assertRaises(pipeline_code.PipelineCodeError):
                    pipeline_code.verify("owner/repo", sha, runs)
                api.assert_not_called()

    def test_api_reads_the_run_through_the_shared_retry_transport(self):
        payload = json.dumps({"head_sha": "a" * 40}).encode()
        with mock.patch.dict(pipeline_code.os.environ, {"GH_TOKEN": "token"}), \
                mock.patch.object(pipeline_code.cloud_layers, "_request", return_value=(payload, {})) as request:
            self.assertEqual(pipeline_code.api("repos/owner/repo/actions/runs/12"), {"head_sha": "a" * 40})
        request.assert_called_once_with("https://api.github.com/repos/owner/repo/actions/runs/12", "token")

    def test_exhausted_transport_failure_exits_with_its_reason(self):
        environment = {"GH_TOKEN": "token", "GITHUB_REPOSITORY": "owner/repo", "GITHUB_SHA": "a" * 40}
        failure = RuntimeError("GitHub API request failed (502) after 5 transient retries: busy")
        with mock.patch.dict(pipeline_code.os.environ, environment), \
                mock.patch.object(pipeline_code.cloud_layers, "_request", side_effect=failure), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            with self.assertRaises(SystemExit) as exit_:
                pipeline_code.main(["--run", "12"])
        self.assertEqual(exit_.exception.code, 1)
        self.assertIn("(502) after 5 transient retries", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
