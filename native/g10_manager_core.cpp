#include "g10_manager_core.hpp"

#include "g10_adapter.hpp"

#include <limits>
#include <stdexcept>
#include <string>
#include <tuple>

namespace varp::g10 {
namespace {

bool same_request(
    const varp::contract::Request& lhs,
    const varp::contract::Request& rhs) {
  return varp::contract::pack(lhs) == varp::contract::pack(rhs);
}

}  // namespace

bool DrainState::quiescent_except_valid_prefetch() const {
  return request_queue_entries == 0u && link_fifo_entries == 0u &&
         reorder_entries == 0u && token_entries == 0u &&
         native_issue_entries == 0u && native_callbacks == 0u &&
         dram_pending == 0u && prefetch_inflight == 0u &&
         prefetch_waiters == 0u && credits_balanced;
}

bool DrainState::fully_drained() const {
  return quiescent_except_valid_prefetch() &&
         prefetch_valid_lines == 0u;
}

RunManagerCore::RunManagerCore(
    WorkloadKind workload,
    std::uint32_t seed,
    std::uint32_t max_in_flight)
    : workload_(workload, seed), max_in_flight_(max_in_flight) {
  if (max_in_flight_ == 0u ||
      max_in_flight_ > kBackendRequestCapacity) {
    throw std::invalid_argument(
        "G10 max_in_flight is outside backend capacity");
  }
}

void RunManagerCore::start() {
  require_phase(RunPhase::kCreated, "start");
  workload_.reset();
  phase_ = RunPhase::kWarmupOffering;
}

const std::optional<ScheduledRequest>& RunManagerCore::offer() {
  if (offered_) {
    return offered_;
  }
  if (outstanding_.size() >= max_in_flight_) {
    return offered_;
  }
  if (phase_ == RunPhase::kWarmupOffering) {
    offered_ = make_scheduled(0u, 0u, warmup_request());
  } else if (
      phase_ == RunPhase::kMeasurementOffering &&
      workload_.has_next()) {
    const auto request = workload_.next();
    offered_ =
        make_scheduled(1u, next_measured_ordinal_, request);
    ++next_measured_ordinal_;
    ++measured_offered_;
    if (!workload_.has_next()) {
      phase_ = RunPhase::kMeasurementDraining;
    }
  }
  return offered_;
}

void RunManagerCore::accept_offer(
    std::uint32_t epoch,
    std::uint32_t transport_ordinal,
    const varp::contract::Request& request) {
  if (!offered_) {
    throw std::logic_error("G10 accepted a request with no held offer");
  }
  const auto expected = *offered_;
  if (epoch != expected.epoch ||
      transport_ordinal != expected.transport_ordinal ||
      !same_request(request, expected.request)) {
    throw std::logic_error("G10 accepted request identity mismatch");
  }
  if (outstanding_.count(request.request_id) != 0u) {
    throw std::logic_error("G10 accepted duplicate live request ID");
  }
  outstanding_.emplace(
      request.request_id,
      Outstanding{
          epoch,
          transport_ordinal,
          request,
          expected.expected_data_tag,
      });
  offered_.reset();
  if (epoch == 0u) {
    require_phase(RunPhase::kWarmupOffering, "warmup accept");
    phase_ = RunPhase::kWarmupRunning;
  } else {
    if (phase_ != RunPhase::kMeasurementOffering &&
        phase_ != RunPhase::kMeasurementDraining) {
      throw std::logic_error(
          "G10 measured accept occurred outside measurement");
    }
    ++measured_accepted_;
    measured_payload_bytes_ += request.length_bytes;
  }
}

void RunManagerCore::terminal(
    std::uint32_t epoch,
    std::uint32_t transport_ordinal,
    const varp::contract::Response& response) {
  const auto found = outstanding_.find(response.request_id);
  if (found == outstanding_.end()) {
    throw std::logic_error("G10 terminal response has no live request");
  }
  const auto& expected = found->second;
  if (epoch != expected.epoch ||
      transport_ordinal != expected.ordinal ||
      response.sequence_id != expected.request.sequence_id ||
      response.address_bytes != expected.request.address_bytes ||
      response.length_bytes != expected.request.length_bytes ||
      response.data_tag != expected.expected_data_tag ||
      response.status != 0u ||
      response.flags != expected.request.flags ||
      response.error_code != 0u ||
      response.reserved != 0u ||
      !varp::contract::valid(response)) {
    throw std::logic_error("G10 terminal response semantics mismatch");
  }
  outstanding_.erase(found);
  if (epoch == 0u) {
    require_phase(RunPhase::kWarmupRunning, "warmup terminal");
    if (!outstanding_.empty() || offered_) {
      throw std::logic_error("G10 warmup did not terminalize alone");
    }
    phase_ = RunPhase::kWarmupBoundary;
  } else {
    if (phase_ != RunPhase::kMeasurementOffering &&
        phase_ != RunPhase::kMeasurementDraining) {
      throw std::logic_error(
          "G10 measured terminal occurred outside measurement");
    }
    ++measured_terminal_;
    if (phase_ == RunPhase::kMeasurementDraining &&
        outstanding_.empty() && !offered_) {
      phase_ = RunPhase::kMeasurementQuiescent;
    }
  }
}

void RunManagerCore::confirm_warmup_boundary(
    const DrainState& state,
    DramBaseline baseline) {
  require_phase(RunPhase::kWarmupBoundary, "warmup boundary");
  if (!state.fully_drained()) {
    throw std::logic_error("G10 warmup boundary is not fully drained");
  }
  if (baseline.dram_cycle == 0u ||
      baseline.cumulative_counters.empty()) {
    throw std::logic_error("G10 warmup DRAM baseline is incomplete");
  }
  warmup_baseline_ = std::move(baseline);
  next_measured_ordinal_ = 0u;
  phase_ = RunPhase::kMeasurementOffering;
}

void RunManagerCore::confirm_measurement_quiescent(
    const DrainState& state) {
  require_phase(
      RunPhase::kMeasurementQuiescent,
      "measurement quiescent");
  if (!state.quiescent_except_valid_prefetch()) {
    throw std::logic_error(
        "G10 measurement backend is not quiescent before drain");
  }
  if (measured_offered_ != workload_.request_count() ||
      measured_accepted_ != workload_.request_count() ||
      measured_terminal_ != workload_.request_count() ||
      !outstanding_.empty() || offered_) {
    throw std::logic_error("G10 measured demand conservation failed");
  }
  phase_ = RunPhase::kPrefetchDraining;
}

void RunManagerCore::confirm_prefetch_drained(
    const DrainState& state) {
  require_phase(RunPhase::kPrefetchDraining, "prefetch drained");
  if (!state.fully_drained()) {
    throw std::logic_error("G10 final prefetch drain is incomplete");
  }
  phase_ = RunPhase::kComplete;
}

RunPhase RunManagerCore::phase() const { return phase_; }

bool RunManagerCore::prefetch_drain_requested() const {
  return phase_ == RunPhase::kPrefetchDraining;
}

std::size_t RunManagerCore::outstanding() const {
  return outstanding_.size();
}

std::uint32_t RunManagerCore::measured_offered() const {
  return measured_offered_;
}

std::uint32_t RunManagerCore::measured_accepted() const {
  return measured_accepted_;
}

std::uint32_t RunManagerCore::measured_terminal() const {
  return measured_terminal_;
}

std::uint64_t RunManagerCore::measured_payload_bytes() const {
  return measured_payload_bytes_;
}

const std::optional<DramBaseline>& RunManagerCore::warmup_baseline() const {
  return warmup_baseline_;
}

void RunManagerCore::require_phase(
    RunPhase expected,
    const char* operation) const {
  if (phase_ != expected) {
    throw std::logic_error(
        std::string("G10 invalid phase for ") + operation);
  }
}

ScheduledRequest RunManagerCore::make_scheduled(
    std::uint32_t epoch,
    std::uint32_t ordinal,
    const varp::contract::Request& request) const {
  if (!varp::contract::valid(request)) {
    throw std::logic_error("G10 scheduled an invalid RequestV1");
  }
  return ScheduledRequest{
      epoch,
      ordinal,
      request,
      expected_payload_tag(
          workload_.seed(),
          request.address_bytes,
          request.length_bytes),
  };
}

}  // namespace varp::g10
