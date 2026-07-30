# G10 Experiment Matrix Contract

Status: proposed before implementation  
Contract version: `1.0.0`

## Normative inputs and boundary

G10 is governed by the archived goal and experiment specifications at these
locked SHA-256 digests:

| Input | SHA-256 |
|---|---|
| `goals/G10_experiment_matrix.md` | `f9a944dac09075f1abc0622a2b5ef1f59de7d720552200ce6f1cf44704bb0475` |
| `experiment_specs/E01_baseline_projection.md` | `8f4fbbaa53c550adac97661bf36836377a5851eea762220a0af6b4fcdcaa58c7` |
| `experiment_specs/E02_channel_sweep.md` | `c762e8cc66860cc5d0676de62b12b80b2534c33207ff066064f3c7a26cfa8247` |
| `experiment_specs/E03_queue_sweep.md` | `23ae93ee77c446296c03de990ac71ce9afd4abf225dd83ea5e2062620b781f4c` |
| `experiment_specs/E04_mapping_sweep.md` | `1edd602277e352f813295ddedb603e45f50e1bb65ec9ad853b0b40ed9d924cc2` |
| `experiment_specs/E05_prefetch_sweep.md` | `a1ce1f9fd31f7d846c58fb5a82a96cd381ecfc8b7da642b9620fbeefe6e7e67d` |
| `experiment_specs/E06_link_sweep.md` | `142c684e942a0bf7ef15499a3b887470fc1f23037fb02dcd23fdfa4f0702c7a3` |
| `experiment_specs/E07_structure_comparison.md` | `22936c9edb7ea0dea7f339af9aa38501d08500c5c71aba7af464a05494195b6b` |
| `experiment_specs/E09_uncertainty.md` | `7f53b041d18724eb21f55b4333beceee6b487efe87977a6b1d1218eb89cb135a` |

The G08 `Workbench` supplies source/provenance, configuration,
direct/replay-correctness, publication, and generic operation semantics. Its
four descriptive request/result metrics do not establish that an
architecture, memory, link, consumer, or policy field affected hardware or
DRAM execution. G08 correctness remains a required artifact/check but is not
a G10 performance metric or evidence type.

G05 component RTL evidence supports packet-link claims only. G06
Verilator–DRAMsim3 evidence supports only its locked bounded component cases.
Neither is silently upgraded to a unified A–E observation or multiplied into
new seed/repetition samples.

G10 metric evidence types are exactly the existing registry enum:

```text
rtl_simulated
dram_simulated
cosim_derived
modeled
estimated_resource
physical_measured
proposed
```

G10 produces no `physical_measured` metric. Theoretical peak is never called
effective bandwidth. Component, modeled, invalid, and unsupported rows are
never called end-to-end successes.

## Two anchors and exact clocks

E01 uses this reference baseline:

```text
structure A; 1 channel; fifo; linear; no prefetch; no links;
double buffer 0; DDR3-1600 registered profile; memory bus 64 bits;
memory queue depth 8; consumer 16/1 bytes/main edge;
attention 1024×1152, lm_head 1152×4096, or MLP 1152×6912 INT8;
link canonical width 128, latency 2, FIFO/credit 16, header 8, CRC 0,
error rate 0, error seed 1, credit return 2, reorder 16
(link fields are inapplicable because link count is zero)
```

The other one-factor families use this D control anchor:

```text
structure D; attention 1024×1152 INT8; 4 channels; DDR3-1600;
memory queue 8; fifo; burst_interleaved; no prefetch;
2 links × 128 bits; fixed latency 2; FIFO/credit 16;
credit return 2; header 8; CRC 0; error rate 0; error seed 1;
reorder 16; consumer 16/1 bytes/main edge with FIFO depth 16;
double buffer 0
```

