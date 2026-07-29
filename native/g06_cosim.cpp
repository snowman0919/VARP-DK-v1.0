#include "g06_adapter.hpp"

#if defined(__GNUC__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wpedantic"
#pragma GCC diagnostic ignored "-Wunused-parameter"
#endif
#include "VG06CosimTop.h"
#include "memory_system.h"
#include "verilated.h"
#include "verilated_fst_c.h"
#if defined(__GNUC__)
#pragma GCC diagnostic pop
#endif

#include <algorithm>
#include <array>
#include <cctype>
#include <cstdint>
#include <deque>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <iterator>
#include <limits>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#ifndef VARP_G06_CHANNELS
#error "VARP_G06_CHANNELS must be defined by CMake"
#endif

namespace {

using varp::g06::CallbackIdentityTable;
using varp::g06::CommandCompletion;
using varp::g06::CommandSnapshot;
using varp::g06::CompletionAggregator;
using varp::g06::DerivedGeometry;
using varp::g06::NativeIdentity;
using varp::g06::NativeTransaction;
using varp::g06::Operation;

constexpr std::uint32_t kChannels = VARP_G06_CHANNELS;
constexpr std::uint64_t kMainPeriodFs = 10'000'000u;
constexpr std::uint64_t kLinkPeriodFs = 14'000'000u;
constexpr std::uint64_t kMemoryPeriodFs = 11'000'000u;
constexpr std::uint64_t kDramPeriodFs = 1'250'000u;
constexpr std::uint64_t kDefaultMaxTimeFs = 20'000'000'000u;
constexpr std::uint64_t kDefaultDeadlockFs = 2'000'000'000u;
constexpr std::uint64_t kMainTimeoutCycles = 200'000u;
constexpr std::uint64_t kCallbackTimeoutDramCycles = 100'000u;
constexpr std::uint32_t kEpoch = 6u;
constexpr std::string_view kSchemaVersion = "1.0.0";

struct Options {
  std::filesystem::path config;
  std::filesystem::path output_dir;
  std::filesystem::path raw_events;
  std::filesystem::path summary;
  std::optional<std::filesystem::path> fst;
  std::uint32_t requests{16u};
  std::uint32_t fence_every{};
  std::uint64_t max_time_fs{kDefaultMaxTimeFs};
  std::uint64_t deadlock_fs{kDefaultDeadlockFs};
};

std::uint64_t parse_u64(const std::string& text, const char* name) {
  std::size_t consumed = 0u;
  const auto value = std::stoull(text, &consumed, 10);
  if (consumed != text.size()) {
    throw std::invalid_argument(std::string(name) + " must be an integer");
  }
  return value;
}

Options parse_options(int argc, char** argv) {
  Options result;
  for (int index = 1; index < argc; ++index) {
    const std::string argument = argv[index];
    const auto value = [&](const char* name) -> std::string {
      if (++index >= argc) {
        throw std::invalid_argument(std::string(name) + " requires a value");
      }
      return argv[index];
    };
    if (argument == "--config") {
      result.config = value("--config");
    } else if (argument == "--output-dir") {
      result.output_dir = value("--output-dir");
    } else if (argument == "--raw-events") {
      result.raw_events = value("--raw-events");
    } else if (argument == "--summary") {
      result.summary = value("--summary");
    } else if (argument == "--fst") {
      result.fst = value("--fst");
    } else if (argument == "--requests") {
      const auto parsed = parse_u64(value("--requests"), "--requests");
      if (parsed == 0u || parsed > 4096u) {
        throw std::invalid_argument("--requests must be in [1, 4096]");
      }
      result.requests = static_cast<std::uint32_t>(parsed);
    } else if (argument == "--fence-every") {
      const auto parsed =
          parse_u64(value("--fence-every"), "--fence-every");
      if (parsed < 2u || parsed > 4096u) {
        throw std::invalid_argument(
            "--fence-every must be in [2, 4096]");
      }
      result.fence_every = static_cast<std::uint32_t>(parsed);
    } else if (argument == "--max-time-fs") {
      result.max_time_fs =
          parse_u64(value("--max-time-fs"), "--max-time-fs");
    } else if (argument == "--deadlock-fs") {
      result.deadlock_fs =
          parse_u64(value("--deadlock-fs"), "--deadlock-fs");
    } else {
      throw std::invalid_argument("unknown argument: " + argument);
    }
  }
  if (result.config.empty() || result.output_dir.empty() ||
      result.raw_events.empty() || result.summary.empty()) {
    throw std::invalid_argument(
        "usage: varp_g06_cosim --config INI --output-dir DIR "
        "--raw-events CSV --summary JSON [--requests N] [--fst FST]");
  }
  if (result.deadlock_fs == 0u ||
      result.deadlock_fs >= result.max_time_fs) {
    throw std::invalid_argument(
        "--deadlock-fs must be positive and below --max-time-fs");
  }
  return result;
}

std::string csv_quote(const std::string& value) {
  if (value.find_first_of(",\"\n\r") == std::string::npos) {
    return value;
  }
  std::string result{"\""};
  for (const char item : value) {
    result += item == '"' ? "\"\"" : std::string(1u, item);
  }
  result += '"';
  return result;
}

std::string json_quote(const std::string& value) {
  std::ostringstream stream;
  stream << '"';
  for (const unsigned char item : value) {
    switch (item) {
      case '"':
        stream << "\\\"";
        break;
      case '\\':
        stream << "\\\\";
        break;
      case '\n':
        stream << "\\n";
        break;
      case '\r':
        stream << "\\r";
        break;
      case '\t':
        stream << "\\t";
        break;
      default:
        if (item < 0x20u) {
          stream << "\\u" << std::hex << std::setw(4) << std::setfill('0')
                 << static_cast<unsigned>(item) << std::dec;
        } else {
          stream << static_cast<char>(item);
        }
    }
  }
  stream << '"';
  return stream.str();
}

class RawWriter {
 public:
  explicit RawWriter(const std::filesystem::path& path) : stream_(path) {
    if (!stream_) {
      throw std::runtime_error("cannot open raw event output");
    }
    for (std::size_t index = 0u; index < fields().size(); ++index) {
      if (index != 0u) {
        stream_ << ',';
      }
      stream_ << fields()[index];
    }
    stream_ << '\n';
  }

