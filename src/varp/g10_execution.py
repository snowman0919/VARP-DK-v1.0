"""Successor identities for the fresh G10 scientific execution matrix."""

from __future__ import annotations

from copy import deepcopy
import csv
from fractions import Fraction
import hashlib
import io
import os
from pathlib import Path
from typing import Any

from varp.contracts import (
    CONTRACT_SHA256,
    ContractError,
    load_schema,
    validate_instance,
)
from varp.g10 import expand_cases
from varp.g10_profiles import EXPECTED_SHARED, load_and_validate
from varp.g10_variant import (
    build_elaboration_key,
    elaboration_key_sha256,
)
from varp.plugins.registry import PluginRegistry
from varp.workbench_support import canonical_json, sha256_file, strict_json_bytes


CONFIG_SCHEMA_VERSION = "varp.g10.resolved-execution-config.v1"
RUNTIME_SCHEMA_VERSION = "varp.g10.runtime-key.v1"
PLAN_SCHEMA_VERSION = "varp.g10.scientific-execution-plan.v1"
CONSUMPTION_SCHEMA_VERSION = "varp.g10.config-consumption.v1"
EXECUTION_DOMAIN = "varp.g10.scientific-execution-case.v1"
SCIENTIFIC_CONTRACT = Path(
    "docs/decisions/G10_scientific_execution_contract.md"
)
OPERATIONS_ROOT = Path("results/runs/g10-experiment-matrix")
HEX64 = frozenset("0123456789abcdef")
FAMILIES = {"S", "C", "R", "QD", "QP", "M", "P", "L", "LL", "LF", "CR", "LR"}
CONFIG_KEYS = {
    "schema_version",
    "source_kind",
    "original",
    "experiment",
    "dram_profile",
    "backend",
}
ORIGINAL_KEYS = {
    "ordinal",
    "case_id",
    "family",
    "level",
    "workload",
    "seed",
    "repetition",
}
PROFILE_KEYS = {
    "registry_schema_version",
    "registry_path",
    "registry_sha256",
    "rate_mtps",
    "source_path",
    "source_sha256",
    "derived_path",
    "derived_sha256",
    "channels",
    "tck_fs",
    "timing_cycles",
    "shared",
    "dramsim3_upstream_commit",
}
TIMING_KEYS = {
    "CL",
    "CWL",
    "tRCD",
    "tRP",
    "tRAS",
    "tRC",
    "tRRD",
    "tFAW",
    "tRFC",
    "tWTR",
    "tWR",
    "tRTP",
    "tCKE",
    "tCKESR",
    "tXS",
    "tXP",
}
BACKEND = {
    "schema_version": "varp.g10.full-backend.v1",
    "rtl_top": "varp.cosim.G10CosimTop",
    "native_manager": "native/g10_cosim.cpp",
    "max_demand_requests": 1_000_000,
    "max_in_flight": 64,
    "native_bridge_capacity": 2,
    "warmup_requests": 1,
}
RUNTIME_KEYS = {
    "schema_version",
    "source_closure_sha256",
    "backend_elaboration_key_sha256",
    "resolved_execution_config_sha256",
    "original_case_id",
    "repetition",
    "run",
    "clocks",
    "workload",
    "dram_profile",
    "evidence",
    "backend",
}
CASE_KEYS = {
    "original_order_ordinal",
    "original_case_id",
    "source_kind",
    "resolved_execution_config_sha256",
    "resolved_execution_config",
    "backend_elaboration_key_sha256",
    "backend_elaboration_key",
    "backend_runtime_key_sha256",
    "backend_runtime_key",
    "execution_identity",
    "execution_case_id",
}
PLAN_KEYS = {
    "schema_version",
    "scientific_execution_contract_sha256",
    "execution_inputs_lock_sha256",
    "source_closure_sha256",
    "original_matrix_spec_sha256",
    "original_matrix_manifest_sha256",
    "ordered_original_case_list_sha256",
    "cases",
}
CONSUMPTION_KEYS = {
    "schema_version",
    "execution_case_id",
    "resolved_execution_config_sha256",
    "backend_elaboration_key_sha256",
    "backend_runtime_key_sha256",
    "entries",
}
CONSUMPTION_ENTRY_KEYS = {
    "path",
    "value",
    "status",
    "consumer",
    "evidence",
    "reason",
}


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _is_digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and set(value) <= HEX64
    )


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _leaves(value: Any, path: str = "$") -> list[tuple[str, Any]]:
    if isinstance(value, dict) and value:
        return [
            leaf
            for name in sorted(value)
            for leaf in _leaves(value[name], f"{path}.{name}")
        ]
    if isinstance(value, list) and value:
        return [
            leaf
            for index, item in enumerate(value)
            for leaf in _leaves(item, f"{path}[{index}]")
        ]
    return [(path, value)]


