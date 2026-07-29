# G06 Verilator–DRAMsim3 co-simulation contract

Status: accepted for G06 implementation and contract 2.0.0

## Boundary and pinned model

G06 replaces only the fixed-latency test stub at
`G05AsyncLinkSystem.io.command/io.completion`. The main FPGA, packet-credit
links, CDC FIFOs, memory-FPGA pipeline, and response reorder remain RTL.
DRAM timing is provided by the pinned DRAMsim3 commit
`29817593b3389f1337235d63cac515024ab8fd6e`; its tracked checkout must be clean.
The adapter verifies the locked API and base DDR3 configuration hashes before
building or running.
Evidence records the actual loaded shared-library real path, SHA-256, ELF build
ID, compiler/CMake versions and flags, `CMD_TRACE=ON`/`-DCMD_TRACE`, and
THERMAL/ADDR_TRACE settings. A self-reported manifest is not sufficient: the
validator rebuilds and reruns from the clean pinned checkout.

The DDR3-1600 base profile is
`configs/DDR3_4Gb_x8_1600.ini`, SHA-256
`cf97f4dc11301d070e5f83a46a24d98fc63246eb791e80cb5ce20af6924f0d25`.
At runtime the public API must report `tCK=1.25 ns`, `bus_width=64`, and
`BL=8`. `GetQueueSize()` must report the INI transaction queue size 32; this
is distinct from the RTL memory queue depth 8 and the eight-entry command
queue for each of eight banks. The native transaction size is therefore 64 bytes and DDR3
`burst_cycle=BL/2=4`. Time is converted once to the exact integer
`1_250_000 fs`; repeated floating-point accumulation is prohibited.

The 1/2/4-channel matrix uses a run-local derived INI in which only
`system.channels` differs from the locked one-channel base profile. Both files,
both hashes, and a semantic diff are evidence inputs. Exactly one
`MemorySystem` is constructed from that derived INI, so its controller, final
JSON, and command-trace channel IDs are exactly `0..channels-1`. Composing
multiple one-channel instances is a different model and is rejected. The
derived file is not described as an upstream vendor profile.
The isolated output directory must already exist and be empty; DRAMsim3's
fallback to the current directory is a failed run.

## Address and burst translation

The resolved experiment geometry records physical device columns. G04 maps
128-byte internal bursts, whereas DRAMsim3 maps 64-byte native transactions.
The pinned INI's `channel_size=8192 MB` contains two 4096 MB ranks after
DRAMsim3 `CalculateSize`; contract 2.0.0 records runtime ranks=2 rather than
the pre-G06 nominal value 1. For the pinned x8 device and 64-bit rank
interface:

```text
page_bytes                  = device_columns * bus_width / 8
internal_columns_per_row    = page_bytes / 128 = 64
native_columns_per_row      = page_bytes / 64  = 128
```

G06 elaborates the G04 mapper with 64 internal-burst columns per row while
preserving runtime ranks=2, banks=8, and rows=65536 from the pinned physical
geometry in the resolved config. Both
geometries and the derivation are included in the case fingerprint.

At `DramCommand.fire`, the harness atomically snapshots every field. The G06
baseline inherits G05's read/fence boundary; a write command is an explicit
unsupported-configuration failure rather than a simulated success. Read
commands are split as:

```text
first_line         = floor(address_bytes / 64) * 64
native_count       = ceil(((address_bytes mod 64) + length_bytes) / 64)
logical_line(j)    = first_line + 64*j
useful_bytes(j)    =
  length([logical_line(j), logical_line(j)+64)
         intersect [address_bytes, address_bytes+length_bytes))
```

The final partial logical range still creates one 64-byte DRAMsim3
transaction. Starting from the command's mapped 128-byte coordinate,
`floor((address_bytes mod 128)/64)` selects its first native column. Native
index increments carry in the order column→bank→rank→row. The adapter packs
the resulting channel/rank/bank/row/native-column through the derived INI's
exact address bit positions, then decodes the result independently and rejects
any coordinate mismatch or overflow. Two adjacent unaligned G04 commands may
legitimately touch the same 64-byte native line; they remain distinct
transactions and identities.
Every packed DRAM address is 64-byte aligned; each decoded coordinate must be
within its field range and the packed address must remain below the derived
system capacity `channels * channel_size`. The channel field is part of the
packed system address, so the 2/4-channel limits are 16/32 GiB, not the
per-channel 8 GiB limit. DRAMsim3's masking is not treated as a range check.

```text
useful_bytes    = sum(DramCommand.length_bytes for reads)
scheduled_bytes = 64 * native_transactions
overfetch_bytes = scheduled_bytes - useful_bytes
```

A fence creates no DRAM transaction. It completes only after every earlier
native callback and blocks submission of later commands until its
`DramCompletion` is accepted.

## Callback identity and completion

The pinned callback returns only address; callback kind distinguishes read and
write. It returns no request ID, length, or user token. Each successful
`AddTransaction` therefore appends a complete identity to a FIFO keyed by
`(is_write, dram_address_bytes)`. A callback pops the oldest identity for the
exact key. Missing, mismatched, duplicated, or leftover identities are fatal.
This FIFO rule is required because same-address reads may be coalesced
internally while still producing one callback per accepted transaction.

One `DramCompletion` is produced after all unique native callbacks belonging
to one command arrive. It echoes
`(epoch, request_id, internal_burst_index, channel)` exactly, uses zero status,
flags, and error code on success, and remains stable under memory-side
backpressure. `request_data_tag` is the request-level FNV-1a-64 value over the
ASCII domain separator `VARP-G06-data-tag-v1`, little-endian epoch, and the
original 32-byte RequestV1; all internal bursts of a parent therefore carry
the same tag.

