# G10 Scientific Execution Contract

Status: locked design before backend implementation
Contract version: `1.0.0`
Scope: scientific-execution gate only

## Purpose and non-retroactivity

This contract specifies a fresh, unified, parameterized RTL–DRAMsim3 backend
capable of executing the 990 logical children pre-registered by
`G10_experiment_matrix_contract.md`. It does not modify, replace, or reinterpret
that operations contract. In particular:

- the accepted operations contract remains pinned at file SHA-256
  `446b65a45a4764c0f9a6aaef97658ff644878901f6fd737b758f226775f88264`
  and Git blob `386884b331156d8d87d238d8bb5d84fd6412c402`;
- the accepted base remains pinned at file SHA-256
  `abcc6ddd89dd47d0c6b0b1dae64794f1581a20ef5d220cf29e379989796a1a47`
  and Git blob `35c32028347f01b119e279af83712da762d9d8ec`;
- the initial classification of 135 `invalid_config` and 855
  `unsupported_backend` children remains historically true;
- existing G04, G05, G06, G07, G08, and G10 operations artifacts are never
  relabeled as fresh G10 scientific observations.

The audited design baseline is Git commit
`ee8c770550a10a7394289a1cb793cd14402835e7`. Later implementation commits
must bind this baseline plus their complete clean source closure; they do not
silently redefine what was present at the baseline.

`contract_adoption_commit` means the first clean Git commit that contains the
final bytes of this file and still contains the two accepted contracts at
their pinned blobs. `scientific_execution_contract_sha256` is SHA-256 of these
final file bytes. Neither value means the later implementation or production
commit. The execution-input lock records both values, so the contract has no
self-referential Git commit.

The matrix/operations gate and scientific-execution gate remain separate.
This contract can make `scientific_execution=pass` only after all requirements
below pass. It cannot change `matrix_operations=pass`, and G10 remains
incomplete while either gate is not `pass`.

## Current blockers recorded at lock time

The repository at this contract's lock point cannot execute the matrix:

1. `G06CosimTop` hard-codes FIFO, `burst_interleaved`, no prefetch, two
   64-bit links, one-cycle fixed latency, FIFO depth 4, credit depth 2,
   consumer 16/1, memory queue depth 8, a 14,000,000 fs link clock, an
   11,000,000 fs memory-FPGA clock, and DDR3-1600 geometry. It is not a G10
   parameterized top.
2. `native/g06_cosim.cpp` hard-codes its clocks and DDR3-1600 runtime checks
   and accepts at most 4,096 requests. G10 workloads require 9,216 attention,
   36,864 lm_head, or 62,208 MLP demand requests per child.
3. No registered DDR3-800 or DDR3-1066 configuration exists in the pinned
   DRAMsim3 tree. The existing DDR3-1333 and DDR3-1600 configurations also
   have different row geometries, so they support a complete-profile
   sensitivity claim, not a rate-only causal claim.
4. The required `output_partition`, `lane_affine`, `bank_aware`,
   `fixed_distance`, and `adaptive_threshold` plugins do not exist.
5. Existing G06 runs use 16 or 64 requests and component-specific parameters.
   They cannot be multiplied into, substituted for, or pooled with the 990
   fresh observations.

Blocker 3 is a scientific-input lock task, not merely an engineering task.
DDR timing values may not be invented. The candidate timing document is
`4Gb_DDR3L.pdf`, Rev. R 09/18, with retained mirror SHA-256
`aa71e4a25901da402147abc017818e5d52fa214c88d73f6090c229edd558be7b`.
It documents the same 4Gb ×8 device family at DDR3L-800/1066/1333/1600,
including tCK and the CL/tRCD/tRP/tRAS/tRC/tFAW/tRRD/tRFC speed-bin tables.
The locked tCK values are respectively 2.500 ns, 1.875 ns, 1.500 ns, and
1.250 ns.

The candidate PDF bytes must be retained with exact digest; mirror transport
alone is not scientific provenance. Their non-cryptographic provenance bridge
uses this exact Micron-origin metadata transaction:

```text
method: POST
url: https://www.micron.com/content/micron/us/en/products/memory/dram-components/ddr3-sdram/part-catalog/part-detail/_jcr_content.download.json/mt41k512m8da-107-p/en_US/false
Content-Type: application/json
body (no LF): {"productTag":"micron:products/memory/dram-components/ddr3-sdram/mt41k512m8da-107-p"}
body SHA-256: 06a6a5fba6c8bbe994fc2069d9157de59c47395b5662215819455483d5e15892
```

The unmodified response bytes and headers are retained. From the response, the
one selected record is serialized with `jq -cS` plus one LF and must have
SHA-256
`ad9d2782e39ff7e54bc40a5285f8b8b4fc1c54d67e0d602fb4f6e96a111f5ef5`.
Its closed selected fields and values are:

```text
documentid: CCMTD-1725822587-3354
last_updated: 2018-10-25
downloadUrl: /content/dam/micron/global/secure/products/data-sheet/dram/ddr3/4gb-ddr3l.pdf
title: 4Gb: x4, x8, x16 DDR3L SDRAM
description: 4Gb DDR3L SDRAM: MT41K1G4, MT41K512M8, MT41K256M16
file_type: pdf
askforlogin: true
ispublic: true
askforcompanynda: false
askforeuc: false
askfornda: false
askforroles: false
askforsla: false
issubscribed: false
subscribable: false
```