def _consumption_class(
    path: str, topology: str
) -> tuple[str, str | None, str | None, str | None]:
    if path.startswith("$.original.") or path in {
        "$.schema_version",
        "$.source_kind",
    }:
        return ("consumed", "successor_manager", "execution_identity", None)
    if path.startswith("$.backend."):
        return ("consumed", "successor_manager", "backend_identity", None)
    if path.startswith("$.dram_profile."):
        return ("consumed", "native_runtime", "backend.json", None)
    if path.startswith("$.experiment.links."):
        field = path.rsplit(".", 1)[1]
        if topology == "direct" and field in {
            "width_bits",
            "fixed_latency_cycles",
            "fifo_depth",
            "credit_depth",
            "credit_return_cycles",
            "header_bytes",
            "crc_bytes",
            "error_rate_ppm",
            "error_seed",
        }:
            return (
                "inapplicable",
                None,
                None,
                "link_inapplicable",
            )
        return (
            "consumed",
            "rtl_elaboration",
            "backend_elaboration_key",
            None,
        )
    if path.startswith("$.experiment.clocks."):
        field = path.rsplit(".", 1)[1]
        if field == "active":
            return (
                "consumed",
                "topology_validation",
                "resolved_execution_config",
                None,
            )
        if field == "source":
            return (
                "consumed",
                "successor_manager",
                "runtime_provenance",
                None,
            )
        return ("consumed", "native_runtime", "backend_runtime_key", None)
    if path.startswith("$.experiment.run."):
        field = path.rsplit(".", 1)[1]
        if field in {"max_requests", "waveform", "trace_level"}:
            return (
                "consumed",
                "successor_manager",
                "attempt_manifest",
                None,
            )
        return ("consumed", "native_runtime", "backend_runtime_key", None)
    if path.startswith("$.experiment.workload."):
        return (
            "consumed",
            "rtl_and_runtime_workload",
            "elaboration_and_runtime_keys",
            None,
        )
    if path.startswith("$.experiment.memory."):
        field = path[len("$.experiment.memory.") :].split(".", 1)[0]
        if field in {
            "protocol",
            "data_rate_mtps",
            "config_path",
            "config_sha256",
            "dramsim_commit",
        }:
            return ("consumed", "native_runtime", "backend.json", None)
        return (
            "consumed",
            "rtl_elaboration",
            "backend_elaboration_key",
            None,
        )
    if path.startswith(
        (
            "$.experiment.architecture.",
            "$.experiment.consumer.",
            "$.experiment.policies.",
        )
    ):
        return (
            "consumed",
            "rtl_elaboration",
            "backend_elaboration_key",
            None,
        )
    if path.startswith("$.experiment.evidence.") or path in {
        "$.experiment.contract_version",
        "$.experiment.schema_fingerprint",
        "$.experiment.experiment_id",
    }:
        return ("consumed", "successor_manager", "attempt_manifest", None)
    raise ValueError(f"unclassified G10 config field: {path}")


def _derived_profile_bytes(source: bytes, channels: int) -> bytes:
    marker = b"channels = 1"
    if source.count(marker) != 1:
        raise ValueError("G10 source profile channel marker is not unique")
    return source.replace(marker, f"channels = {channels}".encode("ascii"))


def _profile_identity(
    root: Path,
    registry: dict[str, Any],
    rate: int,
    channels: int,
) -> dict[str, Any]:
    profile = next(
        row for row in registry["profiles"] if row["rate_mtps"] == rate
    )
    source = (root / profile["path"]).read_bytes()
    derived = _derived_profile_bytes(source, channels)
    tck_fs = Fraction(profile["tck_ns"]) * 1_000_000
    if tck_fs.denominator != 1:
        raise ValueError("G10 profile tCK is not integral femtoseconds")
    return {
        "registry_schema_version": registry["schema_version"],
        "registry_path": "configs/dram/g10_profiles.json",
        "registry_sha256": sha256_file(
            root / "configs/dram/g10_profiles.json"
        ),
        "rate_mtps": rate,
        "source_path": profile["path"],
        "source_sha256": profile["sha256"],
        "derived_path": (
            f"derived/g10_ddr3l_4gb_x8_{rate}_ch{channels}.ini"
        ),
        "derived_sha256": hashlib.sha256(derived).hexdigest(),
        "channels": channels,
        "tck_fs": tck_fs.numerator,
        "timing_cycles": deepcopy(profile["timing_cycles"]),
        "shared": deepcopy(registry["shared"]),
        "dramsim3_upstream_commit": registry[
            "dramsim3_upstream_commit"
        ],
    }


