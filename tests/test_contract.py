from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import unittest

from varp.contracts import (
    ContractError,
    load_schema,
    resolve_experiment_input,
    validate_chip_link_transaction,
    validate_experiment,
    validate_g05_raw_event,
    validate_g06_raw_event,
    validate_metric_row,
    validate_plugin_manifest,
    validate_raw_event_ledger,
    validate_transaction,
)
from varp.generated_contract import (
    CONTRACT_SHA256,
    METRIC_FIELDS,
    REQUEST_FIELDS,
    RESPONSE_FIELDS,
    Request,
    Response,
    SCHEMA_VERSION,
)


ROOT = Path(__file__).resolve().parents[1]


class ContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.request = Request(
            request_id=1,
            sequence_id=2,
            address_bytes=0x1000,
            length_bytes=128,
            tile_id=3,
            stream_id=4,
            burst_index=0,
            burst_count=1,
            operation=0,
            traffic_class=0,
            flags=3,
            reserved=0,
        )
        self.response = Response(
            request_id=1,
            sequence_id=2,
            address_bytes=0x1000,
            length_bytes=128,
            data_tag=0x1122334455667788,
            channel_id=3,
            status=0,
            flags=0,
            error_code=0,
            reserved=0,
        )
        self.config = json.loads(
            (ROOT / "configs/examples/g02_reference.json").read_text(
                encoding="utf-8"
            )
        )

    def test_generated_identity_and_field_counts(self) -> None:
        self.assertEqual(SCHEMA_VERSION, "2.0.0")
        self.assertEqual(self.config["schema_fingerprint"], CONTRACT_SHA256)
        self.assertRegex(CONTRACT_SHA256, r"^[0-9a-f]{64}$")
        self.assertEqual(len(REQUEST_FIELDS), 12)
        self.assertEqual(len(RESPONSE_FIELDS), 10)
        self.assertEqual(len(METRIC_FIELDS), 44)

    def test_256_bit_little_endian_golden_roundtrip(self) -> None:
        request_bytes = self.request.pack()
        response_bytes = self.response.pack()
        self.assertEqual(len(request_bytes), 32)
        self.assertEqual(len(response_bytes), 32)
        self.assertEqual(Request.unpack(request_bytes), self.request)
        self.assertEqual(Response.unpack(response_bytes), self.response)
        self.assertEqual(
            request_bytes.hex(),
            "0100000002000000001000000000000080000000030000000400000001003000",
        )
        self.assertEqual(
            response_bytes.hex(),
            "0100000002000000001000000000000080000000887766554433221103000000",
        )

    def test_request_response_and_cross_message_invariants(self) -> None:
        self.assertTrue(self.request.is_valid())
        self.assertTrue(self.response.is_valid())
        validate_transaction(self.request, self.response, channels=4)
        self.assertFalse(
            Request(
                **{
                    **self.request.__dict__,
                    "burst_index": 1,
                    "burst_count": 1,
                }
            ).is_valid()
        )
        boundary = Request(
            **{
                **self.request.__dict__,
                "address_bytes": (1 << 64) - 32,
                "length_bytes": 32,
            }
        )
        self.assertTrue(boundary.is_valid())
        self.assertEqual(Request.unpack(boundary.pack()), boundary)
        self.assertFalse(
            Request(
                **{
                    **self.request.__dict__,
                    "address_bytes": (1 << 64) - 32,
                    "length_bytes": 64,
                }
            ).is_valid()
        )
        with self.assertRaisesRegex(ContractError, "echo"):
            validate_transaction(
                self.request,
                Response(**{**self.response.__dict__, "sequence_id": 9}),
                channels=4,
            )
        with self.assertRaisesRegex(ContractError, "channel"):
            validate_transaction(
                self.request,
                Response(**{**self.response.__dict__, "channel_id": 4}),
                channels=4,
            )
        crc_error = Response(
            **{**self.response.__dict__, "status": 3, "error_code": 2}
        )
        self.assertTrue(crc_error.is_valid())
        validate_transaction(self.request, crc_error, channels=4)
        validate_chip_link_transaction(self.request, crc_error, channels=4)
        preserved_tag_error = Response(
            **{**self.response.__dict__, "status": 3, "error_code": 1}
        )
        self.assertTrue(preserved_tag_error.is_valid())
        validate_transaction(self.request, preserved_tag_error, channels=4)
        base_only = Response(
            **{**self.response.__dict__, "status": 2, "error_code": 2}
        )
        self.assertTrue(base_only.is_valid())
        validate_transaction(self.request, base_only, channels=4)
        with self.assertRaisesRegex(ContractError, "CRC error code"):
            validate_chip_link_transaction(
                self.request, base_only, channels=4
            )
        preserved_crc = Response(
            **{**self.response.__dict__, "status": 3, "error_code": 5}
        )
        self.assertTrue(preserved_crc.is_valid())
        validate_transaction(self.request, preserved_crc, channels=4)

    def test_reference_experiment_and_structure_constraints(self) -> None:
        validate_experiment(self.config)
        invalid = deepcopy(self.config)
        invalid["links"]["count"] = 0
        with self.assertRaisesRegex(ContractError, "structure"):
            validate_experiment(invalid)

        direct = deepcopy(self.config)
        direct["architecture"]["structure"] = "A"
        direct["memory"]["channels"] = 1
        direct["links"]["count"] = 0
        direct["clocks"]["link"]["active"] = False
        direct["clocks"]["memory_fpga"]["active"] = False
        validate_experiment(direct)
        direct["architecture"]["double_buffer_depth"] = 7
        with self.assertRaisesRegex(ContractError, "structure"):
            validate_experiment(direct)
        direct["architecture"]["structure"] = "B"
        direct["memory"]["channels"] = 2
        with self.assertRaisesRegex(ContractError, "structure"):
            validate_experiment(direct)

    def test_link_credit_and_crc_constraints(self) -> None:
        invalid = deepcopy(self.config)
        invalid["links"]["credit_depth"] = (
            invalid["links"]["fifo_depth"] + 1
        )
        with self.assertRaisesRegex(ContractError, "credit_depth"):
            validate_experiment(invalid)

        invalid = deepcopy(self.config)
        invalid["links"]["error_rate_ppm"] = 1
        with self.assertRaisesRegex(ContractError, "CRC is disabled"):
            validate_experiment(invalid)

        enabled = deepcopy(self.config)
        enabled["links"]["crc_bytes"] = 4
        enabled["links"]["error_rate_ppm"] = 1_000_000
        validate_experiment(enabled)

        invalid = deepcopy(self.config)
        invalid["links"]["header_bytes"] = 7
        with self.assertRaisesRegex(ContractError, "minimum 8"):
            validate_experiment(invalid)

        invalid = deepcopy(self.config)
        invalid["links"]["crc_bytes"] = 8
        with self.assertRaisesRegex(ContractError, "enum"):
            validate_experiment(invalid)

        missing = deepcopy(self.config)
        del missing["links"]["reorder_depth"]
        with self.assertRaisesRegex(ContractError, "reorder_depth"):
            validate_experiment(missing)
        resolved = resolve_experiment_input(missing)
        self.assertEqual(resolved["links"]["reorder_depth"], 16)
        self.assertNotIn("reorder_depth", missing["links"])
        validate_experiment(resolved)

        overflow = deepcopy(self.config)
        overflow["run"]["warmup_requests"] = 1 << 32
        overflow["run"]["max_requests"] = 1
        with self.assertRaisesRegex(ContractError, "u32 ordinals"):
            validate_experiment(overflow)

    def test_dram_profile_binds_rate_tck_path_hash_commit_and_geometry(self) -> None:
        config = deepcopy(self.config)
        config["memory"]["data_rate_mtps"] = 1333
        config["clocks"]["dram"]["period_fs"] = 1_500_000
        config["memory"]["config_path"] = "configs/DDR3_1Gb_x8_1333.ini"
        config["memory"]["config_sha256"] = (
            "337e7c051cd90bcf9735c73eb2391530da6be22eb95ddb593d2be412434de06c"
        )
        config["memory"]["geometry"]["rows"] = 16_384
        validate_experiment(config)
        config["clocks"]["dram"]["period_fs"] = 1_500_001
        with self.assertRaisesRegex(ContractError, "config"):
            validate_experiment(config)
        invalid = deepcopy(self.config)
        invalid["memory"]["data_rate_mtps"] = 800
        invalid["clocks"]["dram"]["period_fs"] = 2_500_000
        invalid["memory"]["config_path"] = "configs/missing.ini"
        invalid["memory"]["config_sha256"] = "0" * 64
        invalid["memory"]["dramsim_commit"] = "0" * 40
        with self.assertRaisesRegex(ContractError, "no pinned"):
            validate_experiment(invalid)

    def test_unknown_key_and_fingerprint_rejection(self) -> None:
        config = deepcopy(self.config)
        config["architecture"]["surprise"] = 1
        with self.assertRaisesRegex(ContractError, "unknown"):
            validate_experiment(config)
        config = deepcopy(self.config)
        config["schema_fingerprint"] = "0" * 64
        with self.assertRaisesRegex(ContractError, "fingerprint"):
            validate_experiment(config)

    def test_tidy_metric_registry_and_null_rule(self) -> None:
        row = {
            "schema_version": "1.0.0",
            "run_id": "g02",
            "case_id": "1" * 64,
            "repetition": 0,
            "seed": 1,
            "metric_name": "channel_busy_ratio",
            "scope": "channel",
            "scope_id": 0,
            "value": 0.5,
            "unit": "ratio",
            "evidence_type": "dram_simulated",
            "aggregation": "raw",
            "valid": True,
            "reason": None,
        }
        validate_metric_row(row)
        row["value"] = None
        row["valid"] = False
        row["reason"] = "zero elapsed DRAM ticks"
        validate_metric_row(row)
        row["reason"] = None
        with self.assertRaisesRegex(ContractError, "null"):
            validate_metric_row(row)
        row = {
            **row,
            "value": -1,
            "valid": True,
            "reason": None,
        }
        with self.assertRaisesRegex(ContractError, "nonnegative"):
            validate_metric_row(row)
        row["value"] = True
        with self.assertRaisesRegex(ContractError, "nonnegative"):
            validate_metric_row(row)
        row["value"] = 0.5
        row["scope"] = "run"
        row["scope_id"] = -1
        with self.assertRaisesRegex(ContractError, "scope"):
            validate_metric_row(row)

    def test_raw_event_schema_and_ledger_order(self) -> None:
        event = {
            "schema_version": "1.0.0",
            "event_index": 0,
            "sim_time_fs": 10,
            "domain": "main",
            "domain_cycle": 1,
            "event_type": "accepted",
            "direction": "request",
            "epoch": 0,
            "transport_ordinal": 0,
            "request_id": 1,
            "sequence_id": 1,
            "tile_id": 0,
            "address_bytes": 0x1000,
            "length_bytes": 32,
            "internal_burst_index": None,
            "native_transaction_index": None,
            "native_transaction_count": None,
            "dram_address_bytes": None,
            "transaction_bytes": None,
            "operation": None,
            "is_write": None,
            "issue_serial": None,
            "callback_serial": None,
            "channel_id": None,
            "link_id": 0,
            "queue_id": None,
            "occupancy": 1,
            "credit_available": 15,
            "beat_index": None,
            "wire_bytes": None,
            "status": None,
            "error_code": None,
            "reason": None,
        }
        validate_g05_raw_event(event)
        later = {**event, "event_index": 1, "sim_time_fs": 20}
        validate_raw_event_ledger([event, later])
        extension_fields = {
            "direction",
            "epoch",
            "transport_ordinal",
            "internal_burst_index",
            "native_transaction_index",
            "native_transaction_count",
            "dram_address_bytes",
            "transaction_bytes",
            "operation",
            "is_write",
            "issue_serial",
            "callback_serial",
            "credit_available",
            "beat_index",
            "wire_bytes",
            "status",
            "error_code",
        }
        legacy = {
            name: value
            for name, value in event.items()
            if name not in extension_fields
        }
        validate_raw_event_ledger([legacy])
        with self.assertRaisesRegex(ContractError, "missing columns"):
            validate_g05_raw_event(legacy)
        link_tx = {
            **event,
            "domain": "link",
            "event_type": "link_tx",
            "beat_index": 0,
            "wire_bytes": 16,
        }
        validate_g05_raw_event(link_tx)
        with self.assertRaisesRegex(ContractError, "positive beat"):
            validate_g05_raw_event({**link_tx, "wire_bytes": 0})
        link_stall = {
            **event,
            "domain": "link",
            "event_type": "link_stall",
            "credit_available": 0,
            "reason": "no_packet_credit",
        }
        validate_g05_raw_event(link_stall)
        with self.assertRaisesRegex(ContractError, "requires non-null"):
            validate_g05_raw_event(
                {**link_stall, "credit_available": None}
            )
        with self.assertRaisesRegex(ContractError, "zero post-edge"):
            validate_g05_raw_event(
                {**link_stall, "credit_available": 1}
            )
        fifo_stall = {
            **event,
            "domain": "link",
            "event_type": "fifo_stall",
            "occupancy": 16,
            "reason": "receiver_packet_fifo_full",
        }
        validate_g05_raw_event(fifo_stall)
        with self.assertRaisesRegex(ContractError, "requires non-null"):
            validate_g05_raw_event({**fifo_stall, "occupancy": None})
        failed = {
            **event,
            "domain": "main",
            "event_type": "failed",
            "direction": "response",
            "status": 3,
            "error_code": 2,
            "reason": "chip_link_crc",
        }
        validate_g05_raw_event(failed)
        with self.assertRaisesRegex(ContractError, "requires non-null"):
            validate_g05_raw_event({**failed, "error_code": None})
        with self.assertRaisesRegex(ContractError, "CRC status"):
            validate_g05_raw_event(
                {**event, "status": 2, "error_code": 2}
            )
        with self.assertRaisesRegex(ContractError, "strictly increase"):
            validate_raw_event_ledger([later, event])
        with self.assertRaisesRegex(ContractError, "minimum"):
            validate_raw_event_ledger([{**event, "occupancy": -1}])

    def test_g06_native_dram_event_profile(self) -> None:
        event = {
            name: None
            for name in load_schema("raw_event.schema.json")["properties"]
        }
        event.update(
            {
                "schema_version": "1.0.0",
                "event_index": 0,
                "sim_time_fs": 1_250_000,
                "domain": "dram",
                "domain_cycle": 1,
                "event_type": "dram_accepted",
                "epoch": 3,
                "request_id": 7,
                "address_bytes": 0x1020,
                "length_bytes": 32,
                "internal_burst_index": 0,
                "native_transaction_index": 0,
                "native_transaction_count": 1,
                "dram_address_bytes": 0x800,
                "transaction_bytes": 64,
                "operation": 0,
                "is_write": False,
                "issue_serial": 0,
                "channel_id": 1,
            }
        )
        validate_g06_raw_event(event)
        with self.assertRaisesRegex(ContractError, "64-byte read"):
            validate_g06_raw_event(
                {**event, "transaction_bytes": 32}
            )
        with self.assertRaisesRegex(ContractError, "requires non-null"):
            validate_g06_raw_event(
                {**event, "native_transaction_count": None}
            )
        completed = {
            **event,
            "event_type": "dram_completed",
            "event_index": 1,
            "sim_time_fs": 2_500_000,
            "domain_cycle": 2,
            "callback_serial": 0,
        }
        validate_g06_raw_event(completed)
        with self.assertRaisesRegex(ContractError, "64-byte read"):
            validate_g06_raw_event(
                {
                    **completed,
                    "native_transaction_index": 1,
                    "native_transaction_count": 1,
                }
            )
        forged_link = {
            name: None
            for name in load_schema("raw_event.schema.json")["properties"]
        }
        forged_link.update(
            {
                "schema_version": "1.0.0",
                "event_index": 2,
                "sim_time_fs": 3_000_000,
                "domain": "harness",
                "domain_cycle": 3,
                "event_type": "link_tx",
            }
        )
        with self.assertRaisesRegex(ContractError, "requires non-null"):
            validate_g06_raw_event(forged_link)

    def test_plan_raw_schema_loading_and_plugin_capabilities(self) -> None:
        self.assertIn(
            "factors", load_schema("experiment_plan.schema.json")["properties"]
        )
        self.assertIn(
            "event_type", load_schema("raw_event.schema.json")["properties"]
        )
        plugin = {
            "kind": "queue",
            "name": "fifo",
            "api_version": "1.0.0",
            "implementation_version": "1.0.0",
            "contract_major": 1,
            "deterministic": True,
            "capabilities": [
                "python_reference",
                "scala_synthesizable",
                "golden_trace",
            ],
            "parameter_schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {},
            },
            "defaults": {},
            "python_entrypoint": "varp.plugins:Fifo",
            "scala_key": "fifo",
        }
        validate_plugin_manifest(plugin)
        with self.assertRaisesRegex(ContractError, "few items"):
            validate_plugin_manifest({**plugin, "capabilities": []})
        with self.assertRaisesRegex(ContractError, "duplicate"):
            validate_plugin_manifest(
                {
                    **plugin,
                    "capabilities": [
                        "python_reference",
                        "scala_synthesizable",
                        "golden_trace",
                        "golden_trace",
                    ],
                }
            )

    def test_boolean_is_not_an_integer(self) -> None:
        config = deepcopy(self.config)
        config["run"]["max_cycles"] = True
        with self.assertRaisesRegex(ContractError, "integer"):
            validate_experiment(config)


if __name__ == "__main__":
    unittest.main()