The pinned API's write callback and write-buffer-forwarded read callback are
transaction callbacks, not proof that physical DDR data transfer completed.
Those paths are outside the G06 baseline. G06 claims callback-level
closed-loop timing only.

## Integer-fs scheduler

One integer-femtosecond event scheduler owns the main, link, memory-FPGA, and
DRAM clocks.

- Rising edges occur at `phase_fs + n*period_fs`.
- All RTL clocks due at the same timestamp toggle and evaluate together.
- A command captured on a memory edge is eligible only at a strictly later
  DRAM edge.
- A DRAM callback becomes completion-FIFO-visible only at a strictly later
  memory edge.
- Each DRAM edge attempts at most one eligible transaction per channel, then
  calls `ClockTick()` exactly once.
- `dram_cycles` equals the number of `ClockTick()` calls and every final
  DRAMsim3 channel `num_cycles`.

Progress is a request, command, AddTransaction, callback, completion, terminal,
or consumption handshake. Clock ticks and rejected `WillAcceptTransaction`
probes are not progress. Outstanding work with no progress for the resolved
deadlock interval emits one terminal `deadlock` event and fails. Main-cycle and
per-native callback timeouts independently emit `timeout` and fail. Failure
evidence preserves all queues and outstanding identities; the harness never
synthesizes success.

Each case is a fresh process with fresh RTL and DRAMsim3 objects. `ResetStats`
does not reset DRAM queues, clocks, banks, refresh, or callback state and is
never presented as a clean model reset. A future mid-run epoch reset must
destroy and recreate the DRAMsim3 objects and every adapter side table.
At least one DRAM tick precedes final statistics, and every callback latency
and interarrival gap must remain below `2^31` DRAM ticks because the pinned
histogram API narrows those values to signed `int`.

## Conservation

For a successful drained run:

```text
native_created
  = sum(ceil(((command.address_bytes mod 64)
              + command.length_bytes) / 64)) for read commands
  = successful AddTransaction calls
  = callbacks

DramCommand.fire
  = DramCompletion.fire
  = unique (epoch, request_id, internal_burst_index)

per-channel AddTransaction = per-channel callbacks
main accepted = parent issued = parent completed = main terminal
all adapter queues, identity FIFOs, aggregators, and RTL occupancies = 0
```

Fences participate in command/completion conservation but not native
transaction conservation. Physical READ/WRITE command count may be lower than
callback count because the pinned model coalesces or forwards transactions.

RawEventV1 contract 2.0.0 adds native index/count, DRAM address, modeled
transaction bytes, operation/kind, and issue/callback serials. `burst_issued`,
`dram_accepted`, `dram_completed`, and completion `dequeued` rows must
reconstruct every equality above. Counters, metrics, processed tables, and the
report must exactly replay from raw rows plus preserved DRAMsim3 outputs.

## DRAM metrics

Final DRAMsim3 JSON and command traces are immutable evidence. G06 builds the
pinned source from a clean checkout with `CMD_TRACE=ON`, records the compile
definition and loaded library identity, and calls `PrintStats()` exactly once.
The final JSON must contain finite values and its channel set must be exactly
`0..channels-1`. The epoch file is optional because the pinned `PrintStats`
path cannot reliably finalize it before the first configured epoch.

```text
row_hits =
  num_read_row_hits + num_write_row_hits

row_misses =
  num_read_cmds + num_write_cmds - row_hits

row_hit_ratio =
  row_hits / (row_hits + row_misses)

read_data_interval =
  [read_issue_cycle + RL, read_issue_cycle + RL + burst_cycle)

write_data_interval =
  [write_issue_cycle + WL, write_issue_cycle + WL + burst_cycle)

channel_busy_ratio =
  length(union(data intervals intersected with the measured DRAM window))
  / measured DRAM cycles
```

Row metrics count issued DRAM transactions, not logical requests. The channel
busy ratio uses only data commands; ACT/PRE/REF are not data-bus busy cycles.
Overlapping data intervals on one DDR3 channel are rejected as corrupt trace
evidence. Command-trace token counts must exactly equal final JSON command
counters, and trace-replayed open-row hits must equal the JSON row-hit
counters. The reference profile fixes `RL=11`, `WL=8`, and `burst_cycle=4`.
The stock `average_bandwidth` and completed callback count are not substituted
for bus utilization. Undefined ratios are null and invalid with a reason.

RTL counters supply main/link/memory cycles, accepted/issued/completed counts,
occupancy, starvation, link wait, credit/fifo stall, and reorder wait.
Cross-event timestamps supply projection, adapter queue, and reorder latency.
No G06 metric is `physical_measured`.

## Gate tests and claim boundary

The gate includes:

1. pin/API/config/runtime-geometry probes;
2. aligned and 32-byte-offset 32/64/96/128-byte split and address round-trip
   tests;
3. duplicate-address FIFO identity and out-of-order command aggregation;
4. command and completion backpressure stability;
5. fence ordering, timeout, and deadlock failure preservation;
6. actual 1/2/4-channel closed-loop cases with traffic on every channel;
7. non-unity common-fs clock ratios and deterministic repeated output;
8. a drained waveform-off long run and an optional representative FST;
9. G04/G05 and full Python regressions;
10. independent raw-ledger, DRAM JSON, command-trace, checksum, and clean
    producer replay.

G06 may state that the pinned Verilator RTL and DRAMsim3 timing model operated
in a bounded closed loop and satisfied the recorded conservation properties.
It may not claim FPGA timing closure, PHY or board bandwidth, signal integrity,
power, thermal behavior, actual device performance, payload-data correctness,
or absence of deadlock outside the recorded finite runs.
