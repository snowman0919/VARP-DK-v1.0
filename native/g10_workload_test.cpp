#include "g10_adapter.hpp"
#include "g10_workload.hpp"

#include <array>
#include <cstdint>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>

namespace {

std::string hex(const varp::contract::PackedRecord& record) {
  std::ostringstream stream;
  stream << std::hex << std::setfill('0');
  for (const auto byte : record) {
    stream << std::setw(2) << static_cast<unsigned>(byte);
  }
  return stream.str();
}

struct Kat {
  varp::g10::WorkloadKind kind;
  std::uint32_t tiles;
  std::uint16_t chunks;
  std::uint32_t requests;
  std::uint64_t address_limit;
  const char* first;
  const char* last;
};

}  // namespace

int main() {
  try {
    constexpr std::array<Kat, 3> kats{{
        {
            varp::g10::WorkloadKind::kAttention,
            288u,
            32u,
            9216u,
            1'179'648u,
            "0000000000000000000000000000000080000000000000000000000020000000",
            "ff230000ff23000080ff110000000000800000001f01000000001f0020001000",
        },
        {
            varp::g10::WorkloadKind::kLmHead,
            1024u,
            36u,
            36864u,
            4'718'592u,
            "0000000000000000000000000000000080000000000000000000000024000000",
            "ff8f0000ff8f000080ff47000000000080000000ff0300000000230024001000",
        },
        {
            varp::g10::WorkloadKind::kMlp,
            1728u,
            36u,
            62208u,
            7'962'624u,
            "0000000000000000000000000000000080000000000000000000000024000000",
            "fff20000fff20000807f79000000000080000000bf0600000000230024001000",
        },
    }};

    for (const auto& kat : kats) {
      varp::g10::ProjectionWorkload workload(kat.kind, 7u);
      if (workload.tile_count() != kat.tiles ||
          workload.canonical_chunks() != kat.chunks ||
          workload.request_count() != kat.requests ||
          workload.address_limit() != kat.address_limit) {
        throw std::runtime_error("G10 workload count KAT mismatch");
      }
      const auto first = workload.next();
      varp::contract::Request last = first;
      std::uint32_t seen = 1u;
      while (workload.has_next()) {
        last = workload.next();
        ++seen;
      }
      if (seen != kat.requests ||
          hex(varp::contract::pack(first)) != kat.first ||
          hex(varp::contract::pack(last)) != kat.last) {
        throw std::runtime_error("G10 packed request KAT mismatch");
      }
      if (last.address_bytes + last.length_bytes !=
              workload.address_limit() ||
          last.flags != 1u) {
        throw std::runtime_error("G10 workload terminal boundary mismatch");
      }
      try {
        static_cast<void>(workload.next());
        throw std::runtime_error("exhausted G10 workload produced a request");
      } catch (const std::out_of_range&) {
      }
      workload.reset();
      if (workload.next().request_id != 0u) {
        throw std::runtime_error("G10 workload reset did not restart IDs");
      }
    }

    const auto warmup = varp::g10::warmup_request();
    if (hex(varp::contract::pack(warmup)) !=
            "ffffff7fffffff7f000000000000000080000000000000000000000001001000" ||
        varp::g10::expected_payload_tag(
            7u, warmup.address_bytes, warmup.length_bytes) !=
            0xce60e940c1b31da5ull) {
      throw std::runtime_error("G10 warmup KAT mismatch");
    }
    if (varp::g10::kBackendRequestCapacity < 65'536u) {
      throw std::runtime_error("G10 backend request capacity is too small");
    }
    try {
      static_cast<void>(varp::g10::parse_workload("unknown"));
      throw std::runtime_error("unknown G10 workload was accepted");
    } catch (const std::invalid_argument&) {
    }
    for (const auto seed : {19u, 43u}) {
      varp::g10::ProjectionWorkload workload(
          varp::g10::WorkloadKind::kAttention, seed);
      if (workload.seed() != seed || workload.next().request_id != 0u) {
        throw std::runtime_error("locked G10 seed was not retained");
      }
    }
    try {
      varp::g10::ProjectionWorkload invalid(
          varp::g10::WorkloadKind::kAttention, 0u);
      static_cast<void>(invalid);
      throw std::runtime_error("unlocked G10 seed was accepted");
    } catch (const std::invalid_argument&) {
    }

    std::cout
        << "G10_WORKLOAD_TEST PASS requests=9216,36864,62208 "
        << "backend_capacity=" << varp::g10::kBackendRequestCapacity
        << " warmup=exact\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "G10_WORKLOAD_TEST FAIL: " << error.what() << '\n';
    return 1;
  }
}
