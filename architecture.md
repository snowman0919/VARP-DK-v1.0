# VARP Architecture Contract

Status: G02 base locked; G03 compatible minor active
Current contract version: 2.0.0
G02 evidence version: 1.0.0
Canonical source: `schemas/index.json`

## Scope

This document freezes the interfaces shared by Python experiment management,
the C++ co-simulation harness, and Scala/SpinalHDL. It is a pre-silicon model
contract. It does not describe measured FPGA, DDR3, PCB, power, thermal, or
end-to-end ONNX Runtime behavior.

## System boundary

An experiment configuration selects a deterministic workload and policy set.
The main-FPGA model emits memory requests over a credit-controlled chip link.
The memory-FPGA model queues, maps, splits, optionally prefetches, and reorders
those requests. The C++ harness advances all clock domains and closes the loop
between Verilated RTL and DRAMsim3. Raw events are the source of counters;
metrics and reports are derived evidence.

The source-controlled diagram is
[`docs/figures/G02_architecture.svg`](docs/figures/G02_architecture.svg).

## Request and response

`schemas/request.schema.json` and `schemas/response.schema.json` are the
normative wire-level semantic contracts. All integer fields are unsigned.
Addresses and transfer lengths are byte-based and 32-byte aligned. RequestV1
and ResponseV1 are each exactly 256 bits, packed least-significant field first
with little-endian bytes. Their schema properties record every bit offset and
width. Generated bindings pack and unpack the same 32-byte golden vectors.

RequestV1 carries request and ordering identity, address and length, tile and
stream identity, burst position/count, operation, traffic class, flags, and a
zero reserved byte. ResponseV1 echoes request/sequence/address/length and adds
a deterministic FNV-1a64 payload tag, channel, status, flags, error code, and
zero reserved byte. Timeout and deadlock are run terminal states, not fabricated
wire responses. Simulation timestamps live in RawEventV1, never in wire records.

An accepted identifier cannot wrap or be reused within a run. Burst children
must be bounded, contiguous, and conserve parent bytes. Each accepted request
terminates once as completed, canceled, or failed. Responses cannot precede
acceptance, duplicate an identifier, or name a channel outside the resolved
geometry. G04 and G05 may pipeline the records but cannot change their packed
boundary semantics.

## Configuration

`schemas/experiment.schema.json` is the immutable resolved single-run contract
used by both CLI and GUI. `schemas/experiment_plan.schema.json` separately
describes preregistered sweep factors, controls, falsification criteria,
constraints, seeds, aggregation, and append-only resume status. Unknown keys
are errors. Resolution precedence is built-in defaults, base config, case
override, then explicit CLI override. Only the resolved object crosses into
elaboration or simulation.

Every resolved configuration stores the contract version/fingerprint, bounded
JSON-safe seed, workload dimensions/tiling, structure, four clocks, rational
consumer rate, DDR config path/hash/DRAMsim commit/geometry, link overhead and
credit fields, versioned policy references, limits, and evidence choices.
Semantic `case_id` hashes resolved config, seed, repetition, and schema
fingerprint; execution attempts remain append-only.

Human-authored YAML may be accepted later, but it must resolve to this object
before elaboration or simulation. The committed G02 reference instance is
`configs/examples/g02_reference.json`.

### Structure constraints

| Structure | Channels | Links | Memory FPGA | Prefetch | Buffer |
|---|---:|---:|---|---|---:|
| A | 1 | 0 | bypassed | none | 0 |
| B | 2 or 4 | 0 | bypassed | none | 0 |
| C | 2 or 4 | 1 | active | none | 0+ |
| D | 2 or 4 | 2 or 4 | active | none | 0+ |
| E | 2 or 4 | 2 or 4 | active | non-none | at least 2 |

Invalid Cartesian combinations are configuration errors counted separately
from runtime failures.

## Metric ownership

