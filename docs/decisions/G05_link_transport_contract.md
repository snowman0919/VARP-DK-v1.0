# G05 chip-link transport contract

Status: accepted for G05 implementation and contract 1.2.0

## Boundaries

The chip link carries RequestV1 from main FPGA to memory FPGA and ResponseV1
plus virtual read payload bytes in the return direction. It does not carry the
G04 `DramCommand`/`DramCompletion` boundary. That boundary remains local to the
memory FPGA and is connected to a test-only fixed-latency DRAM stub in G05;
G06 replaces only that stub.

G05 is limited to structures C/D with `prefetch=none` and read/fence traffic.
Unsolicited G04 prefetch responses are not silently delivered to main.

## Packet encoding

Each full-duplex direction independently stripes whole packets across available
links. Flits from different packets never interleave. Every packet contains:

1. an 8-byte little-endian header (`epoch:u32`, `transport_ordinal:u32`);
2. zero bytes if `header_bytes` is larger than eight;
3. a packed 32-byte RequestV1 or ResponseV1 body;
4. for a successful read response, `length_bytes` virtual payload bytes
   represented by the request-level data tag;
5. optional 4-byte little-endian CRC-32C;
6. zero padding through the last complete link beat.

CRC-32C is reflected Castagnoli with init/xorout `0xffffffff` over the
unpadded header and packed 32-byte record only. Virtual payload bytes are
abstract and explicitly not CRC protected. Error injection changes the
transmitted CRC only; it never changes header or record bits and there is no
retry. A chip-link-generated failure uses status `crc_error`, error code `2`.
Status `crc_error` with another code remains legal so G04 can preserve a
higher-priority DRAM or adapter error.

Packet selection is independent of timing and lane choice. Let all operations
below be unsigned 32-bit wraparound:

```text
x0 = low32(error_seed) xor high32(error_seed) xor epoch
     xor transport_ordinal xor direction_constant
x1 = (x0 xor (x0 >> 16)) * 0x7feb352d
x2 = (x1 xor (x1 >> 15)) * 0x846ca68b
h  = x2 xor (x2 >> 16)
selected = (h mod 1_000_000) < error_rate_ppm
direction_constant(request)  = 0x9e3779b9
direction_constant(response) = 0x85ebca6b
```

RequestV1 flag `inject_error` forces request-direction selection and is legal
only when `crc_bytes=4`; it does not force return corruption.
`crc_bytes=0` requires zero error rate and no injected-error traffic.

On request CRC failure, the memory endpoint does not admit the request to G04.
It creates a canonical response from the intact header/record identity, with
zero data tag/channel/flags and status/error `3/2`, and sends that response with
the same ordinal. On response CRC failure, the main endpoint distrusts the
received record and reconstructs the same canonical response from its reserved
outstanding RequestV1 entry. Both paths enter the normal main response
resequencer and become terminal exactly once.

## Credits, timing, and order

Credits count receiver packet-FIFO entries per link and direction.
`credit_depth <= fifo_depth`; reset initializes exactly `credit_depth` credits.
A packet reserves one credit at admission. One beat is serialized per link
cycle without mid-packet stalls. If the last beat is sent in cycle `t`, the
receiver entry becomes visible in cycle
`t + fixed_latency_cycles + 1`. A dequeue in cycle `d` returns its credit in
cycle `d + credit_return_cycles + 1`.

Main acceptance assigns a contiguous, nonwrapping u32 transport ordinal
independent of RequestV1 sequence IDs. `warmup_requests + max_requests` may not
exceed `2^32`; after ordinal `0xffffffff` is accepted, further admission is
disabled until coordinated reset. Raw-event epoch and ordinal are u32 and the
internal burst index is u16.

Human and pre-1.2 input is passed through `resolve_experiment_input`, which
materializes `reorder_depth=16` before resolved-schema validation, fingerprint,
case hashing, manifest emission, or elaboration. The immutable resolved schema
requires the field. `reorder_depth` sizes both the
memory-ingress resequencer and the unified main outstanding/response table.
Main acceptance atomically reserves one table entry before consuming a link
credit; a full table deasserts request ready, so valid traffic is never admitted
without return capacity. The reservation retains the complete RequestV1 until
terminal response release and is also the trusted reconstruction source.
Memory ingress accepts ordinals in the inclusive window
`[next_expected, next_expected + reorder_depth - 1]`; normal fullness
backpressures the receiver FIFO. Duplicate, unknown, out-of-window, or
old-epoch packets are dropped only when malformed and are counted. Both
resequencers release ordinals strictly in order.

