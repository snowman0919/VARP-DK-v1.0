from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from varp.contracts import resolve_experiment_input
from varp.g10_variant import (
    build_elaboration_key,
    elaboration_key_sha256,
    generate_rtl_variant,
    scala_generator_arguments,
    validate_elaboration_key,
)


ROOT = Path(__file__).resolve().parents[1]
SOURCE_CLOSURE = "a" * 64


class G10VariantTests(unittest.TestCase):
    def base(self) -> dict:
        return resolve_experiment_input(
            json.loads(
                (ROOT / "configs/experiments/g10_base.json").read_text(
                    encoding="utf-8"
                )
            )
        )

    def test_d_anchor_has_closed_compile_identity(self) -> None:
        key = build_elaboration_key(ROOT, self.base(), SOURCE_CLOSURE)
        self.assertEqual(key["structure"], "D")
        self.assertEqual(key["topology"], "linked")
        self.assertEqual(key["channels"], 4)
        self.assertEqual(key["link"]["count"], 2)
        self.assertEqual(key["link"]["width_bits"], 128)
        self.assertEqual(key["link"]["credit_depth"], 16)
        self.assertEqual(key["mapping"]["name"], "burst_interleaved")
        self.assertEqual(key["workload_compile"]["lines_per_full_tile"], 32)
        self.assertRegex(elaboration_key_sha256(key), r"^[0-9a-f]{64}$")

    def test_runtime_seed_and_repetition_do_not_recompile(self) -> None:
        base = self.base()
        first = build_elaboration_key(ROOT, base, SOURCE_CLOSURE)
        changed = deepcopy(base)
        changed["run"]["seed"] = 43
        changed["run"]["repetitions"] = 5
        second = build_elaboration_key(ROOT, changed, SOURCE_CLOSURE)
        self.assertEqual(first, second)
        self.assertEqual(
            elaboration_key_sha256(first),
            elaboration_key_sha256(second),
        )

    def test_compile_time_change_gets_a_distinct_identity(self) -> None:
        base = self.base()
        first = build_elaboration_key(ROOT, base, SOURCE_CLOSURE)
        changed = deepcopy(base)
        changed["memory"]["queue_depth"] = 16
        second = build_elaboration_key(ROOT, changed, SOURCE_CLOSURE)
        self.assertNotEqual(
            elaboration_key_sha256(first),
            elaboration_key_sha256(second),
        )

    def test_direct_structure_marks_every_link_field_inapplicable(self) -> None:
        direct = self.base()
        direct["architecture"] = {
            "structure": "A",
            "double_buffer_depth": 0,
        }
        direct["memory"]["channels"] = 1
        direct["links"]["count"] = 0
        direct["clocks"]["link"]["active"] = False
        direct["clocks"]["memory_fpga"]["active"] = False
        direct["policies"]["mapping"]["name"] = "linear"
        key = build_elaboration_key(ROOT, direct, SOURCE_CLOSURE)
        self.assertEqual(key["topology"], "direct")
        self.assertEqual(key["link"]["applicable"], False)
        self.assertTrue(
            all(
                value is None
                for name, value in key["link"].items()
                if name != "applicable"
            )
        )

    def test_unknown_member_and_cross_boundary_mutations_fail(self) -> None:
        key = build_elaboration_key(ROOT, self.base(), SOURCE_CLOSURE)
        with self.assertRaisesRegex(ValueError, "not closed"):
            validate_elaboration_key({**key, "seed": 7})
        changed = deepcopy(key)
        changed["link"]["credit_depth"] = 32
        with self.assertRaisesRegex(ValueError, "linked"):
            validate_elaboration_key(changed)
        changed = deepcopy(key)
        changed["workload_compile"]["double_buffer_depth"] = 2
        with self.assertRaisesRegex(ValueError, "workload|prefetch"):
            validate_elaboration_key(changed)
        changed = deepcopy(key)
        changed["structure"] = "C"
        with self.assertRaisesRegex(ValueError, "linked"):
            validate_elaboration_key(changed)

    def test_source_closure_is_part_of_identity(self) -> None:
        base = self.base()
        first = build_elaboration_key(ROOT, base, "a" * 64)
        second = build_elaboration_key(ROOT, base, "b" * 64)
        self.assertNotEqual(
            elaboration_key_sha256(first),
            elaboration_key_sha256(second),
        )
        with self.assertRaisesRegex(ValueError, "source-closure"):
            build_elaboration_key(ROOT, base, "not-a-digest")

    def test_scala_boundary_consumes_link_framing_fields(self) -> None:
        key = build_elaboration_key(ROOT, self.base(), SOURCE_CLOSURE)
        arguments = scala_generator_arguments(key, Path("/tmp/variant"))
        pairs = dict(zip(arguments[::2], arguments[1::2], strict=True))
        self.assertEqual(pairs["--crc-bytes"], "0")
        self.assertEqual(pairs["--error-seed"], "1")
        self.assertEqual(pairs["--credit-depth"], "16")
        self.assertEqual(pairs["--link-width-bits"], "128")
        self.assertNotIn("--seed", pairs)

    def test_fixed_distance_e_variant_consumes_exact_distance(self) -> None:
        config = self.base()
        config["architecture"] = {
            "structure": "E",
            "double_buffer_depth": 2,
        }
        config["policies"]["prefetch"] = {
            "name": "fixed_distance",
            "api_version": "1.0.0",
            "implementation_version": "1.0.0",
            "params": {"distance_tiles": 4},
        }
        key = build_elaboration_key(ROOT, config, SOURCE_CLOSURE)
        arguments = scala_generator_arguments(key, Path("/tmp/variant"))
        pairs = dict(zip(arguments[::2], arguments[1::2], strict=True))
        self.assertEqual(pairs["--prefetch"], "fixed_distance")
        self.assertEqual(pairs["--prefetch-distance-tiles"], "4")
        self.assertEqual(pairs["--double-buffer-depth"], "2")
        self.assertEqual(pairs["--workload-line-count"], "32")

    def test_variant_cache_generates_once_and_rejects_tampering(self) -> None:
        key = build_elaboration_key(ROOT, self.base(), SOURCE_CLOSURE)
        calls = []

        def fake(arguments: tuple[str, ...], project_root: Path) -> str:
            self.assertEqual(project_root, ROOT)
            calls.append(arguments)
            pairs = dict(
                zip(arguments[::2], arguments[1::2], strict=True)
            )
            target = Path(pairs["--target"])
            target.mkdir(parents=True)
            (target / "G10CosimTop.v").write_text(
                "module G10CosimTop(); endmodule\n",
                encoding="utf-8",
            )
            return "G10_VARIANT_GENERATED\n"

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            first_root, first_manifest, reused = generate_rtl_variant(
                ROOT, cache, key, generator=fake
            )
            self.assertFalse(reused)
            self.assertEqual(len(calls), 1)
            second_root, second_manifest, reused = generate_rtl_variant(
                ROOT, cache, key, generator=fake
            )
            self.assertTrue(reused)
            self.assertEqual(first_root, second_root)
            self.assertEqual(first_manifest, second_manifest)
            self.assertEqual(len(calls), 1)
            (first_root / "rtl/G10CosimTop.v").write_text(
                "module tampered(); endmodule\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "payload"):
                generate_rtl_variant(ROOT, cache, key, generator=fake)
            self.assertEqual(len(calls), 1)

    def test_generation_failure_preserves_absent_target_staging(self) -> None:
        key = build_elaboration_key(ROOT, self.base(), SOURCE_CLOSURE)

        def fail(_arguments: tuple[str, ...], _root: Path) -> str:
            raise RuntimeError("compiler failed")

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            with self.assertRaisesRegex(RuntimeError, "compiler failed"):
                generate_rtl_variant(ROOT, cache, key, generator=fail)
            digest = elaboration_key_sha256(key)
            self.assertFalse((cache / digest).exists())
            self.assertEqual(
                len(
                    [
                        path
                        for path in cache.iterdir()
                        if path.name.startswith(f".{digest}.")
                    ]
                ),
                1,
            )

    def test_variant_cache_rejects_a_symlinked_root(self) -> None:
        key = build_elaboration_key(ROOT, self.base(), SOURCE_CLOSURE)
        digest = elaboration_key_sha256(key)

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            external = cache / "external"
            external.mkdir()
            (cache / digest).symlink_to(external, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "incomplete"):
                generate_rtl_variant(
                    ROOT,
                    cache,
                    key,
                    generator=lambda _arguments, _root: "",
                )


if __name__ == "__main__":
    unittest.main()