The official DAM URL currently redirects to a universal-login page, and the
Micron metadata supplies no PDF content hash. Therefore this contract makes
no cryptographic claim that the mirrored PDF equals bytes served by Micron.
The retained mirror is
`https://www.micro-processor.com/parts-file/a2-mt41k512m8da-107-p.pdf`,
whose retained bytes have SHA-256
`aa71e4a25901da402147abc017818e5d52fa214c88d73f6090c229edd558be7b`.
Two independent reviewers must inspect those bytes and separately attest that
the PDF internally identifies Micron, title `4Gb: x4, x8, x16 DDR3L SDRAM`,
Micron document code `09005aef85af8fa8`, and `Rev. R 09/18`, and that these
match the official metadata's title, x8 family/part description, document ID,
and date lineage. The official POST establishes Micron metadata identity; the
mirror supplies reviewable bytes; the signed human bridge connects them with
explicitly non-cryptographic confidence. If any of the three records is
missing or disagrees, the input lock cannot be accepted. Four derived
DRAMsim3 INIs must use identical 4Gb ×8 capacity, ranks, banks, rows, columns,
bus width, burst length, and queue size. A reviewed derivation table binds
every PDF row/column, source unit, DRAMsim3 key, exact conversion or cycle
rounding, and resulting INI line. The existing 4Gb ×8 DDR3-1600 profile is
used only if its complete tuple matches the derived source.

Before any R-family scientific child runs, an independently reviewed
`g10_execution_inputs.lock.json` must bind the PDF, derivation table, all four
INI bytes/SHA-256 values, DRAMsim3 commit, tCK, complete timing tuple, bus
width, burst length, queue size, ranks, banks, rows, and columns. Until that
lock exists, full scientific execution is blocked. With that lock, R is a
matched-geometry speed-bin/profile sensitivity study; because timing fields
change with the speed bin, it is still not described as an isolated MT/s
causal effect.

## Closed execution-input lock

`g10_execution_inputs.lock.json` is canonical one-line JSON under the same
closed encoding rules as the accepted operations contract. It is accepted
before expansion and contains no execution ID, case path, output digest,
scientific manifest digest, or other value derived from successor expansion.
Its closed top-level fields are exactly:

```text
schema_version
contract_adoption_commit
scientific_execution_contract_sha256
design_baseline_commit
accepted_operations
source_closure
micron_provenance
dram_profiles
dramsim
schemas
plugins
metric_registry
tools
inventory_versions
review
```

`accepted_operations` binds the accepted operations producer commit, evidence
root name, root checksum-file SHA-256, normalized bundle Merkle root,
`matrix_spec_sha256`, `matrix_manifest_sha256`, ordered original case-list
SHA-256, operations contract file SHA-256/blob, and base file SHA-256/blob.
The named producer commit must reproduce those accepted bundle bytes.

`source_closure` binds the final clean implementation commit and the clean
tracked-source manifest. That commit is created before this generated lock,
does not contain the lock or any execution-derived artifact, and is the exact
commit checked out for production; the accepted lock is mounted read-only.
This ordering prevents a commit↔lock digest cycle. `schemas` binds every
execution, configuration, event-ledger, state, attempt, metric, aggregate,
comparison, and report schema by name/version/path/file SHA-256/Git blob.
`plugins` binds each workload, queue, mapper, and prefetch provider by
kind/key/version/manifest/source-closure SHA-256. `metric_registry` binds its
schema, exact 44 inherited definitions, additions from this contract, and
complete registry file digest. `tools` binds generated cross-language
bindings, compiler/linker/Verilator/DRAMsim3 executable or library, compile
flags, versions, build IDs, and file digests. `inventory_versions` binds the
attempt, full-child, simulator, root, attestation, and reproduction inventory
schemas.

`micron_provenance` binds every exact official-POST bridge artifact described
above. `dram_profiles` binds the reviewed derivation-table digest and each
INI's complete tuple and exact bytes/digest. `dramsim` binds upstream commit,
repository tree, local patch series, instrumentation patch, built library,
and configuration parser. `review` contains two distinct reviewer identities,
their review artifact digests, decision `accepted`, and the digest of every
object reviewed. Missing, unknown, duplicated, cyclic, or placeholder fields
reject the lock.

## One-to-one successor execution identity

The original 990 case IDs remain immutable, including IDs whose original
identity used `attempted_input` because resolution failed. New plugins or
profiles must not make those historical IDs appear to have been valid.

The producer first reads the accepted ordered `cases.csv`. For each ordinal it
selects `attempted_input` when the original disposition is `invalid_config`;
otherwise it selects the original resolved atomic configuration. The successor
transform is closed and canonical:

| Source item | Successor item |
|---|---|
| family, level, workload, seed, repetition | copied byte-for-byte after schema validation |
| A–E or family-local atomic preset | corresponding `G10CosimTop` preset in this contract |
| DDR3-800/1066/1333/1600 label and every profile-owned field | atomically replaced by the exact matching `dram_profiles` key, DRAM clock period/phase/source, INI path/digest, bus/burst/queue values, capacity, ranks/banks/rows/columns, and complete timing tuple from the input lock |
| queue/mapping/prefetch key and params | exact matching locked provider identity and params |
| non-DRAM clocks/run/evidence controls | same accepted values, except backend request capacity is raised without changing `max_requests=1000000` |
| fixed G06 backend identity/disposition | removed and replaced by the locked G10 full-backend identity |

No other default, repair, inference, alias, level change, or cross-family
substitution is permitted. Profile-owned DRAM clock, source, configuration,
geometry, and timing fields are explicitly exempt from byte-for-byte copying:
they must all come from the one selected locked profile, with no retained field
from the original 1333/1600 path and no independently overridden leaf. The new
execution-schema normalizer must accept the result and emit canonical
`resolved_execution_config` bytes; failure is a contract error, not a new
child disposition.

The scientific producer then creates exactly one successor execution child for
each original child:

```text
execution_identity = canonical {
  domain: "varp.g10.scientific-execution-case.v1",
  scientific_execution_contract_sha256,
  execution_inputs_lock_sha256,
  original_matrix_spec_sha256,
  original_matrix_manifest_sha256,
  original_case_id,
  original_order_ordinal,
  resolved_execution_config_sha256,
  backend_elaboration_key_sha256,
  backend_runtime_key_sha256
}
execution_case_id = lowercase_hex(SHA-256(execution_identity))
```

