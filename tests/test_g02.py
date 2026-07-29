from __future__ import annotations

import unittest

from varp.g02 import (
    DEFAULT_RUN_ID,
    INPUTS,
    PROHIBITED_CLAIMS,
    STAGES,
    validate_provenance,
)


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

    def test_provenance_and_claim_boundary_mutations_are_rejected(self) -> None:
        commit = "1" * 40
        manifest = {
            "producer_commit": commit,
            "clean_source": True,
        }
        git_state = {
            "producer_commit": commit,
            "producer_status": "",
            "clean_source_kind": "git archive",
            "clean_source_commit": commit,
        }
        audit = {
            "claims": [],
            "prohibited_claims": sorted(PROHIBITED_CLAIMS),
            "build_validation_checks": [
                {"id": "G02-B01", "status": "supported_build_claim"}
            ],
        }
        self.assertEqual(
            validate_provenance(manifest, git_state, audit), commit
        )
        with self.assertRaisesRegex(ValueError, "clean source"):
            validate_provenance(
                {**manifest, "clean_source": False}, git_state, audit
            )
        with self.assertRaisesRegex(ValueError, "provenance"):
            validate_provenance(
                manifest,
                {**git_state, "producer_status": "DIRTY"},
                audit,
            )
        with self.assertRaisesRegex(ValueError, "claim boundary"):
            validate_provenance(
                manifest, git_state, {**audit, "prohibited_claims": []}
            )