  void emit(
      std::uint64_t time_fs,
      std::string domain,
      std::optional<std::uint64_t> domain_cycle,
      std::string event_type,
      const std::map<std::string, std::string>& values = {}) {
    std::map<std::string, std::string> row{
        {"schema_version", std::string(kSchemaVersion)},
        {"event_index", std::to_string(event_index_)},
        {"sim_time_fs", std::to_string(time_fs)},
        {"domain", std::move(domain)},
        {"domain_cycle",
         domain_cycle ? std::to_string(*domain_cycle) : std::string{}},
        {"event_type", std::move(event_type)},
    };
    for (const auto& [key, value] : values) {
      row[key] = value;
    }
    for (std::size_t index = 0u; index < fields().size(); ++index) {
      if (index != 0u) {
        stream_ << ',';
      }
      stream_ << csv_quote(row[fields()[index]]);
    }
    stream_ << '\n';
    ++event_index_;
  }

  std::uint64_t count() const { return event_index_; }

 private:
  static const std::vector<std::string>& fields() {
    static const std::vector<std::string> value{
        "schema_version",
        "event_index",
        "sim_time_fs",
        "domain",
        "domain_cycle",
        "event_type",
        "direction",
        "epoch",
        "transport_ordinal",
        "request_id",
        "sequence_id",
        "tile_id",
        "address_bytes",
        "length_bytes",
        "internal_burst_index",
        "native_transaction_index",
        "native_transaction_count",
        "dram_address_bytes",
        "transaction_bytes",
        "operation",
        "is_write",
        "issue_serial",
        "callback_serial",
        "channel_id",
        "link_id",
        "queue_id",
        "occupancy",
        "credit_available",
        "beat_index",
        "wire_bytes",
        "status",
        "error_code",
        "reason",
    };
    return value;
  }

  std::ofstream stream_;
  std::uint64_t event_index_{};
};

struct RequestRecord {
  std::array<std::uint8_t, 32> bytes{};

  std::uint32_t request_id() const { return word32(0u); }
  std::uint32_t sequence_id() const { return word32(4u); }
  std::uint64_t address_bytes() const { return word64(8u); }
  std::uint32_t length_bytes() const { return word32(16u); }
  std::uint32_t tile_id() const { return word32(20u); }
  std::uint8_t operation() const {
    return static_cast<std::uint8_t>(bytes[30u] & 0x3u);
  }
  std::uint8_t response_status() const {
    return static_cast<std::uint8_t>(bytes[29u] & 0xfu);
  }

 private:
  std::uint32_t word32(std::size_t offset) const {
    std::uint32_t result = 0u;
    for (std::uint32_t index = 0u; index < 4u; ++index) {
      result |= static_cast<std::uint32_t>(bytes[offset + index])
                << (index * 8u);
    }
    return result;
  }

  std::uint64_t word64(std::size_t offset) const {
    std::uint64_t result = 0u;
    for (std::uint32_t index = 0u; index < 8u; ++index) {
      result |= static_cast<std::uint64_t>(bytes[offset + index])
                << (index * 8u);
    }
    return result;
  }
};

void store32(
    std::array<std::uint8_t, 32>& bytes,
    std::size_t offset,
    std::uint32_t value) {
  for (std::uint32_t index = 0u; index < 4u; ++index) {
    bytes[offset + index] =
        static_cast<std::uint8_t>((value >> (index * 8u)) & 0xffu);
  }
}

void store64(
    std::array<std::uint8_t, 32>& bytes,
    std::size_t offset,
    std::uint64_t value) {
  for (std::uint32_t index = 0u; index < 8u; ++index) {
    bytes[offset + index] =
        static_cast<std::uint8_t>((value >> (index * 8u)) & 0xffu);
  }
}

std::vector<RequestRecord> make_requests(
    std::uint32_t count,
    std::uint32_t fence_every) {
  static constexpr std::array<std::uint32_t, 4> lengths{
      32u, 64u, 96u, 128u};
  std::vector<RequestRecord> result;
  result.reserve(count);
  for (std::uint32_t index = 0u; index < count; ++index) {
    RequestRecord record;
    const std::uint64_t burst =
        index == 1u ? 0u : static_cast<std::uint64_t>(index);
    const std::uint64_t offset = index % 4u == 3u ? 32u : 0u;
    store32(record.bytes, 0u, index + 1u);
    store32(record.bytes, 4u, 0x6000u + index);
    store64(record.bytes, 8u, burst * 128u + offset);
    const bool fence =
        fence_every != 0u && (index + 1u) % fence_every == 0u;
    store32(
        record.bytes, 16u, fence ? 32u : lengths[index % lengths.size()]);
    store32(record.bytes, 20u, index % 4u);
    record.bytes[24u] = static_cast<std::uint8_t>(index & 0xffu);
    record.bytes[25u] = static_cast<std::uint8_t>(index >> 8u);
    record.bytes[28u] = 1u;
    record.bytes[30u] = fence ? 2u : 0u;
    result.push_back(record);
  }
  return result;
}

void set_wide(VlWide<8>& destination, const RequestRecord& record) {
  for (std::size_t word = 0u; word < 8u; ++word) {
    std::uint32_t value = 0u;
    for (std::size_t byte = 0u; byte < 4u; ++byte) {
      value |= static_cast<std::uint32_t>(
                   record.bytes[word * 4u + byte])
               << (byte * 8u);
    }
    destination[word] = value;
  }
}

RequestRecord get_wide(const VlWide<8>& source) {
  RequestRecord result;
  for (std::size_t word = 0u; word < 8u; ++word) {
    for (std::size_t byte = 0u; byte < 4u; ++byte) {
      result.bytes[word * 4u + byte] =
          static_cast<std::uint8_t>(
              (source[word] >> (byte * 8u)) & 0xffu);
    }
  }
  return result;
}

std::uint64_t get_small_wide(const VlWide<3>& source) {
  if (source[2u] != 0u) {
    throw std::overflow_error("small-run RTL counter exceeded 64 bits");
  }
  return static_cast<std::uint64_t>(source[0u]) |
         (static_cast<std::uint64_t>(source[1u]) << 32u);
}

struct PendingNative {
  CommandSnapshot command{};
  NativeTransaction transaction{};
  std::uint64_t eligible_after_fs{};
};

struct CompletionEnvelope {
  CommandCompletion completion{};
  Operation operation{Operation::kRead};
  std::uint64_t visible_after_fs{};
  bool fence{};
};

struct PacketSnapshot {
  RequestRecord record{};
  std::uint32_t epoch{};
  std::uint32_t ordinal{};
  std::uint32_t payload_bytes{};
  std::uint32_t wire_bytes{};
};

struct Clock {
  std::uint64_t half_period_fs{};
  std::uint64_t next_edge_fs{};
  std::uint64_t rising_cycles{};
  bool high{};
};

std::uint64_t next_time(
    const Clock& main,
    const Clock& link,
    const Clock& memory,
    std::uint64_t dram_fs) {
  return std::min(
      std::min(main.next_edge_fs, link.next_edge_fs),
      std::min(memory.next_edge_fs, dram_fs));
}

std::map<std::string, std::string> request_fields(
    const RequestRecord& record,
    std::uint32_t ordinal) {
  return {
      {"direction", "request"},
      {"epoch", std::to_string(kEpoch)},
      {"transport_ordinal", std::to_string(ordinal)},
      {"request_id", std::to_string(record.request_id())},
      {"sequence_id", std::to_string(record.sequence_id())},
      {"tile_id", std::to_string(record.tile_id())},
      {"address_bytes", std::to_string(record.address_bytes())},
      {"length_bytes", std::to_string(record.length_bytes())},
  };
}

PacketSnapshot packet_snapshot(
    const VlWide<8>& record,
    std::uint32_t epoch,
    std::uint32_t ordinal,
    std::uint32_t payload_bytes,
    std::uint32_t wire_bytes) {
  return PacketSnapshot{
      get_wide(record), epoch, ordinal, payload_bytes, wire_bytes};
}

class Simulation {
 public:
  explicit Simulation(Options options)
      : options_(std::move(options)),
        raw_(options_.raw_events),
        requests_(
            make_requests(options_.requests, options_.fence_every)),
        geometry_(kChannels),
        issue_queues_(kChannels),
        context_(std::make_unique<VerilatedContext>()),
        model_(std::make_unique<VG06CosimTop>(context_.get())) {
    validate_paths();
    memory_ = std::make_unique<dramsim3::MemorySystem>(
        options_.config.string(),
        options_.output_dir.string(),
        [this](std::uint64_t address) { callback(false, address); },
        [this](std::uint64_t address) { callback(true, address); });
    if (memory_->GetTCK() != 1.25 || memory_->GetBusBits() != 64 ||
        memory_->GetBurstLength() != 8 || memory_->GetQueueSize() != 32) {
      throw std::runtime_error("DRAMsim3 runtime profile mismatch");
    }
    validate_ini_channels();
    if (options_.fst) {
      context_->traceEverOn(true);
      trace_ = std::make_unique<VerilatedFstC>();
      model_->trace(trace_.get(), 99);
      trace_->open(options_.fst->string().c_str());
      if (!trace_->isOpen()) {
        throw std::runtime_error("cannot open FST output");
      }
    }
    initialize_ports();
  }