The three referenced SHA-256 values hash canonical values stored separately;
none includes `execution_case_id`, an execution path, output, manifest, or
checksum derived from this identity. Thus ID construction is acyclic and does
not depend on the directory in which the child will run. In particular the
runtime key excludes output root, attempt number, PID, host, and wall time.

`resolved_execution_config` uses the new execution schema and exact installed
plugin/profile identities. The manifest contains a bijective ordered table
from all 990 original IDs to all 990 unique execution IDs. There are no
additional scientific children and no missing, shared, aliased, or
many-to-one executions. Subplans retain the original order and remain at or
below 256 children.

`original_to_execution_cases.csv` has the exact header
`original_order_ordinal,original_case_id,source_kind,resolved_execution_config_sha256,backend_elaboration_key_sha256,backend_runtime_key_sha256,execution_case_id`.
Rows use decimal ordinals `0..989`, `source_kind` exactly
`attempted_input` or `resolved_config`, RFC 4180 encoding with LF, and accepted
case order. An independent expander repeats source selection, transformation,
normalization, hashes, IDs, uniqueness, and the complete CSV byte comparison.

The new execution schema, generated cross-language bindings, plugin manifests,
profile lock, and tool lock are source inputs. Any change creates a new
scientific contract or input-lock version and new execution IDs.

## Unified backend boundary

The backend is a new `G10CosimTop` plus a new G10 native manager. It may reuse
reviewed G04–G06 modules, but it is not a mode flag on the fixed G06 binary.
Each successful child is `succeeded_full` only when its demand path traverses
all structure-applicable generated RTL and the pinned DRAMsim3 instance in one
closed execution:

- A: main requester → direct memory queue/mapper/reorder → DRAMsim3 → direct
  response/reorder/consumer;
- B: the same direct path with the complete multi-channel preset;
- C: requester → one chip link → memory-FPGA queue/mapper/reorder → DRAMsim3
  → one return link → main reorder/consumer;
- D: the same linked path with the configured multiple links;
- E: D plus the configured prefetch engine and two-tile double buffer.

For A and B, link logic is structurally bypassed and its metrics are
inapplicable, not zero-valued fabricated observations. For C–E, link logic is
mandatory. Every structure includes real generated RTL and DRAMsim3 timing;
there is no analytical shortcut or modeled substitute.

`succeeded_component` remains a component result and cannot enter any
scientific denominator or decide a family hypothesis. `succeeded_modeled`,
`invalid_config`, `unsupported_backend`, `execution_failed`, `canceled`, and
`skipped` also cannot decide a hypothesis. The scientific gate requires 990
`succeeded_full` children.

## Compile-time and runtime parameterization

The elaboration manifest binds every compile-time value and the runtime
manifest binds every runtime value. A resolved field must be consumed exactly
once or explicitly marked inapplicable by structure.

Compile-time parameters are:

- structure and direct-versus-linked topology;
- channels; links; link width; fixed link latency; link FIFO and credit depth;
- queue, mapping, and prefetch provider implementation identities;
- memory queue depth, reorder depth, consumer FIFO depth, consumer rational
  rate, and E double-buffer depth;
- complete DRAM address geometry and command widths.

Runtime parameters are:

- exact main, link, memory-FPGA, and DRAM edge schedules and phases;
- seed, workload ledger, warmup count, repetition, run limits, and tracing;
- the selected locked DRAMsim3 INI and per-child absent output directory.

Compilation is content-addressed by the complete elaboration key. A compiled
variant may be reused by children with the same key, but no runtime result,
DRAM state, trace, counter, or output directory may be reused. The producer
must not compile separately for each seed or repetition.

## Exact factor semantics and consumption proofs

Every full child contains `config_consumption.json`, generated-Verilog
parameters, native runtime options, an elaboration digest, and factor-specific
raw proof. The validator independently checks these values against the
resolved execution config.

### S — structure

The route ledger gives every demand request's ordered stage sequence. A/B
must contain no link stage; C must name one request and one return link; D/E
must name the configured multi-link selection. E additionally records
double-buffer allocation/release and prefetch events. The A→B, B→C, C→D,
D→E comparisons are the only permitted structure comparisons.

### C — direct-DDR channels

The elaborated channel count, DRAMsim3 channel count, derived INI, callback
arrays, command traces, and per-channel accepted/completed counts must all
equal the requested 1, 2, or 4 preset. Every active channel must receive at
least one measured command. The A/1 and B/2-or-4 bundled presets remain
explicit; this is not described as a one-leaf structure-code contrast.

### R — registered DDR profile

Each level selects one complete locked profile tuple. Runtime `GetTCK`,
`GetBusBits`, burst length, queue size, geometry, per-channel final JSON, and
loaded INI digest must match it. The four derived profiles must have identical
capacity, ranks, banks, rows, columns, bus width, burst length, and queue size.
Their speed-bin timing tuples may differ exactly where the reviewed vendor
table requires. If that matched-geometry proof cannot be completed, no
R-family child runs under this contract; a replacement contract may instead
pre-register a broader registered-profile sensitivity boundary. Even with
matched geometry, no result is attributed causally to MT/s alone.

### QD and QP — queue depth and policy

RTL capacity must equal QD exactly. Raw queue events record accept cycle,
selection cycle, selected index, accepted age, priority, occupancy before and
after, and policy identity. QP must include at least one measured contention
event with two eligible entries; otherwise that child fails its factor proof.
Scheduler priority is derived, not added to RequestV1:
`priority = request.burst_index`. A priority-policy proof additionally
requires a measured selection with at least two distinct eligible priorities.
FIFO selects insertion order, age-aware FIFO selects
`(accepted_cycle, request_id)`, and priority selects
`(-priority, accepted_cycle, request_id)`.

