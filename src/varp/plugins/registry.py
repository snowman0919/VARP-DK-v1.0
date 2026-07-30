"""Filesystem-discovered plugin registry with no central name switch."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
from typing import Any

from varp.contracts import validate_plugin_manifest


ROOT = Path(__file__).resolve().parents[3]
PLUGIN_ROOT = ROOT / "plugins"


@dataclass(frozen=True)
class PluginRecord:
    manifest_path: Path
    manifest: dict[str, Any]
    implementation: type[Any]


class PluginRegistry:
    def __init__(
        self, records: dict[tuple[str, str, str, str], PluginRecord]
    ) -> None:
        self._records = records

    @classmethod
    def discover(cls, root: Path = PLUGIN_ROOT) -> "PluginRegistry":
        records: dict[tuple[str, str, str, str], PluginRecord] = {}
        manifests = sorted(root.glob("**/manifest.json"))
        if not manifests:
            raise ValueError(f"no plugin manifests found under {root}")
        for path in manifests:
            manifest = json.loads(path.read_text(encoding="utf-8"))
            validate_plugin_manifest(manifest)
            source_paths: set[str] = set()
            for source_record in manifest.get("source_digests", []):
                relative = source_record["path"]
                if relative in source_paths:
                    raise ValueError(
                        f"duplicate plugin source digest path: {relative}"
                    )
                source_paths.add(relative)
                source = (ROOT / relative).resolve()
                if ROOT not in source.parents or not source.is_file():
                    raise ValueError(
                        f"plugin source digest path is invalid: {relative}"
                    )
                actual = hashlib.sha256(source.read_bytes()).hexdigest()
                if actual != source_record["sha256"]:
                    raise ValueError(
                        f"plugin source digest mismatch: {relative}"
                    )
            key = (
                manifest["kind"],
                manifest["name"],
                manifest["api_version"],
                manifest["implementation_version"],
            )
            if key in records:
                raise ValueError(
                    f"duplicate plugin {'/'.join(key)}: "
                    f"{records[key].manifest_path} and {path}"
                )
            module_name, symbol = manifest["python_entrypoint"].split(":", 1)
            if module_name.startswith("./"):
                source = (path.parent / module_name[2:]).resolve()
                if path.parent.resolve() not in source.parents:
                    raise ValueError(
                        f"plugin entrypoint escapes its directory: {path}"
                    )
                spec = importlib.util.spec_from_file_location(
                    "varp_external_plugin_"
                    + "_".join(
                        (
                            manifest["kind"],
                            manifest["name"],
                            manifest["implementation_version"],
                        )
                    ),
                    source,
                )
                if spec is None or spec.loader is None:
                    raise ValueError(f"cannot load plugin entrypoint: {source}")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            else:
                module = importlib.import_module(module_name)
            implementation = getattr(module, symbol)
            if not isinstance(implementation, type):
                raise ValueError(f"plugin entrypoint is not a class: {path}")
            records[key] = PluginRecord(path, manifest, implementation)
        return cls(records)

    def keys(self) -> tuple[tuple[str, str], ...]:
        return tuple(sorted({(key[0], key[1]) for key in self._records}))

    def identities(self) -> tuple[tuple[str, str, str, str], ...]:
        return tuple(sorted(self._records))

    def record(
        self,
        kind: str,
        name: str,
        api_version: str | None = None,
        implementation_version: str | None = None,
    ) -> PluginRecord:
        matches = [
            record
            for key, record in self._records.items()
            if key[0] == kind
            and key[1] == name
            and (api_version is None or key[2] == api_version)
            and (
                implementation_version is None
                or key[3] == implementation_version
            )
        ]
        if not matches:
            raise ValueError(
                f"unknown plugin {kind}/{name}/"
                f"{api_version or '*'}/{implementation_version or '*'}"
            )
        if len(matches) != 1:
            raise ValueError(
                f"ambiguous plugin version for {kind}/{name}; "
                "select exact API and implementation versions"
            )
        return matches[0]

    def create(
        self,
        kind: str,
        name: str,
        *,
        api_version: str | None = None,
        implementation_version: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        record = self.record(
            kind, name, api_version, implementation_version
        )
        resolved = {**record.manifest["defaults"], **(params or {})}
        from varp.contracts import validate_instance

        validate_instance(
            record.manifest["parameter_schema"],
            resolved,
            f"$.plugins.{kind}.{name}.params",
        )
        return record.implementation(**resolved)

    def validate_resolved_config(self, config: dict[str, Any]) -> None:
        references = [
            ("workload", config["workload"]),
            ("queue", config["policies"]["queue"]),
            ("mapping", config["policies"]["mapping"]),
            ("prefetch", config["policies"]["prefetch"]),
        ]
        for kind, reference in references:
            record = self.record(
                kind,
                reference["name"],
                reference["api_version"],
                reference["implementation_version"],
            )
            resolved = {
                **record.manifest["defaults"],
                **reference["params"],
            }
            from varp.contracts import validate_instance

            validate_instance(
                record.manifest["parameter_schema"],
                resolved,
                f"$.plugins.{kind}.{reference['name']}.params",
            )

    def create_from_resolved_config(
        self, config: dict[str, Any]
    ) -> dict[str, Any]:
        """Instantiate exact plugins and bind top-level workload geometry."""
        self.validate_resolved_config(config)
        workload_reference = config["workload"]
        workload = self.create(
            "workload",
            workload_reference["name"],
            api_version=workload_reference["api_version"],
            implementation_version=workload_reference[
                "implementation_version"
            ],
            params=workload_reference["params"],
        )
        workload.configure(
            seed=config["run"]["seed"],
            **{
                field: workload_reference[field]
                for field in (
                    "k",
                    "n",
                    "batch",
                    "dtype",
                    "element_bytes",
                    "tile_k",
                    "tile_n",
                    "request_bytes",
                )
            },
        )
        result = {"workload": workload}
        for kind in ("queue", "mapping"):
            reference = config["policies"][kind]
            result[kind] = self.create(
                kind,
                reference["name"],
                api_version=reference["api_version"],
                implementation_version=reference[
                    "implementation_version"
                ],
                params=reference["params"],
            )
        prefetch_reference = config["policies"]["prefetch"]
        prefetch = self.create(
            "prefetch",
            prefetch_reference["name"],
            api_version=prefetch_reference["api_version"],
            implementation_version=prefetch_reference[
                "implementation_version"
            ],
            params=prefetch_reference["params"],
        )
        prefetch.bind_context(
            tile_stride_bytes=prefetch_reference["params"].get(
                "tile_stride_bytes", workload.tile_stride_bytes
            ),
            address_limit=prefetch_reference["params"].get(
                "address_limit", workload.address_limit
            ),
        )
        result["prefetch"] = prefetch
        return result