All cells use `contract_version=2.0.0`, the current generated schema
fingerprint, batch 1, INT8/element byte 1, tile K/N 16/4, request bytes 128,
empty workload/plugin params unless a P level states otherwise, main phase
zero, consumer FIFO depth 16, DDR3 protocol, and profile-owned bus/geometry.
Run controls are `warmup_requests=1`, per-child repetitions 1,
`max_cycles=100000000`, `max_requests=1000000`,
`deadlock_no_progress_cycles=100000`, waveform `none`, and trace level
`full`. Evidence flags are raw events/figures/report/preserve failures all
true. These complete resolved values are committed as canonical
`configs/experiments/g10_base.json`, whose file SHA-256 is
`abcc6ddd89dd47d0c6b0b1dae64794f1581a20ef5d220cf29e379989796a1a47`
and Git-blob ID is `35c32028347f01b119e279af83712da762d9d8ec`.
`matrix_spec_sha256` binds both digests, the exact tracked file bytes, and the
canonical encoding of its strictly parsed JSON value before any producer can
execute.

Both anchors use main period `10_000_000 fs`, DRAM period `1_250_000 fs`,
phase zero, and the registered DDR3-1600 profile. A/B retain canonical link
and memory-FPGA period `10_000_000 fs` but mark those clocks inactive. C/D/E
use active link and memory-FPGA clocks at `10_000_000 fs`. Sources are exact:

```text
main: "modeled 100 MHz"
link: "modeled 100 MHz" (or the LR level's exact source)
memory_fpga: "modeled 100 MHz"
dram: "DRAMsim3 DDR3_4Gb_x8_1600.ini tCK"
```

Structure presets change correlated fields atomically:

| Structure | Channels | Links | Memory/link clocks | Mapping | Prefetch | Buffer |
|---|---:|---:|---|---|---|---:|
| A | 1 | 0 | inactive | linear | none | 0 |
| B | 4 | 0 | inactive | linear | none | 0 |
| C | 4 | 1 | active | linear | none | 0 |
| D | 4 | 2 | active | linear | none | 0 |
| E | 4 | 2 | active | linear | `sequential_next_tile` | 2 |

Thus A→B holds mapping constant and tests channel expansion. B→C is the
bundled memory-FPGA plus one-link transition, C→D is link parallelism, and
D→E is prefetch plus double buffering. The S family deliberately uses linear
for all structures; it is distinct from the burst-interleaved D OFAT anchor.

## Exact 56 levels, 66 cells, and 990 children

The canonical manifest contains these 56 named levels:

| Family | Exact levels | Count |
|---|---|---:|
| `S` structure | A, B, C, D, E | 5 |
| `C` channels | 1, 2, 4 | 3 |
| `R` registered DDR profile label (MT/s) | 800, 1066, 1333, 1600 | 4 |
| `QD` memory queue depth | 4, 8, 16, 32 | 4 |
| `QP` queue plugin | `fifo`, `age_aware_fifo`, `priority` | 3 |
| `M` mapping plugin | `linear`, `burst_interleaved`, `output_partition`, `lane_affine`, `bank_aware` | 5 |
| `P` prefetch plugin | `none`, `sequential_next_tile`, `fixed_distance` at 2/4/8, `adaptive_threshold` | 6 |
| `L` link count × width | `{1,2,4} × {32,64,128,256}` | 12 |
| `LL` link fixed latency cycles | 1, 2, 4, 8 | 4 |
| `LF` link FIFO depth | 2, 4, 8 | 3 |
| `CR` consumer bytes/main edge | 3/2, 16/1, 48/1 | 3 |
| `LR` link clock period | 20,000,000; 14,000,000; 10,000,000; 7,000,000 fs | 4 |

The arithmetic is:

```text
5+3+4+4+3+5+6+12+4+3+3+4 = 56 levels
5 structures × 3 workloads + 51 other levels = 66 cells
66 cells × 3 seeds × 5 repetitions = 990 children
```

All S levels use attention, lm_head, and MLP. Other families use attention.
Seeds are `[7, 19, 43]`, with five repetitions per seed. Each backend drains
and excludes exactly `warmup_requests=1` request before measurement. The
sampling unit is one unique `(cell, workload, seed, repetition)` physical
execution, never a pointer to a shared observation.

The LR source strings are, in period order:

