#include "g10_adapter.hpp"

#include <cstdint>
#include <iostream>
#include <stdexcept>
#include <vector>

namespace {

varp::g06::NativeIdentity identity(
    std::uint64_t address,
    std::uint32_t native_index = 0u,
    std::uint32_t native_count = 1u) {
  varp::g06::NativeIdentity result{};
  result.epoch = 1u;
  result.request_id = native_index + 1u;
  result.internal_burst_index = 0u;
  result.native_index = native_index;
  result.native_count = native_count;
  result.channel = 0u;
  result.operation = varp::g06::Operation::kRead;
  result.logical_line_address_bytes = address;
  result.dram_address_bytes = address;
  result.is_write = false;
  result.useful_address_bytes = address;
  result.useful_bytes = 64u;
  return result;
}

template <typename Function>
void require_throws(Function function, const char* message) {
  try {
    function();
  } catch (const std::exception&) {
    return;
  }
  throw std::runtime_error(message);
}

}  // namespace

int main() {
  try {
    varp::g10::OrderedCallbackTable table;
    const auto first = table.enqueue(identity(0x1000u));
    const auto second = table.enqueue(identity(0x2000u));
    const auto third = table.enqueue(identity(0x3000u));
    if (first.issue_serial != 0u || second.issue_serial != 1u ||
        third.issue_serial != 2u) {
      throw std::runtime_error("native transaction IDs are not contiguous");
    }

    require_throws(
        [&table]() { table.capture(false, 0x3000u); },
        "callback outside a DRAM edge was accepted");
    table.begin_edge(11u);
    table.capture(false, 0x3000u);
    table.capture(false, 0x1000u);
    table.capture(false, 0x2000u);
    const auto callbacks = table.release_edge();
    if (callbacks.size() != 3u) {
      throw std::runtime_error("same-edge callback batch size mismatch");
    }
    for (std::uint64_t index = 0u; index < callbacks.size(); ++index) {
      if (callbacks[index].identity.issue_serial != index ||
          callbacks[index].callback_serial != index) {
        throw std::runtime_error(
            "same-edge callbacks were not ordered by transaction ID");
      }
    }

    const auto fourth = table.enqueue(identity(0x4000u));
    table.begin_edge(12u);
    table.capture(false, 0x4000u);
    const auto next = table.release_edge();
    if (fourth.issue_serial != 3u || next.size() != 1u ||
        next[0].callback_serial != 3u) {
      throw std::runtime_error("cross-edge callback serial is not contiguous");
    }
    table.require_conserved();

    varp::g10::OrderedCallbackTable duplicate_address_table;
    const auto duplicate_first =
        duplicate_address_table.enqueue(identity(0x6000u));
    const auto duplicate_second =
        duplicate_address_table.enqueue(identity(0x6000u));
    duplicate_address_table.begin_edge(21u);
    duplicate_address_table.capture(false, 0x6000u);
    duplicate_address_table.capture(false, 0x6000u);
    const auto duplicate_callbacks =
        duplicate_address_table.release_edge();
    if (duplicate_callbacks.size() != 2u ||
        duplicate_callbacks[0].identity.issue_serial !=
            duplicate_first.issue_serial ||
        duplicate_callbacks[1].identity.issue_serial !=
            duplicate_second.issue_serial) {
      throw std::runtime_error(
          "same-address callback identity did not preserve issue FIFO");
    }
    duplicate_address_table.require_conserved();

    require_throws(
        [&table]() { table.begin_edge(12u); },
        "non-increasing DRAM edge was accepted");
    table.begin_edge(13u);
    require_throws(
        [&table]() { table.capture(false, 0x5000u); },
        "unknown callback was accepted");
    static_cast<void>(table.release_edge());
    require_throws(
        []() {
          varp::g10::expected_payload_tag(7u, 0u, 0u);
        },
        "invalid payload length was accepted");
    require_throws(
        []() {
          varp::g10::canonical_future_flags(32u, 32u);
        },
        "out-of-range future burst was accepted");

    if (varp::g10::expected_payload_tag(7u, 0u, 128u) !=
            0xce60e940c1b31da5ull ||
        varp::g10::expected_payload_tag(19u, 4096u, 128u) !=
            0x1362f091a1f09ea5ull ||
        varp::g10::expected_payload_tag(43u, 8192u, 64u) !=
            0x0697e73248cf7de5ull) {
      throw std::runtime_error("G07 expected-payload tag KAT mismatch");
    }
    if (varp::g10::canonical_future_flags(30u, 32u) != 0u ||
        varp::g10::canonical_future_flags(31u, 32u) != 1u ||
        varp::g10::canonical_future_flags(35u, 36u) != 1u) {
      throw std::runtime_error("canonical future-demand flags mismatch");
    }

    std::cout
        << "G10_ADAPTER_TEST PASS callback_order=transaction_id "
        << "payload_tag_kats=3 future_flag_kats=3\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "G10_ADAPTER_TEST FAIL: " << error.what() << '\n';
    return 1;
  }
}
