from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from varp import g07
from varp.g07_direct import packed_result, projection
from varp.g07_replay import replay
from varp.g07_trace import (
    build_trace,
    contract_sha256,
    permutation,
    splitmix_values,
    stress_summary,
)
from varp.plugins.workload import ProjectionWorkload


ROOT = Path(__file__).resolve().parents[1]
CONTRACT_SHA = contract_sha256(ROOT)


class G07ReferenceTest(unittest.TestCase):
    def test_splitmix_and_permutation_kats(self) -> None:
        self.assertEqual(
            [
                f"{value:016x}"
                for value in splitmix_values(7, "attention", 4)
            ],
            [
                "f8929f6953366fb2",
                "becbe4b5385f9a39",
                "843039173987fbd1",
                "616b2c0e60e79343",
            ],
        )
        self.assertEqual(
            permutation(10, 19, "mlp"),
            (1, 0, 2, 4, 8, 5, 3, 7, 6, 9),
        )

    def test_trace_hash_order_and_stress_kats(self) -> None:
        expected = {
            "attention": (
                "d71eb02cbc96ef689cd32bc13775522b18b6a52573449731ad3cbd68691d7cd3",
                "8c2f29e99b88bab8de8422c4dffdcc2fd397b727cdc9d4843d2acedfafca9715",
                "1b05f47b0b9e34d41ddd4db80292ec0d120e058746f1dc4c373f66066a3646d9",
                {
                    "fixed_points": 0,
                    "displacement_sum": 27962664,
                    "displacement_max": 9125,
                    "backward_address_steps": 4707,
                    "max_abs_address_jump": 1161600,
                },
            ),
            "lm_head": (
                "630ad3fdef1b84bd7bf1b4afbf61667011a6cc5dd6cfd4f033f7b1886795bf44",
                "9943d683156dcf61471476a0e154d25afd23597181981c5607c69bd1d3c70e11",
                "ff779d6f179463a4ea22ba808fd00f421af476c4ed5201c08b3909a8ecde1495",
                {
                    "fixed_points": 2,
                    "displacement_sum": 454431656,
                    "displacement_max": 36753,
                    "backward_address_steps": 18400,
                    "max_abs_address_jump": 4681728,
                },
            ),
            "mlp": (
                "58f562dea3f46e45cd5fcb4c3217f6326e20e09a3a3aa03989ee5a15ea745b12",
                "394ab4d75d35fc1bbf463e94a8abcac2afd6a66a7c5c5a41d65e52dd5f01c77d",
                "dfa92b5ff1ec9de3cbe8b135a772988a91b5cd7584eda13ae0a0b2f0eb84c343",
                {
                    "fixed_points": 2,
                    "displacement_sum": 1292739970,
                    "displacement_max": 62013,
                    "backward_address_steps": 31139,
                    "max_abs_address_jump": 7938816,
                },
            ),
        }
        for workload, values in expected.items():
            sequential = build_trace(
                workload, "sequential", 7, CONTRACT_SHA
            )
            random = build_trace(
                workload, "random", 7, CONTRACT_SHA
            )
            self.assertEqual(
                hashlib.sha256(sequential.payload).hexdigest(), values[0]
            )
            self.assertEqual(
                hashlib.sha256(random.payload).hexdigest(), values[1]
            )
            self.assertEqual(random.manifest["order_sha256"], values[2])
            self.assertEqual(stress_summary(random), values[3])
            self.assertEqual(
                sorted(sequential.request_ids),
                sorted(random.request_ids),
            )

    def test_direct_result_kats_and_seed_alias_semantics(self) -> None:
        expected = {
            "attention": (
                1024,
                1152,
                "99e462f0c303754352766c419feb5129d826f273070ad0ebb00a56db30de304b",
            ),
            "lm_head": (
                1152,
                4096,
                "ffe39333c22662607d80b7ebafc34dcdc47c4440d88d9b2de1d3e6c5eba37eb4",
            ),
            "mlp": (
                1152,
                6912,
                "04d327375c7aea6ba0c0880fdad318764bbc922b4abd1db9617c3108665eba49",
            ),
        }
        for workload, (k_size, n_size, digest) in expected.items():
            values = projection(
                workload,
                k=k_size,
                n=n_size,
                tile_n=4,
                request_bytes=128,
                seed=7,
            )
            self.assertEqual(
                hashlib.sha256(packed_result(values)).hexdigest(), digest
            )
        self.assertEqual(
            projection(
                "fixture",
                k=3,
                n=5,
                tile_n=4,
                request_bytes=32,
                seed=1,
            ),
            projection(
                "fixture",
                k=3,
                n=5,
                tile_n=4,
                request_bytes=32,
                seed=257,
            ),
        )

    def test_padding_fixture_direct_and_replay(self) -> None:
        workload = ProjectionWorkload(
            k=3,
            n=5,
            request_bytes=32,
            tile_n=4,
            tile_k=1,
        )
        workload.configure(seed=7)
        trace = b"".join(
            request.pack()
            + workload.expected_data_tag(request).to_bytes(8, "little")
            for request in workload.generate()
        )
        result = replay(
            trace,
            workload="padding",
            k=3,
            n=5,
            tile_n=4,
            request_bytes=32,
            seed=7,
        )
        direct = projection(
            "padding",
            k=3,
            n=5,
            tile_n=4,
            request_bytes=32,
            seed=7,
        )
        self.assertEqual(
            result.values, (4382, 2387, -5752, -7747, -5122)
        )
        self.assertEqual(result.values, direct)
        self.assertEqual(result.contributed_bytes, 15)
        self.assertEqual(result.tagged_bytes, 64)
        self.assertEqual(
            hashlib.sha256(packed_result(direct)).hexdigest(),
            "78b4db13d52ebbedd4858be0c205c8bf6c03922712a42fe8fefc5c4964eceb24",
        )

    def test_replay_rejects_record_and_tag_mutations(self) -> None:
        artifact = build_trace(
            "attention", "sequential", 7, CONTRACT_SHA
        )
        arguments = {
            "workload": "attention",
            "k": 1024,
            "n": 1152,
            "tile_n": 4,
            "request_bytes": 128,
            "seed": 7,
        }
        duplicate = artifact.payload[:40] + artifact.payload[:40]
        duplicate += artifact.payload[80:]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            replay(duplicate, **arguments)
        bad_tag = bytearray(artifact.payload)
        bad_tag[32] ^= 1
        with self.assertRaisesRegex(ValueError, "tag"):
            replay(bytes(bad_tag), **arguments)
        bad_field = bytearray(artifact.payload)
        bad_field[16] ^= 1
        with self.assertRaisesRegex(ValueError, "bits"):
            replay(bytes(bad_field), **arguments)

    def test_reference_modules_have_structural_import_boundary(self) -> None:
        direct = ast.parse(
            (ROOT / "src/varp/g07_direct.py").read_text(encoding="utf-8")
        )
        replay_tree = ast.parse(
            (ROOT / "src/varp/g07_replay.py").read_text(encoding="utf-8")
        )
        for tree in (direct, replay_tree):
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    self.assertFalse((node.module or "").startswith("varp"))
                if isinstance(node, ast.Import):
                    self.assertTrue(
                        all(not alias.name.startswith("varp") for alias in node.names)
                    )
        names = {
            node.id
            for node in ast.walk(direct)
            if isinstance(node, ast.Name)
        }
        self.assertNotIn("replay", names)

    def test_direct_is_unaffected_by_producer_and_replay_mutations(self) -> None:
        with patch(
            "varp.plugins.workload.ProjectionWorkload.expected_payload",
            side_effect=AssertionError("producer mutation reached direct"),
        ), patch(
            "varp.g07_replay.replay",
            side_effect=AssertionError("replay mutation reached direct"),
        ):
            values = projection(
                "mutation_fixture",
                k=7,
                n=9,
                tile_n=4,
                request_bytes=32,
                seed=23,
            )
        self.assertEqual(len(values), 9)
        self.assertTrue(all(isinstance(value, int) for value in values))

    def test_snapshot_manifests_are_closed_and_canonical(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            for seed in (7, 19):
                destination = Path(temporary) / f"snapshot-{seed}"
                g07.snapshot(destination, seed)
                g07._validate_manifest_fields(destination)
                self.assertEqual(
                    len(list((destination / "artifacts").rglob("*.bin"))),
                    12,
                )
                self.assertEqual(
                    len(list((destination / "manifests").rglob("*.json"))),
                    12,
                )
                self.assertEqual(
                    len(g07._snapshot_stage_events(destination)), 18
                )
            forged_trace_path = (
                Path(temporary)
                / "snapshot-7/manifests/attention/random.trace.json"
            )
            forged_trace = g07._read_canonical(forged_trace_path)
            forged_trace["sha256"] = "0" * 64
            forged_trace["g07_contract_sha256"] = "1" * 64
            forged_trace["request_contract_version"] = "forged"
            g07._write_canonical(forged_trace_path, forged_trace)
            with self.assertRaisesRegex(ValueError, "manifest meaning"):
                g07._validate_artifact_manifests(
                    Path(temporary) / "snapshot-7", 7, ROOT
                )
            forged_result_path = (
                Path(temporary)
                / "snapshot-19/manifests/mlp/random.result.json"
            )
            forged_result = g07._read_canonical(forged_result_path)
            forged_result["samples"][0]["index"] = 2
            g07._write_canonical(forged_result_path, forged_result)
            with self.assertRaisesRegex(ValueError, "manifest meaning"):
                g07._validate_artifact_manifests(
                    Path(temporary) / "snapshot-19", 19, ROOT
                )

    def test_provenance_and_inventory_reject_symbolic_or_extra_state(
        self,
    ) -> None:
        with self.assertRaisesRegex(ValueError, "full lowercase"):
            g07._validate_producer_commit("HEAD")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            g07._validate_producer_commit("0" * 40)
        paths = g07._required_evidence_paths()
        self.assertIn("logs/stages.jsonl", paths)
        self.assertNotIn("logs/tests.txt", paths)
        inputs = g07._source_inputs(ROOT)
        for workload in ("attention", "lm_head", "mlp"):
            self.assertIn(
                f"plugins/workload/{workload}/manifest.json", inputs
            )

    def test_seed_validation_rejects_booleans_and_inexact_json_range(self) -> None:
        for seed in (True, -1, 1 << 53):
            with self.assertRaises(ValueError):
                projection(
                    "fixture",
                    k=3,
                    n=5,
                    tile_n=4,
                    request_bytes=32,
                    seed=seed,
                )
            with self.assertRaises(ValueError):
                build_trace(
                    "attention", "sequential", seed, CONTRACT_SHA
                )


if __name__ == "__main__":
    unittest.main()