### M — mapping

For each internal 128-byte burst, raw evidence records input RequestV1 bits,
burst ordinal, plugin identity, channel/rank/bank/row/column, packed DRAM
address, and independent native re-decode. The five exact algorithms are:

- `linear` and `burst_interleaved`: the existing G03 algorithms;
- `output_partition`: `channel = tile_id mod channels`,
  `coordinate_index = address_bytes / 128`;
- `lane_affine`:
  `channel = (stream_id + tile_id + burst_index) mod channels`,
  `coordinate_index = address_bytes / 128`;
- `bank_aware`: let
  `natural_bank = floor((address_bytes / 128) / columns) mod banks`;
  `channel = (natural_bank + tile_id) mod channels`,
  `coordinate_index = address_bytes / 128`.

The final coordinate decomposition uses the locked geometry. The validator
proves range, determinism, no two distinct demand burst identities mapping to
the same `(channel, rank, bank, row, column)`, channel transaction balance,
row hits/misses, and bank conflicts.

### P — prefetch

Prefetch operates on a demand line at the same burst offset in a future tile.
For distance `d`, the candidate address is
`demand_address + d * tile_stride_bytes`, tile ID is `tile_id + d`, stream
is unchanged, and length equals the demand line length. Out-of-range
candidates are suppressed.

- `none` emits no candidate;
- `sequential_next_tile` is distance 1;
- `fixed_distance` uses exactly 2, 4, or 8;
- `adaptive_threshold` uses distance 1 only when
  `2 * memory_queue_occupancy <= memory_queue_depth`.

For `adaptive_threshold`, occupancy is sampled on the demand-acceptance memory
edge after that demand is admitted and before any candidate from that demand
is enqueued. The event records this integer snapshot, queue depth, comparison,
and decision.

A completed prefetch line is useful only when a later measured demand for the
same `(stream, address, length)` is served from the prefetch buffer. It is
wasted if evicted or still unused at drain. A duplicate candidate that matches
buffered or in-flight state increments `prefetch_deduplicated` and creates no
DRAM command. E has exactly two tile-buffer slots with deterministic LRU
replacement; non-E presets have zero such slots. Raw candidate, accept,
deduplicate, DRAM issue, fill, useful, eviction, and drain events must
conserve.

The prefetch line is exactly one 128-byte G07 demand line, keyed by
`(stream_id, tile_id, address_bytes, length_bytes)`. A tile slot is keyed by
`(stream_id, tile_id)` and contains a finite line table. Line states are
`empty`, `in_flight`, and `valid`; `consumed` is a terminal event that
immediately returns the entry to `empty`. Slot state is derived exactly as
`allocated_empty` when both counts are zero, `filling` when only in-flight
count is nonzero, `valid` when only valid count is nonzero, and
`filling_valid` when both are nonzero. The line table has exactly the
workload's `chunks` entries—32 for attention and 36 for lm_head/MLP—indexed by
canonical burst index; a candidate outside that range is invalid. At most two
distinct tile keys exist.
Allocation uses an empty slot first, otherwise the least-recently-used
unpinned tile, with lexical tile key as the equal-edge tie-break. A slot is
pinned while it has an in-flight fill or a demand waiter. If both slots are
pinned, the candidate is suppressed as `prefetch_no_slot`; no eviction or
DRAM command occurs.

Demand/prefetch ordering on one memory edge is exactly: apply DRAM callbacks in
ascending native transaction ID; complete fills; service existing demand
waiters; accept/select the demand queue; perform the demand buffer lookup;
issue the selected demand if required; observe that demand; evaluate/deduplicate
its candidates; enqueue at most one accepted candidate; then update LRU.
Demand issue has priority over a prefetch issue on the same edge.

- A valid-line demand hit returns the line without a new DRAM transaction,
  marks the line consumed, increments useful exactly once, and updates LRU.
- A demand matching an in-flight prefetch attaches one demand waiter to that
  line; duplicate demand identities remain illegal. It becomes useful only
  when the fill completes and serves that waiter.
- A prefetch candidate matching a valid line, in-flight prefetch, in-flight
  demand line, queued demand, or the demand just selected is deduplicated.
- A demand miss is never delayed merely to wait for a not-yet-issued prefetch.
  A prefetch cannot overtake an older eligible demand in the memory queue.
- Fill completion order is DRAM callback order, with native transaction ID as
  the same-cycle tie-break. A fill for an absent/wrong-generation slot is a
  correctness failure, never a late cache insertion.

Eviction is permitted only with zero in-flight fills and zero waiters. It marks
each remaining valid line wasted exactly once, clears all line entries, emits
one tile eviction, and only then installs the new tile key. At final drain,
each remaining valid line is likewise wasted and cleared; a slot with an
in-flight fill or waiter at drain is a correctness failure. A slot whose last
line was consumed remains allocated until selected for eviction or final drain,
so LRU identity is never inferred from an empty table.

The measured-epoch prefetch ID allocator starts at `0x80000000`. An accepted
candidate receives the current value as both `request_id` and `sequence_id`,
then the allocator increments by one. Deduplicated, suppressed, invalid, or
no-slot candidates allocate no ID. Value `0xffffffff` may be allocated once;
afterward the allocator enters permanent `exhausted` state, suppresses each
later otherwise-acceptable candidate as `prefetch_id_exhausted`, and never
wraps or reuses an ID in that epoch.

