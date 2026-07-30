#pragma once

#include "g06_adapter.hpp"

#include <cstddef>
#include <cstdint>
#include <deque>
#include <map>
#include <optional>
#include <vector>

namespace varp::g10 {

struct OrderedCallback {
  varp::g06::NativeIdentity identity{};
  std::uint64_t callback_serial{};
};

/**
 * Binds address-only DRAMsim3 callbacks back to accepted native identities.
 *
 * issue_serial is the G10 native_transaction_id. Callbacks captured during one
 * DRAM edge are released in ascending native_transaction_id order, independent
 * of read/write callback invocation order inside DRAMsim3::ClockTick().
 */
class OrderedCallbackTable {
 public:
  varp::g06::NativeIdentity enqueue(
      varp::g06::NativeIdentity identity);
  void begin_edge(std::uint64_t dram_cycle);
  void capture(bool is_write, std::uint64_t dram_address_bytes);
  std::vector<OrderedCallback> release_edge();

  std::uint64_t accepted_count() const;
  std::uint64_t callback_count() const;
  std::size_t outstanding() const;
  std::size_t captured() const;
  bool conserved() const;
  void require_conserved() const;

 private:
  struct Key {
    bool is_write{};
    std::uint64_t dram_address_bytes{};

    bool operator<(const Key& other) const;
  };

  std::map<Key, std::deque<varp::g06::NativeIdentity>> pending_;
  std::vector<varp::g06::NativeIdentity> captured_;
  std::uint64_t accepted_count_{};
  std::uint64_t callback_count_{};
  std::size_t outstanding_{};
  std::optional<std::uint64_t> last_edge_;
  bool edge_open_{};
};

std::uint64_t expected_payload_tag(
    std::uint32_t seed,
    std::uint64_t address_bytes,
    std::uint32_t length_bytes);

std::uint8_t canonical_future_flags(
    std::uint16_t burst_index,
    std::uint16_t canonical_chunks);

}  // namespace varp::g10
