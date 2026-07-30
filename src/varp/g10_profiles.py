"""Validation for the pre-registered matched-geometry G10 DDR profiles."""

from __future__ import annotations

import configparser
import csv
import hashlib
from fractions import Fraction
from pathlib import Path
from typing import Any

from varp.workbench_support import strict_json_bytes


PROFILE_REGISTRY = Path("configs/dram/g10_profiles.json")
EXPECTED_RATES = (800, 1066, 1333, 1600)
EXPECTED_DERIVATION_SHA256 = (
    "e3c0d9ab0f9e080c96ef452ebf114212aefa0a2e15a7840e61dfa68d2f9afa2b"
)
EXPECTED_PROFILE_SHA256 = {
    800: "fb12bf95ca2d38bc4361d38ef019924d463f15550c62d9162a84ecf9a8af8383",
    1066: "2b50496998305abbb422d40d845e6385087384807087f9308bb8208ee838d729",
    1333: "b948e1530e62b663333896bc8cccb31ea2ee85b3bf8abfc73b1b64872eebaa94",
    1600: "aa322d3b2ec00df7afeb8a574c235b3978bb3f9094bd3dfbe2658fe80a19c370",
}
EXPECTED_SHARED = {
    "protocol": "DDR3",
    "capacity_gib_per_channel": 8,
    "ranks": 2,
    "bankgroups": 1,
    "banks_per_group": 8,
    "rows": 65536,
    "columns": 1024,
    "device_width_bits": 8,
    "burst_length": 8,
    "bus_width_bits": 64,
    "command_queue_size": 8,
    "transaction_queue_size": 32,
    "row_buffer_policy": "OPEN_PAGE",
    "refresh_policy": "RANK_LEVEL_STAGGERED",
}
EXPECTED_POWER = {
    800: (44, 18, 28, 32, 32, 95, 123, 224, 20),
    1066: (44, 18, 28, 32, 32, 95, 123, 224, 20),
    1333: (47, 18, 29, 35, 35, 110, 140, 228, 20),
    1600: (55, 18, 32, 38, 38, 125, 157, 235, 20),
}
POWER_KEYS = (
    "IDD0",
    "IDD2P",
    "IDD2N",
    "IDD3P",
    "IDD3N",
    "IDD4W",
    "IDD4R",
    "IDD5AB",
    "IDD6x",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _ceil(value: Fraction) -> int:
    return (value.numerator + value.denominator - 1) // value.denominator


def load_and_validate(root: Path) -> dict[str, Any]:
    registry_path = root / PROFILE_REGISTRY
    registry = strict_json_bytes(registry_path.read_bytes())
    if set(registry) != {
        "schema_version",
        "provenance",
        "shared",
        "derivation_rules",
        "derivation_table",
        "profiles",
        "dramsim3_upstream_commit",
    }:
        raise ValueError("G10 DRAM profile registry keys are not closed")
    if registry["schema_version"] != "varp.g10.dram-profiles.v1":
        raise ValueError("unexpected G10 DRAM profile schema")
    if registry["dramsim3_upstream_commit"] != (
        "29817593b3389f1337235d63cac515024ab8fd6e"
    ):
        raise ValueError("unexpected G10 DRAMsim3 commit")
    provenance = registry["provenance"]
    if (
        provenance["document_sha256"]
        != "aa71e4a25901da402147abc017818e5d52fa214c88d73f6090c229edd558be7b"
        or provenance["official_metadata_record_sha256"]
        != "ad9d2782e39ff7e54bc40a5285f8b8b4fc1c54d67e0d602fb4f6e96a111f5ef5"
        or provenance["transport_equality_to_official_bytes"]
        != "not_cryptographically_established"
    ):
        raise ValueError("G10 DRAM profile provenance mismatch")
    profiles = registry["profiles"]
    rates = tuple(row["rate_mtps"] for row in profiles)
    if rates != EXPECTED_RATES:
        raise ValueError(f"unexpected G10 DRAM rates: {rates}")

    derivation = registry["derivation_table"]
    derivation_path = root / derivation["path"]
    if (
        derivation["sha256"] != EXPECTED_DERIVATION_SHA256
        or _sha256(derivation_path) != EXPECTED_DERIVATION_SHA256
    ):
        raise ValueError("G10 DRAM derivation-table digest mismatch")
    with derivation_path.open(newline="", encoding="utf-8") as stream:
        derivation_rows = list(csv.DictReader(stream))
    if len(derivation_rows) != derivation["row_count"]:
        raise ValueError("G10 DRAM derivation-table row count mismatch")
    observed_rates = {
        int(row["rate_mtps"]) for row in derivation_rows
    }
    if observed_rates != set(EXPECTED_RATES):
        raise ValueError("G10 DRAM derivation-table rate coverage mismatch")
    derivation_index = {
        (int(row["rate_mtps"]), row["section"], row["key"]): row
        for row in derivation_rows
    }
    if len(derivation_index) != len(derivation_rows):
        raise ValueError("G10 DRAM derivation-table identity is not unique")

    shared = registry["shared"]
    if shared != EXPECTED_SHARED:
        raise ValueError("G10 DRAM shared geometry/control tuple mismatch")
    shared_observed: set[tuple[Any, ...]] = set()
    for row in profiles:
        if row["sha256"] != EXPECTED_PROFILE_SHA256[row["rate_mtps"]]:
            raise ValueError(f"locked profile digest mismatch: {row['path']}")
        path = root / row["path"]
        if _sha256(path) != row["sha256"]:
            raise ValueError(f"profile digest mismatch: {row['path']}")
        parser = configparser.ConfigParser()
        parser.optionxform = str
        if not parser.read(path, encoding="utf-8"):
            raise ValueError(f"cannot read profile: {row['path']}")
        ini_keys = {
            (row["rate_mtps"], section, key)
            for section in parser.sections()
            for key in parser[section]
        }
        table_keys = {
            identity
            for identity in derivation_index
            if identity[0] == row["rate_mtps"]
            and identity[1] != "derived_validation"
        }
        if table_keys != ini_keys:
            raise ValueError(f"derivation coverage mismatch: {row['path']}")
        for rate, section, key in ini_keys:
            value = parser[section][key]
            table_row = derivation_index[(rate, section, key)]
            if (
                table_row["result_value"] != value
                or table_row["resulting_ini_line"] != f"{key} = {value}"
                or not table_row["source_identity"]
                or not table_row["source_reference"]
                or not table_row["derivation"]
            ):
                raise ValueError(f"invalid derivation row: {rate}/{section}/{key}")

        timing = row["timing_cycles"]
        tck = Fraction(row["tck_ns"])
        if parser["timing"]["tCK"] != row["tck_ns"]:
            raise ValueError(f"tCK mismatch: {row['path']}")
        for key in (
            "CL",
            "CWL",
            "tRCD",
            "tRP",
            "tRAS",
            "tRFC",
            "tFAW",
            "tWR",
            "tRTP",
            "tCKE",
            "tCKESR",
            "tXS",
            "tXP",
        ):
            if parser["timing"].getint(key) != timing[key]:
                raise ValueError(f"{key} mismatch: {row['path']}")
        derived_timing = {
            "tWTR": max(4, _ceil(Fraction(15, 2) / tck)),
            "tWR": _ceil(Fraction(15) / tck),
            "tRTP": max(4, _ceil(Fraction(15, 2) / tck)),
            "tCKE": max(
                3,
                _ceil(
                    {
                        800: Fraction(15, 2),
                        1066: Fraction(45, 8),
                        1333: Fraction(45, 8),
                        1600: Fraction(5),
                    }[row["rate_mtps"]]
                    / tck
                ),
            ),
            "tXP": max(3, _ceil(Fraction(6) / tck)),
        }
        derived_timing["tCKESR"] = derived_timing["tCKE"] + 1
        derived_timing["tXS"] = timing["tRFC"] + _ceil(Fraction(10) / tck)
        for key, expected in derived_timing.items():
            if timing[key] != expected:
                raise ValueError(
                    f"{key} does not satisfy datasheet rounding: {row['path']}"
                )
        if parser["timing"].getint("tRAS") + parser["timing"].getint(
            "tRP"
        ) != timing["tRC"]:
            raise ValueError(f"derived tRC mismatch: {row['path']}")
        if parser["timing"].getint("tRRD_S") != timing["tRRD"]:
            raise ValueError(f"tRRD mismatch: {row['path']}")
        if parser["timing"].getint("tRRD_L") != timing["tRRD"]:
            raise ValueError(f"tRRD_L mismatch: {row['path']}")
        for key in ("tWTR_S", "tWTR_L"):
            if parser["timing"].getint(key) != timing["tWTR"]:
                raise ValueError(f"{key} mismatch: {row['path']}")
        if parser["timing"].getint("tWR2") != timing["tWR"]:
            raise ValueError(f"tWR2 mismatch: {row['path']}")
        if parser["timing"].getint("tRFC2") != timing["tRFC"] or parser[
            "timing"
        ].getint("tRFC4") != timing["tRFC"]:
            raise ValueError(f"DDR3 refresh timing mismatch: {row['path']}")
        if parser["timing"].getint("REFI") != int(Fraction(7800) / tck):
            raise ValueError(f"REFI mismatch: {row['path']}")
        if (
            parser["timing"].getint("tCCD_S") != 4
            or parser["timing"].getint("tCCD_L") != 4
        ):
            raise ValueError(f"tCCD mismatch: {row['path']}")
        observed_power = tuple(
            parser["power"].getint(key) for key in POWER_KEYS
        )
        if observed_power != EXPECTED_POWER[row["rate_mtps"]]:
            raise ValueError(f"power tuple mismatch: {row['path']}")
        if parser["power"]["VDD"] != "1.35" or parser["power"]["IPP0"] != "0.0":
            raise ValueError(f"power constants mismatch: {row['path']}")
        expected_epoch = int(Fraction(1_000_000) / tck)
        if parser["other"].getint("epoch_period") != expected_epoch:
            raise ValueError(f"epoch period mismatch: {row['path']}")
        if parser["other"].getint("output_level") != 1:
            raise ValueError(f"output level mismatch: {row['path']}")
        shared_observed.add(
            (
                parser["dram_structure"]["protocol"],
                parser["dram_structure"].getint("bankgroups"),
                parser["dram_structure"].getint("banks_per_group"),
                parser["dram_structure"].getint("rows"),
                parser["dram_structure"].getint("columns"),
                parser["dram_structure"].getint("device_width"),
                parser["dram_structure"].getint("BL"),
                parser["system"].getint("channel_size"),
                parser["system"].getint("bus_width"),
                parser["system"].getint("cmd_queue_size"),
                parser["system"].getint("trans_queue_size"),
            )
        )
    expected_shared = (
        shared["protocol"],
        shared["bankgroups"],
        shared["banks_per_group"],
        shared["rows"],
        shared["columns"],
        shared["device_width_bits"],
        shared["burst_length"],
        shared["capacity_gib_per_channel"] * 1024,
        shared["bus_width_bits"],
        shared["command_queue_size"],
        shared["transaction_queue_size"],
    )
    if shared_observed != {expected_shared}:
        raise ValueError("G10 DRAM profiles do not have one matched geometry")
    return registry


def derive_channel_profile(
    root: Path,
    destination: Path,
    rate_mtps: int,
    channels: int,
) -> dict[str, Any]:
    """Derive a runtime INI by changing only the registered channel count."""

    if (
        isinstance(rate_mtps, bool)
        or rate_mtps not in EXPECTED_RATES
        or isinstance(channels, bool)
        or channels not in (1, 2, 4)
    ):
        raise ValueError("invalid G10 channel-profile level")
    registry = load_and_validate(root)
    profile = next(
        row for row in registry["profiles"] if row["rate_mtps"] == rate_mtps
    )
    source = root / profile["path"]
    base = source.read_bytes()
    marker = b"channels = 1"
    if base.count(marker) != 1:
        raise ValueError("G10 profile channel marker is not unique")
    replacement = f"channels = {channels}".encode("ascii")
    derived = base.replace(marker, replacement)
    normalized = derived.replace(replacement, marker)
    if (
        normalized != base
        or hashlib.sha256(normalized).hexdigest() != profile["sha256"]
    ):
        raise ValueError("G10 derived profile changes registered bytes")
    if destination.exists():
        if not destination.is_file() or destination.read_bytes() != derived:
            raise ValueError("G10 derived profile destination conflicts")
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(derived)
    lines = base.splitlines()
    marker_line = lines.index(marker) + 1
    return {
        "schema_version": "varp.g10.derived-channel-profile.v1",
        "rate_mtps": rate_mtps,
        "channels": channels,
        "source_path": profile["path"],
        "source_sha256": profile["sha256"],
        "derived_path": str(destination),
        "derived_sha256": hashlib.sha256(derived).hexdigest(),
        "normalized_sha256": hashlib.sha256(normalized).hexdigest(),
        "difference": {
            "line": marker_line,
            "source": marker.decode("ascii"),
            "derived": replacement.decode("ascii"),
        },
    }