The synthesized prefetch RequestV1 is otherwise fully determined:
`address_bytes`, `length_bytes`, `tile_id`, and `stream_id` are the candidate
values; `burst_index` is the observed demand's burst index; `burst_count` is
the workload's canonical chunks count; `operation` equals the observed
demand's operation; `traffic_class=prefetch`; `flags` equals the corresponding
canonical future demand's flags; and `reserved=0`. Allocation occurs only
after deduplication, slot admission, queue capacity, and reorder capacity all
succeed, on the candidate-enqueue edge. The accepted event records allocator
before/after and every packed field.

Its semantic data tag is computed before reserved-ID and traffic-class
substitution as
`fnv1a64(expected_payload(canonical_future_demand, seed))`, and is recorded
alongside the transport request. On a hit or joined
fill the emitted parent response retains the original demand ID, sequence,
flags, status, and expected demand tag; a reserved prefetch ID or tag can never
escape as a demand response. The validator replays every slot/line transition,
pin, LRU update, waiter, issue, callback, tag, usefulness, waste, deduplication,
and terminal drain from raw events.

### L, LL, and LF — chip links

The link ledger records link ID, direction, payload bytes, header/CRC bytes,
beat count, enqueue/dequeue cycles, credit consumption/return, FIFO occupancy,
and fixed-latency release cycle.

- L elaborates exactly the requested count and width. Link selection is
  `transport_ordinal mod link_count`.
- LL releases a packet no earlier and no later than the configured number of
  link rising edges after its final input beat, excluding separately recorded
  credit/FIFO backpressure.
- LF fixes credit depth at 2 and varies only receive FIFO depth. The observed
  occupancy must never exceed the configured depth.

Wire bytes and busy beats are recomputed from payload, width, header, CRC, and
packet count. All linked children must exercise every configured link.

### CR and LR — consumer and link clocks

The consumer uses an integer rational accumulator. On each active main rising
edge it adds the numerator, defines
`service_budget = floor(accumulator / denominator)`, and retains
`accumulator mod denominator`. It consumes
`min(service_budget, available_bytes)`; unused service budget is discarded,
not carried to another edge. Starvation is an active edge on which consumed
bytes are less than service budget. The trace records accumulator before/after,
service budget, available bytes, consumed bytes, and starvation. This directly
proves 3/2, 16/1, or 48/1.

The native scheduler uses the exact LR period and phase from the resolved
config; it does not use a compile-time G06 constant. The edge ledger and RTL
link-cycle counter must agree exactly. LR is a simulated-clock sensitivity
and never a physical-link-frequency claim.

## Workload, seed, warmup, and repetition ledger

Demand RequestV1 bytes are generated by the locked G07 workload algorithm:

| Workload | K×N | Tiles | Measured demand requests |
|---|---:|---:|---:|
| attention | 1024×1152 | 288 | 9,216 |
| lm_head | 1152×4096 | 1,024 | 36,864 |
| MLP | 1152×6912 | 1,728 | 62,208 |

The complete matrix therefore contains exactly 15,171,840 measured demand
requests before any prefetch traffic, plus exactly one warmup demand request
per child.

The warmup request uses warmup epoch `0`; the measured epoch is `1`. Its exact
RequestV1 is:

```text
request_id=0x7fffffff       sequence_id=0x7fffffff
address_bytes=0             length_bytes=128
tile_id=0                   stream_id=0
burst_index=0               burst_count=1
operation=0                 traffic_class=0
flags=1                     reserved=0
```

Its payload tag uses the exact locked G07 semantics:
`payload = expected_payload(warmup_request, seed)` followed by
`request_data_tag = fnv1a64(payload)`. It is not a hash of the packed
RequestV1 bytes. It is accepted through the child's actual structure, mapping,
queue, links if applicable, and selected DRAM profile. It reaches its terminal
response and leaves all RTL/native queues, reorder
entries, credits, callbacks, prefetch entries, and pending DRAM transactions
drained. Prefetch observation is disabled for epoch `0`, so this one request
cannot create warmup prefetches. DRAM row/timing state remains warm.

The DRAM command stream is physically continuous but logically partitioned.
Every adapter issue/callback and command-trace record carries the sidecar epoch
and request identity. At the drained boundary the producer records the exact
DRAM cycle and a complete cumulative-counter baseline, then zeros every
non-DRAM measurement counter and begins epoch `1`. If a DRAMsim counter cannot
be reset without changing DRAM state, its measured value is exactly
`final_cumulative - warmup_boundary_cumulative`; resettable statistics must
produce the same delta. `warmup_events.csv` and
`simulator/files/warmup_dram_events.csv` contain all and only epoch-0 events;
measured ledgers contain all and only epoch-1 events. The validator partitions
the continuous command trace, recomputes the baseline subtraction, and rejects
any warmup identity in a measured numerator or denominator.

The measured workload ledger then begins at request ID zero. A warmup failure,
late callback, residual state, unpartitionable trace, or counter mismatch fails
the child before measurement; the producer may not silently run a replacement
warmup.

Seeds remain `[7, 19, 43]`. Under the locked G07 semantics, seed changes
payload bytes, FNV tag, and the direct/replay correctness result; it does not
change RequestV1 addresses or order. The contract does not falsely describe
these seeds as three traffic schedules. Five repetitions per seed are fresh
process executions from absent DRAM output roots and are operational
repeatability observations, not independent stochastic samples.

Every measured request appears exactly once in `demand_ledger.csv`, is
accepted exactly once, produces its exact internal burst set, reaches exactly
one successful terminal response, and contributes exactly once to G07 replay.
The recorded trace must reproduce the G07 direct packed result for that seed.
DRAMsim3 remains a timing model; payload bytes/tags are carried by the verified
semantic sidecar. This does not claim that RTL performs the matrix multiply.

## Measurement interval and correctness

The interval begins at the first measured demand acceptance after warmup and
ends only after the last measured demand terminal response and complete drain.
All structure-applicable queues, link FIFOs/credits, reorder tables, prefetch
state, native issue/completion queues, callback identities, and DRAM pending
transactions must be empty. Final DRAM statistics are printed only after
drain.