  ~Simulation() {
    if (trace_) {
      trace_->close();
    }
  }

  int run() {
    Clock main{kMainPeriodFs / 2u, 0u, 0u, false};
    Clock link{kLinkPeriodFs / 2u, 0u, 0u, false};
    Clock memory{kMemoryPeriodFs / 2u, 0u, 0u, false};
    std::uint64_t next_dram_fs = 0u;
    std::uint64_t last_progress_fs = 0u;

    while (true) {
      time_fs_ = next_time(main, link, memory, next_dram_fs);
      if (time_fs_ > options_.max_time_fs) {
        preserve_failure("timeout", "maximum simulation time exceeded");
        throw std::runtime_error("G06 simulation timeout");
      }

      bool progress = false;
      if (time_fs_ == next_dram_fs) {
        if (measurement_started_) {
          progress |= issue_dram_transactions();
        }
        memory_->ClockTick();
        progress |= callback_progress_;
        callback_progress_ = false;
        ++total_dram_cycles_;
        if (measurement_started_) {
          ++dram_cycles_;
        }
        next_dram_fs += kDramPeriodFs;
      }

      maybe_queue_fence();
      drive_inputs();
      model_->eval();

      const bool main_due = time_fs_ == main.next_edge_fs;
      const bool link_due = time_fs_ == link.next_edge_fs;
      const bool memory_due = time_fs_ == memory.next_edge_fs;
      const bool main_rising = main_due && !main.high;
      const bool link_rising = link_due && !link.high;
      const bool memory_rising = memory_due && !memory.high;

      const bool request_fire =
          main_rising && model_->io_request_valid &&
          model_->io_request_ready;
      const bool terminal_fire =
          main_rising && model_->io_terminal_valid &&
          model_->io_terminal_ready;
      const bool command_fire =
          memory_rising && model_->io_command_valid &&
          model_->io_command_ready;
      const bool completion_fire =
          memory_rising && model_->io_completion_valid &&
          model_->io_completion_ready;
      const bool consume_fire =
          main_rising && model_->io_consumeValid;
      const bool parent_request_fire =
          memory_rising && model_->io_parentRequestFire;
      const bool parent_response_fire =
          memory_rising && model_->io_parentResponseFire;

      std::optional<CommandSnapshot> command;
      if (command_fire) {
        command = snapshot_command();
      }
      std::optional<PacketSnapshot> terminal;
      if (terminal_fire) {
        terminal = packet_snapshot(
            model_->io_terminal_payload_record,
            model_->io_terminal_payload_epoch,
            model_->io_terminal_payload_transportOrdinal,
            model_->io_terminal_payload_payloadBytes,
            model_->io_terminal_payload_wireBytes);
      }
      std::optional<PacketSnapshot> consumed;
      std::uint32_t consumed_bytes = 0u;
      if (consume_fire) {
        consumed = packet_snapshot(
            model_->io_consumePacket_record,
            model_->io_consumePacket_epoch,
            model_->io_consumePacket_transportOrdinal,
            model_->io_consumePacket_payloadBytes,
            model_->io_consumePacket_wireBytes);
        consumed_bytes = model_->io_consumedThisCycle;
      }
      const bool memory_insert =
          memory_rising && model_->io_memoryReorderInsert;
      const bool memory_release =
          memory_rising && model_->io_memoryReorderRelease;
      const bool main_insert =
          main_rising && model_->io_mainReorderInsert;
      const bool main_release =
          main_rising && model_->io_mainReorderRelease;
      std::optional<PacketSnapshot> memory_insert_packet;
      std::optional<PacketSnapshot> memory_release_packet;
      std::optional<PacketSnapshot> main_insert_packet;
      std::optional<PacketSnapshot> main_release_packet;
      if (memory_insert) {
        memory_insert_packet = packet_snapshot(
            model_->io_memoryReorderInsertPacket_record,
            model_->io_memoryReorderInsertPacket_epoch,
            model_->io_memoryReorderInsertPacket_transportOrdinal,
            model_->io_memoryReorderInsertPacket_payloadBytes,
            model_->io_memoryReorderInsertPacket_wireBytes);
      }
      if (memory_release) {
        memory_release_packet = packet_snapshot(
            model_->io_memoryReorderReleasePacket_record,
            model_->io_memoryReorderReleasePacket_epoch,
            model_->io_memoryReorderReleasePacket_transportOrdinal,
            model_->io_memoryReorderReleasePacket_payloadBytes,
            model_->io_memoryReorderReleasePacket_wireBytes);
      }
      if (main_insert) {
        main_insert_packet = packet_snapshot(
            model_->io_mainReorderInsertPacket_record,
            model_->io_mainReorderInsertPacket_epoch,
            model_->io_mainReorderInsertPacket_transportOrdinal,
            model_->io_mainReorderInsertPacket_payloadBytes,
            model_->io_mainReorderInsertPacket_wireBytes);
      }
      if (main_release) {
        main_release_packet = packet_snapshot(
            model_->io_mainReorderReleasePacket_record,
            model_->io_mainReorderReleasePacket_epoch,
            model_->io_mainReorderReleasePacket_transportOrdinal,
            model_->io_mainReorderReleasePacket_payloadBytes,
            model_->io_mainReorderReleasePacket_wireBytes);
      }

      if (main_due) {
        main.high = !main.high;
        model_->io_mainClock = main.high;
        main.next_edge_fs += main.half_period_fs;
        if (main_rising) {
          ++main.rising_cycles;
        }
      }
      if (link_due) {
        link.high = !link.high;
        model_->io_linkClock = link.high;
        link.next_edge_fs += link.half_period_fs;
        if (link_rising) {
          ++link.rising_cycles;
        }
      }
      if (memory_due) {
        memory.high = !memory.high;
        model_->io_memoryClock = memory.high;
        memory.next_edge_fs += memory.half_period_fs;
        if (memory_rising) {
          ++memory.rising_cycles;
        }
      }
      model_->eval();
      context_->time(time_fs_);
      if (trace_) {
        trace_->dump(time_fs_);
      }

      if (!measurement_started_ && main.rising_cycles >= 4u &&
          link.rising_cycles >= 4u && memory.rising_cycles >= 4u) {
        model_->io_mainReset = 0u;
        model_->io_linkReset = 0u;
        model_->io_memoryReset = 0u;
        model_->io_measurementEnable = 1u;
        model_->io_consumerEnable = 1u;
        memory_->ResetStats();
        measurement_started_ = true;
        measurement_start_fs_ = time_fs_;
        measurement_start_dram_cycle_ = total_dram_cycles_;
        last_progress_fs = time_fs_;
      }

      if (request_fire) {
        raw_.emit(
            time_fs_,
            "main",
            main.rising_cycles,
            "accepted",
            request_fields(requests_[request_index_], request_index_));
        requested_payload_bytes_ +=
            requests_[request_index_].length_bytes();
        ++request_index_;
        request_start_main_cycle_[requests_[request_index_ - 1u].request_id()] =
            main.rising_cycles;
        progress = true;
      }
      if (parent_request_fire) {
        ++observed_parent_request_fires_;
      }
      if (parent_response_fire) {
        ++observed_parent_response_fires_;
      }
      if (command) {
        accept_command(*command, memory.rising_cycles);
        progress = true;
      }
      if (completion_fire) {
        if (completion_queue_.empty()) {
          throw std::logic_error("completion handshake without envelope");
        }
        const auto envelope = completion_queue_.front();
        raw_.emit(
            time_fs_,
            "memory_fpga",
            memory.rising_cycles,
            "dequeued",
            {{"epoch", std::to_string(envelope.completion.key.epoch)},
             {"request_id",
              std::to_string(envelope.completion.key.request_id)},
             {"internal_burst_index",
              std::to_string(
                  envelope.completion.key.internal_burst_index)},
             {"operation",
              std::to_string(static_cast<unsigned>(envelope.operation))},
             {"channel_id",
              std::to_string(envelope.completion.channel)},
             {"status", "0"},
             {"error_code", "0"},
             {"reason", "dram_completion"}});
        if (envelope.fence) {
          fence_blocked_ = false;
          fence_completion_queued_ = false;
          fence_command_.reset();
        }
        completion_queue_.pop_front();
        ++completion_handshakes_;
        progress = true;
      }
      if (memory_insert_packet) {
        emit_reorder(
            "memory_fpga",
            memory.rising_cycles,
            "reorder_insert",
            "request",
            *memory_insert_packet,
            model_->io_memoryIngressOccupancy);
      }
      if (memory_release_packet) {
        emit_reorder(
            "memory_fpga",
            memory.rising_cycles,
            "reorder_release",
            "request",
            *memory_release_packet,
            model_->io_memoryIngressOccupancy);
      }
      if (main_insert_packet) {
        emit_reorder(
            "main",
            main.rising_cycles,
            "reorder_insert",
            "response",
            *main_insert_packet,
            model_->io_outstandingOccupancy);
      }
      if (main_release_packet) {
        emit_reorder(
            "main",
            main.rising_cycles,
            "reorder_release",
            "response",
            *main_release_packet,
            model_->io_outstandingOccupancy);
      }
      if (consumed) {
        raw_.emit(
            time_fs_,
            "main",
            main.rising_cycles,
            "consumed",
            {{"epoch", std::to_string(consumed->epoch)},
             {"transport_ordinal", std::to_string(consumed->ordinal)},
             {"request_id",
              std::to_string(consumed->record.request_id())},
             {"wire_bytes", std::to_string(consumed_bytes)}});
        progress = true;
      }
      if (terminal) {
        if (terminal->record.request_id() == 0u) {
          throw std::logic_error("terminal response has zero request ID");
        }
        if (terminal->record.response_status() != 0u ||
            !terminal_ids_.insert(terminal->record.request_id()).second) {
          throw std::logic_error(
              "terminal response is failed or duplicated");
        }
        if (request_start_main_cycle_.erase(
                terminal->record.request_id()) != 1u) {
          throw std::logic_error(
              "terminal response lacks accepted request");
        }
        ++terminal_count_;
        completed_payload_bytes_ += terminal->payload_bytes;
        progress = true;
      }

      if (progress) {
        last_progress_fs = time_fs_;
      }
      if (measurement_started_ && outstanding_work() &&
          time_fs_ - last_progress_fs > options_.deadlock_fs) {
        preserve_failure(
            "deadlock", "no committed progress inside deadlock window");
        throw std::runtime_error("G06 deadlock detector fired");
      }
      if (measurement_started_) {
        for (const auto& [request_id, start_cycle] :
             request_start_main_cycle_) {
          (void)request_id;
          if (main.rising_cycles - start_cycle > kMainTimeoutCycles) {
            preserve_failure(
                "timeout", "request exceeded main-cycle timeout");
            throw std::runtime_error("G06 main-cycle timeout");
          }
        }
        for (const auto& [serial, issue_cycle] :
             native_issue_cycle_) {
          (void)serial;
          if (dram_cycles_ - issue_cycle >
              kCallbackTimeoutDramCycles) {
            preserve_failure(
                "timeout", "native callback exceeded DRAM-cycle timeout");
            throw std::runtime_error("G06 native callback timeout");
          }
        }
      }
      if (drained()) {
        break;
      }
    }

    identities_.require_conserved();
    aggregator_.require_drained();
    require_success_conservation();
    memory_->PrintStats();
    stats_printed_ = true;
    validate_dram_outputs();
    model_->final();
    write_summary(main.rising_cycles, link.rising_cycles);
    return 0;
  }

