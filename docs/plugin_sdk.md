# VARP Policy Plugin SDK

Status: G03 plugin API 1.0.0 on contract 1.1.0

## Contract

Each plugin has a `manifest.json`, a Python reference class, a fully qualified
Scala provider class, and golden-trace coverage. `PluginRegistry` scans
`plugins/**/manifest.json`; the generated Scala inventory is produced from the
same manifests. Neither registry contains a plugin-name switch.

The exact plugin identity is
`kind/name/api_version/implementation_version`. Duplicate identities,
ambiguous version selection, unknown parameters, missing capabilities, invalid
entrypoints, and unresolved Scala providers are errors. A resolved experiment
uses the manifest registry to validate every name and exact version.

Plugins are deterministic. They do not read wall-clock time, environment
state, or a global random generator.

## Stable interfaces

- Queue: `can_accept`, `push`, `select`, `pop`, `occupancy`,
  `age_metadata`, `step`, and `reset`. State changes only on accepted
  operations. Full same-edge pop plus push is legal, and a stalled Stream
  output remains stable.
- Mapping: pure `Request × Geometry → AddressLocation`. `MapperDut` returns
  the complete channel/rank/bank/row/column result, and the synthesizable
  provider supplies its channel expression.
- Prefetch: `observe`, bounded ID-less `candidates`, `accept`, and `reset`.
  The central issuer—not the policy—assigns request and sequence IDs.
  Candidates remain stable until accepted. The bounded one-entry
  last-accepted history suppresses an immediate duplicate consistently in
  Python and RTL; recursive prefetch observations do not create candidates.
  A pending candidate backpressures a new observation, and address limits are
  checked.
- Workload: `configure(seed)`, `reset`, `has_next`, `next_request`,
  `generate`, and `expected_data_tag`. Projection requests are tile-major,
  with per-tile burst indices/counts and an exact last-in-tile flag. Resolved
  `k/n/batch/tile/request_bytes` geometry is bound in both Python and Scala;
  short final transfers are padded to the RequestV1 32-byte granularity and
  oversized traces fail before generation.

Resolved configuration binds `sequential_next_tile` to the padded workload
tile stride and final address limit. For the reference attention workload this
is a 4,096-byte stride and a 1,179,648-byte limit; it is not a next-request
128-byte increment.

Python protocols and records are in `src/varp/plugins/api.py`. Python reference
implementations are in `src/varp/plugins/`. Scala models and providers are in
`hw/src/main/scala/varp/plugins/PolicySdk.scala`; synthesizable Stream
components are in `PolicyRtl.scala`.

## Add a mapping policy without editing either registry

The complete example is `plugins/examples/xor_interleaved/`. It adds a name
that did not exist in the G02 enums.

1. Create `plugins/examples/<name>/manifest.json`. Use a plugin-local Python
   entrypoint such as `./implementation.py:MyMapper` and a fully qualified
   Scala provider class such as `example.MyMapperProvider`.
2. Put the Python class next to the manifest. Implement `map(request,
   geometry)` and return an in-range `AddressLocation`.
3. Put the Scala source under any `plugins/**/scala/` directory. Extend
   `MapperProvider`, implement the reference `mapper`, and implement
   `rtlChannel` with synthesizable SpinalHDL expressions.
4. Run `make plugin-generate`. This regenerates
   `PluginInventory.scala` from all manifests. Do not edit
   `PluginRegistry` or `PolicyRegistry`.
5. Add canonical JSONL vectors to
   `plugins/golden/g03_policy_cases.jsonl`, update its adjacent SHA-256 file,
   and run `make plugin-check`.

The build automatically includes every plugin-local `scala/` source directory.
The gate resolves the exact generated provider by reflection, elaborates
`MapperDut`, and simulates the full-location JSONL vectors with Verilator.
Removing the manifest, Python class, local Scala source, inventory refresh, or
fixture coverage makes the gate fail.

## Required manifest fields

`kind`, `name`, API and implementation versions, contract major,
`deterministic=true`, capabilities, parameter schema/defaults, Python
entrypoint, and Scala key are mandatory. Queue, mapping, and prefetch plugins
declare `python_reference`, `scala_synthesizable`, and `golden_trace`.
Simulation-only workloads declare `scala_simulation`.

## Gate

`make plugin-check`:

1. checks the generated manifest inventory for freshness;
2. validates and discovers every exact plugin identity;
3. runs Python API, determinism, boundary, reset, backpressure, deduplication,
   tile-boundary, and extension tests;
4. compiles the Scala models and compares the normalized Python/Scala golden
   trace SHA-256;
5. checks the committed 30-case JSONL fixture SHA-256 and Python results for
   all queue, mapping, prefetch, and workload plugins;
6. checks exact Scala workload count/request/tag cases, then elaborates all
   discovered mapping providers plus queue and prefetch RTL;
7. runs Verilator exact cases for full mapping locations, all queue orders,
   and prefetch scenarios, plus queue stall/full exchange and prefetch
   backpressure;
8. confirms `xor_interleaved` came from its plugin-local manifest, Python
   module, and Scala source.

This gate proves SDK discovery, reference parity, synthesizable elaboration,
and the listed RTL behaviors. It does not prove the G04 memory pipeline,
DRAM timing, bandwidth, FPGA timing closure, power, thermal behavior, or
physical hardware performance.
