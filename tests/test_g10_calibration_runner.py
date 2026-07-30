from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from varp.g10_calibration import build_calibration_policy
from varp.g10_calibration_runner import _run_timed, run_calibration_pilot
from varp.g10_execution import build_successor_plan
from varp.g10_profiles import derive_channel_profile


ROOT = Path(__file__).resolve().parents[1]


class G10CalibrationRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cases = build_successor_plan(
            ROOT, "b" * 64, "c" * 64
        )["cases"]
        cls.policy = build_calibration_policy(ROOT, cls.cases)

    def fixture(
        self, pilot_index: int = 0
    ) -> tuple[
        tempfile.TemporaryDirectory[str],
        dict,
        dict,
        Path,
        Path,
        Path,
        Path,
        Path,
    ]:
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        pilot = self.policy["pilots"][pilot_index]
        base = next(
            row
            for row in self.cases
            if row["execution_case_id"]
            == pilot["base_execution_case_id"]
        )
        executable = root / "cosim"
        executable.write_bytes(b"fixture")
        executable.chmod(0o700)
        profile = root / "profile.ini"
        derive_channel_profile(
            ROOT,
            profile,
            pilot["dram_profile"]["rate_mtps"],
            pilot["dram_profile"]["channels"],
        )
        evidence = root / "evidence"
        dramsim = root / "dramsim"
        evidence.mkdir()
        dramsim.mkdir()
        logs = root / "logs"
        return (
            temporary,
            pilot,
            base,
            executable,
            profile,
            evidence,
            dramsim,
            logs,
        )

    def test_measures_one_non_scientific_pilot(self) -> None:
        (
            temporary,
            pilot,
            base,
            executable,
            profile,
            evidence,
            dramsim,
            logs,
        ) = self.fixture()
        self.addCleanup(temporary.cleanup)

        def timed(_command: tuple[str, ...], peak: Path):
            peak.write_text("123\n", encoding="ascii")
            (evidence / "raw").write_bytes(b"raw evidence")
            (dramsim / "stats").write_bytes(b"stats")
            return 0, 456, b"out\n", b""

        report = {
            "execution_case_id": pilot["pilot_identity_sha256"],
            "original_case_id": base["original_case_id"],
            "measured_requests": pilot["demand_requests"],
            "measured_native_transactions": 2 * pilot["demand_requests"],
            "measured_prefetch_event_counts": {},
            "g07_replay": {"valid": True},
        }
        with (
            patch(
                "varp.g10_calibration_runner._run_timed",
                side_effect=timed,
            ),
            patch(
                "varp.g10_calibration_runner.materialize_g07_evidence"
            ),
            patch(
                "varp.g10_calibration_runner.validate_raw_evidence",
                return_value=report,
            ),
        ):
            record = run_calibration_pilot(
                ROOT,
                pilot,
                base,
                executable,
                profile,
                evidence,
                dramsim,
                logs,
                compile_ns=10,
                compile_cache_hit=False,
            )
        self.assertGreater(record["runtime_ns"], 0)
        self.assertGreaterEqual(record["peak_rss_bytes"], 123 * 1024)
        self.assertEqual(record["prefetch_commands"], 0)
        self.assertEqual((logs / "stdout.log").read_bytes(), b"out\n")
        self.assertFalse(record.get("scientific_observation", False))

    def test_failed_process_is_retained_but_not_promoted(self) -> None:
        (
            temporary,
            pilot,
            base,
            executable,
            profile,
            evidence,
            dramsim,
            logs,
        ) = self.fixture()
        self.addCleanup(temporary.cleanup)

        def failed(_command: tuple[str, ...], peak: Path):
            peak.write_text(
                "Command exited with non-zero status 7\n10\n",
                encoding="ascii",
            )
            return 7, 100, b"partial\n", b"failed\n"

        with patch(
            "varp.g10_calibration_runner._run_timed",
            side_effect=failed,
        ):
            with self.assertRaisesRegex(RuntimeError, "exit status 7"):
                run_calibration_pilot(
                    ROOT,
                    pilot,
                    base,
                    executable,
                    profile,
                    evidence,
                    dramsim,
                    logs,
                    compile_ns=10,
                    compile_cache_hit=False,
                )
        self.assertEqual((logs / "stdout.log").read_bytes(), b"partial\n")
        self.assertEqual((logs / "stderr.log").read_bytes(), b"failed\n")

    def test_gnu_time_nonzero_status_line_does_not_mask_peak_rss(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            peak = Path(directory) / "peak.txt"
            returncode, runtime_ns, stdout, stderr = _run_timed(
                ("/bin/sh", "-c", "exit 7"),
                peak,
            )
            self.assertEqual(returncode, 7)
            self.assertGreater(runtime_ns, 0)
            self.assertEqual(stdout, b"")
            self.assertEqual(stderr, b"")
            self.assertGreater(int(peak.read_text().splitlines()[-1]), 0)


if __name__ == "__main__":
    unittest.main()