```text
"modeled 50 MHz"
"modeled 500/7 MHz"
"modeled 100 MHz"
"modeled 1000/7 MHz"
```

These are simulation clocks, not physical-link claims. `14_000_000 fs` is the
existing G06 component clock and `10_000_000 fs` is the D control anchor.

`LF` uses family-local fixed `credit_depth=2` and varies only FIFO depth.
`L=1` atomically selects structure C; `L=2/4` select D. P=`none` selects D
with buffer 0; every non-none P level selects E with buffer 2. These bundled
presets are labeled as such and are not described as pure one-leaf contrasts.

The C family is a direct-DDR comparison: one channel atomically uses
structure A, while two and four channels atomically use structure B. All use
zero links, linear mapping, q8/fifo/none, consumer 16/1, and DDR3-1600. The
structure-code change is required by the locked A/B constraints and is
recorded; the functional topology remains direct DDR with link count held
zero. Existing G06 channel evidence is only a separate capability reference
because it uses a linked component topology.

DDR profile presets are atomic:

- 1600 uses the registered 1600 path/hash/commit/period/bus/geometry tuple.
- 1333 uses the registered 1333 path/hash/commit/period/bus/geometry tuple.
- 800 and 1066 change only `data_rate_mtps` from the 1600 tuple and are
  pre-registered expected `CONFIG_SCHEMA` failures because no profile exists.

The currently registered 1333 and 1600 profiles do not have matched geometry:
1333 is `DDR3_1Gb_x8_1333` with 16,384 rows, while 1600 is
`DDR3_4Gb_x8_1600` with 65,536 rows. Therefore R is a registered-profile
sensitivity family, not an isolated data-rate experiment. Its output must name
the complete profile tuple and must not attribute a delta causally to MT/s.
A future matched-geometry profile set may support a rate-only claim only
through a new preregistered contract version.

Every plugin reference uses API and implementation `1.0.0`.
`fixed_distance` uses exact params `{"distance_tiles":2}`, then 4 and 8.
`adaptive_threshold` uses `{}`. Missing plugin manifests are expected
`CONFIG_PLUGIN` failures. `xor_interleaved` is exploratory and cannot
substitute for an E04 level.

Subplans are split only below the 256-case cap. The top manifest binds their
canonical bytes and ordered union; splitting cannot change identity or
aggregation.

## Pre-registered family hypotheses

The matrix manifest contains the exact text/digest of `hypothesis.md` and one
record per family with the following alternative, null, control, primary
metrics, and permitted comparison:

| Family | Alternative and null | Primary metrics | Permitted comparison |
|---|---|---|---|
| S | A–E may change latency/bandwidth/starvation; null is equal matched distributions | projection latency, effective bandwidth, starvation ratio, channel busy ratio, row-hit ratio | A→B, B→C, C→D, D→E only |
| C | more channels may reduce latency/starvation and raise bandwidth; null is no change | projection latency, effective bandwidth, starvation ratio, channel busy | direct-DDR A/1 vs B/2 vs B/4 presets |
| R | registered DDR profile choice may change memory service; null is no change | projection latency, effective bandwidth, channel busy | each complete profile vs the 1600 profile; no rate-only attribution |
| QD | depth may reduce wait until saturation; null is no change | queue wait p50/p95/max, mean/peak occupancy, effective bandwidth, projection latency | each depth vs 8 |
| QP | scheduling may change wait tail without changing correctness; null is no change | queue wait p50/p95/max, occupancy, effective bandwidth | each policy vs fifo |
| M | mapping may change row locality and channel balance; null is no change | row-hit ratio, bank conflicts, per-channel transaction balance, requests completed | each mapping vs burst-interleaved |
| P | prefetch may reduce starvation at traffic/pressure cost; null is no change | starvation ratio, prefetch useful/wasted/deduplicated, queue occupancy | each policy vs none |
| L | count/width may relieve link limits; null is no change | effective bandwidth, link wait, wire busy, payload efficiency | each grid cell vs 2×128 |
| LL | latency may increase link and projection delay; null is no change | link wait, projection latency | each value vs 2 |
| LF | FIFO depth may reduce receiver stalls; null is no change | RX FIFO stall, projection latency | each value vs 4 |
| CR | demand rate may change starvation; null is no change | starvation cycles/ratio, delivered bandwidth | each value vs 16/1 |
| LR | faster simulated link clock may reduce wait; null is no change | link wait, projection latency, delivered bandwidth | each period vs 10,000,000 fs |

