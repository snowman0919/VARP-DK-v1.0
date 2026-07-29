#!/usr/bin/env python3
"""Generate deterministic Python, C++, and Scala bindings for the G02 contract."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_ROOT = ROOT / "schemas"
OUTPUTS = {
    "python": ROOT / "src/varp/generated_contract.py",
    "cpp": ROOT / "native/generated/varp_contract.hpp",
    "scala": ROOT / "hw/src/main/scala/varp/generated/VarpContract.scala",
}

PYTHON_TYPES = {
    "u64": "int",
    "u32": "int",
    "u16": "int",
    "u8": "int",
    "u4": "int",
    "u2": "int",
}
CPP_TYPES = {
    "u64": "std::uint64_t",
    "u32": "std::uint32_t",
    "u16": "std::uint16_t",
    "u8": "std::uint8_t",
    "u4": "std::uint8_t",
    "u2": "std::uint8_t",
}
SCALA_TYPES = {
    "u64": "BigInt",
    "u32": "Long",
    "u16": "Int",
    "u8": "Int",
    "u4": "Int",
    "u2": "Int",
}
TYPE_WIDTHS = {"u64": 64, "u32": 32, "u16": 16, "u8": 8, "u4": 4, "u2": 2}


def load_contract() -> tuple[dict[str, Any], dict[str, dict[str, Any]], str]:
    index = json.loads((SCHEMA_ROOT / "index.json").read_text(encoding="utf-8"))
    order = index["canonical_order"]
    if len(order) != len(set(order)):
        raise ValueError("schema index contains duplicate entries")
    schemas: dict[str, dict[str, Any]] = {}
    for name in order:
        path = SCHEMA_ROOT / name
        if path.parent != SCHEMA_ROOT or not path.is_file():
            raise ValueError(f"invalid schema index entry: {name}")
        schema = json.loads(path.read_text(encoding="utf-8"))
        if schema.get("$schema") != "https://json-schema.org/draft/2020-12/schema":
            raise ValueError(f"{name} is not a Draft 2020-12 schema")
        if schema.get("additionalProperties") is not False:
            raise ValueError(f"{name} must reject unknown top-level fields")
        schemas[name] = schema
    canonical = json.dumps(
        {"index": index, "schemas": schemas},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")
    return index, schemas, hashlib.sha256(canonical).hexdigest()


def field_specs(schema: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    required = schema["required"]
    properties = schema["properties"]
    if set(required) != set(properties):
        raise ValueError(f"{schema['title']} fields must all be required")
    fields = [(name, properties[name]) for name in required]
    for name, spec in fields:
        kind = spec.get("x-varp-type")
        if kind not in PYTHON_TYPES:
            raise ValueError(f"{schema['title']}.{name} has no fixed VARP type")
        width = spec.get("x-varp-bit-width")
        offset = spec.get("x-varp-bit-offset")
        if (
            not isinstance(width, int)
            or not isinstance(offset, int)
            or width != TYPE_WIDTHS[kind]
        ):
            raise ValueError(f"{schema['title']}.{name} has invalid bit layout")
    occupied = [
        bit
        for _, spec in fields
        for bit in range(
            spec["x-varp-bit-offset"],
            spec["x-varp-bit-offset"] + spec["x-varp-bit-width"],
        )
    ]
    if sorted(occupied) != list(range(256)):
        raise ValueError(f"{schema['title']} must cover exactly 256 bits")
    return fields


def py_condition(name: str, spec: dict[str, Any]) -> str:
    terms = [f"isinstance(self.{name}, int)", f"not isinstance(self.{name}, bool)"]
    if "minimum" in spec:
        terms.append(f"self.{name} >= {spec['minimum']}")
    if "maximum" in spec:
        terms.append(f"self.{name} <= {spec['maximum']}")
    if "multipleOf" in spec:
        terms.append(f"self.{name} % {spec['multipleOf']} == 0")
    if "enum" in spec:
        terms.append(f"self.{name} in {tuple(spec['enum'])!r}")
    if "const" in spec:
        terms.append(f"self.{name} == {spec['const']!r}")
    return " and ".join(terms)


def cpp_condition(name: str, spec: dict[str, Any]) -> str:
    terms: list[str] = []
    if spec.get("minimum", 0) > 0:
        terms.append(f"value.{name} >= {spec['minimum']}u")
    if (
        "maximum" in spec
        and spec["maximum"] < (1 << TYPE_WIDTHS[spec["x-varp-type"]]) - 1
    ):
        terms.append(f"value.{name} <= {spec['maximum']}u")
    if "multipleOf" in spec:
        terms.append(f"value.{name} % {spec['multipleOf']}u == 0u")
    if "enum" in spec:
        allowed = " || ".join(
            f"value.{name} == {item}u" for item in spec["enum"]
        )
        terms.append(f"({allowed})")
    if "const" in spec:
        terms.append(f"value.{name} == {spec['const']}u")
    return " && ".join(terms) or "true"


def scala_condition(name: str, spec: dict[str, Any]) -> str:
    terms: list[str] = []
    if "minimum" in spec:
        terms.append(f"value.{name} >= {spec['minimum']}")
    if "maximum" in spec:
        if spec["x-varp-type"] == "u64":
            maximum = f'BigInt("{spec["maximum"]}")'
        elif spec["x-varp-type"] == "u32":
            maximum = f'{spec["maximum"]}L'
        else:
            maximum = str(spec["maximum"])
        terms.append(f"value.{name} <= {maximum}")
    if "multipleOf" in spec:
        terms.append(f"value.{name} % {spec['multipleOf']} == 0")
    if "enum" in spec:
        terms.append(
            f"Set({', '.join(str(item) for item in spec['enum'])})"
            f".contains(value.{name})"
        )
    if "const" in spec:
        terms.append(f"value.{name} == {spec['const']}")
    return " && ".join(terms) or "true"


def render_python(
    version: str,
    fingerprint: str,
    request: list[tuple[str, dict[str, Any]]],
    response: list[tuple[str, dict[str, Any]]],
    metric_names: list[str],
) -> str:
    def render_class(
        class_name: str, fields: list[tuple[str, dict[str, Any]]]
    ) -> str:
        declarations = "\n".join(
            f"    {name}: {PYTHON_TYPES[spec['x-varp-type']]}"
            for name, spec in fields
        )
        condition_items = [
            f"({py_condition(name, spec)})" for name, spec in fields
        ]
        if class_name == "Request":
            condition_items.extend(
                [
                    "(self.burst_index < self.burst_count)",
                    "(self.address_bytes + self.length_bytes <= (1 << 64))",
                ]
            )
        else:
            condition_items.append(
                "(self.status != 0 or self.error_code == 0)"
            )
        conditions = "\n            and ".join(condition_items)
        packed = "\n".join(
            f"        packed |= self.{name} << {spec['x-varp-bit-offset']}"
            for name, spec in fields
        )
        unpacked = ",\n".join(
            "            "
            f"{name}=(packed >> {spec['x-varp-bit-offset']}) "
            f"& {(1 << spec['x-varp-bit-width']) - 1}"
            for name, spec in fields
        )
        return (
            "@dataclass(frozen=True)\n"
            f"class {class_name}:\n"
            f"{declarations}\n\n"
            "    def is_valid(self) -> bool:\n"
            "        return bool(\n"
            f"            {conditions}\n"
            "        )\n\n"
            "    def pack(self) -> bytes:\n"
            "        if not self.is_valid():\n"
            f"            raise ValueError(\"invalid {class_name}\")\n"
            "        packed = 0\n"
            f"{packed}\n"
            "        return packed.to_bytes(32, byteorder=\"little\")\n\n"
            "    @classmethod\n"
            f"    def unpack(cls, payload: bytes) -> \"{class_name}\":\n"
            "        if len(payload) != 32:\n"
            "            raise ValueError(\"packed contract record must be 32 bytes\")\n"
            "        packed = int.from_bytes(payload, byteorder=\"little\")\n"
            "        value = cls(\n"
            f"{unpacked}\n"
            "        )\n"
            "        if not value.is_valid():\n"
            f"            raise ValueError(\"invalid packed {class_name}\")\n"
            "        return value\n"
        )

    request_names = tuple(name for name, _ in request)
    response_names = tuple(name for name, _ in response)
    return f'''"""Generated by scripts/generate_contract.py; do not edit."""

from dataclasses import dataclass

SCHEMA_VERSION = {version!r}
CONTRACT_SHA256 = {fingerprint!r}
REQUEST_FIELDS = {request_names!r}
RESPONSE_FIELDS = {response_names!r}
METRIC_FIELDS = {tuple(metric_names)!r}


{render_class("Request", request)}

{render_class("Response", response)}
'''


def render_cpp(
    version: str,
    fingerprint: str,
    request: list[tuple[str, dict[str, Any]]],
    response: list[tuple[str, dict[str, Any]]],
    metric_names: list[str],
) -> str:
    def struct_text(
        name: str, fields: list[tuple[str, dict[str, Any]]]
    ) -> str:
        declarations = "\n".join(
            f"  {CPP_TYPES[spec['x-varp-type']]} {field_name};"
            for field_name, spec in fields
        )
        check_items = [
            f"({cpp_condition(field_name, spec)})"
            for field_name, spec in fields
        ]
        if name == "Request":
            check_items.extend(
                [
                    "(value.burst_index < value.burst_count)",
                    "(value.address_bytes <= "
                    "~std::uint64_t{0} - (value.length_bytes - 1u))",
                ]
            )
        else:
            check_items.append(
                "(value.status != 0u || value.error_code == 0u)"
            )
        checks = "\n      && ".join(check_items)
        setters = "\n".join(
            f"  set_bits(packed, {spec['x-varp-bit-offset']}u, "
            f"{spec['x-varp-bit-width']}u, "
            f"static_cast<std::uint64_t>(value.{field_name}));"
            for field_name, spec in fields
        )
        unpacked = ",\n".join(
            f"      static_cast<{CPP_TYPES[spec['x-varp-type']]}>(read_bits("
            f"packed, {spec['x-varp-bit-offset']}u, "
            f"{spec['x-varp-bit-width']}u))"
            for _, spec in fields
        )
        return (
            f"struct {name} {{\n{declarations}\n}};\n\n"
            f"inline bool valid(const {name}& value) {{\n"
            f"  return {checks};\n"
            "}\n\n"
            f"inline PackedRecord pack(const {name}& value) {{\n"
            "  PackedRecord packed{};\n"
            f"{setters}\n"
            "  return packed;\n"
            "}\n\n"
            f"inline {name} unpack_{name.lower()}(const PackedRecord& packed) {{\n"
            f"  return {name}{{\n{unpacked}\n  }};\n"
            "}\n"
        )

    def array_text(symbol: str, values: list[str]) -> str:
        rendered = ", ".join(f'"{value}"' for value in values)
        return (
            f"inline constexpr std::array<std::string_view, {len(values)}> "
            f"{symbol}{{{{{rendered}}}}};"
        )

    return f"""// Generated by scripts/generate_contract.py; do not edit.