Correctness requires:

- exact demand, burst, packet, native transaction, callback, response, and
  terminal conservation;
- exact epoch, request ID, sequence, transport ordinal, address, length, and
  tag preservation;
- no duplicate, missing, old-epoch, invalid, canceled, or failed demand;
- per-channel command/callback conservation and complete command traces;
- finite DRAM statistics with the exact channel set and equal final cycle
  count;
- G07 direct/replay equality for every child;
- zero residual population at the interval end.

A failure after backend launch retains the complete partial inventory defined
by the operations contract and cannot be retried as a new scientific sample.

## Raw evidence and exact metrics

The scientific execution schema must register every metric name before any
result is produced. Evidence types remain exactly:

```text
rtl_simulated
dram_simulated
cosim_derived
modeled
estimated_resource
physical_measured
proposed
```

Full children use only `rtl_simulated`, `dram_simulated`, and
`cosim_derived`. They never use `physical_measured`.

Mandatory raw ledgers are:

- demand, warmup, internal burst, mapping, queue, prefetch, packet/link,
  DRAM issue/callback/command, response/terminal, consumer, occupancy, and
  clock-edge ledgers;
- per-channel DRAMsim3 command traces and final JSON;
- resolved configuration, elaboration parameters, runtime options, generated
  Verilog digest, loaded binary/library identities, and factor proofs;
- G07 request trace, payload-tag trace, direct result, replay result, and
  correctness record.

At minimum the registered tidy metric table contains the existing 44 metric
names plus these pre-registered additions where the existing registry has no
equivalent:

```text
request_latency_p50_main_cycles
request_latency_p95_main_cycles
request_latency_max_main_cycles
queue_wait_p50_memory_cycles
queue_wait_p95_memory_cycles
queue_wait_max_memory_cycles
bank_conflicts
channel_transactions
max_channel_fraction
channel_fraction_range
prefetch_queue_pressure
prefetch_buffer_peak_tiles
```

Definitions are exact:

- projection latency: last measured terminal time minus first measured demand
  acceptance time;
- per-request latency: terminal main edge minus demand acceptance main edge;
- effective bandwidth: measured delivered demand payload bytes divided by
  the exact measurement interval in seconds;
- queue wait: selection memory edge minus queue acceptance memory edge;
- starvation ratio: starvation active main edges divided by consumer-active
  main edges;
- row hit ratio: row hits divided by row hits plus row misses, null only when
  the denominator is zero;
- channel busy ratio: DRAM data-busy cycles divided by measured DRAM cycles,
  scoped per channel;
- link wire busy ratio: busy link beats divided by available link beats
  summed across active links;
- payload efficiency: delivered demand payload bytes divided by wire bytes;
- mean occupancy: exact occupancy-area sum divided by applicable clock edges;
- bank conflict: the pinned DRAMsim scheduler hook observes a newly selected
  native transaction whose target bank has a valid open row unequal to its
  target row; that native transaction is counted exactly once at this first
  row-conflict observation, independent of the later PRE/ACT delay;
- prefetch useful/wasted/deduplicated: the conserved terminal event counts
  defined above.

Quantiles use nearest-rank order statistics: for sorted `n` values, p50 is
element `ceil(0.50*n)-1` and p95 is `ceil(0.95*n)-1`. No floating binary
rounding decides equality; sums, counts, ratios, and means retain integer
numerator/denominator and a canonical decimal rendering.

Bank conflicts are not inferred from a final aggregate. The input lock pins
the exact DRAMsim3 upstream commit plus an instrumentation patch SHA-256. The
patch is at the per-channel transaction scheduler immediately before command
selection and emits
`cycle,native_transaction_id,traffic_class,channel,rank,bank,target_row,open_valid,open_row,first_conflict`.
It does not change scheduler state or choice. The transaction-ID set and
open-row state are independently reconstructed from ACT/PRE/REF command
traces; the emitted `first_conflict` bit must match, and a transaction may
assert it at most once. Any uninstrumented channel, trace gap, or disagreement
invalidates `bank_conflicts`; a generic “bank busy” approximation is forbidden.

The metric registry additionally defines:

- `channel_transactions`: completed measured 64-byte native DRAM transactions,
  scoped by channel and traffic class; the primary balance population is
  demand only, while prefetch rows are separate;
- `max_channel_fraction = max_c(demand_channel_transactions[c]) /
  sum_c(demand_channel_transactions[c])`;
- `channel_fraction_range =
  (max_c(demand_channel_transactions[c]) -
  min_c(demand_channel_transactions[c])) /
  sum_c(demand_channel_transactions[c])`, including active zero-count channels;
- `prefetch_queue_pressure = sum_edges(prefetch_entries_in_memory_queue) /
  (memory_queue_depth * measured_memory_edges)`;
- `prefetch_buffer_peak_tiles =
  max_edges(allocated_tile_slots_after_edge)`, with the drained measurement
  boundary contributing an initial zero sample;
- `link_wire_busy_ratio =
  sum_links,directions(busy_beats) /
  (active_link_count * 2 * measured_link_edges)`.

Channel fractions are null only when total demand native transactions are
zero, which is a correctness failure for a full child. Prefetch queue pressure
is numeric, including zero, only for E/non-none-P children and is null with
`prefetch_inapplicable` for A–D/none-P children. Its occupancy snapshot is
after callback/dequeue and after all demand/prefetch enqueues on each measured
memory edge; every prefetch entry occupies one shared queue slot. Link busy
ratio counts the physically separate request and response directions, so its
factor `2` is mandatory; a beat is busy if any wire bit belongs to one packet.
It is null with `link_inapplicable` for A/B and numeric for C/D/E. Payload
efficiency uses measured demand response payload bytes as numerator and all
measured request-plus-response wire bytes, including prefetch transport, as
denominator; it follows the same link null rule and is null on a zero wire-byte
denominator, which is a linked-child correctness failure.