Controlled fields are the applicable anchor or the explicit family-local
preset above. A failed/unsupported child cannot decide either hypothesis.

## Identity, disposition, and current capability

Identity is two-phase and acyclic. `matrix_spec_sha256` hashes a closed
pre-expansion `spec` object that excludes case IDs, subplan IDs/digests, final
manifest digest, and all self-digests. Case ID is SHA-256 of canonical:

```text
matrix_spec_sha256, family, level, workload, seed, repetition,
identity_input_kind, identity_input
```

The last two fields are exact. `invalid_config` uses
`identity_input_kind="attempted_input"` and the canonical pre-resolution
experiment input. A valid experiment input uses `"resolved_config"` and its
canonical resolved configuration. Only a non-experiment component/model
backend uses `"backend_preset"` and its exact canonical preset. An invalid row
never hashes a nonexistent resolved config, and a normal experiment row never
substitutes a backend preset.

Order is manifest cell, seed, repetition. An independent expander reconstructs
all 990 unique IDs. Subplans are constructed only after expansion. Final
`matrix_manifest_sha256` then binds `matrix_spec_sha256`, the ordered IDs,
canonical subplan bytes, and subplan digests while excluding only its own
digest field. Resume binds `matrix_manifest_sha256`; case identity always uses
`matrix_spec_sha256`. Anchor-equivalent cells still get distinct G10 IDs and
distinct physical executions. If G08 is used, its run ID is derived from the
G10 case ID; no G08 sweep identity or prior run may be shared to inflate n.

Disposition is:

```text
execute_full | execute_component | modeled_only |
invalid_config | unsupported_backend
```

Operational status is nonterminal `pending|running`, or terminal:

```text
succeeded_full | succeeded_component | succeeded_modeled |
invalid_config | unsupported_backend | execution_failed |
canceled | skipped
```

Matrix/operations PASS permits terminal invalid/unsupported rows, but no final
pending, running, canceled, or skipped row. A canceled/skipped child must be
resumed to another terminal classification or the gate remains partial.

The initial G09-commit disposition table is machine-readable in
`matrix_manifest.json` and fixed as follows:

- S A/B/E: unsupported; S C/D: unsupported for a G10 child because prior
  component artifacts did not consume its workload/seed/repetition.
- C 1/2/4: unsupported for a fresh G10 child; G06 is capability evidence only.
- R 800/1066: invalid config; R 1333/1600: unsupported full execution.
- QD all and QP all: unsupported full execution.
- M linear/burst: unsupported full execution; output/lane/bank: invalid plugin.
- P none/sequential: unsupported full execution; fixed/adaptive: invalid plugin.
- L, LL, LF: unsupported for a G10 child; G05 is capability evidence only.
- CR and LR: unsupported full execution.

A later implementation may upgrade a disposition only through a versioned
contract/manifest change and a fresh backend invocation that consumes that
exact child's parameters and produces its own raw evidence. One prior
G04/G05/G06 artifact can never become fifteen observations.

## Independent gates

The matrix and operations gate passes only when all 990 children occur exactly
once with an allowed final classification, inputs/errors are preserved,
resume/recovery passes, and all tables and the capability visualization
recompute from the manifest and attempt ledger. It establishes definition,
capability classification, failure preservation, and resumable management.

The scientific execution gate passes only when every one of the 66 logical
cells has fifteen `succeeded_full` children, each with every applicable
registered primary metric at its designated `rtl_simulated`,
`dram_simulated`, or `cosim_derived` evidence type. `modeled`,
`estimated_resource`, `proposed`, and `physical_measured` values never satisfy
a primary full-execution obligation. Component, modeled, invalid, unsupported,
and failed rows do not satisfy it.