#pragma once

#include <array>
#include <cstdint>
#include <string_view>

namespace varp::contract {{

inline constexpr std::string_view kSchemaVersion = "{version}";
inline constexpr std::string_view kContractSha256 = "{fingerprint}";
{array_text("kRequestFields", [name for name, _ in request])}
{array_text("kResponseFields", [name for name, _ in response])}
{array_text("kMetricFields", metric_names)}

using PackedRecord = std::array<std::uint8_t, 32>;

inline void set_bits(
    PackedRecord& output,
    unsigned offset,
    unsigned width,
    std::uint64_t value) {{
  for (unsigned bit = 0; bit < width; ++bit) {{
    if (((value >> bit) & 1u) != 0u) {{
      output[(offset + bit) / 8u] |=
          static_cast<std::uint8_t>(1u << ((offset + bit) % 8u));
    }}
  }}
}}

inline std::uint64_t read_bits(
    const PackedRecord& input,
    unsigned offset,
    unsigned width) {{
  std::uint64_t value = 0;
  for (unsigned bit = 0; bit < width; ++bit) {{
    const auto source = input[(offset + bit) / 8u];
    value |= static_cast<std::uint64_t>(
        (source >> ((offset + bit) % 8u)) & 1u) << bit;
  }}
  return value;
}}

{struct_text("Request", request)}

{struct_text("Response", response)}

}}  // namespace varp::contract
"""


def render_scala(
    version: str,
    fingerprint: str,
    request: list[tuple[str, dict[str, Any]]],
    response: list[tuple[str, dict[str, Any]]],
    metric_names: list[str],
) -> str:
    def case_class(
        name: str, fields: list[tuple[str, dict[str, Any]]]
    ) -> str:
        declarations = ",\n    ".join(
            f"{field_name}: {SCALA_TYPES[spec['x-varp-type']]}"
            for field_name, spec in fields
        )
        check_items = [
            f"({scala_condition(field_name, spec)})"
            for field_name, spec in fields
        ]
        if name == "Request":
            check_items.extend(
                [
                    "(value.burst_index < value.burst_count)",
                    "(value.address_bytes + value.length_bytes "
                    '<= BigInt("18446744073709551616"))',
                ]
            )
        else:
            check_items.append(
                "(value.status != 0 || value.error_code == 0)"
            )
        checks = "\n      && ".join(check_items)
        packed = "\n".join(
            "      packed |= "
            + (
                f"value.{field_name}"
                if spec["x-varp-type"] == "u64"
                else f"BigInt(value.{field_name})"
            )
            + " << "
            f"{spec['x-varp-bit-offset']}"
            for field_name, spec in fields
        )
        conversions = {
            "u64": "",
            "u32": ".toLong",
            "u16": ".toInt",
            "u8": ".toInt",
            "u4": ".toInt",
            "u2": ".toInt",
        }
        unpacked = ",\n".join(
            f"      {field_name} = ((packed >> "
            f"{spec['x-varp-bit-offset']}) & "
            f"BigInt(\"{(1 << spec['x-varp-bit-width']) - 1}\"))"
            f"{conversions[spec['x-varp-type']]}"
            for field_name, spec in fields
        )
        lower = name.lower()
        return (
            f"  final case class {name}(\n    {declarations}\n  )\n\n"
            f"  def valid(value: {name}): Boolean =\n"
            f"    (\n      {checks}\n    )\n"
            f"\n  def pack(value: {name}): Vector[Int] = {{\n"
            f"    require(valid(value), \"invalid {name}\")\n"
            "    var packed = BigInt(0)\n"
            f"{packed}\n"
            "    Vector.tabulate(32)(index => "
            "((packed >> (index * 8)) & 255).toInt)\n"
            "  }\n"
            f"\n  def unpack{lower.capitalize()}(bytes: Vector[Int]): "
            f"{name} = {{\n"
            "    require(bytes.size == 32, \"packed record must be 32 bytes\")\n"
            "    val packed = bytes.zipWithIndex.foldLeft(BigInt(0)) {\n"
            "      case (value, (byte, index)) =>\n"
            "        require(byte >= 0 && byte <= 255, \"invalid packed byte\")\n"
            "        value | (BigInt(byte) << (index * 8))\n"
            "    }\n"
            f"    val result = {name}(\n{unpacked}\n    )\n"
            "    require(valid(result), \"invalid packed record\")\n"
            "    result\n"
            "  }\n"
        )

    def vector(values: list[str]) -> str:
        return "Vector(" + ", ".join(f'"{item}"' for item in values) + ")"

    return f"""// Generated by scripts/generate_contract.py; do not edit.