 private:
  void validate_paths() {
    if (!std::filesystem::is_regular_file(options_.config)) {
      throw std::invalid_argument("derived INI does not exist");
    }
    if (!std::filesystem::is_directory(options_.output_dir)) {
      throw std::invalid_argument("DRAMsim3 output directory must exist");
    }
    if (!std::filesystem::is_empty(options_.output_dir)) {
      throw std::invalid_argument(
          "DRAMsim3 output directory must be empty");
    }
    if (!options_.raw_events.parent_path().empty()) {
      std::filesystem::create_directories(
          options_.raw_events.parent_path());
    }
    if (!options_.summary.parent_path().empty()) {
      std::filesystem::create_directories(options_.summary.parent_path());
    }
    if (options_.fst && !options_.fst->parent_path().empty()) {
      std::filesystem::create_directories(options_.fst->parent_path());
    }
  }

  void validate_ini_channels() const {
    std::ifstream stream(options_.config);
    std::string line;
    std::optional<std::uint32_t> observed;
    while (std::getline(stream, line)) {
      const std::string prefix = "channels = ";
      if (line.rfind(prefix, 0u) == 0u) {
        if (observed) {
          throw std::runtime_error("derived INI repeats channels");
        }
        observed = static_cast<std::uint32_t>(
            parse_u64(line.substr(prefix.size()), "INI channels"));
      }
    }
    if (!observed || *observed != kChannels) {
      throw std::runtime_error(
          "derived INI channels differ from compiled G06 channels");
    }
  }