def _validate_structure(experiment: dict[str, Any]) -> None:
    architecture = experiment["architecture"]
    structure = architecture["structure"]
    channels = experiment["memory"]["channels"]
    links = experiment["links"]["count"]
    prefetch = experiment["policies"]["prefetch"]["name"]
    memory_active = experiment["clocks"]["memory_fpga"]["active"]
    link_active = experiment["clocks"]["link"]["active"]
    buffer_depth = architecture["double_buffer_depth"]
    valid = {
        "A": (
            channels == 1
            and links == 0
            and not memory_active
            and not link_active
            and prefetch == "none"
            and buffer_depth == 0
        ),
        "B": (
            channels in (2, 4)
            and links == 0
            and not memory_active
            and not link_active
            and prefetch == "none"
            and buffer_depth == 0
        ),
        "C": (
            channels in (2, 4)
            and links == 1
            and memory_active
            and link_active
            and prefetch == "none"
            and buffer_depth == 0
        ),
        "D": (
            channels in (2, 4)
            and links in (2, 4)
            and memory_active
            and link_active
            and prefetch == "none"
            and buffer_depth == 0
        ),
        "E": (
            channels in (2, 4)
            and links in (2, 4)
            and memory_active
            and link_active
            and prefetch != "none"
            and buffer_depth == 2
        ),
    }.get(structure, False)
    if not valid:
        raise ValueError("invalid G10 successor structure preset")


def validate_resolved_execution_config(
    root: Path,
    config: dict[str, Any],
    *,
    registry: PluginRegistry | None = None,
    profiles: dict[str, Any] | None = None,
) -> None:
    """Validate the closed successor without applying historical profile rules."""

    if (
        not isinstance(config, dict)
        or set(config) != CONFIG_KEYS
        or config["schema_version"] != CONFIG_SCHEMA_VERSION
        or config["source_kind"] not in (
            "attempted_input",
            "resolved_config",
        )
        or set(config["original"]) != ORIGINAL_KEYS
        or set(config["dram_profile"]) != PROFILE_KEYS
        or config["backend"] != BACKEND
    ):
        raise ValueError("G10 resolved execution config is not closed")
    original = config["original"]
    if (
        not _is_int(original["ordinal"])
        or original["ordinal"] not in range(990)
        or not _is_digest(original["case_id"])
        or original["family"] not in FAMILIES
        or not isinstance(original["level"], str)
        or not original["level"]
        or original["workload"] not in ("attention", "lm_head", "mlp")
        or not _is_int(original["seed"])
        or original["seed"] not in (7, 19, 43)
        or not _is_int(original["repetition"])
        or original["repetition"] not in range(5)
    ):
        raise ValueError("invalid G10 original-case binding")
    experiment = config["experiment"]
    try:
        validate_instance(
            load_schema("experiment.schema.json"), experiment
        )
    except ContractError as error:
        raise ValueError("invalid G10 successor experiment shape") from error
    if experiment["schema_fingerprint"] != CONTRACT_SHA256:
        raise ValueError("invalid G10 successor experiment fingerprint")
    if (
        experiment["run"]["seed"] != original["seed"]
        or experiment["run"]["repetitions"] != 1
        or experiment["run"]["warmup_requests"] != 1
        or experiment["workload"]["name"] != original["workload"]
    ):
        raise ValueError("G10 successor runtime identity mismatch")
    for clock in experiment["clocks"].values():
        if clock["phase_fs"] >= clock["period_fs"]:
            raise ValueError("invalid G10 successor clock phase")
    links = experiment["links"]
    if (
        links["credit_depth"] > links["fifo_depth"]
        or links["crc_bytes"] == 0
        and links["error_rate_ppm"] != 0
    ):
        raise ValueError("invalid G10 successor link boundary")
    _validate_structure(experiment)

    locked = profiles or load_and_validate(root)
    profile = config["dram_profile"]
    expected = _profile_identity(
        root,
        locked,
        experiment["memory"]["data_rate_mtps"],
        experiment["memory"]["channels"],
    )
    if profile != expected:
        raise ValueError("G10 successor DRAM profile identity mismatch")
    memory = experiment["memory"]
    shared = locked["shared"]
    if (
        memory["config_path"] != profile["derived_path"]
        or memory["config_sha256"] != profile["derived_sha256"]
        or memory["dramsim_commit"]
        != locked["dramsim3_upstream_commit"]
        or memory["bus_width_bits"] != shared["bus_width_bits"]
        or memory["geometry"]
        != {
            "ranks": shared["ranks"],
            "banks": shared["banks_per_group"],
            "rows": shared["rows"],
            "columns": shared["columns"],
        }
        or experiment["clocks"]["dram"]
        != {
            "active": True,
            "period_fs": profile["tck_fs"],
            "phase_fs": 0,
            "source": (
                "G10 locked matched-geometry "
                f"DDR3L-{profile['rate_mtps']} profile"
            ),
        }
    ):
        raise ValueError("G10 successor DRAM fields are not atomic")
    (registry or PluginRegistry.discover(root / "plugins")).validate_resolved_config(
        experiment
    )


