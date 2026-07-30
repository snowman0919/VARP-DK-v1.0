"""Validation for the pre-registered matched-geometry G10 DDR profiles."""

from __future__ import annotations

import configparser
import hashlib
import json
from pathlib import Path
from typing import Any


PROFILE_REGISTRY = Path("configs/dram/g10_profiles.json")
EXPECTED_RATES = (800, 1066, 1333, 1600)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_and_validate(root: Path) -> dict[str, Any]:
    registry_path = root / PROFILE_REGISTRY
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    if registry["schema_version"] != "varp.g10.dram-profiles.v1":
        raise ValueError("unexpected G10 DRAM profile schema")
    profiles = registry["profiles"]
    rates = tuple(row["rate_mtps"] for row in profiles)
    if rates != EXPECTED_RATES:
        raise ValueError(f"unexpected G10 DRAM rates: {rates}")

    shared = registry["shared"]
    shared_observed: set[tuple[Any, ...]] = set()
    for row in profiles:
        path = root / row["path"]
        if _sha256(path) != row["sha256"]:
            raise ValueError(f"profile digest mismatch: {row['path']}")
        parser = configparser.ConfigParser()
        parser.optionxform = str
        if not parser.read(path, encoding="utf-8"):
            raise ValueError(f"cannot read profile: {row['path']}")
        timing = row["timing_cycles"]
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
        if parser["timing"].getint("tRAS") + parser["timing"].getint(
            "tRP"
        ) != timing["tRC"]:
            raise ValueError(f"derived tRC mismatch: {row['path']}")
        if parser["timing"].getint("tRRD_S") != timing["tRRD"]:
            raise ValueError(f"tRRD mismatch: {row['path']}")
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
