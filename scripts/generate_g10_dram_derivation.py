#!/usr/bin/env python3
"""Generate the closed, line-by-line G10 DRAM profile derivation table."""

from __future__ import annotations

import argparse
import configparser
import csv
import io
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "configs/dram/g10_profiles.json"
OUTPUT = ROOT / "configs/dram/g10_derivation.csv"
PDF_SHA256 = (
    "aa71e4a25901da402147abc017818e5d52fa214c88d73f6090c229edd558be7b"
)
CONTRACT_SHA256 = (
    "4a57c1278e4ff074cba471dd401669e07f1e9d50c8c94f42318a61d9336a52ff"
)
DRAMSIM_COMMIT = "29817593b3389f1337235d63cac515024ab8fd6e"
FIELDS = (
    "rate_mtps",
    "section",
    "key",
    "result_value",
    "resulting_ini_line",
    "source_kind",
    "source_identity",
    "source_reference",
    "source_column",
    "source_value",
    "source_unit",
    "derivation",
)

PDF_TABLE_1 = {
    "protocol",
    "bankgroups",
    "banks_per_group",
    "rows",
    "columns",
    "device_width",
    "BL",
}
PDF_TABLE_9 = {
    "tCK",
    "CL",
    "tRCD",
    "tRP",
    "tRAS",
    "tRFC",
    "tRRD_S",
    "tRRD_L",
    "tFAW",
}
PDF_TABLE_58 = {
    "REFI",
    "tWTR_S",
    "tWTR_L",
    "tWR",
    "tWR2",
    "tRTP",
    "tCCD_S",
    "tCCD_L",
    "tCKE",
    "tCKESR",
    "tXS",
    "tXP",
}
PDF_SPEED_BIN = {"CWL"}
PDF_POWER = {
    "VDD",
    "IDD0",
    "IDD2P",
    "IDD2N",
    "IDD3P",
    "IDD3N",
    "IDD4W",
    "IDD4R",
    "IDD5AB",
    "IDD6x",
}
DRAMSIM_KEYS = {
    "tRFC2",
    "tRFC4",
    "tRPRE",
    "tWPRE",
    "tRTRS",
    "IPP0",
    "epoch_period",
    "output_level",
}
CONTRACT_KEYS = {
    "AL",
    "channel_size",
    "channels",
    "bus_width",
    "address_mapping",
    "queue_structure",
    "refresh_policy",
    "row_buf_policy",
    "cmd_queue_size",
    "trans_queue_size",
}