package varp.generated

object VarpContract {{
  val SchemaVersion: String = "{version}"
  val ContractSha256: String = "{fingerprint}"
  val RequestFields: Vector[String] = {vector([name for name, _ in request])}
  val ResponseFields: Vector[String] = {vector([name for name, _ in response])}
  val MetricFields: Vector[String] = {vector(metric_names)}

{case_class("Request", request)}

{case_class("Response", response)}
}}
"""


def generated_outputs() -> tuple[str, dict[str, str]]:
    index, schemas, fingerprint = load_contract()
    request = field_specs(schemas["request.schema.json"])
    response = field_specs(schemas["response.schema.json"])
    metrics = schemas["metrics.schema.json"]
    metric_names = list(metrics["x-varp-registry"])
    if len(metric_names) != len(set(metric_names)):
        raise ValueError("metric registry contains duplicate names")
    version = index["schema_version"]
    return fingerprint, {
        "python": render_python(
            version, fingerprint, request, response, metric_names
        ),
        "cpp": render_cpp(
            version, fingerprint, request, response, metric_names
        ),
        "scala": render_scala(
            version, fingerprint, request, response, metric_names
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail if committed generated bindings are stale",
    )
    args = parser.parse_args()
    fingerprint, outputs = generated_outputs()
    stale: list[str] = []
    for language, content in outputs.items():
        path = OUTPUTS[language]
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                stale.append(str(path.relative_to(ROOT)))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
    if stale:
        print(
            "G02_CODEGEN_CHECK FAILED stale=" + ",".join(stale),
            file=sys.stderr,
        )
        return 1
    action = "CHECK" if args.check else "GENERATE"
    print(f"G02_CODEGEN_{action} PASS sha256={fingerprint}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
