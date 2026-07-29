"""Unit checks for the bounded G08 evidence harness."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from varp import g08
from varp.workbench_support import write_atomic


ROOT = Path(__file__).resolve().parents[1]


class G08EvidenceTest(unittest.TestCase):
    def test_matrix_closure_is_locked(self) -> None:
        self.assertEqual(len(g08.SUCCESS_COMMANDS), 9)
        self.assertEqual(len(g08.ERROR_CASES), 14)
        self.assertEqual(g08.RUN_ID, "g08-reference")
        self.assertEqual(
            g08.EVIDENCE_RELATIVE,
            Path("results/runs/g08-cli-workbench"),
        )

    def test_normalization_replaces_only_project_root(self) -> None:
        payload = {
            "path": str(ROOT / "build/item"),
            "relative": "results/workbench/run",
        }
        self.assertEqual(
            g08._normalize(payload, ROOT),
            {
                "path": "$PROJECT/build/item",
                "relative": "results/workbench/run",
            },
        )

    def test_recursive_checksums_bind_nested_inventory(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / "build") as temporary:
            evidence = Path(temporary)
            (evidence / "commands").mkdir()
            write_atomic(evidence / "report.md", b"report\n")
            write_atomic(evidence / "commands/success.jsonl", b"")
            g08._write_recursive_checksums(evidence)
            self.assertEqual(g08._verify_recursive_checksums(evidence), 2)
            write_atomic(evidence / "report.md", b"changed\n")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                g08._verify_recursive_checksums(evidence)

    def test_error_assertion_rejects_near_match(self) -> None:
        expected = g08._expected_error_envelopes()["usage"]
        near_match = dict(expected)
        near_match["message"] = "invalid command line!"
        with self.assertRaisesRegex(ValueError, "invalid usage"):
            g08._assert_error(
                "usage",
                "cli",
                near_match,
                2,
                expected,
                ROOT,
            )


if __name__ == "__main__":
    unittest.main()
