#include "g10_evidence_writer.hpp"

#include <algorithm>
#include <stdexcept>
#include <string>

namespace varp::g10 {
namespace {

std::ofstream open_ledger(
    const std::filesystem::path& path,
    const char* header) {
  if (std::filesystem::exists(path)) {
    throw std::invalid_argument(
        "G10 evidence ledger already exists: " + path.string());
  }
  std::ofstream stream(path);
  if (!stream) {
    throw std::runtime_error(
        "cannot create G10 evidence ledger: " + path.string());
  }
  stream << header << '\n';
  return stream;
}

void require_stream(std::ofstream& stream) {
  if (!stream) {
    throw std::runtime_error("cannot write G10 evidence ledger");
  }
}

void flush_and_require(std::ofstream& stream) {
  stream.flush();
  require_stream(stream);
}

}  // namespace

EvidenceWriter::EvidenceWriter(const std::filesystem::path& root)
    : warmup_(open_ledger(
          root / "warmup_events.csv",
          "event,time_fs,domain_cycle,epoch,request_id,sequence_id,"
          "transport_ordinal,internal_burst_index,native_index,"
          "address_bytes,length_bytes,channel,data_tag,run_phase")),
      demand_(open_ledger(
          root / "demand_ledger.csv",
          "time_fs,main_cycle,epoch,request_id,sequence_id,"
          "transport_ordinal,address_bytes,length_bytes,tile_id,"
          "stream_id,burst_index,burst_count,operation,traffic_class,"
          "flags,expected_data_tag")),
      bursts_(open_ledger(
          root / "burst_events.csv",
          "time_fs,domain_cycle,epoch,request_id,sequence_id,"
          "internal_burst_index,internal_burst_count,address_bytes,"
          "length_bytes,operation,traffic_class,channel,rank,bank,"
          "row,column")),
      mappings_(open_ledger(
          root / "mapping_events.csv",
          "time_fs,dram_cycle,epoch,request_id,internal_burst_index,"
          "native_index,native_count,traffic_class,"
          "logical_line_address_bytes,dram_address_bytes,channel,"
          "rank,bank,row,native_column")),
      dram_(open_ledger(
          root / "dram_events.csv",
          "event,time_fs,dram_cycle,epoch,native_transaction_id,"
          "request_id,internal_burst_index,native_index,traffic_class,"
          "dram_address_bytes,channel,rank,bankgroup,bank,target_row,"
          "open_valid,open_row,first_conflict")),
      responses_(open_ledger(
          root / "response_events.csv",
          "time_fs,main_cycle,epoch,transport_ordinal,request_id,"
          "sequence_id,address_bytes,length_bytes,data_tag,channel_id,"
          "status,flags,error_code")),
      consumers_(open_ledger(
          root / "consumer_events.csv",
          "time_fs,main_cycle,epoch,request_id,transport_ordinal,"
          "payload_bytes,data_tag")),
      clocks_(open_ledger(
          root / "clock_events.csv",
          "time_fs,domain,edge_index,epoch,run_phase")),
      occupancies_(open_ledger(
          root / "occupancy_events.csv",
          "time_fs,domain,edge_index,epoch,run_phase,memory_queue,"
          "outstanding,memory_reorder,token,prefetch_active_tiles,"
          "prefetch_inflight_lines,prefetch_valid_lines,"
          "prefetch_waiter_lines,credits_balanced,transport_empty")),
      queue_warmup_(open_ledger(
          root / "queue_warmup_events.csv",
          "event,time_fs,domain_cycle,rtl_cycle,epoch,request_id,"
          "sequence_id,external_burst_index,traffic_class,index,"
          "accepted_rtl_cycle,selected_age,priority,eligible_count,"
          "occupancy_before,occupancy_after,policy_id,accept_fire,"
          "select_fire,run_phase")),
      queue_(open_ledger(
          root / "queue_events.csv",
          "event,time_fs,domain_cycle,rtl_cycle,epoch,request_id,"
          "sequence_id,external_burst_index,traffic_class,index,"
          "accepted_rtl_cycle,selected_age,priority,eligible_count,"
          "occupancy_before,occupancy_after,policy_id,accept_fire,"
          "select_fire,run_phase")),
      prefetch_warmup_(open_ledger(
          root / "prefetch_warmup_events.csv",
          "event,time_fs,domain_cycle,rtl_cycle,epoch,request_id_valid,"
          "request_id,demand_request_valid,demand_request_id,stream_id,"
          "tile_id,address_bytes,length_bytes,line_index,slot_id,"
          "generation,buffer_operation,accepted,deduplicated,no_slot,"
          "invalid,hit,joined,miss,useful,id_exhausted,drain_violation,"
          "wasted_lines,external_deduplicate,data_tag,run_phase")),
      prefetch_(open_ledger(
          root / "prefetch_events.csv",
          "event,time_fs,domain_cycle,rtl_cycle,epoch,request_id_valid,"
          "request_id,demand_request_valid,demand_request_id,stream_id,"
          "tile_id,address_bytes,length_bytes,line_index,slot_id,"
          "generation,buffer_operation,accepted,deduplicated,no_slot,"
          "invalid,hit,joined,miss,useful,id_exhausted,drain_violation,"
          "wasted_lines,external_deduplicate,data_tag,run_phase")),
      link_warmup_(open_ledger(
          root / "link_warmup_events.csv",
          "event,time_fs,link_cycle,epoch,direction,lane,request_id,"
          "sequence_id,transport_ordinal,payload_bytes,wire_bytes,"
          "crc_bad,beat_index,beat_count,credits_before,credits_after,"
          "rx_fifo_before,rx_fifo_after,link_count,link_width_bits,"
          "fixed_latency_cycles,fifo_depth,credit_depth,"
          "credit_return_cycles,run_phase")),
      link_(open_ledger(
          root / "link_events.csv",
          "event,time_fs,link_cycle,epoch,direction,lane,request_id,"
          "sequence_id,transport_ordinal,payload_bytes,wire_bytes,"
          "crc_bad,beat_index,beat_count,credits_before,credits_after,"
          "rx_fifo_before,rx_fifo_after,link_count,link_width_bits,"
          "fixed_latency_cycles,fifo_depth,credit_depth,"
          "credit_return_cycles,run_phase")) {
  if (!std::filesystem::is_directory(root)) {
    throw std::invalid_argument(
        "G10 evidence root must be an existing directory");
  }
}

void EvidenceWriter::warmup_event(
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
    std::uint32_t run_phase) {
  if (epoch != 0u) {
    throw std::logic_error("non-warmup event entered warmup ledger");
  }
  warmup_ << event << ',' << time_fs << ',' << domain_cycle << ','
          << epoch << ',' << request_id << ',' << sequence_id << ','
          << transport_ordinal << ',' << internal_burst_index << ','
          << native_index << ',' << address_bytes << ','
          << length_bytes << ',' << channel << ',' << data_tag << ','
          << run_phase << '\n';
  require_stream(warmup_);
}

void EvidenceWriter::request_accepted(
    std::uint64_t time_fs,
    std::uint64_t main_cycle,
    std::uint32_t epoch,
    std::uint32_t run_phase,
    std::uint32_t transport_ordinal,
    const varp::contract::Request& request,
    std::uint64_t expected_data_tag) {
  if (!varp::contract::valid(request) ||
      !accepted_demands_
           .emplace(
               request.request_id,
               AcceptedDemand{
                   epoch,
                   transport_ordinal,
                   request,
                   expected_data_tag})
           .second) {
    throw std::logic_error(
        "duplicate or invalid G10 demand acceptance evidence");
  }
  if (epoch == 0u) {
    warmup_event(
        "request_accept",
        time_fs,
        main_cycle,
        epoch,
        request.request_id,
        request.sequence_id,
        transport_ordinal,
        request.burst_index,
        0u,
        request.address_bytes,
        request.length_bytes,
        0u,
        expected_data_tag,
        run_phase);
    return;
  }
  if (epoch != 1u) {
    throw std::logic_error("G10 demand acceptance epoch is invalid");
  }
  demand_ << time_fs << ',' << main_cycle << ',' << epoch << ','
          << request.request_id << ',' << request.sequence_id << ','
          << transport_ordinal << ',' << request.address_bytes << ','
          << request.length_bytes << ',' << request.tile_id << ','
          << request.stream_id << ',' << request.burst_index << ','
          << request.burst_count << ','
          << static_cast<unsigned>(request.operation) << ','
          << static_cast<unsigned>(request.traffic_class) << ','
          << static_cast<unsigned>(request.flags) << ','
          << expected_data_tag << '\n';
  require_stream(demand_);
  ++measured_accepted_;
}

void EvidenceWriter::command_selected(
    std::uint64_t time_fs,
    std::uint64_t domain_cycle,
    std::uint32_t run_phase,
    const varp::g06::CommandSnapshot& command) {
  const auto request = varp::contract::unpack_request(command.request);
  if (command.epoch == 0u) {
    warmup_event(
        "burst_command",
        time_fs,
        domain_cycle,
        command.epoch,
        command.request_id,
        request.sequence_id,
        0u,
        command.internal_burst_index,
        0u,
        command.address_bytes,
        command.length_bytes,
        command.channel,
        0u,
        run_phase);
    return;
  }
  if (command.epoch != 1u) {
    throw std::logic_error("G10 command evidence epoch is invalid");
  }
  bursts_ << time_fs << ',' << domain_cycle << ',' << command.epoch
          << ',' << command.request_id << ',' << request.sequence_id
          << ',' << command.internal_burst_index << ','
          << command.internal_burst_count << ',' << command.address_bytes
          << ',' << command.length_bytes << ','
          << static_cast<unsigned>(command.operation) << ','
          << static_cast<unsigned>(command.traffic_class) << ','
          << command.channel << ',' << command.rank << ',' << command.bank
          << ',' << command.row << ',' << command.column << '\n';
  require_stream(bursts_);
}

void EvidenceWriter::native_issued(
    std::uint64_t time_fs,
    std::uint64_t dram_cycle,
    std::uint32_t run_phase,
    std::uint8_t traffic_class,
    const varp::g06::NativeIdentity& identity,
    const varp::g06::DramCoordinate& coordinate) {
  if (!native_live_
           .emplace(
               identity.issue_serial,
               LiveNative{identity, traffic_class})
           .second) {
    throw std::logic_error("duplicate G10 native issue evidence");
  }
  if (identity.epoch == 0u) {
    warmup_event(
        "dram_issue",
        time_fs,
        dram_cycle,
        identity.epoch,
        identity.request_id,
        0u,
        0u,
        identity.internal_burst_index,
        identity.native_index,
        identity.dram_address_bytes,
        identity.useful_bytes,
        identity.channel,
        0u,
        run_phase);
  } else if (identity.epoch == 1u) {
    mappings_ << time_fs << ',' << dram_cycle << ',' << identity.epoch
              << ',' << identity.request_id << ','
              << identity.internal_burst_index << ','
              << identity.native_index << ',' << identity.native_count
              << ',' << static_cast<unsigned>(traffic_class) << ','
              << identity.logical_line_address_bytes << ','
              << identity.dram_address_bytes << ',' << coordinate.channel
              << ',' << coordinate.rank << ',' << coordinate.bank << ','
              << coordinate.row << ',' << coordinate.native_column
              << '\n';
    dram_ << "issue," << time_fs << ',' << dram_cycle << ','
          << identity.epoch << ',' << identity.issue_serial << ','
          << identity.request_id << ',' << identity.internal_burst_index
          << ',' << identity.native_index << ','
          << static_cast<unsigned>(traffic_class) << ','
          << identity.dram_address_bytes << ',' << identity.channel
          << ",-1,-1,-1,-1,0,-1,0\n";
    require_stream(mappings_);
    require_stream(dram_);
  } else {
    throw std::logic_error("G10 native issue epoch is invalid");
  }
  ++native_issued_;
}

void EvidenceWriter::scheduler_selected(
    std::uint64_t time_fs,
    std::uint64_t dram_cycle,
    std::uint32_t run_phase,
    const dramsim3::SchedulerEvent& event,
    const varp::g06::NativeIdentity& identity) {
  const auto found = native_live_.find(event.native_transaction_id);
  if (found == native_live_.end() ||
      found->second.identity.issue_serial != identity.issue_serial ||
      found->second.traffic_class != event.traffic_class) {
    throw std::logic_error(
        "G10 scheduler evidence lacks a live native issue");
  }
  if (identity.epoch == 0u) {
    warmup_event(
        "dram_schedule",
        time_fs,
        dram_cycle,
        identity.epoch,
        identity.request_id,
        0u,
        0u,
        identity.internal_burst_index,
        identity.native_index,
        identity.dram_address_bytes,
        identity.useful_bytes,
        identity.channel,
        0u,
        run_phase);
  } else if (identity.epoch == 1u) {
    dram_ << "schedule," << time_fs << ',' << dram_cycle << ','
          << identity.epoch << ',' << event.native_transaction_id << ','
          << identity.request_id << ',' << identity.internal_burst_index
          << ',' << identity.native_index << ','
          << static_cast<unsigned>(event.traffic_class) << ','
          << identity.dram_address_bytes << ',' << event.channel << ','
          << event.rank << ',' << event.bankgroup << ',' << event.bank
          << ',' << event.target_row << ','
          << (event.open_valid ? 1 : 0) << ',' << event.open_row << ','
          << (event.first_conflict ? 1 : 0) << '\n';
    require_stream(dram_);
  } else {
    throw std::logic_error("G10 scheduler evidence epoch is invalid");
  }
  ++native_scheduled_;
}

void EvidenceWriter::native_callback(
    std::uint64_t time_fs,
    std::uint64_t dram_cycle,
    std::uint32_t run_phase,
    const varp::g06::NativeIdentity& identity) {
  const auto found = native_live_.find(identity.issue_serial);
  if (found == native_live_.end()) {
    throw std::logic_error(
        "G10 callback evidence lacks a live native issue");
  }
  if (identity.epoch == 0u) {
    warmup_event(
        "dram_callback",
        time_fs,
        dram_cycle,
        identity.epoch,
        identity.request_id,
        0u,
        0u,
        identity.internal_burst_index,
        identity.native_index,
        identity.dram_address_bytes,
        identity.useful_bytes,
        identity.channel,
        0u,
        run_phase);
  } else if (identity.epoch == 1u) {
    const auto traffic_class = found->second.traffic_class;
    dram_ << "callback," << time_fs << ',' << dram_cycle << ','
          << identity.epoch << ',' << identity.issue_serial << ','
          << identity.request_id << ',' << identity.internal_burst_index
          << ',' << identity.native_index << ','
          << static_cast<unsigned>(traffic_class) << ','
          << identity.dram_address_bytes << ',' << identity.channel
          << ",-1,-1,-1,-1,0,-1,0\n";
    require_stream(dram_);
  } else {
    throw std::logic_error("G10 callback evidence epoch is invalid");
  }
  native_live_.erase(found);
  ++native_callbacks_;
}

void EvidenceWriter::terminal(
    std::uint64_t time_fs,
    std::uint64_t main_cycle,
    std::uint32_t epoch,
    std::uint32_t run_phase,
    std::uint32_t transport_ordinal,
    const varp::contract::Response& response) {
  const auto found = accepted_demands_.find(response.request_id);
  if (found == accepted_demands_.end() ||
      found->second.epoch != epoch ||
      found->second.transport_ordinal != transport_ordinal ||
      response.data_tag != found->second.expected_data_tag) {
    throw std::logic_error(
        "G10 terminal evidence lacks its accepted demand");
  }
  if (epoch == 0u) {
    warmup_event(
        "terminal",
        time_fs,
        main_cycle,
        epoch,
        response.request_id,
        response.sequence_id,
        transport_ordinal,
        0u,
        0u,
        response.address_bytes,
        response.length_bytes,
        response.channel_id,
        response.data_tag,
        run_phase);
  } else if (epoch == 1u) {
    responses_ << time_fs << ',' << main_cycle << ',' << epoch << ','
               << transport_ordinal << ',' << response.request_id << ','
               << response.sequence_id << ',' << response.address_bytes
               << ',' << response.length_bytes << ',' << response.data_tag
               << ',' << static_cast<unsigned>(response.channel_id) << ','
               << static_cast<unsigned>(response.status) << ','
               << static_cast<unsigned>(response.flags) << ','
               << static_cast<unsigned>(response.error_code) << '\n';
    require_stream(responses_);
    consumers_ << time_fs << ',' << main_cycle << ',' << epoch << ','
               << response.request_id << ',' << transport_ordinal << ','
               << response.length_bytes << ',' << response.data_tag << '\n';
    require_stream(consumers_);
    ++measured_terminal_;
  } else {
    throw std::logic_error("G10 terminal evidence epoch is invalid");
  }
  accepted_demands_.erase(found);
}

void EvidenceWriter::clock_edge(
    std::uint64_t time_fs,
    const char* domain,
    std::uint64_t edge_index,
    std::uint32_t epoch,
    std::uint32_t run_phase) {
  if (epoch == 0u) {
    const auto event = std::string("clock_") + domain;
    warmup_event(
        event.c_str(),
        time_fs,
        edge_index,
        epoch,
        0u,
        0u,
        0u,
        0u,
        0u,
        0u,
        0u,
        0u,
        0u,
        run_phase);
    return;
  }
  if (epoch != 1u) {
    throw std::logic_error("G10 clock evidence epoch is invalid");
  }
  clocks_ << time_fs << ',' << domain << ',' << edge_index << ','
          << epoch << ',' << run_phase << '\n';
  require_stream(clocks_);
}

void EvidenceWriter::occupancy(
    std::uint64_t time_fs,
    const char* domain,
    std::uint64_t edge_index,
    std::uint32_t epoch,
    std::uint32_t run_phase,
    const OccupancySnapshot& snapshot) {
  if (epoch == 0u) {
    return;
  }
  if (epoch != 1u) {
    throw std::logic_error("G10 occupancy evidence epoch is invalid");
  }
  occupancies_ << time_fs << ',' << domain << ',' << edge_index << ','
               << epoch << ',' << run_phase << ','
               << snapshot.memory_queue << ','
               << snapshot.outstanding << ',' << snapshot.memory_reorder
               << ',' << snapshot.token << ','
               << snapshot.prefetch_active_tiles << ','
               << snapshot.prefetch_inflight_lines << ','
               << snapshot.prefetch_valid_lines << ','
               << snapshot.prefetch_waiter_lines << ','
               << (snapshot.credits_balanced ? 1 : 0) << ','
               << (snapshot.transport_empty ? 1 : 0) << '\n';
  require_stream(occupancies_);
}

void EvidenceWriter::queue_accepted(
    std::uint64_t time_fs,
    std::uint64_t domain_cycle,
    std::uint32_t run_phase,
    const QueueEventSnapshot& snapshot) {
  const QueueKey key{
      snapshot.epoch,
      snapshot.request.request_id,
      snapshot.request.traffic_class};
  if (!snapshot.accept_fire ||
      snapshot.accepted_rtl_cycle != snapshot.rtl_cycle ||
      snapshot.selected_age != 0u ||
      !queue_live_.emplace(key, snapshot).second) {
    throw std::logic_error("invalid or duplicate G10 queue acceptance");
  }
  queue_event("accept", time_fs, domain_cycle, run_phase, snapshot);
}

void EvidenceWriter::queue_selected(
    std::uint64_t time_fs,
    std::uint64_t domain_cycle,
    std::uint32_t run_phase,
    const QueueEventSnapshot& snapshot) {
  const QueueKey key{
      snapshot.epoch,
      snapshot.request.request_id,
      snapshot.request.traffic_class};
  const auto found = queue_live_.find(key);
  if (!snapshot.select_fire || found == queue_live_.end() ||
      found->second.request.sequence_id != snapshot.request.sequence_id ||
      found->second.request.burst_index != snapshot.request.burst_index ||
      found->second.accepted_rtl_cycle != snapshot.accepted_rtl_cycle ||
      found->second.priority != snapshot.priority ||
      snapshot.rtl_cycle - snapshot.accepted_rtl_cycle !=
          snapshot.selected_age) {
    throw std::logic_error(
        "G10 queue selection lacks its conserved acceptance");
  }
  queue_event("select", time_fs, domain_cycle, run_phase, snapshot);
  queue_live_.erase(found);
}

void EvidenceWriter::queue_event(
    const char* event,
    std::uint64_t time_fs,
    std::uint64_t domain_cycle,
    std::uint32_t run_phase,
    const QueueEventSnapshot& snapshot) {
  if (snapshot.epoch > 1u ||
      !varp::contract::valid(snapshot.request) ||
      snapshot.occupancy_after !=
          snapshot.occupancy_before +
              (snapshot.accept_fire ? 1u : 0u) -
              (snapshot.select_fire ? 1u : 0u)) {
    throw std::logic_error("invalid G10 queue event evidence");
  }
  auto& stream = snapshot.epoch == 0u ? queue_warmup_ : queue_;
  stream << event << ',' << time_fs << ',' << domain_cycle << ','
         << snapshot.rtl_cycle << ',' << snapshot.epoch << ','
         << snapshot.request.request_id << ','
         << snapshot.request.sequence_id << ','
         << snapshot.request.burst_index << ','
         << static_cast<unsigned>(snapshot.request.traffic_class) << ','
         << snapshot.index << ',' << snapshot.accepted_rtl_cycle << ','
         << snapshot.selected_age << ',' << snapshot.priority << ','
         << snapshot.eligible_count << ',' << snapshot.occupancy_before
         << ',' << snapshot.occupancy_after << ',' << snapshot.policy_id
         << ',' << (snapshot.accept_fire ? 1 : 0) << ','
         << (snapshot.select_fire ? 1 : 0) << ',' << run_phase << '\n';
  require_stream(stream);
}

void EvidenceWriter::prefetch_command(
    std::uint64_t time_fs,
    std::uint64_t domain_cycle,
    std::uint32_t run_phase,
    const PrefetchCommandSnapshot& snapshot) {
  if (snapshot.epoch > 1u || snapshot.operation > 3u) {
    throw std::logic_error("invalid G10 prefetch command evidence");
  }
  prefetch_commands_.push_back(snapshot);
  prefetch_event(
      "command", time_fs, domain_cycle, run_phase, snapshot, nullptr);
}

void EvidenceWriter::prefetch_result(
    std::uint64_t time_fs,
    std::uint64_t domain_cycle,
    std::uint32_t run_phase,
    const PrefetchResultSnapshot& snapshot) {
  if (prefetch_commands_.empty() ||
      prefetch_commands_.front().operation != snapshot.operation) {
    throw std::logic_error(
        "G10 prefetch result lacks its serialized command");
  }
  const auto command = prefetch_commands_.front();
  prefetch_commands_.pop_front();
  prefetch_event(
      "result", time_fs, domain_cycle, run_phase, command, &snapshot);
}

void EvidenceWriter::prefetch_issued(
    std::uint64_t time_fs,
    std::uint64_t domain_cycle,
    std::uint32_t run_phase,
    const QueueEventSnapshot& snapshot) {
  if (snapshot.request.traffic_class != 1u) {
    throw std::logic_error("non-prefetch request entered prefetch issue");
  }
  PrefetchCommandSnapshot issue{
      snapshot.rtl_cycle,
      snapshot.epoch,
      0u,
      snapshot.request.stream_id,
      snapshot.request.tile_id,
      snapshot.request.address_bytes,
      snapshot.request.length_bytes,
      snapshot.request.burst_index,
      0u,
      0u,
      snapshot.rtl_cycle,
      {},
      0u,
      false,
      false,
      snapshot.request.request_id};
  prefetch_event(
      "issue", time_fs, domain_cycle, run_phase, issue, nullptr);
}

void EvidenceWriter::prefetch_event(
    const char* event,
    std::uint64_t time_fs,
    std::uint64_t domain_cycle,
    std::uint32_t run_phase,
    const PrefetchCommandSnapshot& command,
    const PrefetchResultSnapshot* result) {
  const bool issue = event[0] == 'i';
  const bool fill = command.operation == 2u;
  const bool command_demand = command.operation == 1u;
  const bool result_demand =
      result != nullptr &&
      std::any_of(
          result->demand_request.begin(),
          result->demand_request.end(),
          [](std::uint32_t word) { return word != 0u; });
  const bool request_valid = issue || fill;
  const auto demand = result_demand
      ? varp::contract::unpack_request(result->demand_request)
      : command_demand
          ? varp::contract::unpack_request(command.demand_request)
          : varp::contract::Request{};
  auto& stream = command.epoch == 0u ? prefetch_warmup_ : prefetch_;
  stream << event << ',' << time_fs << ',' << domain_cycle << ','
         << command.rtl_cycle << ',' << command.epoch << ','
         << (request_valid ? 1 : 0) << ',' << command.request_id << ','
         << ((result_demand || command_demand) ? 1 : 0) << ','
         << demand.request_id << ',' << command.stream_id << ','
         << command.tile_id << ',' << command.address_bytes << ','
         << command.length_bytes << ',' << command.line_index << ','
         << (result == nullptr ? command.slot_id : result->slot_id) << ','
         << (result == nullptr ? command.generation : result->generation)
         << ',' << command.operation << ','
         << (result != nullptr && result->accepted ? 1 : 0) << ','
         << (result != nullptr && result->deduplicated ? 1 : 0) << ','
         << (result != nullptr && result->no_slot ? 1 : 0) << ','
         << (result != nullptr && result->invalid ? 1 : 0) << ','
         << (result != nullptr && result->hit ? 1 : 0) << ','
         << (result != nullptr && result->joined ? 1 : 0) << ','
         << (result != nullptr && result->miss ? 1 : 0) << ','
         << (result != nullptr && result->useful ? 1 : 0) << ','
         << (result != nullptr && result->id_exhausted ? 1 : 0) << ','
         << (result != nullptr && result->drain_violation ? 1 : 0) << ','
         << (result == nullptr ? 0u : result->wasted_lines) << ','
         << (command.external_deduplicate ? 1 : 0) << ','
         << (result == nullptr ? command.data_tag : result->data_tag)
         << ',' << run_phase << '\n';
  require_stream(stream);
}

void EvidenceWriter::link_event(
    const char* event,
    std::uint64_t time_fs,
    std::uint64_t link_cycle,
    std::uint32_t run_phase,
    const LinkEventSnapshot& snapshot) {
  const std::string event_name(event);
  if (event_name != "debit" && event_name != "beat" &&
      event_name != "rx_enqueue" && event_name != "rx_dequeue" &&
      event_name != "credit_return") {
    throw std::logic_error("invalid G10 link event name");
  }
  if (snapshot.packet.epoch > 1u || snapshot.direction > 1u ||
      snapshot.link_count == 0u ||
      snapshot.lane >= snapshot.link_count ||
      snapshot.link_width_bits == 0u ||
      snapshot.link_width_bits % 8u != 0u ||
      snapshot.fifo_depth == 0u || snapshot.credit_depth == 0u ||
      snapshot.credit_depth > snapshot.fifo_depth ||
      snapshot.credits_before > snapshot.credit_depth ||
      snapshot.credits_after > snapshot.credit_depth ||
      snapshot.rx_fifo_before > snapshot.fifo_depth ||
      snapshot.rx_fifo_after > snapshot.fifo_depth ||
      snapshot.packet.wire_bytes == 0u) {
    throw std::logic_error("invalid G10 link event evidence");
  }
  const auto request_identity =
      varp::contract::unpack_request(snapshot.packet.record);
  const auto request_id = request_identity.request_id;
  const auto sequence_id = request_identity.sequence_id;
  const auto beat_bytes = snapshot.link_width_bits / 8u;
  const auto beat_count =
      (snapshot.packet.wire_bytes + beat_bytes - 1u) / beat_bytes;
  if (event_name == "beat" && snapshot.beat_index >= beat_count) {
    throw std::logic_error("invalid G10 link beat index");
  }
  auto& stream =
      snapshot.packet.epoch == 0u ? link_warmup_ : link_;
  stream << event << ',' << time_fs << ',' << link_cycle << ','
         << snapshot.packet.epoch << ',' << snapshot.direction << ','
         << snapshot.lane << ',' << request_id << ',' << sequence_id
         << ',' << snapshot.packet.transport_ordinal << ','
         << snapshot.packet.payload_bytes << ','
         << snapshot.packet.wire_bytes << ','
         << (snapshot.packet.crc_bad ? 1 : 0) << ','
         << snapshot.beat_index << ',' << beat_count << ','
         << snapshot.credits_before << ',' << snapshot.credits_after
         << ',' << snapshot.rx_fifo_before << ','
         << snapshot.rx_fifo_after << ',' << snapshot.link_count << ','
         << snapshot.link_width_bits << ','
         << snapshot.fixed_latency_cycles << ',' << snapshot.fifo_depth
         << ',' << snapshot.credit_depth << ','
         << snapshot.credit_return_cycles << ',' << run_phase << '\n';
  require_stream(stream);
}

void EvidenceWriter::require_conserved(
    std::uint64_t expected_measured_requests) {
  flush_and_require(warmup_);
  flush_and_require(demand_);
  flush_and_require(bursts_);
  flush_and_require(mappings_);
  flush_and_require(dram_);
  flush_and_require(responses_);
  flush_and_require(consumers_);
  flush_and_require(clocks_);
  flush_and_require(occupancies_);
  flush_and_require(queue_warmup_);
  flush_and_require(queue_);
  flush_and_require(prefetch_warmup_);
  flush_and_require(prefetch_);
  flush_and_require(link_warmup_);
  flush_and_require(link_);
  if (!accepted_demands_.empty() || !native_live_.empty() ||
      !queue_live_.empty() || !prefetch_commands_.empty() ||
      measured_accepted_ != expected_measured_requests ||
      measured_terminal_ != expected_measured_requests ||
      native_issued_ == 0u || native_issued_ != native_scheduled_ ||
      native_issued_ != native_callbacks_) {
    throw std::logic_error("G10 raw evidence conservation failed");
  }
}

}  // namespace varp::g10