`prefetch_buffer_peak_tiles` is a per-child integer over measured epoch `1`
only. `allocated_tile_slots_after_edge` is sampled after the complete
same-memory-edge ordering and LRU update defined by the prefetch state machine;
an allocated-empty slot still counts, while an evicted or final-drained slot
does not. The validator recomputes the maximum from slot allocation, eviction,
and drain events and enforces range `0..2`. It is numeric, including zero,
only for E/non-none-P children and null with `prefetch_inapplicable` for
A–D/none-P children. Warmup state and prefetch queue entries do not count as
tile slots.

## Aggregation and permitted inference

Each logical cell has 15 full child observations. Aggregation is reported at
child, seed, cell, and permitted paired-comparison grain. Mean, median, p50,
p95, min, max, and range are recomputed from raw children. A cell is
decision-valid only with all 15 full children and all mandatory metrics.

Comparisons are paired by workload, seed, and repetition. Existing exact
family controls and permitted comparisons from the operations contract remain
normative. Component runs, preflight probes, prefetch lines, DRAM commands,
and per-channel rows are not additional samples. No p-value, confidence
interval, effect-size materiality threshold, or winner claim is introduced by
this contract.

Because the backend is deterministic, equal repetitions and zero ranges are
valid results if independently reproduced. They must not be relabeled as five
independent random trials.

## E07 condition rule

For each S workload, the matched B→C comparison uses:

- projection latency: lower is better;
- starvation ratio: lower is better;
- effective bandwidth: higher is better.

`beneficial` requires C to be no worse on all three exact mean and median
comparisons and strictly better on at least one. `adverse` requires C to be no
better on all three and strictly worse on at least one. `equal` requires all
six deltas to be exactly zero. Any other complete result is `mixed`; an
incomplete side is `not_observed`.

The report lists all three workloads and all six deltas. These labels describe
observed conditions, not materiality, statistical significance, a general
winner, or causality outside the matched comparison. The scientific gate
remains partial unless at least one workload is `beneficial` and at least one
is `adverse`. If the data do not contain both, a new pre-registered crossed
condition is required; the result may not be relabeled.

## Runtime feasibility and scheduling

Before the 990-child run, non-scientific calibration executes these exact
pilot identities. `seed=7`, `repetition=0`, full trace, one exact warmup, and
the complete named workload are common:

| Pilot ID | Exact configuration |
|---|---|
| `g10-cal-a-attention-v1` | accepted S/A attention preset |
| `g10-cal-a-lm-head-v1` | accepted S/A lm_head preset |
| `g10-cal-a-mlp-v1` | accepted S/A MLP preset |
| `g10-cal-stress-v1` | MLP; E linked topology; 4 channels; DDR3-800; QD32/priority; bank_aware; fixed_distance=8/two tile slots; 4×32-bit links; LL8; LF2/credit2; CR=3/2; LR=20,000,000 fs; otherwise D-anchor controls |

These IDs are calibration namespaces, not scientific execution IDs, and their
outputs contribute no observation. The stress pilot is deliberately crossed
and is not reported as a matrix cell. Each pilot records integer
`runtime_ns`, compile-key `compile_ns` (zero on a verified cache hit), peak
RSS, normalized evidence bytes, demand count, native commands, and prefetch
commands.

Let `N_i` be pilot demand requests and define integer ceiling rates:

```text
U_runtime = max_i ceil(runtime_ns_i / N_i)
U_bytes   = max_i ceil(normalized_evidence_bytes_i / N_i)
U_rss     = max_i peak_rss_bytes_i
```

For cell `c`, `N_c` is its exact workload demand count and `K_c` its
elaboration key. The preregistered resource projection is:

```text
cell_runtime_ns[c] = 15 * U_runtime * N_c
cell_bytes[c]      = 15 * U_bytes * N_c
compile_ns[c]      = sum compile_ns[K_c] only for the lexically first cell
                     using K_c; otherwise 0
total_core_ns      = sum_c(cell_runtime_ns[c] + compile_ns[c])
total_bytes        = sum_c(cell_bytes[c])
```

There is exactly one compile-time observation per unique elaboration key.
`calibration.json` lists all 66 cells, their formula inputs, integer products,
compile allocation, and sums; the validator recomputes them without fitting
or extrapolation choices.

Execution may start only if:

- the native executable accepts at least 65,536 demand requests;
- compile caching proves no more than 66 elaborations and no seed/repetition
  recompilation;
- both 62,208-request pilots complete within 30 minutes each;
- projected production is at most 200 core-hours and 250 GiB;
- each worker has at least its measured peak RSS plus 25 percent headroom;
- DRAMsim3 instances and output roots are proven process-isolated.

Default parallelism is the minimum of four, available physical cores divided
by two, and available memory divided by calibrated per-worker memory.
Subplans contain at most 198 children. Waveforms are disabled for production;
one separately labeled factor probe per distinct elaboration may retain FST.

If calibration exceeds a bound, the scientific gate remains blocked. The
producer may improve implementation efficiency without changing semantics,
but it may not shorten workloads, reduce seeds/repetitions, sample commands,
drop raw evidence, or substitute modeled results.

Host-dependent calibration and capacity facts are attestations, not bytes in
the deterministic evidence tree. They live at the sibling root
`results/attestations/g10-scientific-execution/PRODUCTION_BINDING/` and include
`calibration.json`, `host.json`, `statvfs.json`, scheduler limits, pilot logs,
checksums, and reviewer decision. The deterministic scientific manifest binds
only the calibration policy/version and production binding, not a
host-dependent file digest. The validator authenticates the attestation
separately. The second execution has its own attestation and need not
byte-match host name, CPU, memory, runtime, RSS, free space, or scheduling;
none of these values enters a scientific metric or normalized tree.