def _source(section: str, key: str, rate: int, value: str) -> dict[str, str]:
    rate_column = f"DDR3L-{rate}"
    if key in PDF_TABLE_1:
        geometry_facts = {
            "protocol": (
                "Description p.1",
                "DDR3L SDRAM",
                "device family",
                "direct protocol family",
            ),
            "bankgroups": (
                "pinned DRAMsim3 DDR3 configuration semantics",
                "DDR3 bankgroups representation",
                "configured",
                "DDR3 has no bank-group address; encode one group",
            ),
            "banks_per_group": (
                "Micron Table 2, Bank address row",
                "512 Meg x 8",
                "8 banks",
                "direct x8 bank count",
            ),
            "rows": (
                "Micron Table 2, Row address row",
                "512 Meg x 8",
                "64K (A[15:0])",
                "64K = 65536 rows",
            ),
            "columns": (
                "Micron Table 2, Column address row",
                "512 Meg x 8",
                "1K (A[9:0])",
                "1K = 1024 columns",
            ),
            "device_width": (
                "Micron Table 2, Configuration row",
                "512 Meg x 8",
                "64 Meg x 8 x 8 banks",
                "direct x8 device width",
            ),
            "BL": (
                "Features p.1, fixed burst length bullet",
                "all configurations",
                "fixed burst length (BL) of 8",
                "direct BL8 feature",
            ),
        }
        reference, column, raw_value, derivation = geometry_facts[key]
        source_kind = "dramsim3" if key == "bankgroups" else "datasheet"
        source_identity = DRAMSIM_COMMIT if key == "bankgroups" else PDF_SHA256
        return {
            "source_kind": source_kind,
            "source_identity": source_identity,
            "source_reference": reference,
            "source_column": column,
            "source_value": raw_value,
            "source_unit": "declared",
            "derivation": f"{derivation}; result {value}",
        }
    if key in PDF_TABLE_9:
        symbol = {
            "tRRD_S": "tRRD x4/x8",
            "tRRD_L": "tRRD x4/x8",
            "tFAW": "tFAW x4/x8",
            "tRFC": "tRFC 4Gb",
        }.get(key, key)
        return {
            "source_kind": "datasheet",
            "source_identity": PDF_SHA256,
            "source_reference": f"Micron Table 9 (p.33), {symbol} row",
            "source_column": f"{rate_column} non-E timing point",
            "source_value": value,
            "source_unit": "ns" if key == "tCK" else "CK",
            "derivation": "direct selected table value",
        }
    if key in PDF_SPEED_BIN:
        table = {800: "53 backward-compatible 800 point", 1066: "53",
                 1333: "54", 1600: "55"}[rate]
        return {
            "source_kind": "datasheet",
            "source_identity": PDF_SHA256,
            "source_reference": f"Micron Table {table} (pp.78–80), CWL row",
            "source_column": rate_column,
            "source_value": value,
            "source_unit": "CK",
            "derivation": "direct supported CWL at selected CL/tCK",
        }
    if key in PDF_TABLE_58:
        cke_ns = {800: "7.5", 1066: "5.625", 1333: "5.625", 1600: "5"}[rate]
        xp_ns = "7.5" if rate in (800, 1066) else "6"
        source_facts = {
            "REFI": ("7.8", "us"),
            "tWTR_S": ("greater of 4 CK or 7.5 ns", "CK/ns"),
            "tWTR_L": ("greater of 4 CK or 7.5 ns", "CK/ns"),
            "tWR": ("15", "ns"),
            "tWR2": ("15", "ns"),
            "tRTP": ("greater of 4 CK or 7.5 ns", "CK/ns"),
            "tCCD_S": ("4", "CK"),
            "tCCD_L": ("4", "CK"),
            "tCKE": (f"greater of 3 CK or {cke_ns} ns", "CK/ns"),
            "tCKESR": ("tCKE (MIN) + 1 CK", "CK"),
            "tXS": ("greater of 5 CK or tRFC + 10 ns", "CK/ns"),
            "tXP": (f"greater of 3 CK or {xp_ns} ns", "CK/ns"),
        }
        formulas = {
            "REFI": "7800 ns / tCK; exact integer for locked rational tCK",
            "tWTR_S": "max(4 CK, ceil(7.5 ns / tCK))",
            "tWTR_L": "max(4 CK, ceil(7.5 ns / tCK))",
            "tWR": "ceil(15 ns / tCK)",
            "tWR2": "ceil(15 ns / tCK)",
            "tRTP": "max(4 CK, ceil(7.5 ns / tCK))",
            "tCCD_S": "4 CK",
            "tCCD_L": "4 CK",
            "tCKE": "max(3 CK, ceil(rate-specific ns minimum / tCK))",
            "tCKESR": "tCKE + 1 CK",
            "tXS": (
                "contract-conservative componentwise conversion: "
                "max(5 CK, ceil(260 ns / tCK) + ceil(10 ns / tCK))"
            ),
            "tXP": f"max(3 CK, ceil({xp_ns} ns / tCK))",
        }
        raw_value, raw_unit = source_facts[key]
        return {
            "source_kind": "datasheet",
            "source_identity": PDF_SHA256,
            "source_reference": f"Micron Table 58 (pp.83–91), {key} row",
            "source_column": rate_column,
            "source_value": raw_value,
            "source_unit": raw_unit,
            "derivation": f"{formulas[key]} = {value} CK",
        }
    if key in PDF_POWER:
        source_column = "DDR3L-1066 x8" if rate == 800 else f"{rate_column} x8"
        return {
            "source_kind": "datasheet",
            "source_identity": PDF_SHA256,
            "source_reference": (
                "Micron Table 20 (p.44), x8 IDD maximum-limits row"
            ),
            "source_column": source_column,
            "source_value": value,
            "source_unit": "V" if key == "VDD" else "mA",
            "derivation": (
                "direct value; the 800 operating point uses the documented "
                "1066-device limits"
            ),
        }
    if key in CONTRACT_KEYS:
        derivations = {
            "AL": "locked additive latency",
            "channel_size": (
                "4Gb x8 * 8 devices per 64-bit rank * 2 ranks / 8 = 8192 MiB"
            ),
            "channels": "one isolated DRAMsim3 instance per RTL channel",
            "bus_width": "locked 64-bit channel bus",
            "address_mapping": "locked DRAMsim3 mapping; RTL mapping is independently traced",
            "queue_structure": "locked per-bank command queues",
            "refresh_policy": "locked rank-level staggered refresh",
            "row_buf_policy": "locked open-page policy",
            "cmd_queue_size": "locked command queue capacity",
            "trans_queue_size": "locked transaction queue capacity",
        }
        return {
            "source_kind": "scientific_contract",
            "source_identity": CONTRACT_SHA256,
            "source_reference": "G10 locked geometry/profile controls",
            "source_column": "all rates",
            "source_value": value,
            "source_unit": "configured",
            "derivation": derivations[key],
        }
    if key in DRAMSIM_KEYS:
        derivations = {
            "tRFC2": "DDR3 has no fine-granularity refresh; copy tRFC",
            "tRFC4": "DDR3 has no fine-granularity refresh; copy tRFC",
            "tRPRE": "DDR3 parser-required non-DDR4 placeholder",
            "tWPRE": "DDR3 parser-required non-DDR4 placeholder",
            "tRTRS": "DRAMsim3 DDR3 rank-to-rank switch default",
            "IPP0": "DDR3 power-model placeholder unused by DDR3L IDD model",
            "epoch_period": "floor(1,000,000 ns / tCK) for diagnostic epochs only",
            "output_level": "locked summary output level",
        }
        return {
            "source_kind": "dramsim3",
            "source_identity": DRAMSIM_COMMIT,
            "source_reference": "pinned DRAMsim3 DDR3 configuration semantics",
            "source_column": section,
            "source_value": value,
            "source_unit": "configured",
            "derivation": derivations[key],
        }
    raise ValueError(f"missing derivation rule for [{section}] {key}")