  void initialize_ports() {
    model_->io_mainClock = 0u;
    model_->io_linkClock = 0u;
    model_->io_memoryClock = 0u;
    model_->io_mainReset = 1u;
    model_->io_linkReset = 1u;
    model_->io_memoryReset = 1u;
    model_->io_currentEpoch = kEpoch;
    model_->io_request_valid = 0u;
    model_->io_command_ready = 0u;
    model_->io_completion_valid = 0u;
    model_->io_terminal_ready = 1u;
    model_->io_consumerEnable = 0u;
    model_->io_measurementEnable = 0u;
    model_->eval();
    if (model_->io_elaboratedChannels != kChannels) {
      throw std::runtime_error(
          "generated RTL channels differ from compiled G06 channels");
    }
  }

  void drive_inputs() {
    model_->io_request_valid =
        measurement_started_ && request_index_ < requests_.size();
    if (request_index_ < requests_.size()) {
      set_wide(model_->io_request_payload, requests_[request_index_]);
    }
    model_->io_command_ready = measurement_started_ && !fence_blocked_;
    model_->io_completion_valid = 0u;
    if (!completion_queue_.empty() &&
        completion_queue_.front().visible_after_fs < time_fs_) {
      const auto& completion = completion_queue_.front().completion;
      model_->io_completion_valid = 1u;
      model_->io_completion_payload_requestId =
          completion.key.request_id;
      model_->io_completion_payload_epoch = completion.key.epoch;
      model_->io_completion_payload_internalBurstIndex =
          completion.key.internal_burst_index;
      model_->io_completion_payload_channel =
          static_cast<std::uint8_t>(completion.channel);
      model_->io_completion_payload_status = completion.status;
      model_->io_completion_payload_flags = completion.flags;
      model_->io_completion_payload_errorCode = completion.error_code;
      model_->io_completion_payload_requestDataTag =
          completion.request_data_tag;
    }
  }

  CommandSnapshot snapshot_command() const {
    CommandSnapshot result;
    const auto request = get_wide(model_->io_command_payload_request);
    result.request = request.bytes;
    result.epoch = model_->io_command_payload_epoch;
    result.request_id = request.request_id();
    result.internal_burst_index =
        model_->io_command_payload_internalBurstIndex;
    result.internal_burst_count =
        model_->io_command_payload_internalBurstCount;
    result.address_bytes = model_->io_command_payload_addressBytes;
    result.length_bytes = model_->io_command_payload_lengthBytes;
    result.operation =
        static_cast<Operation>(model_->io_command_payload_operation);
    result.traffic_class =
        model_->io_command_payload_trafficClass;
    result.channel = model_->io_command_payload_channel;
    result.rank = model_->io_command_payload_rank;
    result.bank = model_->io_command_payload_bank;
    result.row = model_->io_command_payload_row;
    result.column = model_->io_command_payload_column;
    return result;
  }

  void accept_command(
      const CommandSnapshot& command,
      std::uint64_t memory_cycle) {
    if (command.operation == Operation::kWrite) {
      throw std::runtime_error(
          "G06 baseline rejects write DramCommand");
    }
    if (command.operation != Operation::kRead &&
        command.operation != Operation::kFence) {
      throw std::runtime_error("unknown G06 operation");
    }
    const RequestRecord request{command.request};
    raw_.emit(
        time_fs_,
        "memory_fpga",
        memory_cycle,
        "burst_issued",
        {{"epoch", std::to_string(command.epoch)},
         {"request_id", std::to_string(command.request_id)},
         {"sequence_id", std::to_string(request.sequence_id())},
         {"address_bytes", std::to_string(command.address_bytes)},
         {"length_bytes", std::to_string(command.length_bytes)},
         {"internal_burst_index",
          std::to_string(command.internal_burst_index)},
         {"operation",
          std::to_string(static_cast<unsigned>(command.operation))},
         {"channel_id", std::to_string(command.channel)}});
    ++command_count_;
    if (command.operation == Operation::kFence) {
      if (fence_blocked_) {
        throw std::logic_error("nested G06 fence");
      }
      fence_blocked_ = true;
      fence_command_ = command;
      ++fence_commands_;
      return;
    }
    const auto transactions =
        varp::g06::make_native_transactions(command, geometry_);
    aggregator_.begin(
        command, static_cast<std::uint32_t>(transactions.size()));
    for (const auto& transaction : transactions) {
      issue_queues_.at(transaction.coordinate.channel)
          .push_back(PendingNative{command, transaction, time_fs_});
      scheduled_bytes_ += varp::g06::kNativeBytes;
    }
    useful_bytes_ += command.length_bytes;
    native_created_ += transactions.size();
  }