Before production, the manifest selects exactly one reproduction-space mode.
Immediately before reservation, `statvfs` is recorded for the filesystem that
will hold the roots. Let `P=total_bytes`, `H=max_c(cell_bytes[c]/15)`,
`W` be measured clean-worktree/tool-build bytes, and
`G=max(ceil(P/10),1,073,741,824)`.

- `retained`: require `free_bytes >= 2*P + H + W + G`; retain both complete
  absent roots through final validation.
- `streaming`: require `free_bytes >= P + H + W + G`; retain production
  permanently, but reproduce children in ordinal order into one absent
  per-child staging root. After full semantic validation and byte comparison
  of that normalized child subtree, fsync an append-only comparison record
  containing both Merkle roots, then delete only that reproduced staging
  subtree. After all 990 children, independently regenerate and byte-compare
  every non-case deterministic root file from the comparison records and
  production raw data.

Streaming never deletes or mutates production evidence, never compares a
partial child, and never retains only aggregate equality. Falling below
`H+W+G` free bytes pauses before the next child; it does not waive
reproduction. If neither inequality holds, execution is blocked.

## Exact child inventory

Each `cases/EXECUTION_CASE_ID/attempts/NNNNNNNN/` uses the operations
manager's durable reservation, context binding, digest chain, absent atomic
publication, failure preservation, and recursive checksums. A successful
`full/` contains exactly:

```text
backend.json
config.resolved.json
config_consumption.json
correctness.json
counters.json
metrics.csv
warmup_events.csv
demand_ledger.csv
burst_events.csv
mapping_events.csv
queue_events.csv
prefetch_events.csv
link_events.csv
dram_events.csv
response_events.csv
consumer_events.csv
clock_events.csv
rtl.json
dramsim.json
g07/
simulator/
```

`g07/` contains exact request trace, payload tags, direct packed result,
replay packed result, and replay report. `simulator/` contains
`inventory.json` and `files/`; its closed versioned inventory includes
generated Verilog, executable/library provenance, selected/derived INI,
per-channel command traces, DRAM final JSON/text, normalized logs, and any
declared factor-probe waveform. Inapplicable link or prefetch ledgers exist as
header-only files with an explicit inapplicability record in
`config_consumption.json`; numeric inapplicable metrics are null with reason.

The attempt artifact manifest lists every regular payload file once with
lexical path, bytes, SHA-256, and role. Attempt and root checksum files cover
every other regular file exactly once.

## Scientific evidence root

The new evidence root is separate from the operations bundle:

```text
results/runs/g10-scientific-execution/
```

Its exact top-level entries are:

```text
checksums.sha256
claim_audit.md
clean_source_manifest.json
deterministic_environment.json
execution_inputs.lock.json
scientific_contract.md
scientific_manifest.json
original_to_execution_cases.csv
cases.csv
attempts.jsonl
aggregate_metrics.csv
paired_comparisons.csv
e07_conditions.csv
factor_proofs.json
calibration_policy.json
component_evidence.json
resume_evidence.json
capability_matrix.svg
results.svg
report.md
subplans/
states/
cases/
```

`component_evidence.json` validates G04–G06 only as preflight capability
references. It contributes zero observations. The manifest binds the original
operations bundle digest, both contracts, input lock, execution schema,
generated bindings, plugins, profiles, tools, ordered 990-case bijection,
subplans, hypotheses, metric definitions, formulas, inventory versions,
calibration policy, reproduction-space mode, and production binding.
`deterministic_environment.json` contains only locked tool/source/configuration
identities; host identity and measured capacity belong to the sibling
attestation root.

## Clean production, validation, and reproduction

Production occurs in a fresh detached worktree at one clean commit and an
absent private result root. Publication uses sibling staging, semantic
validation, fsync, and atomic no-replace rename. Tool and dependency records
bind executable paths through placeholders, file digests, build IDs, versions,
compile/link flags, loaded libraries, DRAMsim3 commit, and license.

An independent validator in a second fresh detached worktree:

1. reconstructs the original 56 levels, 66 cells, 990 children, and the exact
   one-to-one successor IDs;
2. validates the execution schema, input lock, every plugin/profile identity,
   elaboration/runtime factor consumption, and absence of shared results;
3. verifies every state, reservation reconciliation, attempt chain, terminal
   payload, inventory, and recursive checksum;
4. independently replays every raw ledger and conservation/correctness rule;
5. independently recomputes every metric, quantile, aggregate, comparison,
   E07 condition, table, SVG, and report;
6. validates component references without promoting them;
7. performs a second fresh execution of all 990 children from absent roots
   and byte-compares the complete normalized evidence tree, either retained or
   by the exact ordinal streaming protocol selected before production.

The second execution is validation evidence only. It contributes no additional
child observation or family denominator.

Durable artifacts contain no absolute worktree/temp path, PID, wall-clock
timestamp, locale-formatted value, host-order collection, or nondeterministic
repository header. UTF-8 uses LF. Non-UTF-8 outputs must reproduce byte for
byte. If full second execution or byte comparison is incomplete, the
scientific gate is partial.

## Gate decision and report boundary

`scientific_execution=pass` requires all of:

- the reviewed execution-input lock exists;
- all 990 mapped children are `succeeded_full`;
- every factor proof, correctness check, metric, aggregate, paired comparison,
  and E07 rule is valid;
- calibration/resource rules were respected;
- independent clean validation and complete reproduction pass.

Otherwise scientific execution is `partial` or `blocked`, with every reason
listed by family and child. A passing scientific gate supports only the
pre-registered simulated comparisons and condition labels. It does not
establish physical performance, production hardware timing, general
materiality, statistical significance, or a universal A–E winner.