def resolve_execution_config(
    root: Path,
    case: dict[str, Any],
    *,
    registry: PluginRegistry | None = None,
    profiles: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply the one allowed successor transform to an original G10 case."""

    source_kind = (
        "attempted_input"
        if case["disposition"] == "invalid_config"
        else "resolved_config"
    )
    source = case[
        "attempted_input"
        if source_kind == "attempted_input"
        else "resolved_config"
    ]
    if not isinstance(source, dict):
        raise ValueError("G10 successor source configuration is absent")
    experiment = deepcopy(source)
    experiment["contract_version"] = "2.0.0"
    experiment["schema_fingerprint"] = CONTRACT_SHA256
    experiment["run"]["seed"] = case["seed"]
    experiment["run"]["repetitions"] = 1

    locked = profiles or load_and_validate(root)
    rate = experiment["memory"]["data_rate_mtps"]
    profile = _profile_identity(
        root, locked, rate, experiment["memory"]["channels"]
    )
    shared = locked["shared"]
    experiment["memory"].update(
        {
            "protocol": shared["protocol"],
            "data_rate_mtps": rate,
            "bus_width_bits": shared["bus_width_bits"],
            "config_path": profile["derived_path"],
            "config_sha256": profile["derived_sha256"],
            "dramsim_commit": locked["dramsim3_upstream_commit"],
            "geometry": {
                "ranks": shared["ranks"],
                "banks": shared["banks_per_group"],
                "rows": shared["rows"],
                "columns": shared["columns"],
            },
        }
    )
    experiment["clocks"]["dram"] = {
        "active": True,
        "period_fs": profile["tck_fs"],
        "phase_fs": 0,
        "source": (
            f"G10 locked matched-geometry DDR3L-{rate} profile"
        ),
    }
    config = {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "source_kind": source_kind,
        "original": {
            "ordinal": case["ordinal"],
            "case_id": case["case_id"],
            "family": case["family"],
            "level": case["level"],
            "workload": case["workload"],
            "seed": case["seed"],
            "repetition": case["repetition"],
        },
        "experiment": experiment,
        "dram_profile": profile,
        "backend": deepcopy(BACKEND),
    }
    validate_resolved_execution_config(
        root,
        config,
        registry=registry,
        profiles=locked,
    )
    return config


def build_runtime_key(
    config: dict[str, Any],
    resolved_execution_config_sha256: str,
    backend_elaboration_key_sha256: str,
    source_closure_sha256: str,
) -> dict[str, Any]:
    for digest in (
        resolved_execution_config_sha256,
        backend_elaboration_key_sha256,
        source_closure_sha256,
    ):
        if not _is_digest(digest):
            raise ValueError("invalid G10 runtime-key digest")
    original = config["original"]
    experiment = config["experiment"]
    key = {
        "schema_version": RUNTIME_SCHEMA_VERSION,
        "source_closure_sha256": source_closure_sha256,
        "backend_elaboration_key_sha256": (
            backend_elaboration_key_sha256
        ),
        "resolved_execution_config_sha256": (
            resolved_execution_config_sha256
        ),
        "original_case_id": original["case_id"],
        "repetition": original["repetition"],
        "run": deepcopy(experiment["run"]),
        "clocks": deepcopy(experiment["clocks"]),
        "workload": deepcopy(experiment["workload"]),
        "dram_profile": deepcopy(config["dram_profile"]),
        "evidence": deepcopy(experiment["evidence"]),
        "backend": deepcopy(config["backend"]),
    }
    validate_runtime_key(key)
    return key


def validate_runtime_key(key: dict[str, Any]) -> None:
    if (
        not isinstance(key, dict)
        or set(key) != RUNTIME_KEYS
        or key["schema_version"] != RUNTIME_SCHEMA_VERSION
        or not all(
            _is_digest(key[name])
            for name in (
                "source_closure_sha256",
                "backend_elaboration_key_sha256",
                "resolved_execution_config_sha256",
                "original_case_id",
            )
        )
        or not _is_int(key["repetition"])
        or key["repetition"] not in range(5)
        or set(key["dram_profile"]) != PROFILE_KEYS
        or key["backend"] != BACKEND
        or key["run"]["repetitions"] != 1
        or key["run"]["warmup_requests"] != 1
    ):
        raise ValueError("invalid G10 runtime key")
    profile = key["dram_profile"]
    if (
        profile["registry_schema_version"]
        != "varp.g10.dram-profiles.v1"
        or profile["registry_path"] != "configs/dram/g10_profiles.json"
        or not all(
            _is_digest(profile[name])
            for name in (
                "registry_sha256",
                "source_sha256",
                "derived_sha256",
            )
        )
        or profile["rate_mtps"] not in (800, 1066, 1333, 1600)
        or profile["channels"] not in (1, 2, 4)
        or profile["tck_fs"]
        not in (1_250_000, 1_500_000, 1_875_000, 2_500_000)
        or set(profile["timing_cycles"]) != TIMING_KEYS
        or not all(
            _is_int(value) and value > 0
            for value in profile["timing_cycles"].values()
        )
        or profile["shared"] != EXPECTED_SHARED
        or profile["dramsim3_upstream_commit"]
        != "29817593b3389f1337235d63cac515024ab8fd6e"
    ):
        raise ValueError("invalid G10 runtime DRAM profile")
    experiment_schema = load_schema("experiment.schema.json")
    try:
        for name in ("run", "clocks", "workload", "evidence"):
            validate_instance(
                experiment_schema["properties"][name],
                key[name],
                f"$.{name}",
            )
    except ContractError as error:
        raise ValueError("invalid G10 runtime configuration") from error


def runtime_key_sha256(key: dict[str, Any]) -> str:
    validate_runtime_key(key)
    return _digest(key)


def _case_record(
    root: Path,
    case: dict[str, Any],
    scientific_contract_sha256: str,
    execution_inputs_lock_sha256: str,
    original_matrix_spec_sha256: str,
    original_matrix_manifest_sha256: str,
    source_closure_sha256: str,
    registry: PluginRegistry,
    profiles: dict[str, Any],
) -> dict[str, Any]:
    config = resolve_execution_config(
        root, case, registry=registry, profiles=profiles
    )
    config_sha = _digest(config)
    elaboration = build_elaboration_key(
        root,
        config,
        source_closure_sha256,
        registry=registry,
        execution_profiles=profiles,
    )
    elaboration_sha = elaboration_key_sha256(elaboration)
    runtime = build_runtime_key(
        config, config_sha, elaboration_sha, source_closure_sha256
    )
    runtime_sha = runtime_key_sha256(runtime)
    identity = {
        "domain": EXECUTION_DOMAIN,
        "scientific_execution_contract_sha256": (
            scientific_contract_sha256
        ),
        "execution_inputs_lock_sha256": execution_inputs_lock_sha256,
        "original_matrix_spec_sha256": original_matrix_spec_sha256,
        "original_matrix_manifest_sha256": (
            original_matrix_manifest_sha256
        ),
        "original_case_id": case["case_id"],
        "original_order_ordinal": case["ordinal"],
        "resolved_execution_config_sha256": config_sha,
        "backend_elaboration_key_sha256": elaboration_sha,
        "backend_runtime_key_sha256": runtime_sha,
    }
    return {
        "original_order_ordinal": case["ordinal"],
        "original_case_id": case["case_id"],
        "source_kind": config["source_kind"],
        "resolved_execution_config_sha256": config_sha,
        "resolved_execution_config": config,
        "backend_elaboration_key_sha256": elaboration_sha,
        "backend_elaboration_key": elaboration,
        "backend_runtime_key_sha256": runtime_sha,
        "backend_runtime_key": runtime,
        "execution_identity": identity,
        "execution_case_id": _digest(identity),
    }


def _accepted_case_order(root: Path) -> tuple[dict[str, Any], list[str], str]:
    operations = root / OPERATIONS_ROOT
    manifest = strict_json_bytes(
        (operations / "matrix_manifest.json").read_bytes()
    )
    payload = (operations / "cases.csv").read_bytes()
    text = payload.decode("utf-8")
    if "\r" in text or not text.endswith("\n"):
        raise ValueError("accepted G10 cases CSV is not canonical LF text")
    rows = list(csv.DictReader(io.StringIO(text, newline="")))
    identifiers = [row["case_id"] for row in rows]
    if (
        len(rows) != 990
        or [int(row["ordinal"]) for row in rows] != list(range(990))
        or len(set(identifiers)) != 990
    ):
        raise ValueError("accepted G10 case order is not bijective")
    return manifest, identifiers, hashlib.sha256(payload).hexdigest()


def build_successor_plan(
    root: Path,
    execution_inputs_lock_sha256: str,
    source_closure_sha256: str,
) -> dict[str, Any]:
    """Build the exact 990-row successor plan without launching a backend."""

    if not _is_digest(execution_inputs_lock_sha256) or not _is_digest(
        source_closure_sha256
    ):
        raise ValueError("invalid G10 successor-plan digest")
    scientific_sha = sha256_file(root / SCIENTIFIC_CONTRACT)
    spec, original_cases = expand_cases(root)
    spec_sha = _digest(spec)
    manifest, accepted_ids, ordered_sha = _accepted_case_order(root)
    if (
        spec_sha != manifest["matrix_spec_sha256"]
        or [case["case_id"] for case in original_cases] != accepted_ids
    ):
        raise ValueError("accepted G10 operations matrix differs")
    registry = PluginRegistry.discover(root / "plugins")
    profiles = load_and_validate(root)
    cases = [
        _case_record(
            root,
            case,
            scientific_sha,
            execution_inputs_lock_sha256,
            spec_sha,
            manifest["matrix_manifest_sha256"],
            source_closure_sha256,
            registry,
            profiles,
        )
        for case in original_cases
    ]
    plan = {
        "schema_version": PLAN_SCHEMA_VERSION,
        "scientific_execution_contract_sha256": scientific_sha,
        "execution_inputs_lock_sha256": execution_inputs_lock_sha256,
        "source_closure_sha256": source_closure_sha256,
        "original_matrix_spec_sha256": spec_sha,
        "original_matrix_manifest_sha256": (
            manifest["matrix_manifest_sha256"]
        ),
        "ordered_original_case_list_sha256": ordered_sha,
        "cases": cases,
    }
    validate_successor_plan(plan)
    validate_successor_plan_against_root(root, plan)
    return plan


def validate_successor_plan(plan: dict[str, Any]) -> None:
    if (
        not isinstance(plan, dict)
        or set(plan) != PLAN_KEYS
        or plan["schema_version"] != PLAN_SCHEMA_VERSION
        or not all(
            _is_digest(plan[name])
            for name in PLAN_KEYS - {"schema_version", "cases"}
        )
        or len(plan["cases"]) != 990
    ):
        raise ValueError("G10 successor execution plan is not closed")
    original_ids: set[str] = set()
    execution_ids: set[str] = set()
    for ordinal, row in enumerate(plan["cases"]):
        if set(row) != CASE_KEYS:
            raise ValueError("G10 successor case record is not closed")
        if (
            row["original_order_ordinal"] != ordinal
            or row["source_kind"]
            not in ("attempted_input", "resolved_config")
            or row["resolved_execution_config_sha256"]
            != _digest(row["resolved_execution_config"])
            or row["backend_elaboration_key_sha256"]
            != elaboration_key_sha256(row["backend_elaboration_key"])
            or row["backend_runtime_key_sha256"]
            != runtime_key_sha256(row["backend_runtime_key"])
            or row["execution_case_id"] != _digest(row["execution_identity"])
        ):
            raise ValueError("G10 successor case digest mismatch")
        config = row["resolved_execution_config"]
        runtime = row["backend_runtime_key"]
        elaboration = row["backend_elaboration_key"]
        if (
            config["source_kind"] != row["source_kind"]
            or config["original"]["ordinal"] != ordinal
            or config["original"]["case_id"] != row["original_case_id"]
            or elaboration["source_closure_sha256"]
            != plan["source_closure_sha256"]
            or runtime["source_closure_sha256"]
            != plan["source_closure_sha256"]
            or runtime["original_case_id"] != row["original_case_id"]
            or runtime["repetition"]
            != config["original"]["repetition"]
            or runtime["resolved_execution_config_sha256"]
            != row["resolved_execution_config_sha256"]
            or runtime["backend_elaboration_key_sha256"]
            != row["backend_elaboration_key_sha256"]
        ):
            raise ValueError("G10 successor case cross-binding mismatch")
        identity = row["execution_identity"]
        expected_identity = {
            "domain": EXECUTION_DOMAIN,
            "scientific_execution_contract_sha256": plan[
                "scientific_execution_contract_sha256"
            ],
            "execution_inputs_lock_sha256": plan[
                "execution_inputs_lock_sha256"
            ],
            "original_matrix_spec_sha256": plan[
                "original_matrix_spec_sha256"
            ],
            "original_matrix_manifest_sha256": plan[
                "original_matrix_manifest_sha256"
            ],
            "original_case_id": row["original_case_id"],
            "original_order_ordinal": ordinal,
            "resolved_execution_config_sha256": row[
                "resolved_execution_config_sha256"
            ],
            "backend_elaboration_key_sha256": row[
                "backend_elaboration_key_sha256"
            ],
            "backend_runtime_key_sha256": row[
                "backend_runtime_key_sha256"
            ],
        }
        if identity != expected_identity:
            raise ValueError("G10 successor execution identity mismatch")
        original_ids.add(row["original_case_id"])
        execution_ids.add(row["execution_case_id"])
    if len(original_ids) != 990 or len(execution_ids) != 990:
        raise ValueError("G10 successor mapping is not bijective")


def validate_successor_plan_against_root(
    root: Path, plan: dict[str, Any]
) -> None:
    """Independently re-expand every allowed transform from accepted inputs."""

    validate_successor_plan(plan)
    spec, originals = expand_cases(root)
    manifest, accepted_ids, ordered_sha = _accepted_case_order(root)
    if (
        sha256_file(root / SCIENTIFIC_CONTRACT)
        != plan["scientific_execution_contract_sha256"]
        or _digest(spec) != plan["original_matrix_spec_sha256"]
        or manifest["matrix_manifest_sha256"]
        != plan["original_matrix_manifest_sha256"]
        or ordered_sha != plan["ordered_original_case_list_sha256"]
        or [case["case_id"] for case in originals] != accepted_ids
    ):
        raise ValueError("G10 successor accepted-input binding mismatch")
    registry = PluginRegistry.discover(root / "plugins")
    profiles = load_and_validate(root)
    for original, row in zip(originals, plan["cases"], strict=True):
        expected_config = resolve_execution_config(
            root,
            original,
            registry=registry,
            profiles=profiles,
        )
        if row["resolved_execution_config"] != expected_config:
            raise ValueError("G10 successor transform differs from contract")
        expected_elaboration = build_elaboration_key(
            root,
            expected_config,
            plan["source_closure_sha256"],
            registry=registry,
            execution_profiles=profiles,
        )
        if row["backend_elaboration_key"] != expected_elaboration:
            raise ValueError("G10 successor elaboration differs from config")
        expected_runtime = build_runtime_key(
            expected_config,
            row["resolved_execution_config_sha256"],
            row["backend_elaboration_key_sha256"],
            plan["source_closure_sha256"],
        )
        if row["backend_runtime_key"] != expected_runtime:
            raise ValueError("G10 successor runtime differs from config")


def original_to_execution_csv(plan: dict[str, Any]) -> bytes:
    validate_successor_plan(plan)
    stream = io.StringIO(newline="")
    fields = (
        "original_order_ordinal",
        "original_case_id",
        "source_kind",
        "resolved_execution_config_sha256",
        "backend_elaboration_key_sha256",
        "backend_runtime_key_sha256",
        "execution_case_id",
    )
    writer = csv.DictWriter(
        stream, fieldnames=fields, lineterminator="\n", extrasaction="ignore"
    )
    writer.writeheader()
    writer.writerows(plan["cases"])
    return stream.getvalue().encode("utf-8")


def native_runtime_command(
    row: dict[str, Any],
    executable: Path,
    derived_config: Path,
    evidence_dir: Path,
    dramsim_output_dir: Path,
) -> tuple[str, ...]:
    """Materialize the exact output-independent runtime key as native CLI."""

    if set(row) != CASE_KEYS:
        raise ValueError("G10 native runtime case record is not closed")
    config = row["resolved_execution_config"]
    runtime = row["backend_runtime_key"]
    if (
        _digest(config) != row["resolved_execution_config_sha256"]
        or runtime_key_sha256(runtime)
        != row["backend_runtime_key_sha256"]
        or runtime["resolved_execution_config_sha256"]
        != row["resolved_execution_config_sha256"]
        or runtime["backend_elaboration_key_sha256"]
        != row["backend_elaboration_key_sha256"]
        or runtime["original_case_id"] != row["original_case_id"]
        or config["original"]["case_id"] != row["original_case_id"]
    ):
        raise ValueError("G10 native runtime case binding mismatch")
    if (
        not executable.is_file()
        or executable.is_symlink()
        or not os.access(executable, os.X_OK)
    ):
        raise ValueError("G10 native executable is not a regular file")
    profile = config["dram_profile"]
    if (
        not derived_config.is_file()
        or derived_config.is_symlink()
        or sha256_file(derived_config) != profile["derived_sha256"]
    ):
        raise ValueError("G10 derived runtime profile mismatch")
    if (
        not evidence_dir.is_dir()
        or evidence_dir.is_symlink()
        or any(evidence_dir.iterdir())
        or not dramsim_output_dir.is_dir()
        or dramsim_output_dir.is_symlink()
        or any(dramsim_output_dir.iterdir())
    ):
        raise ValueError("G10 runtime output roots must exist and be empty")
    experiment = config["experiment"]
    clocks = experiment["clocks"]
    run = experiment["run"]
    max_time_fs = run["max_cycles"] * clocks["main"]["period_fs"]
    deadlock_fs = (
        run["deadlock_no_progress_cycles"]
        * clocks["main"]["period_fs"]
    )
    if max_time_fs > (1 << 64) - 1 or deadlock_fs > (1 << 64) - 1:
        raise ValueError("G10 runtime limit exceeds u64 femtoseconds")
    summary = evidence_dir / "backend.json"
    return (
        str(executable),
        "--config",
        str(derived_config),
        "--evidence-dir",
        str(evidence_dir),
        "--profile-rate",
        str(profile["rate_mtps"]),
        "--config-sha256",
        profile["derived_sha256"],
        "--output-dir",
        str(dramsim_output_dir),
        "--summary",
        str(summary),
        "--execution-case-id",
        row["execution_case_id"],
        "--original-case-id",
        row["original_case_id"],
        "--resolved-config-sha256",
        row["resolved_execution_config_sha256"],
        "--elaboration-key-sha256",
        row["backend_elaboration_key_sha256"],
        "--runtime-key-sha256",
        row["backend_runtime_key_sha256"],
        "--repetition",
        str(config["original"]["repetition"]),
        "--workload",
        experiment["workload"]["name"],
        "--seed",
        str(run["seed"]),
        "--max-in-flight",
        str(config["backend"]["max_in_flight"]),
        "--main-period-fs",
        str(clocks["main"]["period_fs"]),
        "--main-phase-fs",
        str(clocks["main"]["phase_fs"]),
        "--link-period-fs",
        str(clocks["link"]["period_fs"]),
        "--link-phase-fs",
        str(clocks["link"]["phase_fs"]),
        "--memory-period-fs",
        str(clocks["memory_fpga"]["period_fs"]),
        "--memory-phase-fs",
        str(clocks["memory_fpga"]["phase_fs"]),
        "--dram-phase-fs",
        str(clocks["dram"]["phase_fs"]),
        "--max-time-fs",
        str(max_time_fs),
        "--deadlock-fs",
        str(deadlock_fs),
    )


def build_config_consumption(execution_case: dict[str, Any]) -> dict[str, Any]:
    """Account for every resolved successor leaf exactly once."""

    if set(execution_case) != CASE_KEYS:
        raise ValueError("G10 consumption case record is not closed")
    config = execution_case["resolved_execution_config"]
    topology = execution_case["backend_elaboration_key"]["topology"]
    entries = []
    for path, value in _leaves(config):
        status, consumer, evidence, reason = _consumption_class(
            path, topology
        )
        entries.append(
            {
                "path": path,
                "value": deepcopy(value),
                "status": status,
                "consumer": consumer,
                "evidence": evidence,
                "reason": reason,
            }
        )
    artifact = {
        "schema_version": CONSUMPTION_SCHEMA_VERSION,
        "execution_case_id": execution_case["execution_case_id"],
        "resolved_execution_config_sha256": execution_case[
            "resolved_execution_config_sha256"
        ],
        "backend_elaboration_key_sha256": execution_case[
            "backend_elaboration_key_sha256"
        ],
        "backend_runtime_key_sha256": execution_case[
            "backend_runtime_key_sha256"
        ],
        "entries": entries,
    }
    validate_config_consumption(execution_case, artifact)
    return artifact


def validate_config_consumption(
    execution_case: dict[str, Any],
    artifact: dict[str, Any],
) -> None:
    if (
        not isinstance(artifact, dict)
        or set(artifact) != CONSUMPTION_KEYS
        or artifact["schema_version"] != CONSUMPTION_SCHEMA_VERSION
        or artifact["execution_case_id"]
        != execution_case["execution_case_id"]
        or artifact["resolved_execution_config_sha256"]
        != execution_case["resolved_execution_config_sha256"]
        or artifact["backend_elaboration_key_sha256"]
        != execution_case["backend_elaboration_key_sha256"]
        or artifact["backend_runtime_key_sha256"]
        != execution_case["backend_runtime_key_sha256"]
    ):
        raise ValueError("G10 config consumption header mismatch")
    leaves = _leaves(execution_case["resolved_execution_config"])
    if len(artifact["entries"]) != len(leaves):
        raise ValueError("G10 config consumption cardinality mismatch")
    topology = execution_case["backend_elaboration_key"]["topology"]
    expected_paths = []
    for entry, (path, value) in zip(
        artifact["entries"], leaves, strict=True
    ):
        if (
            not isinstance(entry, dict)
            or set(entry) != CONSUMPTION_ENTRY_KEYS
            or entry["path"] != path
            or entry["value"] != value
        ):
            raise ValueError("G10 config consumption leaf mismatch")
        expected = _consumption_class(path, topology)
        observed = (
            entry["status"],
            entry["consumer"],
            entry["evidence"],
            entry["reason"],
        )
        if observed != expected:
            raise ValueError("G10 config consumption classification mismatch")
        expected_paths.append(path)
    if (
        expected_paths != sorted(expected_paths)
        or len(set(expected_paths)) != len(expected_paths)
    ):
        raise ValueError("G10 config consumption paths are not unique")
