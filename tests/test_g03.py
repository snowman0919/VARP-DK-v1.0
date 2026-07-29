from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from varp import g03


ROOT = Path(__file__).resolve().parents[1]


class G03UnitTest(unittest.TestCase):
    def test_default_run_and_stage_contract(self) -> None:
        self.assertEqual(g03.DEFAULT_RUN_ID, "g03-policy-sdk")
        self.assertEqual(
            g03.STAGES,
            ("schema_check", "plugin_check", "full_python_regression"),
        )
        self.assertIn("plugin_inventory.json", g03.REQUIRED)
        self.assertIn("rtl_parity.json", g03.REQUIRED)

    def test_capability_svg_is_accessible_source(self) -> None:
        path = ROOT / "docs/figures/G03_plugin_capabilities.svg"
        root = ET.parse(path).getroot()
        namespace = {"svg": "http://www.w3.org/2000/svg"}
        self.assertIsNotNone(root.find("svg:title", namespace))
        self.assertIsNotNone(root.find("svg:desc", namespace))
        self.assertGreaterEqual(len(root.findall("svg:rect", namespace)), 5)

    def test_claim_boundary_is_explicit(self) -> None:
        self.assertIn(
            "DRAM timing or bandwidth correctness",
            g03.PROHIBITED_CLAIMS,
        )

    def test_metadata_mutations_are_rejected(self) -> None:
        producer = "a" * 40
        contract_sha = "b" * 64
        inputs = [{"path": "source.txt", "sha256": "c" * 64}]
        plugins = [
            {
                "kind": "mapping",
                "name": "example",
                "api_version": "1.0.0",
                "implementation_version": "1.0.0",
                "manifest": "plugins/example/manifest.json",
                "scala_key": "example.Provider",
            }
        ]
        manifest = {
            "schema_version": 1,
            "goal": "G03",
            "run_id": "run",
            "producer_commit": producer,
            "contract_version": "1.1.0",
            "contract_sha256": contract_sha,
            "clean_source": True,
            "reproduce": "make g03 G03_RUN_ID=run",
            "inputs": inputs,
            "visualization": "capabilities.svg",
        }
        inventory = {"plugins": plugins}
        checks = {
            "canonical_fixture_python_passed": True,
            "documented_example_discovered": True,
            "documented_example_scala_is_plugin_local": True,
            "inventory_fresh": True,
            "python_tests": True,
            "rtl_fixture_sha256": "d" * 64,
            "scala_compiled": True,
            "trace_equal": True,
            "verilator_passed": True,
        }
        parity = {
            "trace_sha256": "e" * 64,
            "golden_cases": 2,
            "fixture_counts": {
                "mapping": 1,
                "queue": 0,
                "prefetch": 0,
                "workload": 0,
            },
            "checks": checks,
        }
        arguments = {
            "run_id": "run",
            "producer": producer,
            "contract_version": "1.1.0",
            "contract_sha256": contract_sha,
            "expected_inputs": inputs,
            "expected_plugins": plugins,
            "fixture_sha256": "d" * 64,
            "fixture_counts": parity["fixture_counts"],
            "expected_trace_sha256": "e" * 64,
        }
        g03.validate_metadata(manifest, inventory, parity, **arguments)
        mutations = []
        forged = copy.deepcopy(parity)
        forged["checks"]["verilator_passed"] = False
        mutations.append((manifest, inventory, forged))
        junk_inventory = {"plugins": [dict(plugins[0], name="junk")]}
        mutations.append((manifest, junk_inventory, parity))
        wrong_contract = dict(manifest, contract_sha256="f" * 64)
        mutations.append((wrong_contract, inventory, parity))
        missing_input = dict(manifest, inputs=[])
        mutations.append((missing_input, inventory, parity))
        wrong_trace = dict(parity, trace_sha256="f" * 64)
        mutations.append((manifest, inventory, wrong_trace))
        for mutated_manifest, mutated_inventory, mutated_parity in mutations:
            with self.assertRaises(ValueError):
                g03.validate_metadata(
                    mutated_manifest,
                    mutated_inventory,
                    mutated_parity,
                    **arguments,
                )

        digest = "a" * 64
        lines = [f"{digest}  one.json", f"{digest}  two.json"]
        self.assertEqual(
            len(g03.parse_checksum_index(lines, {"one.json", "two.json"})),
            2,
        )
        with self.assertRaises(ValueError):
            g03.parse_checksum_index(lines[:1], {"one.json", "two.json"})
        self.assertIn(
            "FPGA timing closure, power, thermal, or physical performance",
            g03.PROHIBITED_CLAIMS,
        )

    def test_claim_audit_mutations_are_rejected(self) -> None:
        audit = g03.expected_claim_audit()
        g03.validate_claim_audit(audit)
        mutations = []
        physical_claim = copy.deepcopy(audit)
        physical_claim["build_validation_checks"][0]["check"] = (
            "Physical FPGA performance and timing closure are proven."
        )
        mutations.append(physical_claim)
        missing_evidence = copy.deepcopy(audit)
        missing_evidence["build_validation_checks"][1]["evidence"] = []
        mutations.append(missing_evidence)
        extra_key = copy.deepcopy(audit)
        extra_key["unreviewed"] = True
        mutations.append(extra_key)
        wrong_status = copy.deepcopy(audit)
        wrong_status["build_validation_checks"][0]["status"] = (
            "supported_rtl_sim_claim"
        )
        mutations.append(wrong_status)
        for mutation in mutations:
            with self.assertRaises(ValueError):
                g03.validate_claim_audit(mutation)

    def test_summary_mutations_are_rejected(self) -> None:
        parity = {
            "golden_cases": 2,
            "fixture_counts": {
                "mapping": 1,
                "queue": 2,
                "prefetch": 3,
                "workload": 4,
            },
            "checks": {
                "inventory_fresh": True,
                "trace_equal": True,
                "verilator_passed": True,
                "documented_example_discovered": True,
                "documented_example_scala_is_plugin_local": True,
            },
        }
        inventory = {"plugins": [{"name": "one"}]}
        correctness = g03.expected_correctness(parity)
        counters = g03.expected_counters(inventory, parity, 41)
        g03.validate_correctness_record(correctness, parity)
        g03.validate_counters_record(counters, inventory, parity, 41)
        with self.assertRaises(ValueError):
            g03.validate_correctness_record({"all": True}, parity)
        with self.assertRaises(ValueError):
            g03.validate_counters_record({}, inventory, parity, 41)
        forged = dict(counters, python_tests=42)
        with self.assertRaises(ValueError):
            g03.validate_counters_record(
                forged, inventory, parity, 41
            )

    def test_environment_mutations_are_rejected(self) -> None:
        def validate(value: dict[str, object], lock: dict[str, object]) -> None:
            with patch.object(
                g03,
                "resolve_tool_locator",
                return_value=Path("/bin/true"),
            ):
                g03.validate_environment(value, lock)

        lock = json.loads(
            (ROOT / "configs/toolchains/versions.json").read_text(
                encoding="utf-8"
            )
        )
        configured_names = (
            "sbt_build",
            "scala",
            "spinalhdl",
            "scalatest",
            "pip",
            "setuptools",
            "wheel",
        )
        environment = {
            "schema_version": 1,
            "host": {
                "system": "Linux",
                "machine": "x86_64",
                "platform": "test",
                "lock_key": "x86_64-linux",
            },
            "lock": lock,
            "tools": {
                "python": {
                    "available": True,
                    "path": "$PROJECT_ROOT/.venv/bin/python",
                    "version": lock["python"],
                },
                "java": {
                    "available": True,
                    "path": "$PATH/java",
                    "version": (
                        f'openjdk version "{lock["java"]}" test'
                    ),
                },
                "sbt_wrapper": {
                    "available": True,
                    "path": "$PATH/sbt",
                    "version": lock["sbt_wrapper"],
                },
                "verilator": {
                    "available": True,
                    "path": "$PATH/verilator",
                    "version": f'Verilator {lock["verilator"]} test',
                },
                "cmake": {
                    "available": True,
                    "path": "$PROJECT_ROOT/.venv/bin/cmake",
                    "version": f'cmake version {lock["cmake"]}',
                },
                "ninja": {
                    "available": True,
                    "path": "$PROJECT_ROOT/.venv/bin/ninja",
                    "version": lock["ninja"],
                },
                "configured": {
                    name: lock[name] for name in configured_names
                },
            },
            "dramsim3": {
                "path": "/repo/build/deps/DRAMsim3",
                "available": True,
                "commit": lock["dramsim3"]["commit"],
                "remote": lock["dramsim3"]["remote"],
                "tracked_status": "",
                "license_present": True,
                "license_sha256": lock["dramsim3"][
                    "license_sha256"
                ],
                "api_sha256": lock["dramsim3"]["api_sha256"],
                "reference_config": (
                    "/repo/build/deps/DRAMsim3/"
                    + lock["dramsim3"]["reference_config"]
                ),
                "reference_config_sha256": lock["dramsim3"][
                    "reference_config_sha256"
                ],
            },
            "strict_failures": [],
        }
        validate(environment, lock)
        bad_failure = copy.deepcopy(environment)
        bad_failure["strict_failures"] = ["tool mismatch"]
        with self.assertRaises(ValueError):
            validate(bad_failure, lock)
        bad_host = copy.deepcopy(environment)
        bad_host["host"]["machine"] = "aarch64"
        with self.assertRaises(ValueError):
            validate(bad_host, lock)
        bad_tool = copy.deepcopy(environment)
        bad_tool["tools"]["verilator"]["version"] = "Verilator 0.0"
        with self.assertRaises(ValueError):
            validate(bad_tool, lock)
        bad_path = copy.deepcopy(environment)
        bad_path["tools"]["verilator"]["path"] = (
            "/nonexistent/forged-verilator"
        )
        with self.assertRaises(ValueError):
            validate(bad_path, lock)
        bad_sbt = copy.deepcopy(environment)
        bad_sbt["tools"]["sbt_wrapper"]["version"] = (
            "forged-wrapper-version"
        )
        with self.assertRaises(ValueError):
            validate(bad_sbt, lock)


if __name__ == "__main__":
    unittest.main()