`schemas/metrics.schema.json` defines a tidy row contract and a 44-name metric
registry with unit, source, and evidence type. Rows carry run/case/repetition/
seed, scope and scope ID, value, aggregation, validity, and reason. Undefined
ratios are null with an explicit reason. Cycle metrics name their domain.

RawEventV1 is an ordered, monotonic ledger with common time, domain cycle,
request/sequence/tile identity and optional channel/link/queue context. Empty
CSV fields represent null; numeric sentinels are forbidden. Counters are
recorded before derived metrics. Effective bandwidth is delivered demand bytes
over the measured interval in B/s; channel utilization is busy DRAM ticks over
elapsed DRAM ticks. Conservation identities cover terminal requests, channel
sums, prefetch classification, and wire versus payload bytes.

## Clock model

The common simulation time is an unsigned integer count of femtoseconds.
Main, link, memory-FPGA, and DRAM each have an integer period and phase.
DRAM period is the exact decimal `tCK` from a fingerprinted DRAMsim3
configuration; rate, path, content hash, DRAMsim3 commit, bus width, and
geometry must match one registered profile as a unit. The pinned upstream tree
currently supplies verified DDR3 profiles for 1333 and 1600 MT/s. Although 800
and 1066 remain planned sweep values, validation rejects them until
content-addressed profiles are registered. No clock uses a floating-point
accumulator.

The harness advances to the minimum next edge. All coincident domains evaluate
from the same pre-edge snapshot and commit simultaneously, so source-code
iteration order cannot create same-time behavior. CDC FIFO and credit effects
become visible only through the receive-domain handshake. A/B disable link and
memory-FPGA clocks.

Each counter advances only on the edge of its documented domain. Clock-domain
crossings use ready/valid or credit handshakes; no component may infer progress
from another domain's cycle counter.

## Plugin APIs

`schemas/plugins.schema.json` is normative for plugin identity, versioning, and
method names.

- Queue policy: `canAccept`, `push`, `select`, `pop`, `occupancy`,
  `ageMetadata`, `reset`; full same-edge pop/push is allowed and stalled
  output remains stable.
- Address mapper: pure `map` to channel/rank/bank/row/column.
- Prefetch policy: `observe`, bounded ID-less `candidates`, `accept`, `reset`.
- Workload plugin: `configure`, `reset`, `hasNext`, `nextRequest`,
  `expectedDataTag`.

Every plugin is deterministic for the same configuration and seed. State may
change only when its operation is accepted, and reset returns it to the
configured initial state. The manifest locks API and implementation versions,
capabilities, parameter schema/defaults, Python entrypoint, and Scala key.
Registration rejects duplicates and unknown parameters. G03 supplies the
implementations and golden trace parity.

## Cross-language lock

`scripts/generate_contract.py` canonicalizes the eight schemas in the order
declared by `schemas/index.json`, computes one SHA-256 fingerprint, and emits:

- `src/varp/generated_contract.py`
- `native/generated/varp_contract.hpp`
- `hw/src/main/scala/varp/generated/VarpContract.scala`

Generated files are committed. `--check` fails if any file differs from what
the canonical schemas generate. Python semantic validation plus independently
compiled C++ and Scala probes report the same version, fingerprint, field
order, 256-bit packed golden bytes, round trips, and valid/invalid cases.

## Claim boundary

RTL behavior and cycles are `rtl_simulated`; DDR timing and row behavior are
`dram_simulated`; combined results are `cosim_derived`; formula-only values are
`modeled`. Physical labels require new board evidence. Effective bandwidth is
simulated delivered payload, projection latency is a defined co-simulation
interval, and link latency is modeled. None is actual PCB, DDR3, mobile power,
thermal, price/performance, full ONNX latency, or all-LLM evidence.

## Change control

Breaking field or semantic changes increment the major version. Backward-
compatible additions increment the minor version. Documentation or constraint
clarifications increment the patch version. A version change requires all
three generated bindings, tests, evidence manifests, and dependent examples to
change in the same commit.
