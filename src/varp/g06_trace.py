"""Independent DRAMsim3 final-statistics and command-trace validation."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence


READ_TOKENS = frozenset({"read", "read_p"})
WRITE_TOKENS = frozenset({"write", "write_p"})
DATA_TOKENS = READ_TOKENS | WRITE_TOKENS
COMMAND_TOKENS = DATA_TOKENS | {
    "activate",
    "precharge",
    "refresh_bank",
    "refresh",
    "self_refresh_enter",
    "self_refresh_exit",
}
REQUIRED_COUNTERS = (
    "num_cycles",
    "num_read_cmds",
    "num_write_cmds",
    "num_act_cmds",
    "num_pre_cmds",
    "num_ref_cmds",
    "num_refb_cmds",
    "num_srefe_cmds",
    "num_srefx_cmds",
    "num_read_row_hits",
    "num_write_row_hits",
)
TRACE_COUNTER_TOKENS = {
    "num_read_cmds": READ_TOKENS,
    "num_write_cmds": WRITE_TOKENS,
    "num_act_cmds": frozenset({"activate"}),
    "num_pre_cmds": frozenset({"precharge"}),
    "num_ref_cmds": frozenset({"refresh"}),
    "num_refb_cmds": frozenset({"refresh_bank"}),
    "num_srefe_cmds": frozenset({"self_refresh_enter"}),
    "num_srefx_cmds": frozenset({"self_refresh_exit"}),
}


class TraceEvidenceError(ValueError):
    """Raised when DRAMsim3 evidence is malformed or contradictory."""


@dataclass(frozen=True)
class CommandTraceRecord:
    cycle: int
    command: str
    channel: int
    rank: int
    bankgroup: int
    bank: int
    row: int
    column: int
    line_number: int


@dataclass(frozen=True)
class ChannelTraceMetrics:
    channel: int
    num_cycles: int
    read_commands: int
    write_commands: int
    row_hits: int
    row_misses: int
    row_hit_ratio: float | None
    busy_cycles: int
    busy_ratio: float


def _reject_constant(value: str) -> None:
    raise TraceEvidenceError(f"non-finite JSON constant {value}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TraceEvidenceError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _validate_finite_tree(value: Any, location: str) -> None:
    # DRAMsim3 serializes undefined averages/histograms as JSON null when a
    # command class has no samples (writes in the read-only G06 baseline).
    if value is None:
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TraceEvidenceError(f"{location}: JSON key is not text")
            _validate_finite_tree(item, f"{location}.{key}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_finite_tree(item, f"{location}[{index}]")
        return
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise TraceEvidenceError(
            f"{location}: expected a finite numeric JSON leaf"
        )


def _counter(stats: Mapping[str, Any], name: str, channel: int) -> int:
    value = stats.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TraceEvidenceError(
            f"channel {channel}: {name} must be a nonnegative integer"
        )
    return value


def validate_final_stats(
    payload: Any,
    channels: int,
) -> dict[int, Mapping[str, Any]]:
    """Validate DRAMsim3 final JSON and return integer-indexed channels."""

    if channels not in {1, 2, 4}:
        raise TraceEvidenceError("resolved channels must be one, two, or four")
    if not isinstance(payload, Mapping):
        raise TraceEvidenceError("DRAMsim3 final JSON must be an object")
    expected = {str(channel) for channel in range(channels)}
    observed = set(payload)
    if observed != expected:
        raise TraceEvidenceError(
            "DRAMsim3 final JSON channels differ: "
            f"expected={sorted(expected)}, "
            f"observed={sorted(repr(key) for key in observed)}"
        )

    result: dict[int, Mapping[str, Any]] = {}
    for channel in range(channels):
        value = payload[str(channel)]
        if not isinstance(value, Mapping):
            raise TraceEvidenceError(
                f"channel {channel}: statistics must be an object"
            )
        _validate_finite_tree(value, f"channel[{channel}]")
        if value.get("channel") != channel:
            raise TraceEvidenceError(
                f"channel {channel}: embedded channel identity differs"
            )
        for name in REQUIRED_COUNTERS:
            _counter(value, name, channel)
        if _counter(value, "num_cycles", channel) == 0:
            raise TraceEvidenceError(
                f"channel {channel}: num_cycles must be positive"
            )
        result[channel] = value
    return result


def load_final_stats(
    path: str | Path,
    channels: int,
) -> dict[int, Mapping[str, Any]]:
    """Load final JSON while rejecting duplicate keys and NaN/Infinity."""

    try:
        payload = json.loads(
            Path(path).read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (OSError, json.JSONDecodeError) as error:
        raise TraceEvidenceError(
            f"cannot load DRAMsim3 final JSON: {error}"
        ) from error
    return validate_final_stats(payload, channels)


def _parse_hex_or_decimal(value: str, *, line_number: int) -> int:
    try:
        return int(value, 0)
    except ValueError:
        try:
            return int(value, 10)
        except ValueError as error:
            raise TraceEvidenceError(
                f"trace line {line_number}: invalid integer {value!r}"
            ) from error


def parse_command_trace(
    text: str,
    *,
    expected_channel: int | None = None,
) -> tuple[CommandTraceRecord, ...]:
    """Parse one ``<prefix>ch_Ncmd.trace`` file."""

    records: list[CommandTraceRecord] = []
    previous_cycle = -1
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip():
            continue
        fields = raw_line.split()
        if len(fields) != 8:
            raise TraceEvidenceError(
                f"trace line {line_number}: expected eight fields"
            )
        try:
            cycle = int(fields[0], 10)
            channel = int(fields[2], 10)
            rank = int(fields[3], 10)
            bankgroup = int(fields[4], 10)
            bank = int(fields[5], 10)
        except ValueError as error:
            raise TraceEvidenceError(
                f"trace line {line_number}: invalid decimal field"
            ) from error
        command = fields[1]
        row = _parse_hex_or_decimal(fields[6], line_number=line_number)
        column = _parse_hex_or_decimal(fields[7], line_number=line_number)
        if cycle < 0 or cycle <= previous_cycle:
            raise TraceEvidenceError(
                f"trace line {line_number}: cycles must strictly increase"
            )
        if command not in COMMAND_TOKENS:
            raise TraceEvidenceError(
                f"trace line {line_number}: unknown command {command!r}"
            )
        if expected_channel is not None:
            if expected_channel < 0:
                raise TraceEvidenceError("expected channel must be nonnegative")
            addressless = {
                "refresh",
                "refresh_bank",
                "self_refresh_enter",
                "self_refresh_exit",
            }
            valid_channels = (
                {-1, expected_channel}
                if command == "precharge"
                else {-1}
                if command in addressless
                else {expected_channel}
            )
            if channel not in valid_channels:
                raise TraceEvidenceError(
                    f"trace line {line_number}: command channel differs "
                    f"from trace file channel {expected_channel}"
                )
        records.append(
            CommandTraceRecord(
                cycle=cycle,
                command=command,
                channel=channel,
                rank=rank,
                bankgroup=bankgroup,
                bank=bank,
                row=row,
                column=column,
                line_number=line_number,
            )
        )
        previous_cycle = cycle
    return tuple(records)


def load_command_trace(
    path: str | Path,
    *,
    expected_channel: int | None = None,
) -> tuple[CommandTraceRecord, ...]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as error:
        raise TraceEvidenceError(
            f"cannot load command trace: {error}"
        ) from error
    return parse_command_trace(text, expected_channel=expected_channel)


def _validate_bank_address(
    record: CommandTraceRecord,
    expected_channel: int,
) -> tuple[int, int, int]:
    if (
        record.channel != expected_channel
        or record.rank not in {0, 1}
        or record.bankgroup != 0
        or not 0 <= record.bank < 8
        or not 0 <= record.row < 65536
        or not 0 <= record.column < 128
    ):
        raise TraceEvidenceError(
            f"trace line {record.line_number}: coordinate outside "
            "reference DDR3 geometry"
        )
    return record.rank, record.bankgroup, record.bank


def _validate_record_sequence(
    records: Sequence[CommandTraceRecord],
    *,
    channel: int,
) -> None:
    previous_cycle = -1
    addressless = {
        "refresh",
        "refresh_bank",
        "self_refresh_enter",
        "self_refresh_exit",
    }
    for record in records:
        if record.command not in COMMAND_TOKENS:
            raise TraceEvidenceError(
                f"trace line {record.line_number}: unknown command"
            )
        if record.cycle < 0 or record.cycle <= previous_cycle:
            raise TraceEvidenceError(
                f"trace line {record.line_number}: cycles must "
                "strictly increase"
            )
        valid_channels = (
            {-1, channel}
            if record.command == "precharge"
            else {-1}
            if record.command in addressless
            else {channel}
        )
        if record.channel not in valid_channels:
            raise TraceEvidenceError(
                f"trace line {record.line_number}: command channel differs "
                f"from trace file channel {channel}"
            )
        previous_cycle = record.cycle


def _replay_row_hits(
    records: Sequence[CommandTraceRecord],
    *,
    channel: int,
    measurement_start_cycle: int,
    measurement_end_cycle: int,
) -> tuple[int, int]:
    # Values are (open row, prior plain READ/WRITE count in this activation).
    banks: dict[tuple[int, int, int], tuple[int, int]] = {}
    read_hits = 0
    write_hits = 0
    for record in records:
        measured = measurement_start_cycle <= record.cycle < (
            measurement_end_cycle
        )
        if record.command == "activate":
            key = _validate_bank_address(record, channel)
            if key in banks:
                raise TraceEvidenceError(
                    f"trace line {record.line_number}: ACT on open bank"
                )
            banks[key] = (record.row, 0)
        elif record.command == "precharge":
            if record.channel == -1:
                if (
                    record.rank not in {0, 1}
                    or record.bankgroup != 0
                    or record.bank != 0
                    or record.row != -1
                    or record.column != -1
                ):
                    raise TraceEvidenceError(
                        f"trace line {record.line_number}: invalid PRE-all"
                    )
                opened = [
                    key for key in banks if key[0] == record.rank
                ]
                if not opened:
                    raise TraceEvidenceError(
                        f"trace line {record.line_number}: PRE-all on "
                        "closed rank"
                    )
                for key in opened:
                    del banks[key]
            else:
                key = _validate_bank_address(record, channel)
                if key not in banks:
                    raise TraceEvidenceError(
                        f"trace line {record.line_number}: PRE on closed bank"
                    )
                del banks[key]
        elif record.command in DATA_TOKENS:
            key = _validate_bank_address(record, channel)
            state = banks.get(key)
            if state is None or state[0] != record.row:
                raise TraceEvidenceError(
                    f"trace line {record.line_number}: data command is not "
                    "to the open row"
                )
            is_hit = state[1] != 0
            if measured and is_hit:
                if record.command in READ_TOKENS:
                    read_hits += 1
                else:
                    write_hits += 1
            if record.command.endswith("_p"):
                del banks[key]
            else:
                banks[key] = (state[0], state[1] + 1)
        elif record.command == "refresh":
            if (
                record.rank not in {0, 1}
                or record.bankgroup != -1
                or record.bank != -1
                or record.row != -1
                or record.column != -1
            ):
                raise TraceEvidenceError(
                    f"trace line {record.line_number}: invalid refresh rank"
                )
            if any(key[0] == record.rank for key in banks):
                raise TraceEvidenceError(
                    f"trace line {record.line_number}: REF with open bank"
                )
        elif record.command == "refresh_bank":
            if (
                record.rank not in {0, 1}
                or record.bankgroup != 0
                or not 0 <= record.bank < 8
                or record.row != -1
                or record.column != -1
            ):
                raise TraceEvidenceError(
                    f"trace line {record.line_number}: invalid REFb address"
                )
            key = (record.rank, record.bankgroup, record.bank)
            if key in banks:
                raise TraceEvidenceError(
                    f"trace line {record.line_number}: REFb on open bank"
                )
        elif record.command == "self_refresh_enter":
            if (
                record.rank not in {0, 1}
                or record.bankgroup != -1
                or record.bank != -1
                or record.row != -1
                or record.column != -1
                or any(key[0] == record.rank for key in banks)
            ):
                raise TraceEvidenceError(
                    f"trace line {record.line_number}: invalid SREF entry"
                )
        elif record.command == "self_refresh_exit":
            if (
                record.rank not in {0, 1}
                or record.bankgroup != -1
                or record.bank != -1
                or record.row != -1
                or record.column != -1
            ):
                raise TraceEvidenceError(
                    f"trace line {record.line_number}: invalid SREF exit"
                )
    return read_hits, write_hits


def validate_channel_trace(
    stats: Mapping[str, Any],
    records: Sequence[CommandTraceRecord],
    *,
    channel: int,
    measurement_start_cycle: int = 0,
    measurement_end_cycle: int | None = None,
    read_latency: int = 11,
    write_latency: int = 8,
    burst_cycle: int = 4,
) -> ChannelTraceMetrics:
    """Cross-check one channel and derive clipped data-bus utilization."""

    if stats.get("channel") != channel:
        raise TraceEvidenceError(
            f"channel {channel}: embedded channel identity differs"
        )
    for name in REQUIRED_COUNTERS:
        _counter(stats, name, channel)
    num_cycles = _counter(stats, "num_cycles", channel)
    if measurement_start_cycle < 0:
        raise TraceEvidenceError("measurement start must be nonnegative")
    if measurement_end_cycle is None:
        measurement_end_cycle = measurement_start_cycle + num_cycles
    if (
        measurement_end_cycle <= measurement_start_cycle
        or measurement_end_cycle - measurement_start_cycle != num_cycles
    ):
        raise TraceEvidenceError(
            f"channel {channel}: measurement window differs from num_cycles"
        )
    if read_latency < 0 or write_latency < 0 or burst_cycle <= 0:
        raise TraceEvidenceError("invalid DDR data interval parameters")
    _validate_record_sequence(records, channel=channel)
    if any(record.cycle >= measurement_end_cycle for record in records):
        raise TraceEvidenceError(
            f"channel {channel}: trace command occurs after final DRAM cycle"
        )

    measured = [
        record
        for record in records
        if measurement_start_cycle
        <= record.cycle
        < measurement_end_cycle
    ]
    measured_counts = {
        name: sum(record.command in tokens for record in measured)
        for name, tokens in TRACE_COUNTER_TOKENS.items()
    }
    for name, observed in measured_counts.items():
        if observed != _counter(stats, name, channel):
            raise TraceEvidenceError(
                f"channel {channel}: {name} trace count differs "
                "from final JSON"
            )
    read_commands = measured_counts["num_read_cmds"]
    write_commands = measured_counts["num_write_cmds"]

    replayed_read_hits, replayed_write_hits = _replay_row_hits(
        records,
        channel=channel,
        measurement_start_cycle=measurement_start_cycle,
        measurement_end_cycle=measurement_end_cycle,
    )
    if replayed_read_hits != _counter(
        stats, "num_read_row_hits", channel
    ):
        raise TraceEvidenceError(
            f"channel {channel}: replayed read row hits differ from final JSON"
        )
    if replayed_write_hits != _counter(
        stats, "num_write_row_hits", channel
    ):
        raise TraceEvidenceError(
            f"channel {channel}: replayed write row hits differ from final JSON"
        )

    intervals: list[tuple[int, int, CommandTraceRecord]] = []
    for record in records:
        if record.command not in DATA_TOKENS:
            continue
        latency = (
            read_latency
            if record.command in READ_TOKENS
            else write_latency
        )
        interval_start = record.cycle + latency
        interval_end = interval_start + burst_cycle
        clipped_start = max(interval_start, measurement_start_cycle)
        clipped_end = min(interval_end, measurement_end_cycle)
        if clipped_start < clipped_end:
            intervals.append((clipped_start, clipped_end, record))
    intervals.sort(key=lambda item: (item[0], item[1]))
    busy_cycles = 0
    previous_end = measurement_start_cycle
    previous_record: CommandTraceRecord | None = None
    for start, end, record in intervals:
        if previous_record is not None and start < previous_end:
            raise TraceEvidenceError(
                f"channel {channel}: overlapping data intervals at trace "
                f"lines {previous_record.line_number} and "
                f"{record.line_number}"
            )
        busy_cycles += end - start
        previous_end = end
        previous_record = record
    if busy_cycles > num_cycles:
        raise TraceEvidenceError(
            f"channel {channel}: busy cycles exceed measurement window"
        )

    row_hits = replayed_read_hits + replayed_write_hits
    total_commands = read_commands + write_commands
    if row_hits > total_commands:
        raise TraceEvidenceError(
            f"channel {channel}: row hits exceed data commands"
        )
    row_misses = total_commands - row_hits
    row_hit_ratio = (
        None if total_commands == 0 else row_hits / total_commands
    )
    return ChannelTraceMetrics(
        channel=channel,
        num_cycles=num_cycles,
        read_commands=read_commands,
        write_commands=write_commands,
        row_hits=row_hits,
        row_misses=row_misses,
        row_hit_ratio=row_hit_ratio,
        busy_cycles=busy_cycles,
        busy_ratio=busy_cycles / num_cycles,
    )


def validate_dram_evidence(
    final_stats: Any,
    traces: Mapping[int, Sequence[CommandTraceRecord]],
    *,
    channels: int,
    measurement_start_cycle: int = 0,
    measurement_end_cycle: int | None = None,
) -> dict[int, ChannelTraceMetrics]:
    """Validate the complete derived-N-channel final JSON/trace set."""

    expected_channels = set(range(channels))
    if (
        isinstance(final_stats, Mapping)
        and set(final_stats) == expected_channels
    ):
        # Accept the normalized output of load_final_stats without weakening
        # validate_final_stats's requirement that raw JSON uses string keys.
        stats = validate_final_stats(
            {
                str(channel): final_stats[channel]
                for channel in expected_channels
            },
            channels,
        )
    else:
        stats = validate_final_stats(final_stats, channels)
    if set(traces) != expected_channels:
        raise TraceEvidenceError(
            "command trace channels differ from resolved channel matrix"
        )
    cycle_counts = {
        _counter(stats[channel], "num_cycles", channel)
        for channel in expected_channels
    }
    if len(cycle_counts) != 1:
        raise TraceEvidenceError("final JSON channels disagree on num_cycles")
    return {
        channel: validate_channel_trace(
            stats[channel],
            traces[channel],
            channel=channel,
            measurement_start_cycle=measurement_start_cycle,
            measurement_end_cycle=measurement_end_cycle,
        )
        for channel in range(channels)
    }