  bool issue_dram_transactions() {
    bool progress = false;
    for (std::uint32_t channel = 0u; channel < kChannels; ++channel) {
      auto& queue = issue_queues_[channel];
      if (queue.empty() || queue.front().eligible_after_fs >= time_fs_) {
        continue;
      }
      const auto& pending = queue.front();
      const auto address = pending.transaction.dram_address_bytes;
      const auto is_write = pending.transaction.is_write;
      if (!memory_->WillAcceptTransaction(address, is_write)) {
        continue;
      }
      if (!memory_->AddTransaction(address, is_write)) {
        throw std::logic_error(
            "AddTransaction failed after WillAcceptTransaction");
      }
      NativeIdentity identity{
          pending.command.epoch,
          pending.command.request_id,
          pending.command.internal_burst_index,
          pending.transaction.line.index,
          pending.transaction.line.count,
          pending.transaction.coordinate.channel,
          pending.command.operation,
          pending.transaction.line.logical_line_address_bytes,
          address,
          is_write,
          0u,
          pending.transaction.line.logical_line_address_bytes +
              pending.transaction.line.useful_offset_bytes,
          pending.transaction.line.useful_bytes,
      };
      identity = identities_.enqueue(identity);
      native_issue_cycle_.emplace(identity.issue_serial, dram_cycles_);
      raw_.emit(
          time_fs_,
          "dram",
          dram_cycles_,
          "dram_accepted",
          {{"epoch", std::to_string(identity.epoch)},
           {"request_id", std::to_string(identity.request_id)},
           {"address_bytes",
            std::to_string(identity.useful_address_bytes)},
           {"length_bytes",
            std::to_string(identity.useful_bytes)},
           {"internal_burst_index",
            std::to_string(identity.internal_burst_index)},
           {"native_transaction_index",
            std::to_string(identity.native_index)},
           {"native_transaction_count",
            std::to_string(identity.native_count)},
           {"dram_address_bytes",
            std::to_string(identity.dram_address_bytes)},
           {"transaction_bytes",
            std::to_string(varp::g06::kNativeBytes)},
           {"operation",
            std::to_string(static_cast<unsigned>(identity.operation))},
           {"is_write", identity.is_write ? "true" : "false"},
           {"issue_serial", std::to_string(identity.issue_serial)},
           {"channel_id", std::to_string(identity.channel)}});
      ++channel_accepted_[channel];
      queue.pop_front();
      progress = true;
    }
    return progress;
  }

  void callback(bool is_write, std::uint64_t address) {
    const auto match = identities_.callback(is_write, address);
    const auto& identity = match.identity;
    if (native_issue_cycle_.erase(identity.issue_serial) != 1u) {
      throw std::logic_error("callback issue cycle is missing");
    }
    raw_.emit(
        time_fs_,
        "dram",
        dram_cycles_,
        "dram_completed",
        {{"epoch", std::to_string(identity.epoch)},
         {"request_id", std::to_string(identity.request_id)},
         {"address_bytes",
          std::to_string(identity.useful_address_bytes)},
         {"length_bytes", std::to_string(identity.useful_bytes)},
         {"internal_burst_index",
          std::to_string(identity.internal_burst_index)},
         {"native_transaction_index",
          std::to_string(identity.native_index)},
         {"native_transaction_count",
          std::to_string(identity.native_count)},
         {"dram_address_bytes",
          std::to_string(identity.dram_address_bytes)},
         {"transaction_bytes",
          std::to_string(varp::g06::kNativeBytes)},
         {"operation",
          std::to_string(static_cast<unsigned>(identity.operation))},
         {"is_write", identity.is_write ? "true" : "false"},
         {"issue_serial", std::to_string(identity.issue_serial)},
         {"callback_serial", std::to_string(match.callback_serial)},
         {"channel_id", std::to_string(identity.channel)}});
    ++channel_callbacks_.at(identity.channel);
    const auto completion = aggregator_.record(identity);
    if (completion) {
      completion_queue_.push_back(
          CompletionEnvelope{
              *completion, identity.operation, time_fs_, false});
    }
    callback_progress_ = true;
  }

  void maybe_queue_fence() {
    if (!fence_blocked_ || !fence_command_ || fence_completion_queued_) {
      return;
    }
    bool issue_empty = true;
    for (const auto& queue : issue_queues_) {
      issue_empty = issue_empty && queue.empty();
    }
    if (!issue_empty || identities_.outstanding() != 0u ||
        aggregator_.pending_commands() != 0u) {
      return;
    }
    const auto& command = *fence_command_;
    completion_queue_.push_back(
        CompletionEnvelope{
            CommandCompletion{
                {command.epoch,
                 command.request_id,
                 command.internal_burst_index},
                command.channel,
                0u,
                varp::g06::fnv1a_request_tag(
                    command.epoch, command.request),
                0u,
                0u,
                0u},
            Operation::kFence,
            time_fs_,
            true});
    fence_completion_queued_ = true;
  }

  void emit_reorder(
      const std::string& domain,
      std::uint64_t cycle,
      const std::string& event,
      const std::string& direction,
      const PacketSnapshot& packet,
      std::uint32_t occupancy) {
    raw_.emit(
        time_fs_,
        domain,
        cycle,
        event,
        {{"direction", direction},
         {"epoch", std::to_string(packet.epoch)},
         {"transport_ordinal", std::to_string(packet.ordinal)},
         {"occupancy", std::to_string(occupancy)}});
  }

  void preserve_failure(
      const std::string& event_type,
      const std::string& reason) {
    raw_.emit(
        time_fs_,
        "harness",
        std::nullopt,
        event_type,
        {{"reason", reason}});
    if (!stats_printed_) {
      memory_->PrintStats();
      stats_printed_ = true;
    }
    std::size_t issue_queued = 0u;
    for (const auto& queue : issue_queues_) {
      issue_queued += queue.size();
    }
    std::ofstream output(options_.summary);
    if (!output) {
      throw std::runtime_error("cannot preserve failure summary");
    }
    output << "{\n"
           << "  \"contract_version\": \"2.0.0\",\n"
           << "  \"status\": \"failed\",\n"
           << "  \"failure_event\": " << json_quote(event_type) << ",\n"
           << "  \"reason\": " << json_quote(reason) << ",\n"
           << "  \"sim_time_fs\": " << time_fs_ << ",\n"
           << "  \"request_index\": " << request_index_ << ",\n"
           << "  \"terminal_count\": " << terminal_count_ << ",\n"
           << "  \"issue_queue_entries\": " << issue_queued << ",\n"
           << "  \"identity_outstanding\": "
           << identities_.outstanding() << ",\n"
           << "  \"aggregator_pending\": "
           << aggregator_.pending_commands() << ",\n"
           << "  \"completion_queue_entries\": "
           << completion_queue_.size() << ",\n"
           << "  \"rtl_outstanding\": "
           << static_cast<unsigned>(model_->io_outstandingOccupancy)
           << ",\n"
           << "  \"rtl_memory_ingress\": "
           << static_cast<unsigned>(model_->io_memoryIngressOccupancy)
           << ",\n"
           << "  \"rtl_memory_queue\": "
           << static_cast<unsigned>(model_->io_memoryQueueOccupancy)
           << ",\n"
           << "  \"rtl_token\": "
           << static_cast<unsigned>(model_->io_tokenOccupancy)
           << "\n}\n";
  }