Overall G10 is complete only when both gates pass. A matrix-only delivery says
`matrix_operations=pass`, `scientific_execution=partial`, and leaves G10
incomplete.

Every successful full/component attempt also passes the applicable
correctness, request/response conservation, drained-queue, source-provenance,
and plugin-identity checks. These are Boolean artifact invariants, not numeric
primary metrics and are never averaged.

### Proof that a factor reached execution

A changed input field is not execution evidence. Every successful observation
must carry an independently checked factor-to-evidence record:

Before the family-specific proof, every full observation must also bind the
complete workload-and-sampling path. Its resolved workload provider identity,
profile fields, params, seed, and repetition produce a canonical RequestV1
ledger with separate warmup and measured populations. The record contains
each population's ordered digest, count, and total bytes. Raw timing-backend
offer and acceptance events must reconstruct exactly the same request IDs,
packed RequestV1 bytes, ordering, and population digests; a G08-only ledger is
insufficient. The seed record enumerates every generator, randomized model,
error injector, or policy that can consume a seed and proves its derived seed
or explicit seed-independence. The physical attempt and retained simulator
outputs are unique to the repetition and cannot be shared with another child.
The single warmup request must reach its terminal response, leave all
applicable request/reorder/link/memory/DRAM queues drained, and be excluded
from the measurement-window raw populations, counters, and metrics.

| Family | Required execution proof |
|---|---|
| S | resolved workload provider/profile and its timing-backend ledger proof above; generated-top structure key; instantiated/bypassed link and memory-FPGA blocks; elaborated prefetch and double-buffer depth |
| C | elaborated channel parameter; RTL `elaboratedChannels`; runtime DRAM channel set; at least one accepted/completed transaction per channel |
| R | atomic profile digest; elaborated DRAM period; runtime tCK, bus width, burst length, and geometry |
| QD | generated RTL queue-capacity parameter and observed occupancy bounded by that exact capacity |
| QP | elaborated queue-provider key plus manifest/source digest and provider-specific selection trace |
| M | elaborated mapper-provider key/digest plus raw request-to-channel/rank/bank/row/column replay |
| P | elaborated prefetch-provider key/digest, params, double-buffer depth, and raw issued/useful/wasted/deduplicated events |
| L | generated link count/width, RTL vector dimensions, observed link-ID set, and wire bytes per beat equal to width/8 |
| LL | generated fixed-latency parameter and a raw packet latency conformance check |
| LF | generated FIFO/credit capacities and observed occupancy/credit bounds |
| CR | generated numerator/denominator and a raw enabled-edge consumption schedule matching the exact rational accumulator |
| LR | scheduler link period plus equality between counted link edges and the integer-fs event schedule |

The validator obtains generated parameters from source/elaboration records and
cross-checks them against independent RTL ports, raw events, DRAM runtime
values, or structural Verilog facts. A backend that merely echoes the config,
or produces unchanged RTL without the required structural/runtime proof, does
not consume the factor and cannot be `succeeded_full`.

## Metric registration and statistics

Before scientific execution, every primary metric must exist in a versioned
metric schema with exact name, unit, scope, evidence enum, raw population,
formula, denominator, and null/invalid rule. In particular, G10 must register:

- per-channel completed transactions, maximum channel fraction, and range;
- queue-wait p50/p95/max over completed demand requests;
- bank conflicts with an authoritative DRAM-command definition;
- prefetch queue pressure with an exact occupancy population.

Until registered and replayable, the affected cell is incomplete. Modeled
metrics additionally bind formula version, canonical input record, units, and
all source evidence; they never satisfy the full-execution gate.

Successful full/component/model attempts must include raw/formula evidence
for every emitted metric. Results from different dispositions or backend
versions are never pooled.

`aggregate_metrics.csv` records:

```text
n_planned
n_succeeded_full
n_succeeded_component
n_succeeded_modeled
n_invalid
n_unsupported
n_execution_failed
n_canceled
n_skipped
n_attempts
n_operational_failures
n_retries
n_numeric
mean_numerator
mean_denominator
mean_decimal
p50
p95
min
max
range
decision_valid
```

