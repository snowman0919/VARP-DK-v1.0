from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET

from varp import g06
from varp.g06_case import derive_ini
from varp.g06_trace import ChannelTraceMetrics


ROOT = Path(__file__).resolve().parents[1]
BASE = Path(
    os.environ.get("VARP_DRAMSIM3_ROOT", ROOT / "build/deps/DRAMsim3")
) / "configs/DDR3_4Gb_x8_1600.ini"


class G06UnitTest(unittest.TestCase):
    def test_derived_ini_changes_only_channel_count(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for channels in (1, 2, 4):
                result = derive_ini(
                    BASE, root / f"ch{channels}.ini", channels
                )
                self.assertEqual(result["channels"], channels)
                self.assertEqual(
                    len(result["differences"]), 0 if channels == 1 else 1
                )
                if channels != 1:
                    self.assertEqual(
                        result["differences"][0]["derived"],
                        f"channels = {channels}",
                    )
            forged = root / "forged.ini"
            forged.write_text(
                BASE.read_text(encoding="utf-8") + "\n# mutation\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                derive_ini(forged, root / "bad.ini", 2)
            with self.assertRaises(ValueError):
                derive_ini(BASE, root / "bad-channels.ini", 3)

    def test_case_identity_binds_channels_and_request_count(self) -> None:
        identities = {
            g06._case_id(channels, requests)
            for channels, requests in g06.CASE_REQUESTS.items()
        }
        self.assertEqual(len(identities), 3)
        self.assertTrue(
            all(
                len(value) == 64
                and set(value) <= set("0123456789abcdef")
                for value in identities
            )
        )

    def test_metric_rows_are_registry_valid_and_channel_scoped(self) -> None:
        summary = {
            "sim_time_fs": 100,
            "main_cycles": 10,
            "link_cycles": 9,
            "memory_fpga_cycles": 8,
            "dram_cycles": 12,
            "measurement_start_dram_cycle": 3,
            "accepted_requests": 1,
            "parent_requests_issued": 1,
            "internal_bursts_issued": 1,
            "completed_requests": 1,
            "requested_payload_bytes": 64,
            "completed_payload_bytes": 64,
            "delivered_payload_bytes": 64,
            "wire_bytes": 128,
            "memory_command_wait_cycles": 0,
            "link_wait_main_cycles": 0,
            "link_credit_stall_cycles": 0,
            "link_rx_fifo_stall_cycles": 0,
            "main_reorder_wait_main_cycles": 0,
            "starvation_main_cycles": 0,
            "consumer_active_main_cycles": 4,
            "memory_queue_peak_occupancy": 1,
            "memory_queue_occupancy_area": 4,
            "token_peak_occupancy": 1,
        }
        trace = {
            0: ChannelTraceMetrics(
                channel=0,
                num_cycles=12,
                read_commands=1,
                write_commands=0,
                row_hits=0,
                row_misses=1,
                row_hit_ratio=0.0,
                busy_cycles=1,
                busy_ratio=1 / 12,
            )
        }
        rows = g06._metric_rows("unit", 1, 1, summary, trace)
        busy = [
            row for row in rows if row["metric_name"] == "channel_busy_ratio"
        ]
        self.assertEqual(len(busy), 1)
        self.assertEqual(busy[0]["scope"], "channel")
        self.assertEqual(busy[0]["scope_id"], 0)

    def test_processed_figure_is_valid_svg(self) -> None:
        rows = [
            {
                "channels": 1,
                "channel_id": 0,
                "channel_busy_ratio": 0.25,
            },
            {
                "channels": 2,
                "channel_id": 1,
                "channel_busy_ratio": 0.5,
            },
        ]
        ET.fromstring(g06._channel_svg(rows))

    def test_summary_rejects_boolean_or_wrong_contract(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "summary.json"
            path.write_text(
                json.dumps(
                    {"contract_version": "2.0.0", "counter": True}
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                g06._summary(path)
            path.write_text(
                json.dumps(
                    {"contract_version": "1.0.0", "counter": 1}
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                g06._summary(path)

    def test_claim_boundary_remains_explicit(self) -> None:
        audit = g06.expected_claim_audit()
        self.assertEqual(len(audit["claims"]), 2)
        self.assertIn(
            "payload-data correctness or physical write completion",
            audit["prohibited_claims"],
        )

    def test_rtl_generation_disables_repository_header(self) -> None:
        source = (
            ROOT
            / "hw/src/main/scala/varp/cosim/G06CosimTop.scala"
        ).read_text(encoding="utf-8")
        self.assertIn("headerWithRepoHash = false", source)

    def test_compile_provenance_uses_actual_cmake_compiler(self) -> None:
        compiler = Path("/usr/bin/g++")
        self.assertTrue(compiler.is_file())
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            build = source / "build/g06-native-ch4"
            native = source / "native/g06_cosim.cpp"
            build.mkdir(parents=True)
            native.parent.mkdir(parents=True)
            native.write_text("// unit fixture\n", encoding="utf-8")
            (build / "CMakeCache.txt").write_text(
                f"CMAKE_CXX_COMPILER:FILEPATH={compiler}\n",
                encoding="utf-8",
            )
            command = [
                str(compiler),
                f"-ffile-prefix-map={source}=/varp/source",
                "-c",
                str(native),
                "-o",
                str(build / "g06_cosim.cpp.o"),
            ]
            database = [{"file": str(native), "arguments": command}]
            (build / "compile_commands.json").write_text(
                json.dumps(database), encoding="utf-8"
            )
            result = g06._compile_provenance(source)
            self.assertEqual(result["compiler_path"], str(compiler))
            self.assertTrue(result["compiler_version"].startswith("g++ "))
            self.assertIn(
                "$CLEAN_SOURCE/native/g06_cosim.cpp",
                result["cosim_compile_command"],
            )
            database[0]["arguments"][0] = "/usr/bin/c++"
            (build / "compile_commands.json").write_text(
                json.dumps(database), encoding="utf-8"
            )
            with self.assertRaises(RuntimeError):
                g06._compile_provenance(source)
            local_compiler = source / "toolchain/cxx"
            local_compiler.parent.mkdir()
            local_compiler.write_text(
                "#!/bin/sh\necho local-cxx 1.0\n", encoding="utf-8"
            )
            local_compiler.chmod(0o755)
            (build / "CMakeCache.txt").write_text(
                f"CMAKE_CXX_COMPILER:FILEPATH={local_compiler}\n",
                encoding="utf-8",
            )
            database[0]["arguments"][0] = str(local_compiler)
            (build / "compile_commands.json").write_text(
                json.dumps(database), encoding="utf-8"
            )
            local = g06._compile_provenance(source)
            self.assertEqual(
                local["compiler_path"], "$CLEAN_SOURCE/toolchain/cxx"
            )
            self.assertEqual(
                local["cosim_compile_command"][0],
                "$CLEAN_SOURCE/toolchain/cxx",
            )
            with self.assertRaisesRegex(ValueError, "fields"):
                g06._validate_build_provenance_shape(
                    {"schema_version": 1}
                )

    def test_shared_dram_lock_excludes_cross_entrypoint_process(self) -> None:
        script = (
            "import sys,time\n"
            "from pathlib import Path\n"
            "from varp.g06_case import _exclusive_lock,shared_lock_path\n"
            "with _exclusive_lock(shared_lock_path(Path(sys.argv[1]))):\n"
            " Path(sys.argv[2]).write_text('acquired')\n"
            " time.sleep(float(sys.argv[3]))\n"
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dram = root / "shared/DRAMsim3"
            dram.mkdir(parents=True)
            lock = g06.shared_lock_path(dram)
            first_marker = root / "first"
            second_marker = root / "second"
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(ROOT / "src")
            environment["VARP_G06_LOCK_HELD"] = str(lock.resolve())
            first = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    script,
                    str(dram),
                    str(first_marker),
                    "0.25",
                ],
                env=environment,
            )
            deadline = time.monotonic() + 2
            while not first_marker.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(first_marker.exists())
            second = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    script,
                    str(dram),
                    str(second_marker),
                    "0",
                ],
                env=environment,
            )
            time.sleep(0.05)
            self.assertFalse(second_marker.exists())
            self.assertEqual(first.wait(timeout=2), 0)
            self.assertEqual(second.wait(timeout=2), 0)
            self.assertTrue(second_marker.exists())

    def test_case_library_hashes_bind_build_provenance(self) -> None:
        digest = "a" * 64
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary)
            success = {
                "contract_version": "2.0.0",
                "dramsim_library_sha256": digest,
            }
            for channels in g06.CASE_REQUESTS:
                (run / f"summary_ch{channels}.json").write_text(
                    json.dumps(success), encoding="utf-8"
                )
            (run / "fence_summary.json").write_text(
                json.dumps(success), encoding="utf-8"
            )
            failure = {"dramsim_library_sha256": digest}
            for event in ("timeout", "deadlock"):
                (run / f"{event}_summary.json").write_text(
                    json.dumps(failure), encoding="utf-8"
                )
            provenance = {"library_sha256": digest}
            g06._validate_case_library_provenance(run, provenance)
            failure["dramsim_library_sha256"] = "b" * 64
            (run / "timeout_summary.json").write_text(
                json.dumps(failure), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "library hashes"):
                g06._validate_case_library_provenance(run, provenance)


if __name__ == "__main__":
    unittest.main()
