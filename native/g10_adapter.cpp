#include "g10_adapter.hpp"

#include <algorithm>
#include <limits>
#include <stdexcept>
#include <tuple>

namespace varp::g10 {
namespace {

constexpr std::uint64_t kFnvOffsetBasis = 0xcbf29ce484222325ull;
constexpr std::uint64_t kFnvPrime = 0x100000001b3ull;
constexpr std::uint64_t kPayloadStep = 0x9e3779b1ull;

bool is_transaction(varp::g06::Operation operation) {
  return operation == varp::g06::Operation::kRead ||
         operation == varp::g06::Operation::kWrite;
}

}  // namespace

bool OrderedCallbackTable::Key::operator<(const Key& other) const {
  return std::tie(is_write, dram_address_bytes) <
         std::tie(other.is_write, other.dram_address_bytes);
}

varp::g06::NativeIdentity OrderedCallbackTable::enqueue(
    varp::g06::NativeIdentity identity) {
  if (identity.dram_address_bytes % varp::g06::kNativeBytes != 0u) {
    throw std::invalid_argument("G10 native address is not aligned");
  }
  if (identity.native_count == 0u ||
      identity.native_index >= identity.native_count) {
    throw std::invalid_argument("G10 native index is invalid");
  }
  if (!is_transaction(identity.operation) ||
      identity.is_write !=
          (identity.operation == varp::g06::Operation::kWrite)) {
    throw std::invalid_argument(
        "G10 native operation and callback kind differ");
  }
  if (accepted_count_ == std::numeric_limits<std::uint64_t>::max()) {
    throw std::overflow_error("G10 native transaction ID overflow");
  }
  identity.issue_serial = accepted_count_;
  pending_[Key{identity.is_write, identity.dram_address_bytes}].push_back(
      identity);
  ++accepted_count_;
  ++outstanding_;
  return identity;
}

void OrderedCallbackTable::capture(
    bool is_write,
    std::uint64_t dram_address_bytes) {
  if (!edge_open_) {
    throw std::logic_error("G10 callback was captured outside a DRAM edge");
  }
  const Key key{is_write, dram_address_bytes};
  const auto found = pending_.find(key);
  if (found == pending_.end() || found->second.empty()) {
    throw std::logic_error(
        "G10 callback has no matching accepted native identity");
  }
  captured_.push_back(found->second.front());
  found->second.pop_front();
  if (found->second.empty()) {
    pending_.erase(found);
  }
}

void OrderedCallbackTable::begin_edge(std::uint64_t dram_cycle) {
  if (edge_open_ || !captured_.empty()) {
    throw std::logic_error("G10 callback edge is already open");
  }
  if (last_edge_ && dram_cycle <= *last_edge_) {
    throw std::logic_error("G10 DRAM callback edges are not increasing");
  }
  last_edge_ = dram_cycle;
  edge_open_ = true;
}

std::vector<OrderedCallback> OrderedCallbackTable::release_edge() {
  if (!edge_open_) {
    throw std::logic_error("G10 callback release has no open DRAM edge");
  }
  std::sort(
      captured_.begin(),
      captured_.end(),
      [](const auto& lhs, const auto& rhs) {
        return lhs.issue_serial < rhs.issue_serial;
      });
  std::vector<OrderedCallback> result;
  result.reserve(captured_.size());
  for (const auto& identity : captured_) {
    if (callback_count_ == std::numeric_limits<std::uint64_t>::max()) {
      throw std::overflow_error("G10 callback serial overflow");
    }
    result.push_back(OrderedCallback{identity, callback_count_});
    ++callback_count_;
    --outstanding_;
  }
  captured_.clear();
  edge_open_ = false;
  return result;
}

std::uint64_t OrderedCallbackTable::accepted_count() const {
  return accepted_count_;
}

std::uint64_t OrderedCallbackTable::callback_count() const {
  return callback_count_;
}

std::size_t OrderedCallbackTable::outstanding() const {
  return outstanding_;
}

std::size_t OrderedCallbackTable::captured() const {
  return captured_.size();
}

bool OrderedCallbackTable::conserved() const {
  return accepted_count_ == callback_count_ && outstanding_ == 0u &&
         pending_.empty() && captured_.empty() && !edge_open_;
}

void OrderedCallbackTable::require_conserved() const {
  if (!conserved()) {
    throw std::logic_error(
        "G10 native identities and ordered callbacks do not conserve");
  }
}

std::uint64_t expected_payload_tag(
    std::uint32_t seed,
    std::uint64_t address_bytes,
    std::uint32_t length_bytes) {
  if (length_bytes < varp::g06::kRequestAlignmentBytes ||
      length_bytes > varp::g06::kMaxDramCommandBytes ||
      length_bytes % varp::g06::kRequestAlignmentBytes != 0u) {
    throw std::invalid_argument(
        "G10 payload length must be a supported 32-byte multiple");
  }
  std::uint64_t result = kFnvOffsetBasis;
  for (std::uint32_t offset = 0u; offset < length_bytes; ++offset) {
    const auto byte = static_cast<std::uint8_t>(
        static_cast<std::uint64_t>(seed) + address_bytes +
        static_cast<std::uint64_t>(offset) * kPayloadStep);
    result = (result ^ byte) * kFnvPrime;
  }
  return result;
}

std::uint8_t canonical_future_flags(
    std::uint16_t burst_index,
    std::uint16_t canonical_chunks) {
  if (canonical_chunks == 0u || burst_index >= canonical_chunks) {
    throw std::invalid_argument(
        "G10 canonical burst identity is outside the workload tile");
  }
  return static_cast<std::uint8_t>(
      burst_index + 1u == canonical_chunks ? 1u : 0u);
}

}  // namespace varp::g10