`n_numeric` is exactly the number of same-backend, same-evidence-type values
used in the row. Scientific rows use only `succeeded_full`; component and
modeled summaries use separate rows and remain decision-invalid. A cell-level
row has `n_planned=15`; a seed-within-cell row has `n_planned=5`. At either
grain, its eight final child-status counts sum exactly to that row's
`n_planned`. Values sort numerically and nearest-rank quantiles use
`x[ceil(p*n)-1]`. Repetitions establish repeatability, not confidence
intervals or physical uncertainty.

Timeout, deadlock, correctness, and conservation failures are adverse
scientific outcomes and are not retried into success. Only infrastructure
interruption, explicit cancellation, and tool startup failure are retriable;
their earlier attempts remain in `attempts.jsonl` and the attempt-level
`n_attempts`, `n_operational_failures`, and `n_retries` fields, but not in the
fifteen-child scientific denominator. At cell grain the final counts sum to
15; at seed grain they sum to 5. When `n_numeric=0`, every numeric statistic
is null and `decision_valid=false`.

G10 is strictly descriptive. `decision_valid` means only that all fifteen
full-execution observations and primary checks are complete; it is not an
inferential hypothesis decision. Matched tables report exact candidate minus
baseline mean/median deltas and label them only `lower`, `equal`, or `higher`
by exact numeric comparison. Except for the closed E07 condition rule below,
they do not use favorable/adverse/beneficial/material, confidence,
significance, or winner labels. A later directional or materiality claim
requires a new preregistered threshold contract.

E07 uses one separately preregistered, non-inferential condition rule for the
matched B→C additional-memory-FPGA comparison at each of the three S
workloads. The directional set is projection latency and starvation ratio
lower-is-better, and effective bandwidth higher-is-better. A workload is
`beneficial` only when C is no worse on all three exact mean and median
comparisons and strictly better on at least one; it is `adverse` only when C
is no better on all three and strictly worse on at least one; it is `equal`
when all six deltas are exactly zero, `mixed` otherwise, and `not_observed`
when either matched side is incomplete. These words describe observed
workload conditions, never materiality, statistical significance, a general
winner, or a causal effect outside the matched comparison. The report lists
all three conditions and their six lower/equal/higher deltas. E07's required
two-sided condition result, and therefore the scientific gate, remains
partial unless at least one workload is `beneficial` and at least one is
`adverse`; if either side is absent, a new preregistered crossed-condition
contract and fresh executions are required rather than relabeling a result.

## Exact state, attempt, and artifact inventory

The evidence root is `results/runs/g10-experiment-matrix/`. Its exact
top-level entries are:

```text
checksums.sha256
claim_audit.md
clean_source_manifest.json
environment.json
hypothesis.md
matrix_manifest.json
cases.csv
attempts.jsonl
aggregate_metrics.csv
component_evidence.json
resume_evidence.json
capability_matrix.svg
report.md
operations_probe/
subplans/
states/
cases/
```

`subplans/SUBPLAN_ID/` contains exactly `plan.json` and
`cases.sha256`. `cases.sha256` lists that subplan's ordered G10 case IDs.

Every `states/NNNNNNNN/` contains exactly:

```text
state.json
cases.jsonl
attempts.jsonl
summary.json
checksums.sha256
```

The state checksum covers the other four files. `state.json` binds version,
parent version, matrix/subplan digests, and the three snapshot payload hashes.
States are append-only and zero-padded without gaps.

Every `cases/CASE_ID/` contains exactly `input.json`, `case.json`, and
`attempts/`. `attempts/NNNNNNNN/` always contains:

```text
attempt.json
events.jsonl
stdout.log
stderr.log
artifact_manifest.json
checksums.sha256
```

It also contains exactly one terminal payload:

- `error.json` for invalid or pre-backend tool/configuration failure;
- `failure/` for runtime timeout, deadlock, correctness/conservation failure,
  cancellation after launch, or process interruption;
