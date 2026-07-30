from pathlib import Path
import tempfile
import unittest

from varp.g10_calibration import build_calibration_policy
from varp.g10_execution import build_successor_plan
from varp.g10_native_variant import compile_native_variant
from varp.workbench_support import canonical_json, sha256_file


ROOT = Path(__file__).resolve().parents[1]


class G10NativeVariantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cases = build_successor_plan(ROOT, "b" * 64, "c" * 64)["cases"]
        cls.key = build_calibration_policy(ROOT, cases)["pilots"][0][
            "elaboration_key"
        ]

    def rtl_fixture(self, root: Path) -> Path:
        rtl = root / "rtl-variant"
        (rtl / "rtl").mkdir(parents=True)
        verilog = rtl / "rtl/G10CosimTop.v"
        verilog.write_bytes(b"module G10CosimTop; endmodule\n")
        compile_log = rtl / "compile.log"
        compile_log.write_bytes(b"fixture compile\n")
        from varp.g10_variant import elaboration_key_sha256

        manifest = {
            "schema_version": "varp.g10.rtl-variant.v1",
            "elaboration_key_sha256": elaboration_key_sha256(self.key),
            "elaboration_key": self.key,
            "verilog_path": "rtl/G10CosimTop.v",
            "verilog_sha256": sha256_file(verilog),
            "compile_log_path": "compile.log",
            "compile_log_sha256": sha256_file(compile_log),
        }
        (rtl / "manifest.json").write_bytes(canonical_json(manifest))
        return rtl

    def test_compiles_once_then_strictly_reuses_executable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rtl = self.rtl_fixture(root)
            calls = 0

            def compiler(
                project: Path,
                build: Path,
                _rtl: Path,
                _key: dict,
                _cmake: str,
            ) -> bytes:
                nonlocal calls
                calls += 1
                executable = build / "varp_g10_cosim"
                executable.write_bytes(b"native fixture")
                executable.chmod(0o700)
                return (
                    f"source={project}\nbuild={build}\n".encode("utf-8")
                )

            first, manifest, reused, compile_ns = compile_native_variant(
                ROOT, root / "cache", rtl, self.key, compiler=compiler
            )
            self.assertFalse(reused)
            self.assertGreater(compile_ns, 0)
            self.assertEqual(calls, 1)
            self.assertNotIn(
                str(ROOT).encode("utf-8"),
                (first / "compile.log").read_bytes(),
            )
            self.assertEqual(
                manifest["executable_path"], "bin/varp_g10_cosim"
            )

            second, second_manifest, reused, compile_ns = (
                compile_native_variant(
                    ROOT,
                    root / "cache",
                    rtl,
                    self.key,
                    compiler=compiler,
                )
            )
            self.assertEqual(second, first)
            self.assertEqual(second_manifest, manifest)
            self.assertTrue(reused)
            self.assertEqual(compile_ns, 0)
            self.assertEqual(calls, 1)

            (first / "bin/varp_g10_cosim").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "payload"):
                compile_native_variant(
                    ROOT,
                    root / "cache",
                    rtl,
                    self.key,
                    compiler=compiler,
                )

    def test_rtl_digest_mutation_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rtl = self.rtl_fixture(root)
            (rtl / "rtl/G10CosimTop.v").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "RTL digest"):
                compile_native_variant(
                    ROOT, root / "cache", rtl, self.key
                )


if __name__ == "__main__":
    unittest.main()
