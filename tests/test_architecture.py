from __future__ import annotations

import json
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]


class ArchitectureAssetTest(unittest.TestCase):
    def test_schema_index_is_complete_and_ids_are_unique(self) -> None:
        index = json.loads(
            (ROOT / "schemas/index.json").read_text(encoding="utf-8")
        )
        names = index["canonical_order"]
        self.assertEqual(len(names), 8)
        self.assertEqual(len(names), len(set(names)))
        schemas = [
            json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8"))
            for name in names
        ]
        self.assertEqual(len({schema["$id"] for schema in schemas}), len(names))
        self.assertTrue(
            {"experiment.schema.json", "experiment_plan.schema.json"}
            <= set(names)
        )

    def test_architecture_diagram_is_accessible_svg_source(self) -> None:
        path = ROOT / "docs/figures/G02_architecture.svg"
        tree = ET.parse(path)
        root = tree.getroot()
        namespace = {"svg": "http://www.w3.org/2000/svg"}
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        self.assertTrue(root.find("svg:title", namespace).text)
        self.assertTrue(root.find("svg:desc", namespace).text)
        text = path.read_text(encoding="utf-8")
        self.assertIn("four integer-fs clock domains", text)

    def test_reference_dram_provenance_matches_toolchain_lock(self) -> None:
        config = json.loads(
            (ROOT / "configs/examples/g02_reference.json").read_text(
                encoding="utf-8"
            )
        )
        lock = json.loads(
            (ROOT / "configs/toolchains/versions.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            config["memory"]["dramsim_commit"], lock["dramsim3"]["commit"]
        )
        self.assertEqual(
            config["memory"]["config_sha256"],
            lock["dramsim3"]["reference_config_sha256"],
        )

    def test_architecture_document_locks_claim_and_structure_boundaries(self) -> None:
        text = (ROOT / "architecture.md").read_text(encoding="utf-8")
        for phrase in (
            "Structure constraints",
            "RequestV1",
            "RawEventV1",
            "four clocks",
            "Claim boundary",
            "append-only",
        ):
            self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