- `unsupported.json` for unsupported;
- `full/` for succeeded-full;
- `component/` for succeeded-component;
- `modeled/` for succeeded-modeled.

Invalid/unsupported logical classifications use a null physical backend
reservation in `attempt.json`; their zero-padded logical attempt still exists.

`full/` contains exactly:

```text
backend.json
config.resolved.json
correctness.json
counters.json
metrics.csv
raw_events.csv
rtl.json
dramsim.json
simulator/
```

`component/` contains the same common config/correctness/counters/metrics/raw
files plus `backend.json`, `rtl.json`, and `simulator/`; inapplicable files are
not fabricated. `modeled/` contains exactly `backend.json`, `inputs.json`,
`formula.json`, and `metrics.csv`.

`failure/` contains exactly:

```text
error.json
backend.json
config.resolved.json
rtl.json
dramsim.json
counters.partial.json
queues.partial.json
raw_events.partial.csv
simulator/
```

It is mandatory once backend launch or RTL reset begins. The raw prefix ends
in the exact timeout/deadlock/correctness/conservation/canceled/interrupted
terminal event. Counter and queue snapshots include every outstanding,
reorder, link FIFO/credit, memory queue, adapter identity, and DRAM pending
population applicable to that backend. `dramsim.json` records partial final
statistics or an explicit API-unavailable reason; it is never fabricated as a
clean final state. The simulator inventory preserves every output produced
before failure. Only a failure before backend launch may use lone
`error.json`.

Each `simulator/` contains `inventory.json` and `files/`.
`inventory.json` is canonical, lists every regular file under `files/` once
in lexical order with byte count/SHA-256/semantic role, and declares the
backend-specific closed inventory version. G10 full cosim inventory requires
the generated Verilog, loaded model/library identity, DRAM final JSON,
per-channel command traces, derived INI/diff, raw logs, and drained summary.

`artifact_manifest.json` declares the exact terminal status, allowed payload
directory, and recursive inventory/digests. The attempt checksum covers every
other regular file in that attempt exactly once. The root checksum recursively
covers every other regular file in the full bundle exactly once.

`component_evidence.json` binds exact existing G04/G05/G06 paths and digests as
capability references only. It creates no G10 observation.

The capability SVG derives only from `cases.csv`, labels every disposition and
status distinctly, includes accessible title/description/text, and makes no
performance ranking.

`operations_probe/` is outside the 990 scientific children. It contains
exactly `binding.json`, `states/`, `attempts/`, `resume.json`,
`uninterrupted.json`, `terminal_failure/`, and `checksums.sha256`. It invokes
the exact same matrix-manager reservation, lock, state transition,
reconciliation, checksum, attempt-chain, and atomic-publication functions as a
scientific child; only the backend adapter is the fixed non-scientific G08
reference-correctness fixture. It contributes no G10 metric or scientific
denominator.

Probe attempt `00000000` has status `process_interrupted` and exactly
`attempt.json`, `events.jsonl`, `error.json`, and `checksums.sha256`. Probe
attempt `00000001` has status `succeeded_reference` and exactly
`attempt.json`, `events.jsonl`, `reference/`, and `checksums.sha256`.
`reference/` is the exact closed G08 twelve-file run inventory, including its
own checksum. These probe-only statuses are prohibited in scientific
`cases.csv` and `aggregate_metrics.csv`.

The uninterrupted probe runs in a temporary absent root and is deleted only
after `uninterrupted.json` records its closed twelve-file lexical inventory,
byte counts, hashes, run/config/correctness identities, and equality to
attempt `00000001`. No unrecorded uninterrupted artifact survives.