  void require_success_conservation() const {
    const auto request_count =
        static_cast<std::uint64_t>(requests_.size());
    if (request_index_ != requests_.size() ||
        terminal_count_ != request_count ||
        terminal_ids_.size() != requests_.size() ||
        !request_start_main_cycle_.empty() ||
        command_count_ != completion_handshakes_ ||
        native_created_ != identities_.accepted_count() ||
        native_created_ != identities_.callback_count() ||
        !native_issue_cycle_.empty() ||
        observed_parent_request_fires_ != request_count ||
        observed_parent_response_fires_ != request_count ||
        model_->io_acceptedRequests != request_count ||
        model_->io_parentRequestsIssued != request_count ||
        model_->io_completedRequests != request_count ||
        model_->io_measurementAccepted != request_count ||
        model_->io_measurementTerminal != request_count ||
        !model_->io_measurementComplete ||
        model_->io_ordinalExhausted ||
        model_->io_outstandingOccupancy != 0u ||
        model_->io_memoryIngressOccupancy != 0u ||
        model_->io_memoryQueueOccupancy != 0u ||
        model_->io_tokenOccupancy != 0u ||
        model_->io_memoryIngressDuplicates != 0u ||
        model_->io_memoryIngressInvalidPackets != 0u ||
        model_->io_memoryIngressOldEpochPackets != 0u ||
        model_->io_mainDuplicateResponses != 0u ||
        model_->io_mainInvalidResponses != 0u ||
        model_->io_mainOldEpochResponses != 0u) {
      throw std::logic_error("G06 terminal conservation check failed");
    }
    for (std::uint32_t channel = 0u; channel < kChannels; ++channel) {
      if (channel_accepted_[channel] == 0u ||
          channel_accepted_[channel] != channel_callbacks_[channel]) {
        throw std::logic_error(
            "G06 per-channel transaction conservation failed");
      }
    }
  }

  void validate_dram_outputs() const {
    const auto stats_path = options_.output_dir / "dramsim3.json";
    std::ifstream stream(stats_path);
    if (!stream) {
      throw std::runtime_error("DRAMsim3 final JSON is missing");
    }
    const std::string stats(
        (std::istreambuf_iterator<char>(stream)),
        std::istreambuf_iterator<char>());
    if (stats.empty()) {
      throw std::runtime_error("DRAMsim3 final JSON is missing");
    }
    std::string lower = stats;
    std::transform(
        lower.begin(), lower.end(), lower.begin(), [](unsigned char item) {
          return static_cast<char>(std::tolower(item));
        });
    if (lower.find("nan") != std::string::npos ||
        lower.find("infinity") != std::string::npos) {
      throw std::runtime_error("DRAMsim3 final JSON is non-finite");
    }
    std::size_t cycle_matches = 0u;
    const std::string cycle_token =
        "\"num_cycles\":" + std::to_string(dram_cycles_);
    for (std::size_t offset = stats.find(cycle_token);
         offset != std::string::npos;
         offset = stats.find(cycle_token, offset + 1u)) {
      ++cycle_matches;
    }
    if (cycle_matches != kChannels) {
      throw std::runtime_error(
          "DRAMsim3 final JSON cycle count differs");
    }
    for (std::uint32_t channel = 0u; channel < kChannels; ++channel) {
      const std::string top_key =
          (channel == 0u ? "{" : ",\n") +
          json_quote(std::to_string(channel)) + ":{";
      if (stats.find(top_key) == std::string::npos) {
        throw std::runtime_error(
            "DRAMsim3 final JSON channel set differs");
      }
      const auto trace =
          options_.output_dir /
          ("dramsim3ch_" + std::to_string(channel) + "cmd.trace");
      if (!std::filesystem::is_regular_file(trace) ||
          std::filesystem::file_size(trace) == 0u) {
        throw std::runtime_error(
            "DRAMsim3 command trace is missing or empty");
      }
    }
    const std::string extra_key =
        ",\n" + json_quote(std::to_string(kChannels)) + ":{";
    if (stats.find(extra_key) != std::string::npos) {
      throw std::runtime_error(
          "DRAMsim3 final JSON has an extra channel");
    }
  }

  bool outstanding_work() const {
    if (request_index_ < requests_.size() ||
        terminal_count_ < requests_.size() ||
        !completion_queue_.empty() || identities_.outstanding() != 0u ||
        aggregator_.pending_commands() != 0u || fence_blocked_ ||
        model_->io_outstandingOccupancy != 0u ||
        model_->io_memoryIngressOccupancy != 0u ||
        model_->io_memoryQueueOccupancy != 0u ||
        model_->io_tokenOccupancy != 0u) {
      return true;
    }
    for (const auto& queue : issue_queues_) {
      if (!queue.empty()) {
        return true;
      }
    }
    return false;
  }

  bool drained() {
    if (!measurement_started_ || terminal_count_ != requests_.size() ||
        outstanding_work()) {
      return false;
    }
    return true;
  }

