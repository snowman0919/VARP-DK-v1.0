#include "g06_adapter.hpp"

#include <algorithm>
#include <limits>
#include <stdexcept>
#include <tuple>

namespace varp::g06 {
namespace {

constexpr std::uint64_t kFnvOffsetBasis = 0xcbf29ce484222325ull;
constexpr std::uint64_t kFnvPrime = 0x100000001b3ull;
constexpr std::string_view kTagDomain = "VARP-G06-data-tag-v1";

std::uint64_t fnv1a_byte(std::uint64_t value, std::uint8_t byte) {
  return (value ^ static_cast<std::uint64_t>(byte)) * kFnvPrime;
}

bool is_transaction(Operation operation) {
  return operation == Operation::kRead || operation == Operation::kWrite;
}

CommandKey command_key(const CommandSnapshot& command) {
  return CommandKey{
      command.epoch,
      command.request_id,
      command.internal_burst_index,
  };
}

CommandKey command_key(const NativeIdentity& identity) {
  return CommandKey{
      identity.epoch,
      identity.request_id,
      identity.internal_burst_index,
  };
}

}  // namespace

bool operator==(const DramCoordinate& lhs, const DramCoordinate& rhs) {
  return std::tie(
             lhs.channel,
             lhs.rank,
             lhs.bank,
             lhs.row,
             lhs.native_column) ==
         std::tie(
             rhs.channel,
             rhs.rank,
             rhs.bank,
             rhs.row,
             rhs.native_column);
}

bool operator!=(const DramCoordinate& lhs, const DramCoordinate& rhs) {
  return !(lhs == rhs);
}

DerivedGeometry::DerivedGeometry(std::uint32_t channels)
    : channels_(channels), channel_bits_(0u) {
  if (channels_ != 1u && channels_ != 2u && channels_ != 4u) {
    throw std::invalid_argument("G06 channels must be one, two, or four");
  }
  if (channels_ == 2u) {
    channel_bits_ = 1u;
  } else if (channels_ == 4u) {
    channel_bits_ = 2u;
  }
}

std::uint32_t DerivedGeometry::channels() const { return channels_; }

std::uint32_t DerivedGeometry::channel_bits() const {
  return channel_bits_;
}

std::uint64_t DerivedGeometry::system_capacity_bytes() const {
  return static_cast<std::uint64_t>(channels_) * kChannelCapacityBytes;
}

std::uint64_t DerivedGeometry::lines_per_channel() const {
  return static_cast<std::uint64_t>(kRows) * kRanks * kBanks *
         kNativeColumns;
}

void DerivedGeometry::validate(const DramCoordinate& coordinate) const {
  if (coordinate.channel >= channels_ || coordinate.rank >= kRanks ||
      coordinate.bank >= kBanks || coordinate.row >= kRows ||
      coordinate.native_column >= kNativeColumns) {
    throw std::out_of_range("DRAM coordinate is outside derived geometry");
  }
}

DramCoordinate DerivedGeometry::advance(
    const DramCoordinate& coordinate,
    std::uint64_t native_lines) const {
  validate(coordinate);
  const std::uint64_t flat =
      (((static_cast<std::uint64_t>(coordinate.row) * kRanks +
         coordinate.rank) *
            kBanks +
        coordinate.bank) *
           kNativeColumns +
       coordinate.native_column);
  const auto capacity = lines_per_channel();
  if (native_lines >= capacity || flat > capacity - 1u - native_lines) {
    throw std::overflow_error("native coordinate carry exceeds channel");
  }

  std::uint64_t remaining = flat + native_lines;
  DramCoordinate result{};
  result.channel = coordinate.channel;
  result.native_column =
      static_cast<std::uint32_t>(remaining % kNativeColumns);
  remaining /= kNativeColumns;
  result.bank = static_cast<std::uint32_t>(remaining % kBanks);
  remaining /= kBanks;
  result.rank = static_cast<std::uint32_t>(remaining % kRanks);
  remaining /= kRanks;
  result.row = static_cast<std::uint32_t>(remaining);
  validate(result);
  return result;
}

std::uint64_t DerivedGeometry::pack(
    const DramCoordinate& coordinate) const {
  validate(coordinate);
  constexpr std::uint32_t column_position = 0u;
  constexpr std::uint32_t bank_position = 7u;
  constexpr std::uint32_t rank_position = 10u;
  constexpr std::uint32_t channel_position = 11u;
  const std::uint32_t row_position = channel_position + channel_bits_;

  const std::uint64_t line =
      (static_cast<std::uint64_t>(coordinate.native_column)
       << column_position) |
      (static_cast<std::uint64_t>(coordinate.bank) << bank_position) |
      (static_cast<std::uint64_t>(coordinate.rank) << rank_position) |
      (static_cast<std::uint64_t>(coordinate.channel)
       << channel_position) |
      (static_cast<std::uint64_t>(coordinate.row) << row_position);
  const std::uint64_t address = line * kNativeBytes;
  if (address >= system_capacity_bytes()) {
    throw std::overflow_error("packed address exceeds derived system");
  }
  return address;
}

DramCoordinate DerivedGeometry::decode(std::uint64_t address_bytes) const {
  if (address_bytes % kNativeBytes != 0u) {
    throw std::invalid_argument("DRAM address must be 64-byte aligned");
  }
  if (address_bytes >= system_capacity_bytes()) {
    throw std::out_of_range("DRAM address exceeds derived system");
  }

  const std::uint64_t line = address_bytes / kNativeBytes;
  const std::uint64_t channel_mask =
      channel_bits_ == 0u ? 0u : (std::uint64_t{1u} << channel_bits_) - 1u;
  DramCoordinate result{};
  result.native_column = static_cast<std::uint32_t>(line & 0x7fu);
  result.bank = static_cast<std::uint32_t>((line >> 7u) & 0x7u);
  result.rank = static_cast<std::uint32_t>((line >> 10u) & 0x1u);
  result.channel =
      static_cast<std::uint32_t>((line >> 11u) & channel_mask);
  result.row =
      static_cast<std::uint32_t>(line >> (11u + channel_bits_));
  validate(result);
  return result;
}

std::vector<NativeLine> split_native_lines(
    const CommandSnapshot& command) {
  if (command.operation == Operation::kFence) {
    return {};
  }
  if (!is_transaction(command.operation)) {
    throw std::invalid_argument("unknown G06 operation");
  }
  if (command.address_bytes % kRequestAlignmentBytes != 0u) {
    throw std::invalid_argument("command address must be 32-byte aligned");
  }
  if (command.length_bytes < kRequestAlignmentBytes ||
      command.length_bytes > kMaxDramCommandBytes ||
      command.length_bytes % kRequestAlignmentBytes != 0u) {
    throw std::invalid_argument(
        "command length must be a supported 32-byte multiple");
  }
  const std::uint64_t length = command.length_bytes;
  if (command.address_bytes >
      std::numeric_limits<std::uint64_t>::max() - (length - 1u)) {
    throw std::overflow_error("command byte range overflows u64");
  }

  const std::uint64_t last_byte = command.address_bytes + length - 1u;
  const std::uint64_t first_line =
      command.address_bytes & ~(kNativeBytes - 1u);
  const std::uint64_t last_line = last_byte & ~(kNativeBytes - 1u);
  const std::uint64_t count64 =
      (last_line - first_line) / kNativeBytes + 1u;
  if (count64 > std::numeric_limits<std::uint32_t>::max()) {
    throw std::overflow_error("native line count exceeds u32");
  }
  const auto count = static_cast<std::uint32_t>(count64);

  std::vector<NativeLine> result;
  result.reserve(count);
  for (std::uint32_t index = 0u; index < count; ++index) {
    const std::uint64_t line =
        first_line + static_cast<std::uint64_t>(index) * kNativeBytes;
    const std::uint64_t useful_first =
        std::max(line, command.address_bytes);
    const std::uint64_t useful_last =
        std::min(line + kNativeBytes - 1u, last_byte);
    result.push_back(NativeLine{
        index,
        count,
        line,
        static_cast<std::uint32_t>(useful_first - line),
        static_cast<std::uint32_t>(useful_last - useful_first + 1u),
    });
  }
  return result;
}

std::vector<NativeTransaction> make_native_transactions(
    const CommandSnapshot& command,
    const DerivedGeometry& geometry) {
  const auto lines = split_native_lines(command);
  if (lines.empty()) {
    return {};
  }
  if (command.internal_burst_count == 0u ||
      command.internal_burst_index >= command.internal_burst_count) {
    throw std::invalid_argument("invalid G04 internal burst identity");
  }
  if (command.column >= kG04Columns) {
    throw std::out_of_range("G04 column exceeds 128-byte geometry");
  }

  const std::uint64_t first_line_offset =
      (command.address_bytes % 128u) / 64u;
  const DramCoordinate base{
      command.channel,
      command.rank,
      command.bank,
      command.row,
      command.column * 2u,
  };

  std::vector<NativeTransaction> result;
  result.reserve(lines.size());
  for (const auto& line : lines) {
    const auto coordinate =
        geometry.advance(base, first_line_offset + line.index);
    const auto address = geometry.pack(coordinate);
    if (geometry.decode(address) != coordinate) {
      throw std::logic_error("packed DRAM address failed round trip");
    }
    result.push_back(NativeTransaction{
        line,
        coordinate,
        address,
        command.operation == Operation::kWrite,
    });
  }
  return result;
}

bool CallbackIdentityTable::Key::operator<(const Key& other) const {
  return std::tie(is_write, dram_address_bytes) <
         std::tie(other.is_write, other.dram_address_bytes);
}

NativeIdentity CallbackIdentityTable::enqueue(NativeIdentity identity) {
  if (identity.dram_address_bytes % kNativeBytes != 0u) {
    throw std::invalid_argument("identity DRAM address is not aligned");
  }
  if (identity.native_count == 0u ||
      identity.native_index >= identity.native_count) {
    throw std::invalid_argument("identity native index is invalid");
  }
  if (identity.is_write != (identity.operation == Operation::kWrite) ||
      !is_transaction(identity.operation)) {
    throw std::invalid_argument("identity operation and callback kind differ");
  }
  if (accepted_count_ == std::numeric_limits<std::uint64_t>::max()) {
    throw std::overflow_error("issue serial overflow");
  }
  identity.issue_serial = accepted_count_;
  pending_[Key{identity.is_write, identity.dram_address_bytes}].push_back(
      identity);
  ++accepted_count_;
  ++outstanding_;
  return identity;
}

CallbackMatch CallbackIdentityTable::callback(
    bool is_write,
    std::uint64_t dram_address_bytes) {
  const Key key{is_write, dram_address_bytes};
  const auto found = pending_.find(key);
  if (found == pending_.end() || found->second.empty()) {
    throw std::logic_error("callback has no matching accepted identity");
  }
  if (callback_count_ == std::numeric_limits<std::uint64_t>::max()) {
    throw std::overflow_error("callback serial overflow");
  }
  auto identity = found->second.front();
  found->second.pop_front();
  if (found->second.empty()) {
    pending_.erase(found);
  }
  const auto serial = callback_count_;
  ++callback_count_;
  --outstanding_;
  return CallbackMatch{identity, serial};
}

std::uint64_t CallbackIdentityTable::accepted_count() const {
  return accepted_count_;
}

std::uint64_t CallbackIdentityTable::callback_count() const {
  return callback_count_;
}

std::size_t CallbackIdentityTable::outstanding() const {
  return outstanding_;
}

bool CallbackIdentityTable::conserved() const {
  return accepted_count_ == callback_count_ && outstanding_ == 0u &&
         pending_.empty();
}

void CallbackIdentityTable::require_conserved() const {
  if (!conserved()) {
    throw std::logic_error("accepted identities and callbacks do not conserve");
  }
}

bool CommandKey::operator<(const CommandKey& other) const {
  return std::tie(epoch, request_id, internal_burst_index) <
         std::tie(other.epoch, other.request_id, other.internal_burst_index);
}

bool CommandKey::operator==(const CommandKey& other) const {
  return std::tie(epoch, request_id, internal_burst_index) ==
         std::tie(other.epoch, other.request_id, other.internal_burst_index);
}

void CompletionAggregator::begin(
    const CommandSnapshot& command,
    std::uint32_t native_count) {
  if (!is_transaction(command.operation) || native_count == 0u) {
    throw std::invalid_argument(
        "transaction aggregation requires at least one native line");
  }
  const auto key = command_key(command);
  if (pending_.count(key) != 0u || completed_.count(key) != 0u) {
    throw std::logic_error("command aggregation already exists");
  }
  pending_.emplace(
      key,
      State{
          command,
          native_count,
          0u,
          std::vector<bool>(native_count, false),
      });
}

std::optional<CommandCompletion> CompletionAggregator::record(
    const NativeIdentity& identity) {
  const auto key = command_key(identity);
  const auto found = pending_.find(key);
  if (found == pending_.end()) {
    if (completed_.count(key) != 0u) {
      throw std::logic_error("duplicate callback for completed command");
    }
    throw std::logic_error("callback is missing command aggregation");
  }

  auto& state = found->second;
  if (identity.operation != state.command.operation ||
      identity.channel != state.command.channel ||
      identity.native_count != state.expected ||
      identity.native_index >= state.expected) {
    throw std::logic_error("callback identity disagrees with aggregation");
  }
  if (state.seen[identity.native_index]) {
    throw std::logic_error("duplicate native callback in aggregation");
  }
  state.seen[identity.native_index] = true;
  ++state.received;
  if (state.received != state.expected) {
    return std::nullopt;
  }

  const CommandCompletion completion{
      key,
      state.command.channel,
      state.expected,
      fnv1a_request_tag(state.command.epoch, state.command.request),
      0u,
      0u,
      0u,
  };
  pending_.erase(found);
  completed_.insert(key);
  ++completed_count_;
  return completion;
}

std::size_t CompletionAggregator::pending_commands() const {
  return pending_.size();
}

std::uint64_t CompletionAggregator::completed_commands() const {
  return completed_count_;
}

void CompletionAggregator::require_drained() const {
  if (!pending_.empty()) {
    throw std::logic_error("command aggregation has missing callbacks");
  }
}

std::uint64_t fnv1a_request_tag(
    std::uint32_t epoch,
    const std::array<std::uint8_t, 32>& request) {
  std::uint64_t value = kFnvOffsetBasis;
  for (const char item : kTagDomain) {
    value = fnv1a_byte(value, static_cast<std::uint8_t>(item));
  }
  for (std::uint32_t byte = 0u; byte < 4u; ++byte) {
    value = fnv1a_byte(
        value,
        static_cast<std::uint8_t>((epoch >> (byte * 8u)) & 0xffu));
  }
  for (const auto byte : request) {
    value = fnv1a_byte(value, byte);
  }
  return value;
}

}  // namespace varp::g06
