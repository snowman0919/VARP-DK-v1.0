#pragma once

#include "generated/varp_contract.hpp"
#include "g06_adapter.hpp"

#if defined(__GNUC__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-parameter"
#endif
#include "common.h"
#if defined(__GNUC__)
#pragma GCC diagnostic pop
#endif

#include <cstdint>
#include <filesystem>
#include <fstream>
#include <map>
#include <tuple>

namespace varp::g10 {

struct OccupancySnapshot {
  std::uint64_t memory_queue{};
  std::uint64_t outstanding{};
  std::uint64_t memory_reorder{};
  std::uint64_t token{};
  std::uint64_t prefetch_active_tiles{};
  std::uint64_t prefetch_inflight_lines{};
  std::uint64_t prefetch_valid_lines{};
  std::uint64_t prefetch_waiter_lines{};
  bool credits_balanced{};
  bool transport_empty{};
};

struct QueueEventSnapshot {
  std::uint32_t rtl_cycle{};
  std::uint32_t epoch{};
  varp::contract::Request request{};
  std::uint32_t index{};
  std::uint32_t accepted_rtl_cycle{};
  std::uint32_t selected_age{};
  std::uint32_t priority{};
  std::uint32_t eligible_count{};
  std::uint32_t occupancy_before{};
  std::uint32_t occupancy_after{};
  std::uint32_t policy_id{};
  bool accept_fire{};
  bool select_fire{};
};

class EvidenceWriter {
 public:
  explicit EvidenceWriter(const std::filesystem::path& root);

  void request_accepted(
      std::uint64_t time_fs,
      std::uint64_t main_cycle,
      std::uint32_t epoch,
      std::uint32_t run_phase,
      std::uint32_t transport_ordinal,
      const varp::contract::Request& request,
      std::uint64_t expected_data_tag);
  void command_selected(
      std::uint64_t time_fs,
      std::uint64_t domain_cycle,
      std::uint32_t run_phase,
      const varp::g06::CommandSnapshot& command);
  void native_issued(
      std::uint64_t time_fs,
      std::uint64_t dram_cycle,
      std::uint32_t run_phase,
      std::uint8_t traffic_class,
      const varp::g06::NativeIdentity& identity,
      const varp::g06::DramCoordinate& coordinate);
  void scheduler_selected(
      std::uint64_t time_fs,
      std::uint64_t dram_cycle,
      std::uint32_t run_phase,
      const dramsim3::SchedulerEvent& event,
      const varp::g06::NativeIdentity& identity);
  void native_callback(
      std::uint64_t time_fs,
      std::uint64_t dram_cycle,
      std::uint32_t run_phase,
      const varp::g06::NativeIdentity& identity);
  void terminal(
      std::uint64_t time_fs,
      std::uint64_t main_cycle,
      std::uint32_t epoch,
      std::uint32_t run_phase,
      std::uint32_t transport_ordinal,
      const varp::contract::Response& response);
  void clock_edge(
      std::uint64_t time_fs,
      const char* domain,
      std::uint64_t edge_index,
      std::uint32_t epoch,
      std::uint32_t run_phase);
  void occupancy(
      std::uint64_t time_fs,
      const char* domain,
      std::uint64_t edge_index,
      std::uint32_t epoch,
      std::uint32_t run_phase,
      const OccupancySnapshot& snapshot);
  void queue_accepted(
      std::uint64_t time_fs,
      std::uint64_t domain_cycle,
      std::uint32_t run_phase,
      const QueueEventSnapshot& snapshot);
  void queue_selected(
      std::uint64_t time_fs,
      std::uint64_t domain_cycle,
      std::uint32_t run_phase,
      const QueueEventSnapshot& snapshot);

  void require_conserved(
      std::uint64_t expected_measured_requests);

 private:
  struct AcceptedDemand {
    std::uint32_t epoch{};
    std::uint32_t transport_ordinal{};
    varp::contract::Request request{};
    std::uint64_t expected_data_tag{};
  };

  struct LiveNative {
    varp::g06::NativeIdentity identity{};
    std::uint8_t traffic_class{};
  };

  using QueueKey =
      std::tuple<std::uint32_t, std::uint32_t, std::uint8_t>;

  void queue_event(
      const char* event,
      std::uint64_t time_fs,
      std::uint64_t domain_cycle,
      std::uint32_t run_phase,
      const QueueEventSnapshot& snapshot);

  void warmup_event(
      const char* event,
      std::uint64_t time_fs,
      std::uint64_t domain_cycle,
      std::uint32_t epoch,
      std::uint32_t request_id,
      std::uint32_t sequence_id,
      std::uint32_t transport_ordinal,
      std::uint16_t internal_burst_index,
      std::uint32_t native_index,
      std::uint64_t address_bytes,
      std::uint32_t length_bytes,
      std::uint32_t channel,
      std::uint64_t data_tag,
      std::uint32_t run_phase);

  std::ofstream warmup_;
  std::ofstream demand_;
  std::ofstream bursts_;
  std::ofstream mappings_;
  std::ofstream dram_;
  std::ofstream responses_;
  std::ofstream consumers_;
  std::ofstream clocks_;
  std::ofstream occupancies_;
  std::ofstream queue_warmup_;
  std::ofstream queue_;
  std::map<std::uint32_t, AcceptedDemand> accepted_demands_;
  std::map<std::uint64_t, LiveNative> native_live_;
  std::map<QueueKey, QueueEventSnapshot> queue_live_;
  std::uint64_t measured_accepted_{};
  std::uint64_t measured_terminal_{};
  std::uint64_t native_issued_{};
  std::uint64_t native_scheduled_{};
  std::uint64_t native_callbacks_{};
};

}  // namespace varp::g10