  void write_summary(
      std::uint64_t main_total_cycles,
      std::uint64_t link_total_cycles) {
    if (!stats_printed_) {
      throw std::logic_error("summary written before PrintStats");
    }
    std::ofstream output(options_.summary);
    if (!output) {
      throw std::runtime_error("cannot open summary output");
    }
    output << "{\n"
           << "  \"contract_version\": "
           << json_quote(std::string(varp::g06::kContractVersion))
           << ",\n"
           << "  \"channels\": " << kChannels << ",\n"
           << "  \"requests\": " << requests_.size() << ",\n"
           << "  \"terminal\": " << terminal_count_ << ",\n"
           << "  \"commands\": " << command_count_ << ",\n"
           << "  \"fence_commands\": " << fence_commands_ << ",\n"
           << "  \"completion_handshakes\": "
           << completion_handshakes_ << ",\n"
           << "  \"native_created\": " << native_created_ << ",\n"
           << "  \"dram_accepted\": "
           << identities_.accepted_count() << ",\n"
           << "  \"dram_callbacks\": "
           << identities_.callback_count() << ",\n"
           << "  \"requested_payload_bytes\": "
           << requested_payload_bytes_ << ",\n"
           << "  \"useful_command_bytes\": " << useful_bytes_
           << ",\n"
           << "  \"scheduled_bytes\": " << scheduled_bytes_ << ",\n"
           << "  \"overfetch_bytes\": "
           << scheduled_bytes_ - useful_bytes_ << ",\n"
           << "  \"completed_payload_bytes\": "
           << completed_payload_bytes_ << ",\n"
           << "  \"sim_time_fs\": " << time_fs_ << ",\n"
           << "  \"measurement_start_fs\": "
           << measurement_start_fs_ << ",\n"
           << "  \"measurement_start_dram_cycle\": "
           << measurement_start_dram_cycle_ << ",\n"
           << "  \"main_total_cycles\": " << main_total_cycles
           << ",\n"
           << "  \"main_cycles\": "
           << model_->io_measurementIntervalMainCycles << ",\n"
           << "  \"link_total_cycles\": " << link_total_cycles
           << ",\n"
           << "  \"link_cycles\": " << model_->io_linkCycles << ",\n"
           << "  \"memory_fpga_cycles\": "
           << model_->io_memoryFpgaCycles << ",\n"
           << "  \"dram_cycles\": " << dram_cycles_ << ",\n"
           << "  \"accepted_requests\": "
           << model_->io_acceptedRequests << ",\n"
           << "  \"parent_requests_issued\": "
           << model_->io_parentRequestsIssued << ",\n"
           << "  \"internal_bursts_issued\": "
           << model_->io_internalBurstsIssued << ",\n"
           << "  \"completed_requests\": "
           << model_->io_completedRequests << ",\n"
           << "  \"measurement_accepted\": "
           << model_->io_measurementAccepted << ",\n"
           << "  \"measurement_terminal\": "
           << model_->io_measurementTerminal << ",\n"
           << "  \"consumer_active_main_cycles\": "
           << model_->io_measurementConsumerActiveMainCycles << ",\n"
           << "  \"delivered_payload_bytes\": "
           << model_->io_deliveredPayloadBytes << ",\n"
           << "  \"consumed_payload_bytes\": "
           << model_->io_consumedPayloadBytes << ",\n"
           << "  \"starvation_main_cycles\": "
           << model_->io_starvationMainCycles << ",\n"
           << "  \"link_wait_main_cycles\": "
           << model_->io_linkWaitMainCycles << ",\n"
           << "  \"main_reorder_wait_main_cycles\": "
           << model_->io_mainReorderWaitMainCycles << ",\n"
           << "  \"memory_ingress_reorder_wait_cycles\": "
           << model_->io_memoryIngressReorderWaitCycles << ",\n"
           << "  \"token_peak_occupancy\": "
           << static_cast<unsigned>(model_->io_tokenPeakOccupancy)
           << ",\n"
           << "  \"wire_bytes\": "
           << get_small_wide(model_->io_totalWireBytes) << ",\n"
           << "  \"link_busy_beats\": "
           << get_small_wide(model_->io_totalBusyBeats) << ",\n"
           << "  \"link_credit_stall_cycles\": "
           << get_small_wide(model_->io_totalCreditStallCycles)
           << ",\n"
           << "  \"link_rx_fifo_stall_cycles\": "
           << get_small_wide(model_->io_totalRxFifoStallCycles)
           << ",\n"
           << "  \"memory_command_wait_cycles\": "
           << model_->io_memoryCommandWaitCycles << ",\n"
           << "  \"memory_queue_occupancy_area\": "
           << get_small_wide(model_->io_memoryQueueOccupancyArea)
           << ",\n"
           << "  \"memory_queue_peak_occupancy\": "
           << static_cast<unsigned>(
                  model_->io_memoryQueuePeakOccupancy)
           << ",\n"
           << "  \"raw_event_count\": " << raw_.count() << ",\n"
           << "  \"channel_accepted\": [";
    for (std::uint32_t channel = 0u; channel < kChannels; ++channel) {
      output << (channel == 0u ? "" : ", ")
             << channel_accepted_[channel];
    }
    output << "],\n  \"channel_callbacks\": [";
    for (std::uint32_t channel = 0u; channel < kChannels; ++channel) {
      output << (channel == 0u ? "" : ", ")
             << channel_callbacks_[channel];
    }
    output << "]\n}\n";
  }

  Options options_;
  RawWriter raw_;
  std::vector<RequestRecord> requests_;
  std::size_t request_index_{};
  DerivedGeometry geometry_;
  std::vector<std::deque<PendingNative>> issue_queues_;
  CallbackIdentityTable identities_;
  CompletionAggregator aggregator_;
  std::deque<CompletionEnvelope> completion_queue_;
  bool fence_blocked_{};
  bool fence_completion_queued_{};
  std::optional<CommandSnapshot> fence_command_;
  std::unique_ptr<VerilatedContext> context_;
  std::unique_ptr<VG06CosimTop> model_;
  std::unique_ptr<VerilatedFstC> trace_;
  std::unique_ptr<dramsim3::MemorySystem> memory_;
  std::uint64_t time_fs_{};
  std::uint64_t measurement_start_fs_{};
  std::uint64_t measurement_start_dram_cycle_{};
  std::uint64_t total_dram_cycles_{};
  std::uint64_t dram_cycles_{};
  std::uint64_t command_count_{};
  std::uint64_t fence_commands_{};
  std::uint64_t completion_handshakes_{};
  std::uint64_t terminal_count_{};
  std::uint64_t native_created_{};
  std::uint64_t useful_bytes_{};
  std::uint64_t scheduled_bytes_{};
  std::uint64_t requested_payload_bytes_{};
  std::uint64_t completed_payload_bytes_{};
  std::array<std::uint64_t, kChannels> channel_accepted_{};
  std::array<std::uint64_t, kChannels> channel_callbacks_{};
  std::map<std::uint64_t, std::uint64_t> native_issue_cycle_;
  std::map<std::uint32_t, std::uint64_t> request_start_main_cycle_;
  std::set<std::uint32_t> terminal_ids_;
  std::uint64_t observed_parent_request_fires_{};
  std::uint64_t observed_parent_response_fires_{};
  bool measurement_started_{};
  bool stats_printed_{};
  bool callback_progress_{};
};

}  // namespace

int main(int argc, char** argv) {
  try {
    auto options = parse_options(argc, argv);
    Simulation simulation(std::move(options));
    return simulation.run();
  } catch (const std::exception& error) {
    std::cerr << "G06_COSIM_ERROR: " << error.what() << '\n';
    return 1;
  }
}
