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
#include <deque>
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

struct PrefetchCommandSnapshot {
  std::uint32_t rtl_cycle{};
  std::uint32_t epoch{};
  std::uint32_t operation{};
  std::uint32_t stream_id{};
  std::uint32_t tile_id{};
  std::uint64_t address_bytes{};
  std::uint32_t length_bytes{};
  std::uint32_t line_index{};
  std::uint32_t slot_id{};
  std::uint32_t generation{};
  std::uint32_t memory_edge{};
  varp::contract::PackedRecord demand_request{};
  std::uint64_t data_tag{};
  bool id_exhausted{};
  bool external_deduplicate{};
  std::uint32_t request_id{};
};

struct PrefetchResultSnapshot {
  std::uint32_t operation{};
  bool accepted{};
  bool deduplicated{};
  bool no_slot{};
  bool invalid{};
  bool hit{};
  bool joined{};
  bool miss{};
  bool useful{};
  bool id_exhausted{};
  bool drain_violation{};
  std::uint32_t wasted_lines{};
  std::uint32_t slot_id{};
  std::uint32_t generation{};
  varp::contract::PackedRecord demand_request{};
  std::uint32_t epoch{};
  std::uint64_t data_tag{};
};

struct LinkPacketSnapshot {
  varp::contract::PackedRecord record{};
  std::uint32_t epoch{};
  std::uint32_t transport_ordinal{};
  std::uint32_t payload_bytes{};
  bool crc_bad{};
  std::uint32_t wire_bytes{};
};

struct LinkEventSnapshot {
  LinkPacketSnapshot packet{};
  std::uint32_t direction{};
  std::uint32_t lane{};
  std::uint32_t beat_index{};
  std::uint32_t credits_before{};
  std::uint32_t credits_after{};
  std::uint32_t rx_fifo_before{};
  std::uint32_t rx_fifo_after{};
  std::uint32_t link_count{};
  std::uint32_t link_width_bits{};
  std::uint32_t fixed_latency_cycles{};
  std::uint32_t fifo_depth{};
  std::uint32_t credit_depth{};
  std::uint32_t credit_return_cycles{};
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
  void prefetch_command(
      std::uint64_t time_fs,
      std::uint64_t domain_cycle,
      std::uint32_t run_phase,
      const PrefetchCommandSnapshot& snapshot);
  void prefetch_result(
      std::uint64_t time_fs,
      std::uint64_t domain_cycle,
      std::uint32_t run_phase,
      const PrefetchResultSnapshot& snapshot);
  void prefetch_issued(
      std::uint64_t time_fs,
      std::uint64_t domain_cycle,
      std::uint32_t run_phase,
      const QueueEventSnapshot& snapshot);
  void link_event(
      const char* event,
      std::uint64_t time_fs,
      std::uint64_t link_cycle,
      std::uint32_t run_phase,
      const LinkEventSnapshot& snapshot);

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
  void prefetch_event(
      const char* event,
      std::uint64_t time_fs,
      std::uint64_t domain_cycle,
      std::uint32_t run_phase,
      const PrefetchCommandSnapshot& command,
      const PrefetchResultSnapshot* result);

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
  std::ofstream prefetch_warmup_;
  std::ofstream prefetch_;
  std::ofstream link_warmup_;
  std::ofstream link_;
  std::map<std::uint32_t, AcceptedDemand> accepted_demands_;
  std::map<std::uint64_t, LiveNative> native_live_;
  std::map<QueueKey, QueueEventSnapshot> queue_live_;
  std::deque<PrefetchCommandSnapshot> prefetch_commands_;
  std::uint64_t measured_accepted_{};
  std::uint64_t measured_terminal_{};
  std::uint64_t native_issued_{};
  std::uint64_t native_scheduled_{};
  std::uint64_t native_callbacks_{};
};

}  // namespace varp::g10
