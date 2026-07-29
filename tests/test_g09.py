"""Qt-free G09 model and contract checks."""

from __future__ import annotations

from pathlib import Path
import ast
import unittest

from varp.gui_model import (
    GuiError,
    evidence_destination,
    reference_config,
    structure_preset,
    waveform_record,
)
from varp.workbench_support import sha256_file


ROOT = Path(__file__).resolve().parents[1]


class G09ModelTest(unittest.TestCase):
    def test_atomic_structure_presets_are_valid(self) -> None:
        raw = reference_config(ROOT)
        preset_a, inspected_a = structure_preset(raw, "A", root=ROOT)
        preset_d, inspected_d = structure_preset(
            preset_a, "D", root=ROOT
        )
        self.assertEqual(
            (
                inspected_a["resolved_config"]["architecture"]["structure"],
                inspected_a["resolved_config"]["memory"]["channels"],
                inspected_a["resolved_config"]["links"]["count"],
            ),
            ("A", 1, 0),
        )
        self.assertEqual(
            (
                inspected_d["resolved_config"]["architecture"]["structure"],
                inspected_d["resolved_config"]["memory"]["channels"],
                inspected_d["resolved_config"]["links"]["count"],
            ),
            ("D", 4, 2),
        )
        self.assertEqual(raw["architecture"]["structure"], "D")
        self.assertEqual(preset_d["architecture"]["structure"], "D")

    def test_waveform_dry_run_is_host_independent(self) -> None:
        self.assertEqual(
            waveform_record(
                "results/runs/g04-memory-fpga/waveform.vcd",
                root=ROOT,
            ),
            {
                "program": "gtkwave",
                "arguments": [
                    "results/runs/g04-memory-fpga/waveform.vcd"
                ],
            },
        )
        with self.assertRaises(GuiError):
            waveform_record("README.md", root=ROOT)

    def test_evidence_destination_defers_existing_path_to_service(self) -> None:
        existing = evidence_destination("README.md", root=ROOT)
        self.assertEqual(existing.relative, "README.md")
        with self.assertRaises(ValueError):
            evidence_destination("../outside", root=ROOT)

    def test_contract_font_and_dependency_lock(self) -> None:
        self.assertEqual(
            sha256_file(ROOT / "assets/fonts/DejaVuSans.ttf"),
            "ae7b7855e115a5966d8b1b3f80f254ccc117ec86f9965e202ee2940453837280",
        )
        contract = (
            ROOT / "docs/decisions/G09_gui_workbench_contract.md"
        ).read_text(encoding="utf-8")
        self.assertIn("PySide6 6.11.1", contract)
        self.assertIn("GUI_SMOKE_RESULT_ROOT_NOT_EMPTY", contract)
        self.assertNotIn("first selected run", contract)

    def test_gui_sources_do_not_import_cli_or_subprocess(self) -> None:
        for relative in ("src/varp/gui.py", "src/varp/gui_model.py"):
            source = (ROOT / relative).read_text(encoding="utf-8")
            tree = ast.parse(source)
            imported = {
                alias.name
                for node in ast.walk(tree)
                if isinstance(node, (ast.Import, ast.ImportFrom))
                for alias in node.names
            }
            self.assertNotIn("subprocess", imported)
            self.assertNotIn("varp.cli", imported)


if __name__ == "__main__":
    unittest.main()
