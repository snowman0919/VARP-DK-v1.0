# G04 internal burst and reset contract

Status: accepted for G04 implementation

## Queue, mapping, and burst order

The G04 goal names `RequestQueue → ChannelMapper → BurstGenerator`. A logical
RequestV1 can span multiple DRAM bursts and, under burst-interleaved mapping,
those bursts can target different channels. Mapping only the parent address
would therefore produce an incorrect channel for later bursts.

G04 resolves the ambiguity as follows:

1. `RequestQueue` schedules an unchanged logical RequestV1.
2. `BurstGenerator` creates internal burst metadata without changing RequestV1.
3. `InternalBurstMapper` maps each internal burst address.

The policy identity is resolved before elaboration, but channel/location is
evaluated per internal burst. This is the only mapping used by the G05/G06
adapter.

## Adapter command and completion

RequestV1 `burst_index` and `burst_count` remain workload-owned fields and are
never overwritten by G04. The adapter boundary uses a separate namespace:

```text
DramCommand
  request                 original 256-bit RequestV1
  epoch                   run/reset generation
  internal_burst_index    G04 split index
  internal_burst_count    G04 split count
  address_bytes           internal burst address
  length_bytes            internal burst length
  operation
  traffic_class
  channel/rank/bank/row/column

DramCompletion
  request_id
  epoch
  internal_burst_index
  channel
  status/flags/error_code
  request_data_tag
```

G05/G06 must echo the command identity tuple
`(epoch, request_id, internal_burst_index)` exactly.

## Prefetch identity

Sequential prefetch candidates are ID-less. G04 accepts them only when queue
and reorder capacity are both available, allocates `request_id` and
`sequence_id` from the reserved high-bit namespace `0x80000000..0xffffffff`,
sets `traffic_class=prefetch`, and reinjects the complete RequestV1 through the
same queue/reorder admission point. External demand IDs must have bit 31 clear.
Prefetch traffic is observed but never recursively prefetched.
The allocator may issue reserved IDs through `0xffffffff` once. It then marks
the namespace exhausted, discards later candidates, and continues accepting
demand traffic; it never wraps an ID within an epoch.

## Parent response aggregation

One parent ResponseV1 is emitted after all unique internal bursts complete.

- responses are emitted in logical request acceptance order;
- duplicate internal burst completions are counted and ignored;
- `channel_id` is the channel of internal burst zero;
- `request_data_tag` is a request-level tag and must be identical on every
  completion; a mismatch produces status `error`, error code `1`, and a
  mismatch counter;
- a tag mismatch is merged as a synthetic `error` candidate, so an existing
  or incoming `crc_error` remains higher priority;
- if a tag mismatch and an ordinary `error` have equal priority, the mismatch
  error code `1` wins independent of completion order;
- the retained tag is from the lowest received internal burst index;
- flags are bitwise OR;
- status priority is `crc_error > error > canceled_reset > ok`;
- equal nonzero statuses select the lowest internal burst index's error code.

This rule is deterministic under arbitrary completion order.

## Reset and late responses

`runEpoch` is supplied by the simulation harness. It must remain stable during
a run and must change before accepting requests after an asserted RTL reset.
Clock-domain reset clears the queue, burst state, reorder state, and counters.
Late completions from an older epoch cannot match new requests and are counted
as invalid. Request IDs must not be reused within one epoch.

G04 proves this reset/epoch functional contract in Verilator. It does not claim
DRAM timing, physical reset behavior, FPGA timing closure, or hardware
performance.