`terminal_failure/` uses the same manager path and a deterministic backend
adapter that enters backend-running state, emits one raw event and nonempty
counter/queue/outstanding snapshots, then raises `PROBE_RUNTIME_FAILURE`.
Its top level contains exactly `binding.json`, `states/`, `attempts/`,
`failure.json`, and `checksums.sha256`. `attempts/00000000/` contains exactly
`attempt.json`, `events.jsonl`, `stdout.log`, `stderr.log`,
`artifact_manifest.json`, `failure/`, and `checksums.sha256`. The attempt
wrapper records a physical reservation and terminal `execution_failed`
status; its event prefix ends in `PROBE_RUNTIME_FAILURE`, its artifact
manifest binds the recursive failure-payload digest, and its attempt-chain
digest is the first link from the null predecessor. The attempt-local checksum
covers every other file recursively exactly once. `failure/` follows the
runtime failure inventory above with explicit probe backend/DRAM
not-applicable records. Root `failure.json` binds the attempt ID, reservation,
terminal event, attempt-chain digest, and failure-payload digest. This proves
retained runtime failure plumbing but makes no scientific claim.

## Resume and deterministic reproduction

Before a scientific backend launch the manager writes a durable running state
and reserves a zero-padded physical attempt. Unsupported/invalid
classifications use the null physical reservation already specified. Attempt
records form an append-only digest chain. Resume requires identical manifest,
source commit, contracts, subplans, profiles, plugins, and tools. It validates
completed artifacts before skip, keeps invalid/unsupported terminal, and
reconciles reserved staging, published result, or retained failure exactly
once.

Because the initial 990 rows contain no fresh executable G10 backend, recovery
is proven by the separate non-scientific operations probe. Its fixed binding
is SHA-256 of canonical
`{"fixture":"g08_reference","purpose":"g10_resume_probe","version":"1"}`.
The deterministic failpoint is
`after_probe_physical_reservation_before_trace`. Producer and validator enact
it once. The first physical attempt is retained as `PROCESS_INTERRUPTED` with
probe status `process_interrupted`; a second attempt reaches
`succeeded_reference`. `resume.json` binds the exact fixture digest, attempt
numbers, states, event prefixes, and final publication. No scientific
timeout/deadlock/correctness result is retried.

An uninterrupted probe uses a separate absent root and a single successful
attempt. Its final correctness, config, and scientific artifact bytes must
equal the resumed probe's successful attempt; it cannot share artifacts.

Every durable UTF-8 artifact—not only JSON—uses LF endings, replaces the exact
worktree root with literal `<PROJECT_ROOT>`, and rejects any remaining absolute
worktree/temp path, PID, wall-clock timestamp, locale-formatted time, or
host-order collection. stdout/stderr and simulator logs are filtered by
versioned line allowlists before bundling. Generated Verilog disables
repository headers. Derived INI, command traces, CSV, SVG, and reports are
canonical deterministic bytes. External compiler executables and shared
libraries are not copied; canonical identity records bind their path
placeholder, digest, build ID, version, and flags. Every retained non-UTF-8
scientific binary must reproduce byte-for-byte or validation fails.

With that rule, producer and validator byte-compare the complete normalized
bundle including probe interruption history. The uninterrupted probe is
validated for semantic/success-artifact equality and is not copied into or
byte-compared as the resumed bundle.

No state, attempt, failure, ordinal, result, or baseline is overwritten. A
changed binding creates a new matrix.

## Clean validation and completion report

Production and validation use separate fresh detached worktrees at the exact
producer commit and absent result roots. The validator independently:

1. reconstructs 56 levels, 66 cells, and 990 unique children;
2. verifies all atomic presets, plugin identities, hypotheses, controls, and
   initial dispositions;
3. verifies every state, attempt chain, terminal artifact, recursive checksum,
   and exact error/unsupported payload, including the operations-probe
   terminal-failure reservation, wrapper, event chain, and retained payload;
4. rejects shared physical evidence across distinct G10 observations;
5. validates all referenced G04/G05/G06 capability artifacts without
   promoting them;
6. recomputes registered metrics, every status count/statistic/table, and SVG
   from mandatory raw/formula evidence;
7. proves deterministic operations-probe recovery and uninterrupted
   success-artifact equivalence;
8. reruns the producer and byte-compares the complete normalized bundle.

The report states the two gates separately, lists every unresolved family and
missing metric/backend, preserves all lower/equal/higher descriptive deltas,
and makes no materiality, A–E winner, or physical-performance claim. G10 is
not reported complete while scientific execution is partial.
