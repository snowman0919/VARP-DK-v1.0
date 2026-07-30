#pragma once

#include "generated/varp_contract.hpp"

#include <cstdint>
#include <string_view>

namespace varp::g10 {

inline constexpr std::uint32_t kBackendRequestCapacity = 1'000'000u;
static_assert(kBackendRequestCapacity >= 65'536u);

enum class WorkloadKind {
  kAttention,
  kLmHead,
  kMlp,
};

WorkloadKind parse_workload(std::string_view name);
std::string_view workload_name(WorkloadKind kind);

class ProjectionWorkload {
 public:
  ProjectionWorkload(WorkloadKind kind, std::uint32_t seed);

  void reset();
  bool has_next() const;
  varp::contract::Request next();

  std::uint32_t seed() const;
  std::uint32_t k() const;
  std::uint32_t n() const;
  std::uint32_t tile_count() const;
  std::uint16_t canonical_chunks() const;
  std::uint32_t request_count() const;
  std::uint64_t tile_stride_bytes() const;
  std::uint64_t address_limit() const;

 private:
  std::uint64_t tile_bytes(std::uint32_t tile) const;
  std::uint16_t tile_chunks(std::uint32_t tile) const;

  WorkloadKind kind_;
  std::uint32_t seed_;
  std::uint32_t k_;
  std::uint32_t n_;
  std::uint32_t tile_count_;
  std::uint16_t canonical_chunks_;
  std::uint32_t request_count_;
  std::uint64_t tile_stride_bytes_;
  std::uint64_t address_limit_;
  std::uint32_t tile_{};
  std::uint16_t chunk_{};
  std::uint32_t request_id_{};
};

varp::contract::Request warmup_request();

}  // namespace varp::g10
