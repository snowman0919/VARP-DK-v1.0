from __future__ import annotations

import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from varp import g04


ROOT = Path(__file__).resolve().parents[1]


class G04UnitTest(unittest.TestCase):
    def test_default_run_and_stage_contract(self) -> None:
        self.assertEqual(g04.DEFAULT_RUN_ID, "g04-memory-fpga")
        self.assertEqual(
            g04.STAGES,
            (
                "g04_rtl",
                "schema_check",
                "plugin_check",
                "full_python_regression",
            ),
        )
        self.assertIn("waveform.vcd", g04.REQUIRED)
        self.assertIn("command_contract.json", g04.REQUIRED)

    def test_architecture_svg_is_accessible_source(self) -> None:
        path = ROOT / "docs/figures/G04_memory_pipeline.svg"
        root = ET.parse(path).getroot()
        namespace = {"svg": "http://www.w3.org/2000/svg"}
        self.assertIsNotNone(root.find("svg:title", namespace))
        self.assertIsNotNone(root.find("svg:desc", namespace))
        self.assertGreaterEqual(len(root.findall("svg:rect", namespace)), 8)

    def test_command_contract_mutations_are_rejected(self) -> None:
        g04.validate_command_contract(copy.deepcopy(g04.COMMAND_CONTRACT))
        mutations = []
        mutated_request = copy.deepcopy(g04.COMMAND_CONTRACT)
        mutated_request["request_v1_mutated"] = True
        mutations.append(mutated_request)
        missing_identity = copy.deepcopy(g04.COMMAND_CONTRACT)
        missing_identity["command_identity"].remove("epoch")
        mutations.append(missing_identity)
        missing_completion = copy.deepcopy(g04.COMMAND_CONTRACT)
        missing_completion["completion_fields"].remove(
            "internal_burst_index"
        )
        mutations.append(missing_completion)
        wrong_order = copy.deepcopy(g04.COMMAND_CONTRACT)
        wrong_order["response_order"] = "completion order"
        mutations.append(wrong_order)
        for mutation in mutations:
            with self.assertRaises(ValueError):
                g04.validate_command_contract(mutation)

    def test_claim_audit_mutations_are_rejected(self) -> None:
        audit = g04.expected_claim_audit()
        g04.validate_claim_audit(audit)
        mutations = []
        physical_claim = copy.deepcopy(audit)
        physical_claim["build_validation_checks"][0]["check"] = (
            "Physical FPGA timing closure and DDR bandwidth are proven."
        )
        mutations.append(physical_claim)
        missing_evidence = copy.deepcopy(audit)
        missing_evidence["build_validation_checks"][0]["evidence"] = []
        mutations.append(missing_evidence)
        extra_key = copy.deepcopy(audit)
        extra_key["unreviewed"] = True
        mutations.append(extra_key)
        for mutation in mutations:
            with self.assertRaises(ValueError):
                g04.validate_claim_audit(mutation)

    def test_correctness_mutations_are_rejected(self) -> None:
        correctness = g04.expected_correctness()
        g04.validate_correctness(correctness)
        forged = copy.deepcopy(correctness)
        forged["deterministic_aggregation_passed"] = False
        with self.assertRaises(ValueError):
            g04.validate_correctness(forged)
        with self.assertRaises(ValueError):
            g04.validate_correctness({"all": True})

    def test_plugin_check_requires_exact_source_bound_checks(self) -> None:
        plugins, fixture_sha256, fixture_counts = (
            g04._plugin_expectations(ROOT)
        )
        trace_sha256 = "d" * 64
        checks = {
            name: (
                fixture_sha256
                if name == "rtl_fixture_sha256"
                else True
            )
            for name in g04.REQUIRED_PLUGIN_CHECKS
        }
        result = {
            "schema_version": 1,
            "status": "pass",
            "trace_sha256": trace_sha256,
            "golden_cases": len(plugins) + 1,
            "fixture_counts": fixture_counts,
            "plugins": plugins,
            "checks": checks,
        }
        arguments = {
            "expected_plugins": plugins,
            "fixture_sha256": fixture_sha256,
            "fixture_counts": fixture_counts,
            "trace_sha256": trace_sha256,
        }
        g04.validate_plugin_result(result, **arguments)
        missing_checks = copy.deepcopy(result)
        missing_checks["checks"] = {}
        with self.assertRaises(ValueError):
            g04.validate_plugin_result(missing_checks, **arguments)
        wrong_fixture = copy.deepcopy(result)
        wrong_fixture["checks"]["rtl_fixture_sha256"] = "e" * 64
        with self.assertRaises(ValueError):
            g04.validate_plugin_result(wrong_fixture, **arguments)
        missing_plugin = copy.deepcopy(result)
        missing_plugin["plugins"] = plugins[:-1]
        with self.assertRaises(ValueError):
            g04.validate_plugin_result(missing_plugin, **arguments)

    def test_waveform_hash_is_anchored_outside_mutable_bundle(self) -> None:
        producer = "a" * 40
        waveform_text = "\n".join(g04.REQUIRED_WAVEFORM_SIGNALS) + "\n"
        provenance = {
            "schema_version": 1,
            "waveform": "waveform.vcd",
            "sha256": g04.EXPECTED_WAVEFORM_SHA256,
            "format": "VCD",
            "timescale": "1ps",
            "simulator": "Verilator",
            "test": (
                "internal bursts preserve RequestV1 and reorder unique "
                "completions"
            ),
            "seed": 1025,
            "producer_commit": producer,
        }
        with tempfile.TemporaryDirectory() as temporary:
            waveform = Path(temporary) / "waveform.vcd"
            waveform.write_text(waveform_text, encoding="utf-8")
            with patch.object(
                g04,
                "sha256",
                return_value=g04.EXPECTED_WAVEFORM_SHA256,
            ):
                g04.validate_waveform_evidence(
                    waveform, provenance, producer
                )
            forged_hash = "e" * 64
            forged = copy.deepcopy(provenance)
            forged["sha256"] = forged_hash
            with patch.object(
                g04,
                "sha256",
                return_value=forged_hash,
            ):
                with self.assertRaises(ValueError):
                    g04.validate_waveform_evidence(
                        waveform, forged, producer
                    )

    def test_rtl_log_rejects_failed_summary_with_marker(self) -> None:
        valid = "\n".join(
            (
                g04.RTL_MARKER,
                "[info] Total number of tests run: 6",
                g04.RTL_SUCCESS_SUMMARY,
                g04.RTL_ALL_PASSED,
            )
        )
        self.assertEqual(g04.validate_rtl_log(valid), 6)
        failed = valid.replace(
            g04.RTL_SUCCESS_SUMMARY,
            (
                "[info] Tests: succeeded 0, failed 6, canceled 0, "
                "ignored 0, pending 0"
            ),
        ).replace(g04.RTL_ALL_PASSED, "[info] *** 6 TESTS FAILED ***")
        with self.assertRaises(ValueError):
            g04.validate_rtl_log(failed)

    def test_source_and_document_contracts_are_explicit(self) -> None:
        rtl = (
            ROOT / "hw/src/main/scala/varp/memory/MemoryFpga.scala"
        ).read_text(encoding="utf-8")
        decision = (
            ROOT / "docs/decisions/G04_internal_burst_contract.md"
        ).read_text(encoding="utf-8")
        for token in (
            "internalBurstIndex",
            "runEpoch",
            "prefetchQueue",
            "prefetchIdsExhausted",
            "duplicateResponses",
            "tagMismatches",
        ):
            self.assertIn(token, rtl)
        for phrase in (
            "without changing RequestV1",
            "duplicate internal burst completions",
            "status priority",
            "runEpoch",
        ):
            self.assertIn(phrase, decision)

    def test_input_closure_includes_g04_sources(self) -> None:
        paths = set(g04._inputs(ROOT))
        for path in (
            "hw/src/main/scala/varp/memory/MemoryFpga.scala",
            "hw/src/test/scala/varp/MemoryFpgaSpec.scala",
            "docs/claim_audits/G04.md",
            "docs/decisions/G04_internal_burst_contract.md",
            "docs/figures/G04_memory_pipeline.svg",
            "docs/memory_fpga.md",
            "docs/stage_reports/G04.md",
            "src/varp/g04.py",
            "tests/test_g04.py",
        ):
            self.assertIn(path, paths)


if __name__ == "__main__":
    unittest.main()
