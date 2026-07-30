#pragma once

#include "g10_workload.hpp"

#include <cstddef>
#include <cstdint>
#include <map>
#include <optional>
#include <vector>

namespace varp::g10 {

enum class RunPhase {
  kCreated,
  kWarmupOffering,
  kWarmupRunning,
  kWarmupBoundary,
  kMeasurementOffering,
  kMeasurementDraining,
  kMeasurementQuiescent,
  kPrefetchDraining,
  kComplete,
};

struct ScheduledRequest {
  std::uint32_t epoch{};
  std::uint32_t transport_ordinal{};
  varp::contract::Request request{};
  std::uint64_t expected_data_tag{};
};

struct DrainState {
  std::uint64_t request_queue_entries{};
  std::uint64_t link_fifo_entries{};
  std::uint64_t reorder_entries{};
  std::uint64_t token_entries{};
  std::uint64_t native_issue_entries{};
  std::uint64_t native_callbacks{};
  std::uint64_t dram_pending{};
  std::uint64_t prefetch_inflight{};
  std::uint64_t prefetch_waiters{};
  std::uint64_t prefetch_valid_lines{};
  bool credits_balanced{true};

  bool quiescent_except_valid_prefetch() const;
  bool fully_drained() const;
};

struct DramBaseline {
  std::uint64_t dram_cycle{};
  std::vector<std::uint64_t> cumulative_counters;
};

class RunManagerCore {
 public:
  RunManagerCore(
      WorkloadKind workload,
      std::uint32_t seed,
      std::uint32_t max_in_flight);

  void start();
  const std::optional<ScheduledRequest>& offer();
  void accept_offer(
      std::uint32_t epoch,
      std::uint32_t transport_ordinal,
      const varp::contract::Request& request);
  void terminal(
      std::uint32_t epoch,
      std::uint32_t transport_ordinal,
      const varp::contract::Response& response);

  void confirm_warmup_boundary(
      const DrainState& state,
      DramBaseline baseline);
  void confirm_measurement_quiescent(const DrainState& state);
  void confirm_prefetch_drained(const DrainState& state);

  RunPhase phase() const;
  bool prefetch_drain_requested() const;
  std::size_t outstanding() const;
  std::uint32_t measured_offered() const;
  std::uint32_t measured_accepted() const;
  std::uint32_t measured_terminal() const;
  std::uint64_t measured_payload_bytes() const;
  const std::optional<DramBaseline>& warmup_baseline() const;

 private:
  void require_phase(RunPhase expected, const char* operation) const;
  ScheduledRequest make_scheduled(
      std::uint32_t epoch,
      std::uint32_t ordinal,
      const varp::contract::Request& request) const;

  struct Outstanding {
    std::uint32_t epoch{};
    std::uint32_t ordinal{};
    varp::contract::Request request{};
    std::uint64_t expected_data_tag{};
  };

  ProjectionWorkload workload_;
  std::uint32_t max_in_flight_;
  RunPhase phase_{RunPhase::kCreated};
  std::optional<ScheduledRequest> offered_;
  std::map<std::uint32_t, Outstanding> outstanding_;
  std::optional<DramBaseline> warmup_baseline_;
  std::uint32_t next_measured_ordinal_{};
  std::uint32_t measured_offered_{};
  std::uint32_t measured_accepted_{};
  std::uint32_t measured_terminal_{};
  std::uint64_t measured_payload_bytes_{};
};

}  // namespace varp::g10
