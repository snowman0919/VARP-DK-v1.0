#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <map>
#include <optional>
#include <set>
#include <string_view>
#include <vector>

namespace varp::g06 {

inline constexpr std::string_view kContractVersion = "2.0.0";
inline constexpr std::uint64_t kNativeBytes = 64u;
inline constexpr std::uint32_t kRequestAlignmentBytes = 32u;
inline constexpr std::uint32_t kMaxDramCommandBytes = 128u;
inline constexpr std::uint32_t kRanks = 2u;
inline constexpr std::uint32_t kBanks = 8u;
inline constexpr std::uint32_t kRows = 65536u;
inline constexpr std::uint32_t kNativeColumns = 128u;
inline constexpr std::uint32_t kG04Columns = 64u;
inline constexpr std::uint64_t kChannelCapacityBytes = 8192ull << 20u;

enum class Operation : std::uint8_t {
  kRead = 0u,
  kWrite = 1u,
  kFence = 2u,
};

struct CommandSnapshot {
  std::array<std::uint8_t, 32> request{};
  std::uint32_t epoch{};
  std::uint32_t request_id{};
  std::uint16_t internal_burst_index{};
  std::uint16_t internal_burst_count{1u};
  std::uint64_t address_bytes{};
  std::uint32_t length_bytes{};
  Operation operation{Operation::kRead};
  std::uint8_t traffic_class{};
  std::uint32_t channel{};
  std::uint32_t rank{};
  std::uint32_t bank{};
  std::uint32_t row{};
  std::uint32_t column{};
};

struct NativeLine {
  std::uint32_t index{};
  std::uint32_t count{};
  std::uint64_t logical_line_address_bytes{};
  std::uint32_t useful_offset_bytes{};
  std::uint32_t useful_bytes{};
};

struct DramCoordinate {
  std::uint32_t channel{};
  std::uint32_t rank{};
  std::uint32_t bank{};
  std::uint32_t row{};
  std::uint32_t native_column{};
};

bool operator==(const DramCoordinate& lhs, const DramCoordinate& rhs);
bool operator!=(const DramCoordinate& lhs, const DramCoordinate& rhs);

class DerivedGeometry {
 public:
  explicit DerivedGeometry(std::uint32_t channels);

  std::uint32_t channels() const;
  std::uint32_t channel_bits() const;
  std::uint64_t system_capacity_bytes() const;
  std::uint64_t lines_per_channel() const;

  DramCoordinate advance(
      const DramCoordinate& coordinate,
      std::uint64_t native_lines) const;
  std::uint64_t pack(const DramCoordinate& coordinate) const;
  DramCoordinate decode(std::uint64_t address_bytes) const;

 private:
  void validate(const DramCoordinate& coordinate) const;

  std::uint32_t channels_;
  std::uint32_t channel_bits_;
};

struct NativeTransaction {
  NativeLine line{};
  DramCoordinate coordinate{};
  std::uint64_t dram_address_bytes{};
  bool is_write{};
};

std::vector<NativeLine> split_native_lines(const CommandSnapshot& command);
std::vector<NativeTransaction> make_native_transactions(
    const CommandSnapshot& command,
    const DerivedGeometry& geometry);

struct NativeIdentity {
  std::uint32_t epoch{};
  std::uint32_t request_id{};
  std::uint16_t internal_burst_index{};
  std::uint32_t native_index{};
  std::uint32_t native_count{};
  std::uint32_t channel{};
  Operation operation{Operation::kRead};
  std::uint64_t logical_line_address_bytes{};
  std::uint64_t dram_address_bytes{};
  bool is_write{};
  std::uint64_t issue_serial{};
  std::uint64_t useful_address_bytes{};
  std::uint32_t useful_bytes{};
};

struct CallbackMatch {
  NativeIdentity identity{};
  std::uint64_t callback_serial{};
};

class CallbackIdentityTable {
 public:
  NativeIdentity enqueue(NativeIdentity identity);
  CallbackMatch callback(bool is_write, std::uint64_t dram_address_bytes);

  std::uint64_t accepted_count() const;
  std::uint64_t callback_count() const;
  std::size_t outstanding() const;
  bool conserved() const;
  void require_conserved() const;

 private:
  struct Key {
    bool is_write{};
    std::uint64_t dram_address_bytes{};

    bool operator<(const Key& other) const;
  };

  std::map<Key, std::deque<NativeIdentity>> pending_;
  std::uint64_t accepted_count_{};
  std::uint64_t callback_count_{};
  std::size_t outstanding_{};
};

struct CommandKey {
  std::uint32_t epoch{};
  std::uint32_t request_id{};
  std::uint16_t internal_burst_index{};

  bool operator<(const CommandKey& other) const;
  bool operator==(const CommandKey& other) const;
};

struct CommandCompletion {
  CommandKey key{};
  std::uint32_t channel{};
  std::uint32_t native_count{};
  std::uint64_t request_data_tag{};
  std::uint8_t status{};
  std::uint8_t flags{};
  std::uint8_t error_code{};
};

class CompletionAggregator {
 public:
  void begin(const CommandSnapshot& command, std::uint32_t native_count);
  std::optional<CommandCompletion> record(const NativeIdentity& identity);

  std::size_t pending_commands() const;
  std::uint64_t completed_commands() const;
  void require_drained() const;

 private:
  struct State {
    CommandSnapshot command{};
    std::uint32_t expected{};
    std::uint32_t received{};
    std::vector<bool> seen{};
  };

  std::map<CommandKey, State> pending_;
  std::set<CommandKey> completed_;
  std::uint64_t completed_count_{};
};

std::uint64_t fnv1a_request_tag(
    std::uint32_t epoch,
    const std::array<std::uint8_t, 32>& request);

}  // namespace varp::g06
