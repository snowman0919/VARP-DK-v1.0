#include "g10_workload.hpp"

#include <algorithm>
#include <limits>
#include <stdexcept>
#include <string>

namespace varp::g10 {
namespace {

constexpr std::uint32_t kRequestBytes = 128u;
constexpr std::uint32_t kTileN = 4u;

std::pair<std::uint32_t, std::uint32_t> dimensions(
    WorkloadKind kind) {
  switch (kind) {
    case WorkloadKind::kAttention:
      return {1024u, 1152u};
    case WorkloadKind::kLmHead:
      return {1152u, 4096u};
    case WorkloadKind::kMlp:
      return {1152u, 6912u};
  }
  throw std::invalid_argument("unknown G10 workload kind");
}

std::uint64_t align32(std::uint64_t value) {
  if (value > std::numeric_limits<std::uint64_t>::max() - 31u) {
    throw std::overflow_error("G10 workload alignment overflow");
  }
  return ((value + 31u) / 32u) * 32u;
}

}  // namespace

WorkloadKind parse_workload(std::string_view name) {
  if (name == "attention") {
    return WorkloadKind::kAttention;
  }
  if (name == "lm_head") {
    return WorkloadKind::kLmHead;
  }
  if (name == "mlp") {
    return WorkloadKind::kMlp;
  }
  throw std::invalid_argument("unknown G10 workload: " + std::string(name));
}

std::string_view workload_name(WorkloadKind kind) {
  switch (kind) {
    case WorkloadKind::kAttention:
      return "attention";
    case WorkloadKind::kLmHead:
      return "lm_head";
    case WorkloadKind::kMlp:
      return "mlp";
  }
  throw std::invalid_argument("unknown G10 workload kind");
}

ProjectionWorkload::ProjectionWorkload(
    WorkloadKind kind,
    std::uint32_t seed)
    : kind_(kind), seed_(seed) {
  if (seed_ != 7u && seed_ != 19u && seed_ != 43u) {
    throw std::invalid_argument("G10 seed must be 7, 19, or 43");
  }
  const auto [k, n] = dimensions(kind_);
  k_ = k;
  n_ = n;
  tile_count_ = (n_ + kTileN - 1u) / kTileN;
  tile_stride_bytes_ =
      align32(static_cast<std::uint64_t>(k_) * kTileN);
  address_limit_ =
      static_cast<std::uint64_t>(tile_count_) * tile_stride_bytes_;
  canonical_chunks_ = tile_chunks(0u);
  if (tile_chunks(tile_count_ - 1u) != canonical_chunks_) {
    throw std::logic_error(
        "locked G10 workloads require a uniform tile line count");
  }
  const auto requests =
      static_cast<std::uint64_t>(tile_count_) * canonical_chunks_;
  if (requests > kBackendRequestCapacity ||
      requests > std::numeric_limits<std::uint32_t>::max()) {
    throw std::overflow_error("G10 workload exceeds backend capacity");
  }
  request_count_ = static_cast<std::uint32_t>(requests);
}

void ProjectionWorkload::reset() {
  tile_ = 0u;
  chunk_ = 0u;
  request_id_ = 0u;
}

bool ProjectionWorkload::has_next() const {
  return request_id_ < request_count_;
}

varp::contract::Request ProjectionWorkload::next() {
  if (!has_next()) {
    throw std::out_of_range("G10 workload is exhausted");
  }
  const auto chunks = tile_chunks(tile_);
  const auto base =
      static_cast<std::uint64_t>(tile_) * tile_stride_bytes_;
  const auto address =
      base + static_cast<std::uint64_t>(chunk_) * kRequestBytes;
  const auto remaining =
      tile_bytes(tile_) - static_cast<std::uint64_t>(chunk_) * kRequestBytes;
  const auto length = static_cast<std::uint32_t>(
      std::min<std::uint64_t>(kRequestBytes, align32(remaining)));
  const varp::contract::Request result{
      request_id_,
      request_id_,
      address,
      length,
      tile_,
      0u,
      chunk_,
      chunks,
      0u,
      0u,
      static_cast<std::uint8_t>(chunk_ + 1u == chunks ? 1u : 0u),
      0u,
  };
  if (!varp::contract::valid(result)) {
    throw std::logic_error("generated G10 demand is not RequestV1-valid");
  }
  ++request_id_;
  ++chunk_;
  if (chunk_ == chunks) {
    ++tile_;
    chunk_ = 0u;
  }
  return result;
}

std::uint32_t ProjectionWorkload::seed() const { return seed_; }
std::uint32_t ProjectionWorkload::k() const { return k_; }
std::uint32_t ProjectionWorkload::n() const { return n_; }
std::uint32_t ProjectionWorkload::tile_count() const {
  return tile_count_;
}
std::uint16_t ProjectionWorkload::canonical_chunks() const {
  return canonical_chunks_;
}
std::uint32_t ProjectionWorkload::request_count() const {
  return request_count_;
}
std::uint64_t ProjectionWorkload::tile_stride_bytes() const {
  return tile_stride_bytes_;
}
std::uint64_t ProjectionWorkload::address_limit() const {
  return address_limit_;
}

std::uint64_t ProjectionWorkload::tile_bytes(std::uint32_t tile) const {
  if (tile >= tile_count_) {
    throw std::out_of_range("G10 tile index is out of range");
  }
  const auto first_column = tile * kTileN;
  const auto columns = std::min(kTileN, n_ - first_column);
  return static_cast<std::uint64_t>(k_) * columns;
}

std::uint16_t ProjectionWorkload::tile_chunks(
    std::uint32_t tile) const {
  const auto bytes = tile_bytes(tile);
  const auto chunks = (bytes + kRequestBytes - 1u) / kRequestBytes;
  if (chunks == 0u ||
      chunks > std::numeric_limits<std::uint16_t>::max()) {
    throw std::overflow_error("G10 tile chunks exceed RequestV1");
  }
  return static_cast<std::uint16_t>(chunks);
}

varp::contract::Request warmup_request() {
  const varp::contract::Request result{
      0x7fffffffu,
      0x7fffffffu,
      0u,
      128u,
      0u,
      0u,
      0u,
      1u,
      0u,
      0u,
      1u,
      0u,
  };
  if (!varp::contract::valid(result)) {
    throw std::logic_error("G10 warmup request is not RequestV1-valid");
  }
  return result;
}

}  // namespace varp::g10
