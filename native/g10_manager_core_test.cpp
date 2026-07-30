#include "g10_manager_core.hpp"

#include <cstdint>
#include <iostream>
#include <stdexcept>

namespace {

varp::contract::Response successful_response(
    const varp::g10::ScheduledRequest& scheduled) {
  return varp::contract::Response{
      scheduled.request.request_id,
      scheduled.request.sequence_id,
      scheduled.request.address_bytes,
      scheduled.request.length_bytes,
      scheduled.expected_data_tag,
      0u,
      0u,
      scheduled.request.flags,
      0u,
      0u,
  };
}

varp::g10::DrainState drained() {
  return varp::g10::DrainState{};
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
    varp::g10::RunManagerCore manager(
        varp::g10::WorkloadKind::kAttention, 7u, 16u);
    manager.start();
    const auto warmup = *manager.offer();
    if (warmup.epoch != 0u || warmup.transport_ordinal != 0u ||
        warmup.request.request_id != 0x7fffffffu) {
      throw std::runtime_error("G10 manager warmup offer mismatch");
    }
    manager.accept_offer(
        warmup.epoch, warmup.transport_ordinal, warmup.request);
    manager.terminal(
        warmup.epoch,
        warmup.transport_ordinal,
        successful_response(warmup));
    require_throws(
        [&manager]() {
          auto not_drained = drained();
          not_drained.dram_pending = 1u;
          manager.confirm_warmup_boundary(
              not_drained, {10u, {1u, 2u}});
        },
        "non-drained warmup boundary was accepted");
    manager.confirm_warmup_boundary(
        drained(), {10u, {1u, 2u, 3u}});

    std::uint32_t expected_id = 0u;
    while (manager.measured_terminal() < 9216u) {
      const auto& maybe = manager.offer();
      if (!maybe) {
        throw std::runtime_error("G10 manager failed to offer demand");
      }
      const auto scheduled = *maybe;
      if (scheduled.epoch != 1u ||
          scheduled.transport_ordinal != expected_id ||
          scheduled.request.request_id != expected_id) {
        throw std::runtime_error(
            "G10 measured request/ordinal did not restart at zero");
      }
      manager.accept_offer(
          scheduled.epoch,
          scheduled.transport_ordinal,
          scheduled.request);
      manager.terminal(
          scheduled.epoch,
          scheduled.transport_ordinal,
          successful_response(scheduled));
      ++expected_id;
    }
    if (manager.phase() !=
            varp::g10::RunPhase::kMeasurementQuiescent ||
        manager.measured_offered() != 9216u ||
        manager.measured_accepted() != 9216u ||
        manager.measured_terminal() != 9216u ||
        manager.measured_payload_bytes() != 9216u * 128u) {
      throw std::runtime_error("G10 measured conservation mismatch");
    }
    auto before_prefetch_drain = drained();
    before_prefetch_drain.prefetch_valid_lines = 2u;
    manager.confirm_measurement_quiescent(before_prefetch_drain);
    if (!manager.prefetch_drain_requested()) {
      throw std::runtime_error("G10 prefetch drain was not requested");
    }
    require_throws(
        [&manager, &before_prefetch_drain]() {
          manager.confirm_prefetch_drained(before_prefetch_drain);
        },
        "G10 accepted a drain with live prefetch lines");
    manager.confirm_prefetch_drained(drained());
    if (manager.phase() != varp::g10::RunPhase::kComplete) {
      throw std::runtime_error("G10 manager did not complete");
    }

    varp::g10::RunManagerCore negative(
        varp::g10::WorkloadKind::kAttention, 19u, 1u);
    negative.start();
    const auto held = *negative.offer();
    require_throws(
        [&negative, &held]() {
          negative.accept_offer(1u, 0u, held.request);
        },
        "wrong warmup epoch was accepted");
    negative.accept_offer(
        held.epoch, held.transport_ordinal, held.request);
    auto corrupt = successful_response(held);
    ++corrupt.data_tag;
    require_throws(
        [&negative, &held, &corrupt]() {
          negative.terminal(
              held.epoch, held.transport_ordinal, corrupt);
        },
        "corrupt warmup tag was accepted");
    negative.terminal(
        held.epoch,
        held.transport_ordinal,
        successful_response(held));
    require_throws(
        [&negative, &held]() {
          negative.terminal(
              held.epoch,
              held.transport_ordinal,
              successful_response(held));
        },
        "duplicate terminal response was accepted");

    require_throws(
        []() {
          varp::g10::RunManagerCore invalid(
              varp::g10::WorkloadKind::kAttention, 7u, 0u);
          static_cast<void>(invalid);
        },
        "zero max-in-flight was accepted");

    std::cout
        << "G10_MANAGER_CORE_TEST PASS warmup=1 measured=9216 "
        << "epochs=0,1 drain=conserved\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "G10_MANAGER_CORE_TEST FAIL: " << error.what() << '\n';
    return 1;
  }
}