Round-robin selection skips unavailable lanes and advances only on packet
admission. It never changes the ordinal sequence.

All serializers, propagation pipelines, receiver packet FIFOs, and credit
return pipelines are owned by the link clock. Endpoint crossings use explicit
asynchronous ready/valid FIFOs. Receiver dequeue is the receiver-link rising
edge that transfers a packet from its packet FIFO into the endpoint CDC FIFO;
the credit becomes sender-link-domain visible exactly
`credit_return_cycles + 1` sender-link edges after the synchronized return
token. `fixed_latency_cycles` covers link-domain serialization-to-RX visibility
only; endpoint CDC latency is separate and remains visible in raw timestamps.

## Weight FIFO and consumer

An OK demand response becomes an abstract weight token containing identity,
remaining `length_bytes`, and `data_tag`; actual bytes are not materialized.
FIFO depth is entries and byte occupancy is counted separately.

For consumer rate `p/q`, each enabled main edge computes
`candidate = phase + p`, `need = floor(candidate / q)`, and
`next_phase = candidate mod q`. If `need=0`, phase advances. If at least
`need` bytes are buffered, exactly that many bytes are consumed across token
boundaries and phase advances. Otherwise no bytes are consumed, phase holds,
and one starvation cycle is counted.

Warmup demands must become terminal and all successful warmup bytes must be
consumed before the measured phase begins. FIFO contents are therefore empty,
while transport state and rational phase are retained. The measured interval
starts on the main edge accepting the first measured demand and ends only when
every measured demand is terminal and every successful measured payload
byte/token has been consumed; no measured token may remain. An error response
is terminal with no payload but cannot hide earlier successful tokens.
Consumer-active edges are enabled main edges inside that inclusive interval. If
no measured demand is accepted, interval-derived metrics are invalid/null;
starvation ratio is also invalid/null when there are zero consumer-active
edges.

## Measurement

`link_wait_main_cycles` counts main edges with request valid and not ready.
`link_credit_stall_link_cycles` and `link_rx_fifo_stall_link_cycles` are
per-link sums across the two full-duplex directions, so either can grow by two
on one link edge. Wire bytes include padded beats in both directions. Per-link
busy ratio is exactly `(request busy beats + response busy beats) /
(2 * observed link cycles)`. Delivered bytes are OK demand bytes enqueued at
main; effective bandwidth is `delivered_payload_bytes /
measurement_interval_seconds`. `requests_issued` counts parent RequestV1
admissions after memory-ingress resequencing, while
`internal_bursts_issued` counts G04 DramCommand fires.
`main_reorder_wait_main_cycles` counts main edges where the expected live
ordinal has no response and at least one later response is resident.

Reset dominates every coincident ready/valid or credit handshake. The harness
asserts reset into every domain, waits for all-domain reset acknowledgement,
then increments the epoch and enables new main admission. Reset flushes
serializers, latency and credit-return pipes, CDC/packet FIFOs, credits,
resequencers, outstanding state, weight tokens, rational phase, and ordinal
state. No old return token can replenish a new-epoch credit. The harness
records every accepted old-epoch demand exactly once as canceled; later old
traffic only increments invalid counters.

RawEventV1 retains its 1.0.0 base shape. G05 columns are optional additive
contract fields for backward compatibility, but a resolved G05 run emits all
columns and its validator enforces the event-specific non-null map in
`raw_event.schema.json`. Rows describe a committed edge; occupancy and credit
are post-edge. `link_tx` is beat-granular, `link_rx` is packet-granular, and the
schema fixes their respective wire-byte meanings.

This is a deterministic packet-level RTL model. It does not claim physical
transceiver latency, signal integrity, board bandwidth, or hardware CRC rate.
