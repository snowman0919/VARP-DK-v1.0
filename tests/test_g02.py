from __future__ import annotations

import unittest

from varp.g02 import DEFAULT_RUN_ID, INPUTS, STAGES


class G02UnitTest(unittest.TestCase):
    def test_default_run_and_stage_contract(self) -> None:
        self.assertEqual(DEFAULT_RUN_ID, "g02-architecture-lock")
        self.assertEqual(
            STAGES,
            ("schema_check", "full_python_regression", "generated_fresh"),
        )

    def test_canonical_inputs_cover_all_schemas_and_visual(self) -> None:
        schema_inputs = [name for name in INPUTS if name.startswith("schemas/")]
        self.assertEqual(len(schema_inputs), 9)
        self.assertIn("docs/figures/G02_architecture.svg", INPUTS)

