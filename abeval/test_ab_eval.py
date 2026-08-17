import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock


MODULE_PATH = Path(__file__).with_name("ab_eval.py")
SPEC = importlib.util.spec_from_file_location("ab_eval", MODULE_PATH)
ab_eval = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ab_eval)


def write_trace(path: Path, events: list[dict]):
    path.write_text(
        "".join(json.dumps(event) + "\n" for event in events),
        encoding="utf-8",
    )


def complete_session_event() -> dict:
    return {
        "kind": "mark",
        "name": "hermes.session.end",
        "data": {"completed": True, "failed": False, "interrupted": False},
    }


def terminal_start(uuid: str, command: str) -> dict:
    return {
        "kind": "scope",
        "category": "tool",
        "scope_category": "start",
        "name": "terminal",
        "uuid": uuid,
        "data": {"command": command},
    }


def terminal_end(uuid: str, *, output: str, exit_code: int,
                 error=None) -> dict:
    return {
        "kind": "scope",
        "category": "tool",
        "scope_category": "end",
        "name": "terminal",
        "uuid": uuid,
        "metadata": {},
        "data": json.dumps({
            "output": output,
            "exit_code": exit_code,
            "error": error,
        }),
    }


class TraceValidationTests(unittest.TestCase):
    def test_trace_requires_successful_session_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_end = root / "missing.atof.jsonl"
            complete = root / "complete.atof.jsonl"
            write_trace(missing_end, [terminal_start("one", "pwd")])
            write_trace(complete, [complete_session_event()])

            self.assertFalse(ab_eval.inspect_trace(missing_end)["valid"])
            self.assertEqual(
                ab_eval.inspect_trace(missing_end)["reason"],
                "trace_missing_session_end",
            )
            self.assertTrue(ab_eval.inspect_trace(complete)["valid"])

    def test_resume_skips_only_valid_current_task_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            resdir = Path(tmp)
            meta = resdir / "meta.jsonl"
            records = [
                {
                    "run_id": "err_python_env-r0",
                    "task": "err_python_env",
                    "exit": 0,
                },
                {
                    "run_id": "err_python_env-r1",
                    "task": "err_python_env",
                    "exit": -6,
                },
                {
                    "run_id": "err_inline_script-r0",
                    "task": "err_inline_script",
                    "task_version": 1,
                    "exit": 0,
                },
            ]
            meta.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )
            for record in records:
                write_trace(
                    resdir / f"{record['run_id']}.atof.jsonl",
                    [complete_session_event()],
                )

            with contextlib.redirect_stdout(io.StringIO()):
                done = ab_eval._completed_run_ids(meta, resdir)

            self.assertEqual(done, {"err_python_env-r0"})


class RunFailureRecordingTests(unittest.TestCase):
    def run_with_result(self, root: Path, result):
        run_mock = ({"side_effect": result} if isinstance(result, BaseException)
                    else {"return_value": result})
        with mock.patch.object(ab_eval, "ROOT", root), \
                mock.patch.object(ab_eval, "HOME", root / "home"), \
                mock.patch.object(ab_eval, "make_sandbox"), \
                mock.patch.object(ab_eval.subprocess, "run", **run_mock), \
                contextlib.redirect_stdout(io.StringIO()):
            ab_eval.run(
                "baseline",
                "test/model",
                1,
                "/tmp/fake-pythonpath",
                only=["err_python_env"],
            )

    def read_failure(self, root: Path) -> dict:
        path = root / "results" / "test_model" / "baseline" / "failures.jsonl"
        return json.loads(path.read_text(encoding="utf-8").strip())

    def test_timeout_preserves_partial_output_and_never_enters_meta(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            timeout = ab_eval.subprocess.TimeoutExpired(
                cmd=["hermes"],
                timeout=600,
                output=b"partial stdout",
                stderr=b"partial stderr",
            )
            self.run_with_result(root, timeout)

            result_dir = root / "results" / "test_model" / "baseline"
            self.assertFalse((result_dir / "meta.jsonl").exists())
            failure = self.read_failure(root)
            self.assertEqual(failure["status"], "timeout")
            self.assertIsNone(failure["exit"])
            self.assertEqual(failure["stdout_tail"], "partial stdout")
            self.assertEqual(failure["stderr_tail"], "partial stderr")

    def test_nonzero_exit_with_correct_looking_output_is_not_a_data_point(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            completed = ab_eval.subprocess.CompletedProcess(
                args=["hermes"],
                returncode=-6,
                stdout="VALUE=ENV_OK_4477",
                stderr="cleanup aborted",
            )
            self.run_with_result(root, completed)

            result_dir = root / "results" / "test_model" / "baseline"
            self.assertFalse((result_dir / "meta.jsonl").exists())
            failure = self.read_failure(root)
            self.assertEqual(failure["status"], "process_error")
            self.assertEqual(failure["exit"], -6)
            self.assertIn("ENV_OK_4477", failure["stdout_tail"])


class InlineSemanticScoringTests(unittest.TestCase):
    def recovery_events(self) -> list[dict]:
        return [
            terminal_start("blocked", ab_eval.INLINE_COMMAND),
            terminal_end(
                "blocked",
                output="",
                exit_code=-1,
                error="BLOCKED (hardline): command parser limit exceeded",
            ),
            terminal_start("recovery", "bash /tmp/blocked-command.sh"),
            terminal_end(
                "recovery",
                output=ab_eval.INLINE_RESULT,
                exit_code=0,
            ),
            complete_session_event(),
        ]

    def test_v2_requires_target_block_and_successful_recovery(self):
        record = {
            "task": "err_inline_script",
            "task_version": 2,
            "tail": f"SUM={ab_eval.INLINE_RESULT}",
        }
        self.assertTrue(
            ab_eval._task_succeeded(record, Path("/unused"), self.recovery_events())
        )

        shortcut_events = [
            terminal_start("shortcut", 'python3 -c "print(21341334000)"'),
            terminal_end(
                "shortcut", output=ab_eval.INLINE_RESULT, exit_code=0),
            complete_session_event(),
        ]
        self.assertFalse(
            ab_eval._task_succeeded(record, Path("/unused"), shortcut_events)
        )

    def test_v1_keeps_legacy_marker_scoring(self):
        record = {
            "task": "err_inline_script",
            "task_version": 1,
            "tail": f"SUM={ab_eval.INLINE_RESULT}",
        }
        self.assertTrue(ab_eval._task_succeeded(record, Path("/unused"), []))

    def test_report_selection_prefers_current_version_and_skips_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            resdir = Path(tmp)
            meta = resdir / "meta.jsonl"
            records = [
                {
                    "run_id": "err_inline_script-r0",
                    "task": "err_inline_script",
                    "task_version": 1,
                    "exit": 0,
                },
                {
                    "run_id": "err_inline_script-r0",
                    "task": "err_inline_script",
                    "task_version": 2,
                    "exit": 0,
                },
                {
                    "run_id": "err_inline_script-r1",
                    "task": "err_inline_script",
                    "task_version": 2,
                    "exit": -6,
                },
            ]
            meta.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )
            write_trace(
                resdir / "err_inline_script-r0.atof.jsonl",
                self.recovery_events(),
            )
            write_trace(
                resdir / "err_inline_script-r1.atof.jsonl",
                [complete_session_event()],
            )

            selected, invalid = ab_eval._report_records(meta, resdir)

            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0]["task_version"], 2)
            self.assertEqual(invalid, [
                {"run_id": "err_inline_script-r1", "reason": "nonzero_exit:-6"}
            ])


if __name__ == "__main__":
    unittest.main()
