# Chip-link and main-side consumer

G05 models a packetized, full-duplex link between the main FPGA and the G04
memory FPGA. `RequestV1` travels toward memory; `ResponseV1` and an abstract
payload length travel back. The G04 `DramCommand`/`DramCompletion` interface
stays local to memory and is connected to a fixed-latency test stub until G06.

The RTL source is
`hw/src/main/scala/varp/link/ChipLink.scala`. It contains:

- a main requester with an atomic outstanding-table reservation and a
  contiguous, nonwrapping transport ordinal;
- one, two, or four whole-packet striped links at 32, 64, 128, or 256 bits;
- packet-entry credits, fixed propagation latency, receiver FIFOs, and delayed
  credit return;
- explicit asynchronous endpoint FIFOs for independent main, link, and memory
  clocks;
- memory-ingress and main-response resequencers;
- deterministic request/response CRC-error selection and canonical terminal
  reconstruction;
- a weight-token FIFO and exact rational-rate NPU consumer;
- interval, wait, wire-byte, busy-beat, reorder, FIFO, and starvation
  counters.

`G05AsyncLinkSystem` is the integration boundary carried into G06. The
requester/reorder/consumer run on the main clock, the packet links run on the
link clock, and the G04 pipeline runs on the memory-FPGA clock. The bounded
integration test drives those domains at distinct 10/14/22 simulation
periods; `G05LinkSystem` is retained only for compact same-clock CRC fixtures.

The authoritative edge and packet semantics are frozen in
`docs/decisions/G05_link_transport_contract.md`.

## Verification and evidence

Run the bounded RTL suite:

```bash
make g05-rtl
```

Create and validate clean-room evidence:

```bash
make g05 G05_RUN_ID=g05-chip-link
make validate-g05 G05_RUN_ID=g05-chip-link
```

The sweep table is produced by nineteen actual Verilator simulations: twelve
cover the Cartesian product of link counts `[1, 2, 4]` and widths
`[32, 64, 128, 256]`, four vary fixed latency, and three vary FIFO/credit
depth. A wider fixed-latency/FIFO elaboration matrix is also checked. Reported
cycle counts are model cycles, not physical link latency or board bandwidth.
The representative integration run also emits an edge-derived raw ledger for
accepted requests, every link beat, complete packet arrival, credit
debit/return, reorder insert/release, and consumer byte transfer. Replay
validation checks timestamp order and reconciles the ledger with RTL counters.
