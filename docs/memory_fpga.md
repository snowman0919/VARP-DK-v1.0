# Memory FPGA RTL

G04 provides a synthesizable, backpressured SpinalHDL memory-side functional
pipeline. It validates request movement and identity; DDR timing begins at G06.

## Pipeline

```text
demand RequestV1 ─┐
                  ├─ atomic queue + reorder admission
ID-less prefetch ─┘        │
                           ▼
                 QueuePolicyDut
                           │ unchanged RequestV1
                           ▼
                 BurstGenerator
                           │ internal burst metadata
                           ▼
                 InternalBurstMapper
                           │
                           ├─ DramCommand → G05/G06 adapter
                           └─ PrefetchDut → reserved-ID reinjection

DramCompletion → ResponseReorder → one ordered ResponseV1
```

The internal order differs deliberately from the shorthand in the G04 goal:
mapping is evaluated after splitting because burst-interleaved requests can
cross channels. The decision and adapter contract are fixed in
`docs/decisions/G04_internal_burst_contract.md`.

## Configuration

`MemoryFpgaPipeline` is elaborated with exact G03 providers and:

- DRAM geometry, including 1, 2, or 4 channels;
- queue and reorder depths;
- internal burst size (128 bytes in G04 evidence);
- prefetch tile stride and address limit.

The internal burst size must equal the mapper geometry burst size; elaboration
fails if the two configuration sources disagree.

The runtime `runEpoch` input must be stable during a run and changed after RTL
reset. Demand IDs use the low-half namespace. G04 allocates prefetch IDs from
the high-half namespace. After issuing the final ID `0xffffffff`, it discards
new prefetch candidates without blocking demand and does not wrap.

## Correctness rules

- queue and reorder allocation fire atomically;
- original RequestV1 bits, including workload burst fields, are preserved;
- every internal command has an independent index/count and mapped location;
- command payload remains stable during backpressure;
- a completion is keyed by `(epoch, request_id, internal_burst_index)`;
- duplicate completions are accepted, counted, and ignored;
- a parent response appears once, in request acceptance order, after all
  unique internal bursts complete;
- late responses from an older epoch are invalid;
- request-level tags must agree across internal completions.

## Reproduce

```bash
make g04-rtl
make test
```

The RTL suite covers no-loss, no-duplicate, ordering, backpressure, reset and
late-response injection, random requests, queue full, deterministic response
aggregation, prefetch reinjection, and integrated 1/2/4-channel mapping.
The prefetch case also fills reorder capacity, checks stalled command
stability, releases the candidate exactly once, and exercises ID exhaustion.

## Boundary

G04 is bounded functional RTL simulation. It does not model DDR command timing,
row hits, bandwidth, physical FPGA timing closure, power, or real hardware.