def generated_bytes() -> bytes:
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    rows: list[dict[str, str | int]] = []
    for profile in registry["profiles"]:
        rate = profile["rate_mtps"]
        parser = configparser.ConfigParser()
        parser.optionxform = str
        if not parser.read(ROOT / profile["path"], encoding="utf-8"):
            raise ValueError(f"cannot read {profile['path']}")
        for section in parser.sections():
            for key, value in parser.items(section):
                rows.append(
                    {
                        "rate_mtps": rate,
                        "section": section,
                        "key": key,
                        "result_value": value,
                        "resulting_ini_line": f"{key} = {value}",
                        **_source(section, key, rate, value),
                    }
                )
        rows.append(
            {
                "rate_mtps": rate,
                "section": "derived_validation",
                "key": "ranks",
                "result_value": "2",
                "resulting_ini_line": "channel_size = 8192",
                "source_kind": "scientific_contract",
                "source_identity": CONTRACT_SHA256,
                "source_reference": "G10 locked matched geometry",
                "source_column": "all rates",
                "source_value": "4Gb x8, 64-bit bus, 8192 MiB channel",
                "source_unit": "devices/ranks",
                "derivation": (
                    "8192 MiB / (4Gb * 8 devices / 8 bits) = 2 ranks"
                ),
            }
        )
        rows.append(
            {
                "rate_mtps": rate,
                "section": "derived_validation",
                "key": "tRC",
                "result_value": str(profile["timing_cycles"]["tRC"]),
                "resulting_ini_line": (
                    f"tRAS = {profile['timing_cycles']['tRAS']}; "
                    f"tRP = {profile['timing_cycles']['tRP']}"
                ),
                "source_kind": "datasheet",
                "source_identity": PDF_SHA256,
                "source_reference": "Micron Table 9 (p.33), tRC row",
                "source_column": f"DDR3L-{rate} non-E timing point",
                "source_value": str(profile["timing_cycles"]["tRC"]),
                "source_unit": "CK",
                "derivation": "validate tRC = tRAS + tRP",
            }
        )
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    expected = generated_bytes()
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_bytes() != expected:
            print(f"G10 DRAM derivation table is stale: {OUTPUT}", file=sys.stderr)
            return 1
        print(f"G10 DRAM derivation table is current: {OUTPUT}")
        return 0
    OUTPUT.write_bytes(expected)
    print(f"wrote {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
