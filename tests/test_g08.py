"""G08 workbench contract, artifact, and transaction tests."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

from varp.contracts import load_schema, validate_instance
from varp.workbench import (
    CancellationToken,
    ProducerContext,
    RUN_FILES,
    Workbench,
    WorkbenchError,
)
from varp.workbench_support import (
    DuplicateKeyError,
    G08_CONTRACT_SHA256,
    canonical_json,
    checksum_lines,
    producer_commit,
    project_relative_path,
    rename_absent,
    sha256_bytes,
    source_inputs,
    strict_json_bytes,
    write_atomic,
    write_atomic_absent,
    write_canonical,
)


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs/examples/g08_reference.json"


class SupportTests(unittest.TestCase):
    def test_canonical_json_and_strict_parser(self) -> None:
        self.assertEqual(canonical_json({"b": 2, "a": 1}), b'{"a":1,"b":2}\n')
        self.assertEqual(
            strict_json_bytes(b'{"a":1,"b":[true,null]}\n'),
            {"a": 1, "b": [True, None]},
        )
        with self.assertRaises(DuplicateKeyError):
            strict_json_bytes(b'{"a":1,"a":2}')
        with self.assertRaises(ValueError):
            strict_json_bytes(b'{"a":NaN}')

    def test_project_paths_reject_escape_absolute_and_symlink(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            relative_root = Path(temporary).relative_to(ROOT)
            (Path(temporary) / "file").write_text("x", encoding="utf-8")
            resolved, lexical = project_relative_path(
                ROOT, relative_root / "file", must_exist=True, regular=True
            )
            self.assertEqual(resolved.read_text(encoding="utf-8"), "x")
            self.assertEqual(lexical, f"{relative_root.as_posix()}/file")
            (Path(temporary) / "link").symlink_to("file")
            with self.assertRaises(ValueError):
                project_relative_path(
                    ROOT,
                    relative_root / "link",
                    must_exist=True,
                    regular=True,
                )
        with self.assertRaises(ValueError):
            project_relative_path(ROOT, Path("../escape"))
        with self.assertRaises(ValueError):
            project_relative_path(ROOT, ROOT / "absolute")

    def test_git_source_closure_is_sorted_closed_and_mode_bound(self) -> None:
        commit = producer_commit(ROOT)
        inputs = source_inputs(ROOT, commit)
        self.assertGreater(len(inputs), 100)
        self.assertEqual(
            [item["path"] for item in inputs],
            sorted(item["path"] for item in inputs),
        )
        self.assertIn(
            "docs/decisions/G08_cli_workbench_contract.md",
            {item["path"] for item in inputs},
        )
        self.assertTrue(
            all(item["mode"] in {"100644", "100755"} for item in inputs)
        )

    def test_atomic_absent_publication_has_one_winner(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "report.md"
            barrier = threading.Barrier(2)
            outcomes: list[str] = []

            def publish(payload: bytes) -> None:
                barrier.wait()
                try:
                    write_atomic_absent(target, payload)
                    outcomes.append("success")
                except FileExistsError:
                    outcomes.append("exists")

            threads = [
                threading.Thread(target=publish, args=(payload,))
                for payload in (b"first\n", b"second\n")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertCountEqual(outcomes, ["success", "exists"])
            self.assertIn(target.read_bytes(), {b"first\n", b"second\n"})

            directory = Path(temporary) / "export"
            sources = [
                Path(temporary) / "staging-a",
                Path(temporary) / "staging-b",
            ]
            for index, source in enumerate(sources):
                source.mkdir()
                (source / "value").write_text(
                    str(index), encoding="ascii"
                )
            barrier = threading.Barrier(2)
            directory_outcomes: list[str] = []

            def publish_directory(source: Path) -> None:
                barrier.wait()
                try:
                    rename_absent(source, directory)
                    directory_outcomes.append("success")
                except FileExistsError:
                    directory_outcomes.append("exists")

            threads = [
                threading.Thread(
                    target=publish_directory, args=(source,)
                )
                for source in sources
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertCountEqual(
                directory_outcomes, ["success", "exists"]
            )
            self.assertIn(
                (directory / "value").read_text(encoding="ascii"),
                {"0", "1"},
            )


class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workbench = Workbench(ROOT)
        self.raw = strict_json_bytes(CONFIG.read_bytes())

    def test_error_and_cancellation_contract(self) -> None:
        token = CancellationToken()
        self.assertFalse(token.canceled)
        result = self.workbench.stop(token)
        self.assertTrue(token.canceled)
        self.assertEqual(result["schema_version"], "varp.workbench.stop.v1")
        error = WorkbenchError("run", "RUN_ID_INVALID", "bad")
        self.assertEqual(
            set(error.envelope()),
            {
                "schema_version",
                "status",
                "command",
                "stage",
                "error_code",
                "message",
                "log",
                "rerun",
            },
        )

        events: list[dict[str, object]] = []
        canceled = CancellationToken()
        canceled.cancel()
        cancel_workbench = Workbench(ROOT, events.append)
        with self.assertRaises(WorkbenchError) as raised:
            cancel_workbench.run(
                Path("configs/examples/g08_reference.json"),
                "canceled-before-source",
                canceled,
            )
        self.assertEqual(raised.exception.error_code, "RUN_CANCELED")
        self.assertEqual(
            [(item["stage"], item["status"]) for item in events],
            [("source", "start"), ("source", "fail")],
        )

    def test_idempotent_stage_sequence_honors_cancellation(self) -> None:
        token = CancellationToken()
        token.cancel()
        operation = self.workbench._operation("run", "run:idempotent")
        with self.assertRaises(WorkbenchError) as raised:
            self.workbench._complete_idempotent_events(
                operation,
                token,
                ["python", "-m", "varp.cli", "run", "CONFIG"],
            )
        self.assertEqual(raised.exception.error_code, "RUN_CANCELED")
        self.assertEqual(
            [(item["stage"], item["status"]) for item in operation.events],
            [("trace", "start"), ("trace", "fail")],
        )

    def test_recovery_and_retained_failure_are_exact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workbench = Workbench(root)
            run_id = "recovery-test"
            attempt = "00000000"
            invocation_sha = "1" * 64
            reservation = (
                workbench.result_root
                / "reservations"
                / run_id
                / f"{attempt}.json"
            )
            write_canonical(
                reservation,
                {
                    "schema_version": "evil",
                    "run_id": run_id,
                    "attempt": attempt,
                    "invocation_sha256": invocation_sha,
                    "owner_kind": "standalone",
                    "owner_id": None,
                    "extra": True,
                },
            )
            staging = (
                workbench.result_root
                / ".staging/runs"
                / f"{run_id}.{attempt}"
            )
            staging.mkdir(parents=True)
            with self.assertRaisesRegex(
                ValueError, "reservation mismatch"
            ):
                workbench._recover_standalone_staging(
                    run_id,
                    invocation_sha,
                    ["python", "-m", "varp.cli", "run", "CONFIG"],
                )
            self.assertTrue(staging.exists())

            failure = (
                workbench.result_root
                / "failures"
                / run_id
                / attempt
            )
            failure.mkdir(parents=True)
            write_canonical(
                failure / "error.json",
                {
                    "schema_version": "varp.workbench.error.v1",
                    "status": "success",
                    "command": "evidence",
                    "stage": "parse",
                    "error_code": "RUN_CANCELED",
                    "message": "contradictory",
                    "log": str(
                        failure.relative_to(root).as_posix()
                    ),
                    "rerun": [
                        "python",
                        "-m",
                        "varp.cli",
                        "run",
                        "../secret",
                    ],
                },
            )
            write_canonical(
                failure / "events.jsonl",
                {
                    "schema_version": "wrong",
                    "operation_id": "wrong",
                    "index": 0,
                    "command": "evidence",
                    "stage": "parse",
                    "status": "fail",
                    "message": "wrong",
                },
            )
            with self.assertRaisesRegex(
                ValueError, "failure error envelope"
            ):
                workbench._validate_failure(failure)
            missing_prefix = {
                "schema_version": "varp.workbench.error.v1",
                "status": "error",
                "command": "run",
                "stage": "trace",
                "error_code": "RUN_CANCELED",
                "message": "run canceled",
                "log": str(failure.relative_to(root).as_posix()),
                "rerun": [
                    "python",
                    "-m",
                    "varp.cli",
                    "run",
                    "CONFIG",
                    "--run-id",
                    run_id,
                ],
            }
            write_canonical(failure / "error.json", missing_prefix)
            write_atomic(
                failure / "events.jsonl",
                b"".join(
                    canonical_json(event)
                    for event in (
                        {
                            "schema_version":
                                "varp.workbench.event.v1",
                            "operation_id": f"run:{run_id}",
                            "index": 0,
                            "command": "run",
                            "stage": "trace",
                            "status": "start",
                            "message": "start trace",
                        },
                        {
                            "schema_version":
                                "varp.workbench.event.v1",
                            "operation_id": f"run:{run_id}",
                            "index": 1,
                            "command": "run",
                            "stage": "trace",
                            "status": "fail",
                            "message": "fail trace: RUN_CANCELED",
                        },
                    )
                ),
            )
            with self.assertRaisesRegex(
                ValueError, "stage prefix mismatch"
            ):
                workbench._validate_failure(failure)
            impossible = {
                "schema_version": "varp.workbench.error.v1",
                "status": "error",
                "command": "run",
                "stage": "evidence",
                "error_code": "EVIDENCE_DESTINATION_EXISTS",
                "message": "SUPERSECRET",
                "log": str(failure.relative_to(root).as_posix()),
                "rerun": [
                    "python",
                    "-m",
                    "varp.cli",
                    "run",
                    "SUPERSECRET",
                    "--run-id",
                    run_id,
                ],
            }
            write_canonical(failure / "error.json", impossible)
            write_atomic(
                failure / "events.jsonl",
                b"".join(
                    canonical_json(event)
                    for event in (
                        {
                            "schema_version":
                                "varp.workbench.event.v1",
                            "operation_id": f"run:{run_id}",
                            "index": 0,
                            "command": "run",
                            "stage": "evidence",
                            "status": "start",
                            "message": "start evidence",
                        },
                        {
                            "schema_version":
                                "varp.workbench.event.v1",
                            "operation_id": f"run:{run_id}",
                            "index": 1,
                            "command": "run",
                            "stage": "evidence",
                            "status": "fail",
                            "message":
                                "fail evidence: "
                                "EVIDENCE_DESTINATION_EXISTS",
                        },
                    )
                ),
            )
            with self.assertRaisesRegex(
                ValueError, "failure error envelope"
            ):
                workbench._validate_failure(failure)

    def test_preidentity_inspect_failure_emits_closed_stream(self) -> None:
        events: list[dict[str, object]] = []
        workbench = Workbench(ROOT, events.append)
        with self.assertRaises(WorkbenchError):
            workbench.inspect(Path("configs/examples/missing.json"))
        self.assertEqual(len(events), 2)
        self.assertTrue(
            str(events[0]["operation_id"]).startswith("pre:inspect:")
        )
        self.assertEqual(events[0]["status"], "start")
        self.assertEqual(events[1]["status"], "fail")
        events.clear()
        with self.assertRaises(WorkbenchError) as unsupported:
            workbench.inspect({1: "not a JSON object key"})  # type: ignore[dict-item]
        self.assertEqual(
            unsupported.exception.error_code, "CONFIG_PARSE"
        )
        self.assertEqual(
            events[0]["operation_id"],
            "pre:inspect:"
            + sha256_bytes(b"unsupported-api-input")[:16],
        )

    def test_doctor_and_inspect_api(self) -> None:
        doctor = self.workbench.doctor()
        self.assertEqual(doctor["g08_contract_sha256"], G08_CONTRACT_SHA256)
        inspected = self.workbench.inspect(self.raw)
        self.assertEqual(
            inspected["workload_profile"]["name"], "attention"
        )
        self.assertEqual(inspected["resolved_config"]["run"]["seed"], 7)
        self.assertEqual(
            [item["kind"] for item in inspected["plugins"]],
            ["workload", "queue", "mapping", "prefetch"],
        )

    def test_inspect_rejects_unsupported_geometry(self) -> None:
        invalid = deepcopy(self.raw)
        invalid["workload"]["n"] = 1153
        with self.assertRaises(WorkbenchError) as raised:
            self.workbench.inspect(invalid)
        self.assertEqual(raised.exception.error_code, "CONFIG_UNSUPPORTED")

    def test_callback_failure_is_closed(self) -> None:
        def callback(_: dict[str, object]) -> None:
            raise RuntimeError("callback object address must not leak")

        workbench = Workbench(ROOT, callback)
        with self.assertRaises(WorkbenchError) as raised:
            workbench.inspect(self.raw)
        self.assertEqual(raised.exception.error_code, "CALLBACK_FAILED")
        self.assertNotIn("0x", raised.exception.message)

        delivered = 0

        def terminal_callback(_: dict[str, object]) -> None:
            nonlocal delivered
            delivered += 1
            if delivered == 2:
                raise RuntimeError("terminal callback")

        terminal_workbench = Workbench(ROOT, terminal_callback)
        with self.assertRaises(WorkbenchError) as terminal:
            terminal_workbench.inspect(self.raw)
        self.assertEqual(
            terminal.exception.error_code, "CALLBACK_FAILED"
        )

    def test_private_artifact_production_and_independent_validation(self) -> None:
        resolved = self.workbench._resolve_config(
            "run",
            self.raw,
            ["python", "-m", "varp.cli", "run", "CONFIG"],
        )
        plugins = self.workbench._plugin_records(
            resolved,
            "run",
            ["python", "-m", "varp.cli", "run", "CONFIG"],
        )
        operation = self.workbench._operation("run", "run:unit-artifact")
        for stage in ("source", "config", "plugins"):
            operation.start(stage)
            operation.terminal(stage, "pass")
        with tempfile.TemporaryDirectory() as temporary:
            staging = Path(temporary)
            config_sha = sha256_bytes(canonical_json(resolved))
            self.workbench._write_run_artifacts(
                staging,
                run_id="unit-artifact",
                raw_bytes=canonical_json(self.raw),
                resolved=resolved,
                operation=operation,
                commit="0" * 40,
                sources=sorted(
                    [
                        {
                            "path": (
                                f"plugins/{item['kind']}/"
                                f"{item['name']}/manifest.json"
                            ),
                            "mode": "100644",
                            "sha256": item["manifest_sha256"],
                        }
                        for item in plugins
                    ],
                    key=lambda item: item["path"],
                ),
                plugins=plugins,
                invocation={
                    "command": "run",
                    "config_sha256": config_sha,
                    "run_id": "unit-artifact",
                },
                token=None,
                rerun=[
                    "python",
                    "-m",
                    "varp.cli",
                    "run",
                    "CONFIG",
                    "--run-id",
                    "unit-artifact",
                ],
            )
            manifest = self.workbench._validate_run(
                staging, verify_source=False
            )
            self.assertEqual(set(path.name for path in staging.iterdir()), RUN_FILES)
            self.assertEqual(manifest["run_id"], "unit-artifact")
            events = [
                json.loads(line)
                for line in (staging / "events.jsonl").read_text().splitlines()
            ]
            self.assertEqual(len(events), 14)
            self.assertEqual(events[-1]["message"], "pass artifacts")
            original_manifest = deepcopy(manifest)
            invalid_id = deepcopy(original_manifest)
            invalid_id["run_id"] = "bad/id"
            write_canonical(staging / "manifest.json", invalid_id)
            write_atomic(
                staging / "checksums.sha256",
                checksum_lines(
                    staging, sorted(RUN_FILES - {"checksums.sha256"})
                ),
            )
            with self.assertRaisesRegex(ValueError, "manifest identity"):
                self.workbench._validate_run(
                    staging, verify_source=False
                )
            symbolic_commit = deepcopy(original_manifest)
            symbolic_commit["producer_commit"] = "HEAD"
            write_canonical(staging / "manifest.json", symbolic_commit)
            write_atomic(
                staging / "checksums.sha256",
                checksum_lines(
                    staging, sorted(RUN_FILES - {"checksums.sha256"})
                ),
            )
            with self.assertRaisesRegex(ValueError, "manifest identity"):
                self.workbench._validate_run(
                    staging, verify_source=False
                )
            write_canonical(staging / "manifest.json", original_manifest)
            write_atomic(
                staging / "checksums.sha256",
                checksum_lines(
                    staging, sorted(RUN_FILES - {"checksums.sha256"})
                ),
            )
            with (staging / "result.i32le.bin").open("r+b") as stream:
                first = stream.read(1)
                stream.seek(0)
                stream.write(bytes([first[0] ^ 1]))
            with self.assertRaises(ValueError):
                self.workbench._validate_run(
                    staging, verify_source=False
                )

    def test_plan_expansion_has_four_stable_cases(self) -> None:
        plan = strict_json_bytes(
            (ROOT / "configs/experiments/g08_cli_sweep.json").read_bytes()
        )
        loaded, loaded_bytes, loaded_path, _ = (
            self.workbench._load_json_input(
                "sweep",
                Path("configs/experiments/g08_cli_sweep.json"),
                tracked=True,
                commit=producer_commit(ROOT),
                kind="PLAN",
            )
        )
        validate_instance(
            load_schema("experiment_plan.schema.json"), loaded
        )
        self.assertEqual(loaded, plan)
        self.assertEqual(loaded_bytes, canonical_json(plan))
        self.assertEqual(
            loaded_path, "configs/experiments/g08_cli_sweep.json"
        )
        expanded = self.workbench._expand_plan(plan, self.raw)
        self.assertEqual(len(expanded), 4)
        self.assertEqual(
            [item[0]["workload"]["n"] for item in expanded],
            [1152, 1153, 1152, 1153],
        )

    def test_snapshot_is_immutable_and_append_only(self) -> None:
        plan_bytes = (
            ROOT / "configs/experiments/g08_cli_sweep.json"
        ).read_bytes()
        base_bytes = CONFIG.read_bytes()
        plan = strict_json_bytes(plan_bytes)
        expanded = self.workbench._expand_plan(plan, self.raw)
        binding = {
            "schema_version": "varp.workbench.sweep-binding.v1",
            "sweep_id": plan["experiment_id"],
            "plan_sha256": sha256_bytes(plan_bytes),
            "producer_commit": "0" * 40,
            "g08_contract_sha256": G08_CONTRACT_SHA256,
            "request_contract_version": "2.0.0",
            "request_contract_sha256":
                "7c9fcf3f32c210d8610d290f5121b7686378a8fe00ce66638f5081c46ebcdd05",
            "plan_path": "configs/experiments/g08_cli_sweep.json",
            "base_config_path": "configs/examples/g08_reference.json",
            "base_config_blob_sha256": sha256_bytes(base_bytes),
            "base_config_input_sha256": sha256_bytes(base_bytes),
            "source_inputs_sha256": "1" * 64,
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "sweep"
            self.workbench._initial_sweep(
                root,
                plan_bytes=plan_bytes,
                base_bytes=base_bytes,
                binding=binding,
                expanded=expanded,
            )
            cases, attempts, first = self.workbench._read_snapshot(root)
            original = (
                root / "snapshots" / first / "cases.jsonl"
            ).read_bytes()
            second = self.workbench._snapshot(
                root,
                cases,
                attempts,
                binding,
                sha256_bytes(base_bytes),
            )
            self.assertEqual(first, "00000000")
            self.assertEqual(second, "00000001")
            self.assertEqual(
                (root / "snapshots" / first / "cases.jsonl").read_bytes(),
                original,
            )
            cases, attempts, current = self.workbench._read_snapshot(root)
            self.assertEqual(current, second)
            self.assertTrue(
                all(case["status"] == "pending" for case in cases)
            )
            self.assertEqual(attempts, [])

            forged_error = WorkbenchError(
                "sweep",
                "INTERNAL_ERROR",
                "forged",
                stage="sweep",
            ).envelope()
            forged_record = self.workbench._attempt_record(
                cases[0],
                status="execution_failed",
                run_attempt=None,
                run_path=None,
                failure_path="../outside",
                error=forged_error,
            )
            attempts.append(forged_record)
            cases[0].update(
                status="execution_failed",
                attempts=1,
                run_attempt=None,
                failure_path="../outside",
                error=forged_error,
            )
            with self.assertRaises(ValueError):
                self.workbench._snapshot(
                    root,
                    cases,
                    attempts,
                    binding,
                    sha256_bytes(base_bytes),
                )
            self.assertFalse(
                (root / "snapshots/00000002").exists()
            )
            self.assertEqual(
                (root / "CURRENT").read_text(encoding="ascii"),
                "00000001\n",
            )
            for candidate in root.glob(".snapshot-*"):
                shutil.rmtree(candidate)
            cases, attempts, _ = self.workbench._read_snapshot(root)
            canceled_error = WorkbenchError(
                "sweep",
                "RUN_CANCELED",
                "sweep canceled before case execution",
                stage="sweep",
                log="../outside",
                rerun=[
                    "python",
                    "-m",
                    "varp.cli",
                    "sweep",
                    "configs/experiments/g08_cli_sweep.json",
                    "--resume",
                ],
            ).envelope()
            canceled_record = self.workbench._attempt_record(
                cases[0],
                status="canceled",
                run_attempt=None,
                run_path=None,
                failure_path=None,
                error=canceled_error,
            )
            attempts.append(canceled_record)
            cases[0].update(
                status="canceled",
                attempts=1,
                run_attempt=None,
                failure_path=None,
                error=canceled_error,
            )
            with self.assertRaisesRegex(
                ValueError, "unretained attempt"
            ):
                self.workbench._snapshot(
                    root,
                    cases,
                    attempts,
                    binding,
                    sha256_bytes(base_bytes),
                )
            self.assertFalse(
                (root / "snapshots/00000002").exists()
            )


class CliTests(unittest.TestCase):
    def _run(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "varp.cli", *arguments],
            cwd=ROOT,
            env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "src")},
            text=True,
            capture_output=True,
            check=False,
        )

    def test_json_success_and_usage_error(self) -> None:
        success = self._run("doctor", "--json")
        self.assertEqual(success.returncode, 0, success.stderr)
        self.assertEqual(json.loads(success.stdout)["status"], "success")
        usage = self._run("compare", "only-one", "--json")
        self.assertEqual(usage.returncode, 5)
        error = json.loads(usage.stderr)
        self.assertEqual(error["error_code"], "COMPARE_ARITY")
        self.assertEqual(error["stage"], "compare")
        self.assertIsNone(error["log"])

    def test_invalid_id_has_parse_exit_and_no_traceback(self) -> None:
        result = self._run(
            "run",
            "configs/examples/g08_reference.json",
            "--run-id",
            "bad/id",
            "--json",
        )
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)
        error = json.loads(result.stderr)
        self.assertEqual(error["error_code"], "RUN_ID_INVALID")
        self.assertEqual(error["stage"], "parse")
        secret = self._run("doctor", "--password=SUPERSECRET")
        self.assertEqual(secret.returncode, 2)
        self.assertNotIn("SUPERSECRET", secret.stderr)


if __name__ == "__main__":
    unittest.main()
