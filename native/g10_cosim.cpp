#include "g06_adapter.hpp"
#include "g10_adapter.hpp"
#include "g10_evidence_writer.hpp"
#include "g10_manager_core.hpp"

#if defined(__GNUC__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wpedantic"
#pragma GCC diagnostic ignored "-Wunused-parameter"
#endif
#include "VG10CosimTop.h"
#include "json.hpp"
#include "memory_system.h"
#include <openssl/evp.h>
#include "verilated.h"
#if defined(__GNUC__)
#pragma GCC diagnostic pop
#endif

#include <algorithm>
#include <array>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <deque>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <limits>
#include <map>
#include <memory>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#ifndef VARP_G10_CHANNELS
#error "VARP_G10_CHANNELS must be defined by CMake"
#endif

#ifndef VARP_G10_LINKED
#error "VARP_G10_LINKED must be defined by CMake"
#endif

namespace {

using varp::g06::CommandCompletion;
using varp::g06::CommandKey;
using varp::g06::CommandSnapshot;
using varp::g06::CompletionAggregator;
using varp::g06::DerivedGeometry;
using varp::g06::DramCoordinate;
using varp::g06::NativeIdentity;
using varp::g06::NativeTransaction;
using varp::g06::Operation;
using varp::g10::DrainState;
using varp::g10::OrderedCallbackTable;
using varp::g10::RunManagerCore;
using varp::g10::RunPhase;
using varp::g10::ScheduledRequest;

constexpr std::uint32_t kChannels = VARP_G10_CHANNELS;
constexpr bool kLinked = VARP_G10_LINKED != 0;
// One RTL command expands atomically into at most two 64-byte native
// transactions.  Keep exactly one command of elastic storage in the native
// bridge so DRAMsim3 service pressure reaches the RTL memory queue.
constexpr std::uint64_t kNativeBridgeCapacity = 2u;
constexpr std::uint64_t kDefaultMaxTimeFs = 10'000'000'000'000ull;
constexpr std::uint64_t kDefaultDeadlockFs = 5'000'000'000ull;

struct Options {
  std::filesystem::path config;
  std::filesystem::path evidence_dir;
  std::filesystem::path output_dir;
  std::filesystem::path summary;
  std::uint32_t profile_rate{};
  std::string config_sha256;
  std::string execution_case_id;
  std::string original_case_id;
  std::string resolved_config_sha256;
  std::string elaboration_key_sha256;
  std::string runtime_key_sha256;
  std::uint32_t repetition{};
  varp::g10::WorkloadKind workload{varp::g10::WorkloadKind::kAttention};
  std::uint32_t seed{7u};
  std::uint32_t max_in_flight{64u};
  std::uint64_t main_period_fs{10'000'000u};
  std::uint64_t main_phase_fs{};
  std::uint64_t link_period_fs{14'000'000u};
  std::uint64_t link_phase_fs{};
  std::uint64_t memory_period_fs{11'000'000u};
  std::uint64_t memory_phase_fs{};
  std::uint64_t dram_phase_fs{};
  std::uint64_t max_time_fs{kDefaultMaxTimeFs};
  std::uint64_t deadlock_fs{kDefaultDeadlockFs};
  bool main_period_supplied{};
  bool main_phase_supplied{};
  bool link_period_supplied{};
  bool link_phase_supplied{};
  bool memory_period_supplied{};
  bool memory_phase_supplied{};
  bool dram_phase_supplied{};
  bool repetition_supplied{};
};

struct LockedProfile {
  std::uint32_t rate_mtps{};
  std::uint64_t tck_fs{};
  std::uint32_t read_latency{};
  std::uint32_t write_latency{};
  const char* base_sha256{};
};

constexpr std::array<LockedProfile, 4> kLockedProfiles{{
    {800u,
     2'500'000u,
     6u,
     5u,
     "fb12bf95ca2d38bc4361d38ef019924d463f15550c62d9162a84ecf9a8af8383"},
    {1066u,
     1'875'000u,
     8u,
     6u,
     "2b50496998305abbb422d40d845e6385087384807087f9308bb8208ee838d729"},
    {1333u,
     1'500'000u,
     10u,
     7u,
     "b948e1530e62b663333896bc8cccb31ea2ee85b3bf8abfc73b1b64872eebaa94"},
    {1600u,
     1'250'000u,
     11u,
     8u,
     "aa322d3b2ec00df7afeb8a574c235b3978bb3f9094bd3dfbe2658fe80a19c370"},
}};

std::uint64_t parse_u64(const std::string& text, const char* name) {
  std::size_t consumed = 0u;
  const auto value = std::stoull(text, &consumed, 10);
  if (consumed != text.size()) {
    throw std::invalid_argument(std::string(name) + " must be an integer");
  }
  return value;
}

std::uint32_t parse_u32(const std::string& text, const char* name) {
  const auto value = parse_u64(text, name);
  if (value > std::numeric_limits<std::uint32_t>::max()) {
    throw std::invalid_argument(std::string(name) + " exceeds u32");
  }
  return static_cast<std::uint32_t>(value);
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
    } else if (argument == "--evidence-dir") {
      result.evidence_dir = value("--evidence-dir");
    } else if (argument == "--profile-rate") {
      result.profile_rate =
          parse_u32(value("--profile-rate"), "--profile-rate");
    } else if (argument == "--config-sha256") {
      result.config_sha256 = value("--config-sha256");
    } else if (argument == "--execution-case-id") {
      result.execution_case_id = value("--execution-case-id");
    } else if (argument == "--original-case-id") {
      result.original_case_id = value("--original-case-id");
    } else if (argument == "--resolved-config-sha256") {
      result.resolved_config_sha256 =
          value("--resolved-config-sha256");
    } else if (argument == "--elaboration-key-sha256") {
      result.elaboration_key_sha256 =
          value("--elaboration-key-sha256");
    } else if (argument == "--runtime-key-sha256") {
      result.runtime_key_sha256 = value("--runtime-key-sha256");
    } else if (argument == "--repetition") {
      result.repetition =
          parse_u32(value("--repetition"), "--repetition");
      result.repetition_supplied = true;
    } else if (argument == "--output-dir") {
      result.output_dir = value("--output-dir");
    } else if (argument == "--summary") {
      result.summary = value("--summary");
    } else if (argument == "--workload") {
      result.workload = varp::g10::parse_workload(value("--workload"));
    } else if (argument == "--seed") {
      result.seed = parse_u32(value("--seed"), "--seed");
    } else if (argument == "--max-in-flight") {
      result.max_in_flight =
          parse_u32(value("--max-in-flight"), "--max-in-flight");
    } else if (argument == "--main-period-fs") {
      result.main_period_fs =
          parse_u64(value("--main-period-fs"), "--main-period-fs");
      result.main_period_supplied = true;
    } else if (argument == "--main-phase-fs") {
      result.main_phase_fs =
          parse_u64(value("--main-phase-fs"), "--main-phase-fs");
      result.main_phase_supplied = true;
    } else if (argument == "--link-period-fs") {
      result.link_period_fs =
          parse_u64(value("--link-period-fs"), "--link-period-fs");
      result.link_period_supplied = true;
    } else if (argument == "--link-phase-fs") {
      result.link_phase_fs =
          parse_u64(value("--link-phase-fs"), "--link-phase-fs");
      result.link_phase_supplied = true;
    } else if (argument == "--memory-period-fs") {
      result.memory_period_fs =
          parse_u64(value("--memory-period-fs"), "--memory-period-fs");
      result.memory_period_supplied = true;
    } else if (argument == "--memory-phase-fs") {
      result.memory_phase_fs =
          parse_u64(value("--memory-phase-fs"), "--memory-phase-fs");
      result.memory_phase_supplied = true;
    } else if (argument == "--dram-phase-fs") {
      result.dram_phase_fs =
          parse_u64(value("--dram-phase-fs"), "--dram-phase-fs");
      result.dram_phase_supplied = true;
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
  if (result.config.empty() || result.evidence_dir.empty() ||
      result.output_dir.empty() ||
      result.summary.empty() || result.profile_rate == 0u ||
      result.config_sha256.empty() || result.execution_case_id.empty() ||
      result.original_case_id.empty() ||
      result.resolved_config_sha256.empty() ||
      result.elaboration_key_sha256.empty() ||
      result.runtime_key_sha256.empty() || !result.repetition_supplied) {
    throw std::invalid_argument(
        "usage: varp_g10_cosim --config INI --output-dir DIR "
        "--evidence-dir DIR --summary JSON --profile-rate MTPS "
        "--config-sha256 HEX --execution-case-id HEX "
        "--original-case-id HEX --resolved-config-sha256 HEX "
        "--elaboration-key-sha256 HEX --runtime-key-sha256 HEX "
        "--repetition N "
        "--workload NAME --seed N and all period/phase options");
  }
  const bool all_schedule_fields_supplied =
      result.main_period_supplied && result.main_phase_supplied &&
      result.link_period_supplied && result.link_phase_supplied &&
      result.memory_period_supplied && result.memory_phase_supplied &&
      result.dram_phase_supplied;
  if (!all_schedule_fields_supplied) {
    throw std::invalid_argument(
        "G10 requires explicit main/link/memory periods and phases "
        "and the DRAM phase");
  }
  const auto is_sha256 = [](const std::string& digest) {
    return digest.size() == 64u &&
           std::all_of(
               digest.begin(),
               digest.end(),
               [](unsigned char character) {
                 return std::isdigit(character) ||
                        (character >= 'a' && character <= 'f');
               });
  };
  if (!is_sha256(result.config_sha256) ||
      !is_sha256(result.execution_case_id) ||
      !is_sha256(result.original_case_id) ||
      !is_sha256(result.resolved_config_sha256) ||
      !is_sha256(result.elaboration_key_sha256) ||
      !is_sha256(result.runtime_key_sha256)) {
    throw std::invalid_argument(
        "G10 identities must be 64 lowercase hexadecimal characters");
  }
  if (result.repetition > 4u) {
    throw std::invalid_argument("--repetition must be in 0..4");
  }
  const bool known_profile = std::any_of(
      kLockedProfiles.begin(),
      kLockedProfiles.end(),
      [&result](const LockedProfile& profile) {
        return profile.rate_mtps == result.profile_rate;
      });
  if (!known_profile) {
    throw std::invalid_argument(
        "--profile-rate must be 800, 1066, 1333, or 1600");
  }
  const auto validate_clock = [](std::uint64_t period,
                                 std::uint64_t phase,
                                 const char* name) {
    if (period == 0u || period % 2u != 0u || phase >= period) {
      throw std::invalid_argument(
          std::string(name) + " period must be positive/even and phase < period");
    }
  };
  validate_clock(
      result.main_period_fs, result.main_phase_fs, "main clock");
  validate_clock(
      result.link_period_fs, result.link_phase_fs, "link clock");
  validate_clock(
      result.memory_period_fs, result.memory_phase_fs, "memory clock");
  if (result.deadlock_fs == 0u ||
      result.deadlock_fs >= result.max_time_fs) {
    throw std::invalid_argument(
        "--deadlock-fs must be positive and below --max-time-fs");
  }
  return result;
}

std::string sha256(const std::string& bytes) {
  std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> context(
      EVP_MD_CTX_new(), &EVP_MD_CTX_free);
  if (!context ||
      EVP_DigestInit_ex(context.get(), EVP_sha256(), nullptr) != 1 ||
      EVP_DigestUpdate(context.get(), bytes.data(), bytes.size()) != 1) {
    throw std::runtime_error("cannot initialize SHA-256");
  }
  std::array<unsigned char, EVP_MAX_MD_SIZE> digest{};
  unsigned int digest_length = 0u;
  if (EVP_DigestFinal_ex(
          context.get(), digest.data(), &digest_length) != 1 ||
      digest_length != 32u) {
    throw std::runtime_error("cannot finalize SHA-256");
  }
  constexpr char kHex[] = "0123456789abcdef";
  std::string result(digest_length * 2u, '0');
  for (unsigned int index = 0u; index < digest_length; ++index) {
    result[index * 2u] = kHex[digest[index] >> 4u];
    result[index * 2u + 1u] = kHex[digest[index] & 0x0fu];
  }
  return result;
}

std::string read_binary(const std::filesystem::path& path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw std::runtime_error("cannot read G10 DRAM INI");
  }
  return std::string(
      std::istreambuf_iterator<char>(stream),
      std::istreambuf_iterator<char>());
}

template <typename Wide>
void set_wide(Wide& destination, const varp::contract::PackedRecord& record) {
  for (std::size_t word = 0u; word < 8u; ++word) {
    std::uint32_t value = 0u;
    for (std::size_t byte = 0u; byte < 4u; ++byte) {
      value |= static_cast<std::uint32_t>(record[word * 4u + byte])
               << (byte * 8u);
    }
    destination[word] = value;
  }
}

template <typename Wide>
varp::contract::PackedRecord get_wide(const Wide& source) {
  varp::contract::PackedRecord result{};
  for (std::size_t word = 0u; word < 8u; ++word) {
    for (std::size_t byte = 0u; byte < 4u; ++byte) {
      result[word * 4u + byte] = static_cast<std::uint8_t>(
          (source[word] >> (byte * 8u)) & 0xffu);
    }
  }
  return result;
}

template <typename Wide>
std::uint64_t get_small_wide(const Wide& source) {
  if (source[2] != 0u) {
    throw std::overflow_error("G10 wide metric exceeds uint64");
  }
  return static_cast<std::uint64_t>(source[0]) |
         (static_cast<std::uint64_t>(source[1]) << 32u);
}

struct Clock {
  std::uint64_t half_period_fs{};
  std::uint64_t next_edge_fs{};
  std::uint64_t rising_cycles{};
  bool high{};
};

struct PendingNative {
  CommandSnapshot command{};
  NativeTransaction transaction{};
  std::uint64_t eligible_after_fs{};
};

struct CompletionEnvelope {
  CommandCompletion completion{};
  std::uint64_t visible_after_fs{};
};

struct CompletionSemantics {
  std::uint64_t data_tag{};
  std::uint8_t flags{};
};

struct SchedulerExpectation {
  NativeIdentity identity{};
  DramCoordinate coordinate{};
  std::uint8_t traffic_class{};
};

struct CommandTraceRow {
  std::uint64_t cycle{};
  std::string command;
  int channel{};
  int rank{};
  int bankgroup{};
  int bank{};
  int row{};
  int column{};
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

CommandKey key(const CommandSnapshot& command) {
  return CommandKey{
      command.epoch, command.request_id, command.internal_burst_index};
}

CommandKey key(const NativeIdentity& identity) {
  return CommandKey{
      identity.epoch,
      identity.request_id,
      identity.internal_burst_index};
}

enum class LinkEventKind {
  kDebit,
  kBeat,
  kRxEnqueue,
  kRxDequeue,
  kCreditReturn,
};

struct RtlMetricSnapshot {
  std::uint64_t accepted_requests{};
  std::uint64_t parent_requests_issued{};
  std::uint64_t internal_bursts_issued{};
  std::uint64_t completed_requests{};
  std::uint64_t delivered_payload_bytes{};
  std::uint64_t consumed_payload_bytes{};
  std::uint64_t starvation_main_cycles{};
  std::uint64_t link_wait_main_cycles{};
  std::uint64_t main_reorder_wait_main_cycles{};
  std::uint64_t memory_ingress_reorder_wait_cycles{};
  std::uint64_t link_cycles{};
  std::uint64_t wire_bytes{};
  std::uint64_t link_busy_beats{};
  std::uint64_t link_credit_stall_cycles{};
  std::uint64_t link_rx_fifo_stall_cycles{};
};

class Simulation {
 public:
  explicit Simulation(Options options)
      : options_(std::move(options)),
        manager_(
            options_.workload,
            options_.seed,
            options_.max_in_flight),
        geometry_(kChannels),
        issue_queues_(kChannels),
        context_(std::make_unique<VerilatedContext>()),
        model_(std::make_unique<VG10CosimTop>(context_.get())) {
    initialize_ports();
    validate_paths();
    evidence_ =
        std::make_unique<varp::g10::EvidenceWriter>(
            options_.evidence_dir);
    validate_locked_profile();
    memory_ = std::make_unique<dramsim3::MemorySystem>(
        options_.config.string(),
        options_.output_dir.string(),
        [this](std::uint64_t address) {
          callbacks_.capture(false, address);
        },
        [this](std::uint64_t address) {
          callbacks_.capture(true, address);
        });
    const auto dram_period_fs = static_cast<std::uint64_t>(
        std::llround(memory_->GetTCK() * 1'000'000.0));
    if (dram_period_fs == 0u) {
      throw std::runtime_error("DRAMsim3 returned an invalid tCK");
    }
    dram_period_fs_ = dram_period_fs;
    if (dram_period_fs_ != locked_profile().tck_fs ||
        options_.dram_phase_fs >= dram_period_fs_ ||
        memory_->GetBusBits() != 64 ||
        memory_->GetBurstLength() != 8 ||
        memory_->GetQueueSize() != 32) {
      throw std::runtime_error("G10 DRAM runtime tuple mismatch");
    }
    open_scheduler_ledgers();
    memory_->RegisterSchedulerCallback(
        [this](const dramsim3::SchedulerEvent& event) {
          accept_scheduler_event(event);
        });
  }

  int run() {
    Clock main{
        options_.main_period_fs / 2u,
        options_.main_phase_fs,
        0u,
        false};
    Clock link{
        options_.link_period_fs / 2u,
        options_.link_phase_fs,
        0u,
        false};
    Clock memory{
        options_.memory_period_fs / 2u,
        options_.memory_phase_fs,
        0u,
        false};
    std::uint64_t next_dram_fs = options_.dram_phase_fs;
    std::uint64_t last_progress_fs = 0u;

    while (manager_.phase() != RunPhase::kComplete) {
      time_fs_ = next_time(main, link, memory, next_dram_fs);
      if (time_fs_ > options_.max_time_fs) {
        throw std::runtime_error("G10 simulation timeout");
      }
      bool progress = false;
      const bool edges_enabled = reset_released_;
      const bool dram_due = time_fs_ == next_dram_fs;

      if (dram_due) {
        progress |= issue_dram_transactions();
        callbacks_.begin_edge(dram_cycles_);
        memory_->ClockTick();
        for (const auto& callback : callbacks_.release_edge()) {
          accept_callback(callback.identity);
          progress = true;
        }
        ++dram_cycles_;
        next_dram_fs += dram_period_fs_;
      }

      drive_inputs();
      model_->eval();

      const bool main_due = time_fs_ == main.next_edge_fs;
      const bool link_due = time_fs_ == link.next_edge_fs;
      const bool memory_due = time_fs_ == memory.next_edge_fs;
      const bool main_rising = main_due && !main.high;
      const bool link_rising = link_due && !link.high;
      const bool memory_rising = memory_due && !memory.high;
      const bool command_rising = kLinked ? memory_rising : main_rising;

      const bool request_fire =
          main_rising && model_->io_request_valid &&
          model_->io_request_ready;
      const bool terminal_fire =
          main_rising && model_->io_terminal_valid &&
          model_->io_terminal_ready;
      const bool command_fire =
          command_rising && model_->io_command_valid &&
          model_->io_command_ready;
      const bool completion_fire =
          command_rising && model_->io_completion_valid &&
          model_->io_completion_ready;

      std::optional<varp::contract::Request> accepted_request;
      if (request_fire) {
        accepted_request = varp::contract::unpack_request(
            get_wide(model_->io_request_payload));
      }
      std::optional<CommandSnapshot> command;
      if (command_fire) {
        command = snapshot_command();
      }
      const bool queue_accept_fire =
          command_rising && model_->io_queueAcceptFire;
      const bool queue_select_fire =
          command_rising && model_->io_queueSelectFire;
      std::optional<varp::g10::QueueEventSnapshot> queue_accept;
      std::optional<varp::g10::QueueEventSnapshot> queue_select;
      if (queue_accept_fire) {
        queue_accept = varp::g10::QueueEventSnapshot{
            model_->io_queueCycle,
            model_->io_currentEpoch,
            varp::contract::unpack_request(
                get_wide(model_->io_queueAcceptRequest)),
            model_->io_queueAcceptIndex,
            model_->io_queueCycle,
            0u,
            model_->io_queueAcceptPriority,
            model_->io_queueEligibleCount,
            model_->io_queueOccupancyBefore,
            model_->io_queueOccupancyAfter,
            model_->io_queuePolicyId,
            queue_accept_fire,
            queue_select_fire};
      }
      if (queue_select_fire) {
        queue_select = varp::g10::QueueEventSnapshot{
            model_->io_queueCycle,
            model_->io_currentEpoch,
            varp::contract::unpack_request(
                get_wide(model_->io_queueSelectRequest)),
            model_->io_queueSelectedIndex,
            model_->io_queueSelectAcceptedCycle,
            model_->io_queueSelectedAge,
            model_->io_queueSelectedPriority,
            model_->io_queueEligibleCount,
            model_->io_queueOccupancyBefore,
            model_->io_queueOccupancyAfter,
            model_->io_queuePolicyId,
            queue_accept_fire,
            queue_select_fire};
      }
      std::optional<varp::g10::PrefetchCommandSnapshot>
          prefetch_command;
      std::optional<varp::g10::PrefetchResultSnapshot>
          prefetch_result;
      if (command_rising && model_->io_prefetchCommandFire) {
        prefetch_command = varp::g10::PrefetchCommandSnapshot{
            model_->io_queueCycle,
            model_->io_prefetchCommandEpoch,
            model_->io_prefetchCommandOperation,
            model_->io_prefetchCommandStreamId,
            model_->io_prefetchCommandTileId,
            model_->io_prefetchCommandAddressBytes,
            model_->io_prefetchCommandLengthBytes,
            model_->io_prefetchCommandLineIndex,
            model_->io_prefetchCommandSlotId,
            model_->io_prefetchCommandGeneration,
            model_->io_prefetchCommandMemoryEdge,
            get_wide(model_->io_prefetchCommandDemandRequest),
            model_->io_prefetchCommandDataTag,
            model_->io_prefetchCommandIdExhausted != 0u,
            model_->io_prefetchCommandExternalDeduplicate != 0u,
            model_->io_prefetchCommandRequestId};
      }
      if (command_rising && model_->io_prefetchResultValid) {
        prefetch_result = varp::g10::PrefetchResultSnapshot{
            model_->io_prefetchResultOperation,
            model_->io_prefetchResultAccepted != 0u,
            model_->io_prefetchResultDeduplicated != 0u,
            model_->io_prefetchResultNoSlot != 0u,
            model_->io_prefetchResultInvalid != 0u,
            model_->io_prefetchResultHit != 0u,
            model_->io_prefetchResultJoined != 0u,
            model_->io_prefetchResultMiss != 0u,
            model_->io_prefetchResultUseful != 0u,
            model_->io_prefetchResultIdExhausted != 0u,
            model_->io_prefetchResultDrainViolation != 0u,
            model_->io_prefetchResultWastedLines,
            model_->io_prefetchResultSlotId,
            model_->io_prefetchResultGeneration,
            get_wide(model_->io_prefetchResultDemandRequest),
            model_->io_prefetchResultEpoch,
            model_->io_prefetchResultDataTag};
      }
      const auto link_rtl_cycle = model_->io_linkCycles;
      const auto link_events =
          link_rising && edges_enabled
              ? snapshot_link_events()
              : std::vector<
                    std::pair<
                        const char*,
                        varp::g10::LinkEventSnapshot>>{};
      std::optional<varp::contract::Response> response;
      std::uint32_t response_epoch = 0u;
      std::uint32_t response_ordinal = 0u;
      std::uint32_t response_payload_bytes = 0u;
      bool response_crc_bad = false;
      if (terminal_fire) {
        response = varp::contract::unpack_response(
            get_wide(model_->io_terminal_payload_record));
        response_epoch = model_->io_terminal_payload_epoch;
        response_ordinal =
            model_->io_terminal_payload_transportOrdinal;
        response_payload_bytes =
            model_->io_terminal_payload_payloadBytes;
        response_crc_bad = model_->io_terminal_payload_crcBad;
      }

      toggle(main_due, main, model_->io_mainClock);
      toggle(link_due, link, model_->io_linkClock);
      toggle(memory_due, memory, model_->io_memoryClock);
      model_->eval();
      measurement_complete_seen_ =
          measurement_complete_seen_ || model_->io_measurementComplete;
      context_->time(time_fs_);

      if (!reset_released_ && main.rising_cycles >= 4u &&
          link.rising_cycles >= 4u && memory.rising_cycles >= 4u) {
        model_->io_mainReset = 0u;
        model_->io_linkReset = 0u;
        model_->io_memoryReset = 0u;
        model_->io_consumerEnable = 1u;
        manager_.start();
        main_reset_baseline_ = main.rising_cycles;
        link_reset_baseline_ = link.rising_cycles;
        memory_reset_baseline_ = memory.rising_cycles;
        dram_reset_baseline_ = dram_cycles_;
        reset_released_ = true;
        last_progress_fs = time_fs_;
        progress = true;
      }
      if (accepted_request) {
        const auto& held = manager_.offer();
        if (!held) {
          throw std::logic_error("RTL accepted without a manager offer");
        }
        evidence_->request_accepted(
            time_fs_,
            active_edge_index(
                main.rising_cycles, main_reset_baseline_, "main"),
            model_->io_currentEpoch,
            phase_value(),
            held->transport_ordinal,
            *accepted_request,
            held->expected_data_tag);
        manager_.accept_offer(
            model_->io_currentEpoch,
            held->transport_ordinal,
            *accepted_request);
        progress = true;
      }
      if (command) {
        evidence_->command_selected(
            time_fs_,
            kLinked
                ? active_edge_index(
                      memory.rising_cycles,
                      memory_reset_baseline_,
                      "memory")
                : active_edge_index(
                      main.rising_cycles, main_reset_baseline_, "main"),
            phase_value(),
            *command);
        accept_command(*command);
        progress = true;
      }
      const auto queue_domain_cycle = [&]() {
        return kLinked
            ? active_edge_index(
                  memory.rising_cycles,
                  memory_reset_baseline_,
                  "memory")
            : active_edge_index(
                  main.rising_cycles, main_reset_baseline_, "main");
      };
      // Selection precedes insertion in the queue's simultaneous pop/push
      // transition, which also permits a just-freed identity to be reused.
      if (queue_select) {
        evidence_->queue_selected(
            time_fs_, queue_domain_cycle(), phase_value(), *queue_select);
        progress = true;
      }
      if (queue_accept) {
        evidence_->queue_accepted(
            time_fs_, queue_domain_cycle(), phase_value(), *queue_accept);
        if (queue_accept->request.traffic_class == 1u) {
          evidence_->prefetch_issued(
              time_fs_,
              queue_domain_cycle(),
              phase_value(),
              *queue_accept);
        }
        progress = true;
      }
      if (prefetch_result) {
        evidence_->prefetch_result(
            time_fs_,
            queue_domain_cycle(),
            phase_value(),
            *prefetch_result);
        progress = true;
      }
      if (prefetch_command) {
        evidence_->prefetch_command(
            time_fs_,
            queue_domain_cycle(),
            phase_value(),
            *prefetch_command);
        progress = true;
      }
      if (!link_events.empty()) {
        for (const auto& [event, snapshot] : link_events) {
          evidence_->link_event(
              event,
              time_fs_,
              link_rtl_cycle,
              phase_value(),
              snapshot);
        }
        progress = true;
      }
      if (completion_fire) {
        if (completion_queue_.empty()) {
          throw std::logic_error("RTL consumed a missing completion");
        }
        completion_queue_.pop_front();
        progress = true;
      }
      if (response) {
        if (response_crc_bad ||
            response->channel_id >= kChannels ||
            response_payload_bytes != response->length_bytes) {
          throw std::logic_error(
              "G10 terminal sideband semantics mismatch");
        }
        evidence_->terminal(
            time_fs_,
            active_edge_index(
                main.rising_cycles, main_reset_baseline_, "main"),
            response_epoch,
            phase_value(),
            response_ordinal,
            *response);
        manager_.terminal(
            response_epoch, response_ordinal, *response);
        progress = true;
      }

      if (edges_enabled) {
        const auto phase = manager_.phase();
        const auto evidence_epoch =
            phase <= RunPhase::kWarmupBoundary ? 0u : 1u;
        const auto phase_value = static_cast<std::uint32_t>(phase);
        const varp::g10::OccupancySnapshot occupancy{
            model_->io_memoryQueueOccupancy,
            model_->io_outstandingOccupancy,
            model_->io_memoryReorderOccupancy,
            model_->io_tokenOccupancy,
            model_->io_prefetchActiveTiles,
            model_->io_prefetchInFlightLines,
            model_->io_prefetchValidLines,
            model_->io_prefetchWaiterLines,
            model_->io_creditsBalanced != 0u,
            model_->io_transportEmpty != 0u};
        if (main_rising) {
          const auto edge_index = active_edge_index(
              main.rising_cycles, main_reset_baseline_, "main");
          evidence_->clock_edge(
              time_fs_,
              "main",
              edge_index,
              evidence_epoch,
              phase_value);
          evidence_->occupancy(
              time_fs_,
              "main",
              edge_index,
              evidence_epoch,
              phase_value,
              occupancy);
        }
        if (link_rising) {
          evidence_->clock_edge(
              time_fs_,
              "link",
              active_edge_index(
                  link.rising_cycles, link_reset_baseline_, "link"),
              evidence_epoch,
              phase_value);
        }
        if (memory_rising) {
          const auto edge_index = active_edge_index(
              memory.rising_cycles, memory_reset_baseline_, "memory");
          evidence_->clock_edge(
              time_fs_,
              "memory",
              edge_index,
              evidence_epoch,
              phase_value);
          evidence_->occupancy(
              time_fs_,
              "memory",
              edge_index,
              evidence_epoch,
              phase_value,
              occupancy);
        }
        if (dram_due) {
          evidence_->clock_edge(
              time_fs_,
              "dram",
              active_dram_edge_index(),
              evidence_epoch,
              phase_value);
        }
      }

      progress |= advance_phase();
      if (progress) {
        last_progress_fs = time_fs_;
      }
      if (reset_released_ &&
          time_fs_ - last_progress_fs > options_.deadlock_fs) {
        const auto state = drain_state();
        std::ostringstream message;
        message
            << "G10 deadlock detector fired"
            << " phase=" << static_cast<unsigned>(manager_.phase())
            << " offered=" << manager_.measured_offered()
            << " accepted=" << manager_.measured_accepted()
            << " terminal=" << manager_.measured_terminal()
            << " manager_outstanding=" << manager_.outstanding()
            << " request_queue=" << state.request_queue_entries
            << " link_fifo=" << state.link_fifo_entries
            << " reorder=" << state.reorder_entries
            << " token=" << state.token_entries
            << " native_issue=" << state.native_issue_entries
            << " native_callbacks=" << state.native_callbacks
            << " dram_pending=" << state.dram_pending
            << " prefetch_inflight=" << state.prefetch_inflight
            << " prefetch_waiters=" << state.prefetch_waiters
            << " prefetch_valid=" << state.prefetch_valid_lines
            << " credits_balanced=" << state.credits_balanced
            << " rtl_accepted=" << model_->io_acceptedRequests
            << " rtl_parent_issued=" << model_->io_parentRequestsIssued
            << " rtl_bursts=" << model_->io_internalBurstsIssued
            << " rtl_completed=" << model_->io_completedRequests
            << " rtl_measurement_accepted="
            << model_->io_measurementAccepted
            << " rtl_measurement_terminal="
            << model_->io_measurementTerminal
#if VARP_G10_LINKED
            << " ingress_duplicates="
            << model_->io_memoryIngressDuplicates
            << " ingress_invalid="
            << model_->io_memoryIngressInvalidPackets
            << " ingress_old_epoch="
            << model_->io_memoryIngressOldEpochPackets
            << " main_duplicates="
            << model_->io_mainDuplicateResponses
            << " main_invalid="
            << model_->io_mainInvalidResponses
            << " main_old_epoch="
            << model_->io_mainOldEpochResponses
            << " prefetch_errors=" << model_->io_prefetchErrors
#endif
            ;
        throw std::runtime_error(message.str());
      }
    }

    callbacks_.require_conserved();
    aggregator_.require_drained();
    if (!scheduler_expectations_.empty() ||
        scheduler_event_count_ != callbacks_.accepted_count()) {
      throw std::logic_error(
          "G10 scheduler instrumentation is not conserved");
    }
    scheduler_warmup_.flush();
    scheduler_measured_.flush();
    if (!scheduler_warmup_ || !scheduler_measured_) {
      throw std::runtime_error(
          "cannot flush G10 scheduler instrumentation ledgers");
    }
    validate_scheduler_against_command_traces();
    evidence_->require_conserved(manager_.measured_terminal());
    require_rtl_clean();
    memory_->PrintStats();
    validate_final_dram_stats();
    model_->final();
    write_summary(main.rising_cycles, link.rising_cycles, memory.rising_cycles);
    return 0;
  }

 private:
  varp::g10::LinkPacketSnapshot snapshot_link_packet(
      LinkEventKind event,
      std::uint32_t direction,
      std::uint32_t lane) const {
#define VARP_LINK_PACKET_CASE(prefix, index)                         \
  case index:                                                       \
    return varp::g10::LinkPacketSnapshot{                           \
        get_wide(model_->prefix##_##index##_record),                \
        model_->prefix##_##index##_epoch,                           \
        model_->prefix##_##index##_transportOrdinal,                \
        model_->prefix##_##index##_payloadBytes,                    \
        model_->prefix##_##index##_crcBad != 0u,                    \
        model_->prefix##_##index##_wireBytes}
#define VARP_LINK_PACKET_SWITCH(prefix)                             \
  switch (lane) {                                                   \
    VARP_LINK_PACKET_CASE(prefix, 0);                               \
    VARP_LINK_PACKET_CASE(prefix, 1);                               \
    VARP_LINK_PACKET_CASE(prefix, 2);                               \
    VARP_LINK_PACKET_CASE(prefix, 3);                               \
    default:                                                        \
      throw std::logic_error("invalid G10 link lane");              \
  }
    if (direction == 0u) {
      switch (event) {
        case LinkEventKind::kDebit:
          VARP_LINK_PACKET_SWITCH(io_requestCreditDebitPacket);
        case LinkEventKind::kBeat:
          VARP_LINK_PACKET_SWITCH(io_requestTxBeatPacket);
        case LinkEventKind::kRxEnqueue:
          VARP_LINK_PACKET_SWITCH(io_requestRxPacket);
        case LinkEventKind::kRxDequeue:
          VARP_LINK_PACKET_SWITCH(io_requestRxDequeuePacket);
        case LinkEventKind::kCreditReturn:
          VARP_LINK_PACKET_SWITCH(io_requestCreditReturnPacket);
      }
    } else if (direction == 1u) {
      switch (event) {
        case LinkEventKind::kDebit:
          VARP_LINK_PACKET_SWITCH(io_responseCreditDebitPacket);
        case LinkEventKind::kBeat:
          VARP_LINK_PACKET_SWITCH(io_responseTxBeatPacket);
        case LinkEventKind::kRxEnqueue:
          VARP_LINK_PACKET_SWITCH(io_responseRxPacket);
        case LinkEventKind::kRxDequeue:
          VARP_LINK_PACKET_SWITCH(io_responseRxDequeuePacket);
        case LinkEventKind::kCreditReturn:
          VARP_LINK_PACKET_SWITCH(io_responseCreditReturnPacket);
      }
    }
#undef VARP_LINK_PACKET_SWITCH
#undef VARP_LINK_PACKET_CASE
    throw std::logic_error("invalid G10 link direction");
  }

  bool link_event_valid(
      LinkEventKind event,
      std::uint32_t direction,
      std::uint32_t lane) const {
#define VARP_LINK_VALUE_CASE(prefix, index) \
  case index:                               \
    return model_->prefix##_##index != 0u
#define VARP_LINK_VALUE_SWITCH(prefix)      \
  switch (lane) {                          \
    VARP_LINK_VALUE_CASE(prefix, 0);        \
    VARP_LINK_VALUE_CASE(prefix, 1);        \
    VARP_LINK_VALUE_CASE(prefix, 2);        \
    VARP_LINK_VALUE_CASE(prefix, 3);        \
    default:                               \
      throw std::logic_error("invalid G10 link lane"); \
  }
    if (direction == 0u) {
      switch (event) {
        case LinkEventKind::kDebit:
          VARP_LINK_VALUE_SWITCH(io_requestCreditDebitValid);
        case LinkEventKind::kBeat:
          VARP_LINK_VALUE_SWITCH(io_requestTxBeatValid);
        case LinkEventKind::kRxEnqueue:
          VARP_LINK_VALUE_SWITCH(io_requestRxPacketValid);
        case LinkEventKind::kRxDequeue:
          VARP_LINK_VALUE_SWITCH(io_requestRxDequeueValid);
        case LinkEventKind::kCreditReturn:
          VARP_LINK_VALUE_SWITCH(io_requestCreditReturnValid);
      }
    } else if (direction == 1u) {
      switch (event) {
        case LinkEventKind::kDebit:
          VARP_LINK_VALUE_SWITCH(io_responseCreditDebitValid);
        case LinkEventKind::kBeat:
          VARP_LINK_VALUE_SWITCH(io_responseTxBeatValid);
        case LinkEventKind::kRxEnqueue:
          VARP_LINK_VALUE_SWITCH(io_responseRxPacketValid);
        case LinkEventKind::kRxDequeue:
          VARP_LINK_VALUE_SWITCH(io_responseRxDequeueValid);
        case LinkEventKind::kCreditReturn:
          VARP_LINK_VALUE_SWITCH(io_responseCreditReturnValid);
      }
    }
#undef VARP_LINK_VALUE_SWITCH
#undef VARP_LINK_VALUE_CASE
    throw std::logic_error("invalid G10 link direction");
  }

  std::uint32_t link_lane_value(
      bool fifo,
      std::uint32_t direction,
      std::uint32_t lane) const {
#define VARP_LINK_LANE_CASE(prefix, index) \
  case index:                              \
    return model_->prefix##_##index
#define VARP_LINK_LANE_SWITCH(prefix)      \
  switch (lane) {                         \
    VARP_LINK_LANE_CASE(prefix, 0);        \
    VARP_LINK_LANE_CASE(prefix, 1);        \
    VARP_LINK_LANE_CASE(prefix, 2);        \
    VARP_LINK_LANE_CASE(prefix, 3);        \
    default:                               \
      throw std::logic_error("invalid G10 link lane"); \
  }
    if (fifo && direction == 0u) {
      VARP_LINK_LANE_SWITCH(io_requestRxFifoOccupancy);
    }
    if (fifo && direction == 1u) {
      VARP_LINK_LANE_SWITCH(io_responseRxFifoOccupancy);
    }
    if (!fifo && direction == 0u) {
      VARP_LINK_LANE_SWITCH(io_requestCredits);
    }
    if (!fifo && direction == 1u) {
      VARP_LINK_LANE_SWITCH(io_responseCredits);
    }
#undef VARP_LINK_LANE_SWITCH
#undef VARP_LINK_LANE_CASE
    throw std::logic_error("invalid G10 link direction");
  }

  std::uint32_t link_beat_index(
      std::uint32_t direction,
      std::uint32_t lane) const {
#define VARP_LINK_INDEX_CASE(prefix, index) \
  case index:                               \
    return model_->prefix##_##index
#define VARP_LINK_INDEX_SWITCH(prefix)      \
  switch (lane) {                          \
    VARP_LINK_INDEX_CASE(prefix, 0);        \
    VARP_LINK_INDEX_CASE(prefix, 1);        \
    VARP_LINK_INDEX_CASE(prefix, 2);        \
    VARP_LINK_INDEX_CASE(prefix, 3);        \
    default:                               \
      throw std::logic_error("invalid G10 link lane"); \
  }
    if (direction == 0u) {
      VARP_LINK_INDEX_SWITCH(io_requestTxBeatIndex);
    }
    if (direction == 1u) {
      VARP_LINK_INDEX_SWITCH(io_responseTxBeatIndex);
    }
#undef VARP_LINK_INDEX_SWITCH
#undef VARP_LINK_INDEX_CASE
    throw std::logic_error("invalid G10 link direction");
  }

  std::vector<
      std::pair<const char*, varp::g10::LinkEventSnapshot>>
  snapshot_link_events() const {
    std::vector<
        std::pair<const char*, varp::g10::LinkEventSnapshot>>
        result;
    const auto link_count =
        static_cast<std::uint32_t>(model_->io_elaboratedLinkCount);
    if (link_count == 0u) {
      return result;
    }
    if (link_count > 4u) {
      throw std::logic_error("G10 RTL link count exceeds evidence ports");
    }
    constexpr std::array<
        std::pair<LinkEventKind, const char*>,
        5>
        event_names{{
            {LinkEventKind::kDebit, "debit"},
            {LinkEventKind::kBeat, "beat"},
            {LinkEventKind::kRxEnqueue, "rx_enqueue"},
            {LinkEventKind::kRxDequeue, "rx_dequeue"},
            {LinkEventKind::kCreditReturn, "credit_return"},
        }};
    for (std::uint32_t direction = 0u; direction < 2u; ++direction) {
      for (std::uint32_t lane = 0u; lane < link_count; ++lane) {
        const bool debit =
            link_event_valid(LinkEventKind::kDebit, direction, lane);
        const bool enqueue =
            link_event_valid(LinkEventKind::kRxEnqueue, direction, lane);
        const bool dequeue =
            link_event_valid(LinkEventKind::kRxDequeue, direction, lane);
        const bool returned =
            link_event_valid(
                LinkEventKind::kCreditReturn, direction, lane);
        const auto credits_before =
            link_lane_value(false, direction, lane);
        const auto fifo_before =
            link_lane_value(true, direction, lane);
        const auto credits_after_signed =
            static_cast<int>(credits_before) - (debit ? 1 : 0) +
            (returned ? 1 : 0);
        const auto fifo_after_signed =
            static_cast<int>(fifo_before) + (enqueue ? 1 : 0) -
            (dequeue ? 1 : 0);
        if (credits_after_signed < 0 || fifo_after_signed < 0) {
          throw std::logic_error("G10 link state underflow");
        }
        for (const auto& [event, name] : event_names) {
          if (!link_event_valid(event, direction, lane)) {
            continue;
          }
          result.emplace_back(
              name,
              varp::g10::LinkEventSnapshot{
                  snapshot_link_packet(event, direction, lane),
                  direction,
                  lane,
                  event == LinkEventKind::kBeat
                      ? link_beat_index(direction, lane)
                      : 0u,
                  credits_before,
                  static_cast<std::uint32_t>(credits_after_signed),
                  fifo_before,
                  static_cast<std::uint32_t>(fifo_after_signed),
                  link_count,
                  model_->io_elaboratedLinkWidthBits,
                  model_->io_elaboratedFixedLatencyCycles,
                  model_->io_elaboratedLinkFifoDepth,
                  model_->io_elaboratedCreditDepth,
                  model_->io_elaboratedCreditReturnCycles});
        }
      }
    }
    return result;
  }

  static std::uint64_t active_edge_index(
      std::uint64_t rising_cycles,
      std::uint64_t reset_baseline,
      const char* domain) {
    if (rising_cycles <= reset_baseline) {
      throw std::logic_error(
          std::string("G10 ") + domain +
          " event lacks an active rising edge");
    }
    return rising_cycles - reset_baseline - 1u;
  }

  std::uint64_t active_dram_cycle() const {
    if (!reset_released_ || dram_cycles_ < dram_reset_baseline_) {
      throw std::logic_error(
          "G10 DRAM event precedes the active clock interval");
    }
    return dram_cycles_ - dram_reset_baseline_;
  }

  std::uint64_t active_dram_edge_index() const {
    if (!reset_released_ || dram_cycles_ <= dram_reset_baseline_) {
      throw std::logic_error(
          "G10 DRAM clock lacks an active edge");
    }
    return dram_cycles_ - dram_reset_baseline_ - 1u;
  }

  std::uint32_t phase_value() const {
    return static_cast<std::uint32_t>(manager_.phase());
  }

  void validate_paths() const {
    if (!std::filesystem::is_regular_file(options_.config)) {
      throw std::invalid_argument("G10 DRAM INI does not exist");
    }
    if (!std::filesystem::is_directory(options_.output_dir) ||
        !std::filesystem::is_empty(options_.output_dir)) {
      throw std::invalid_argument(
          "G10 DRAM output directory must exist and be empty");
    }
    if (!std::filesystem::is_directory(options_.evidence_dir)) {
      throw std::invalid_argument(
          "G10 evidence directory must exist");
    }
    if (!options_.summary.parent_path().empty()) {
      std::filesystem::create_directories(
          options_.summary.parent_path());
    }
  }

  const LockedProfile& locked_profile() const {
    const auto profile = std::find_if(
        kLockedProfiles.begin(),
        kLockedProfiles.end(),
        [this](const LockedProfile& candidate) {
          return candidate.rate_mtps == options_.profile_rate;
        });
    if (profile == kLockedProfiles.end()) {
      throw std::logic_error("unknown validated G10 profile");
    }
    return *profile;
  }

  void validate_locked_profile() {
    const std::string bytes = read_binary(options_.config);
    actual_config_sha256_ = sha256(bytes);
    if (actual_config_sha256_ != options_.config_sha256) {
      throw std::runtime_error(
          "G10 INI SHA-256 differs from --config-sha256");
    }

    std::istringstream stream(bytes);
    std::ostringstream normalized;
    std::string line;
    std::optional<std::uint32_t> observed;
    while (std::getline(stream, line)) {
      const bool had_carriage_return =
          !line.empty() && line.back() == '\r';
      if (had_carriage_return) {
        line.pop_back();
      }
      const std::string prefix = "channels = ";
      if (line.rfind(prefix, 0u) == 0u) {
        if (observed) {
          throw std::runtime_error("G10 INI repeats channels");
        }
        observed = parse_u32(line.substr(prefix.size()), "INI channels");
        line = "channels = 1";
      }
      normalized << line;
      if (had_carriage_return) {
        normalized << '\r';
      }
      if (!stream.eof()) {
        normalized << '\n';
      }
    }
    if (!observed || *observed != kChannels) {
      throw std::runtime_error(
          "G10 INI channels differ from compiled RTL");
    }
    normalized_config_sha256_ = sha256(normalized.str());
    if (normalized_config_sha256_ != locked_profile().base_sha256) {
      throw std::runtime_error(
          "G10 INI is not the selected locked profile "
          "(only the channels field may differ)");
    }
  }

  void initialize_ports() {
    model_->io_mainClock = 0u;
    model_->io_linkClock = 0u;
    model_->io_memoryClock = 0u;
    model_->io_mainReset = 1u;
    model_->io_linkReset = 1u;
    model_->io_memoryReset = 1u;
    model_->io_currentEpoch = 0u;
    model_->io_prefetchDrain = 0u;
    model_->io_request_valid = 0u;
    model_->io_command_ready = 0u;
    model_->io_completion_valid = 0u;
    model_->io_terminal_ready = 1u;
    model_->io_consumerEnable = 0u;
    model_->io_measurementEnable = 0u;
    model_->eval();
    if (model_->io_elaboratedChannels != kChannels) {
      throw std::runtime_error(
          "G10 generated RTL channel count mismatch");
    }
    if (model_->io_elaboratedMemoryQueueDepth != 4u &&
        model_->io_elaboratedMemoryQueueDepth != 8u &&
        model_->io_elaboratedMemoryQueueDepth != 16u &&
        model_->io_elaboratedMemoryQueueDepth != 32u) {
      throw std::runtime_error(
          "G10 generated RTL memory queue depth mismatch");
    }
    if (model_->io_elaboratedConsumerNumerator == 0u ||
        model_->io_elaboratedConsumerDenominator == 0u ||
        model_->io_elaboratedConsumerFifoDepth == 0u ||
        model_->io_elaboratedReorderDepth < 16u) {
      throw std::runtime_error(
          "G10 generated RTL consumer configuration mismatch");
    }
    if (model_->io_elaboratedPrefetchPolicyId > 3u ||
        model_->io_elaboratedPrefetchDistance > 8u ||
        model_->io_elaboratedDoubleBufferDepth > 2u) {
      throw std::runtime_error(
          "G10 generated RTL prefetch configuration mismatch");
    }
    if (model_->io_elaboratedMappingPolicyId > 4u) {
      throw std::runtime_error(
          "G10 generated RTL mapping configuration mismatch");
    }
    const bool rtl_link_bypass = model_->io_structuralLinkBypass != 0u;
    if (rtl_link_bypass != !kLinked) {
      throw std::runtime_error(
          "G10 generated RTL topology differs from G10_TOPOLOGY");
    }
    if ((kLinked &&
         (model_->io_elaboratedHeaderBytes != 8u ||
          model_->io_elaboratedCrcBytes != 0u ||
          model_->io_elaboratedErrorRatePpm != 0u ||
          model_->io_elaboratedErrorSeed != 1u)) ||
        (!kLinked &&
         (model_->io_elaboratedHeaderBytes != 0u ||
          model_->io_elaboratedCrcBytes != 0u ||
          model_->io_elaboratedErrorRatePpm != 0u ||
          model_->io_elaboratedErrorSeed != 0u))) {
      throw std::runtime_error(
          "G10 generated RTL link framing configuration mismatch");
    }
  }

  void open_scheduler_ledgers() {
    constexpr const char* kHeader =
        "cycle,native_transaction_id,epoch,request_id,"
        "internal_burst_index,native_line_index,traffic_class,"
        "channel,rank,bankgroup,bank,target_row,open_valid,"
        "open_row,first_conflict\n";
    scheduler_warmup_.open(
        options_.output_dir / "g10_scheduler_warmup.csv");
    scheduler_measured_.open(
        options_.output_dir / "g10_scheduler_measured.csv");
    if (!scheduler_warmup_ || !scheduler_measured_) {
      throw std::runtime_error(
          "cannot create G10 scheduler instrumentation ledgers");
    }
    scheduler_warmup_ << kHeader;
    scheduler_measured_ << kHeader;
  }

  void accept_scheduler_event(
      const dramsim3::SchedulerEvent& event) {
    const auto found =
        scheduler_expectations_.find(event.native_transaction_id);
    if (found == scheduler_expectations_.end()) {
      throw std::logic_error(
          "G10 scheduler emitted an unknown or duplicate transaction");
    }
    const auto& expected = found->second;
    if (event.cycle != dram_cycles_ ||
        event.traffic_class != expected.traffic_class ||
        event.channel !=
            static_cast<int>(expected.coordinate.channel) ||
        event.rank != static_cast<int>(expected.coordinate.rank) ||
        event.bankgroup != 0 ||
        event.bank != static_cast<int>(expected.coordinate.bank) ||
        event.target_row != static_cast<int>(expected.coordinate.row) ||
        event.open_valid != (event.open_row >= 0) ||
        event.first_conflict !=
            (event.open_valid &&
             event.open_row != event.target_row)) {
      throw std::logic_error(
          "G10 scheduler instrumentation disagrees with native identity");
    }
    std::ofstream* ledger = nullptr;
    if (expected.identity.epoch == 0u) {
      ledger = &scheduler_warmup_;
      ++scheduler_warmup_count_;
    } else if (expected.identity.epoch == 1u) {
      ledger = &scheduler_measured_;
      ++scheduler_measured_count_;
      scheduler_measured_audit_events_.push_back(event);
      if (event.first_conflict) {
        ++measured_bank_conflicts_;
      }
    } else {
      throw std::logic_error(
          "G10 scheduler event has an unsupported epoch");
    }
    *ledger << event.cycle << ','
            << event.native_transaction_id << ','
            << expected.identity.epoch << ','
            << expected.identity.request_id << ','
            << expected.identity.internal_burst_index << ','
            << expected.identity.native_index << ','
            << static_cast<unsigned>(event.traffic_class) << ','
            << event.channel << ',' << event.rank << ','
            << event.bankgroup << ',' << event.bank << ','
            << event.target_row << ','
            << (event.open_valid ? 1 : 0) << ','
            << event.open_row << ','
            << (event.first_conflict ? 1 : 0) << '\n';
    if (!*ledger) {
      throw std::runtime_error(
          "cannot write G10 scheduler instrumentation ledger");
    }
    ++scheduler_event_count_;
    evidence_->scheduler_selected(
        time_fs_,
        active_dram_cycle(),
        phase_value(),
        event,
        expected.identity);
    scheduler_audit_events_.push_back(event);
    scheduler_expectations_.erase(found);
  }

  static int parse_trace_coordinate(
      const std::string& text,
      const char* field) {
    std::size_t consumed = 0u;
    const auto value = std::stoll(text, &consumed, 0);
    if (consumed != text.size() ||
        value < std::numeric_limits<int>::min() ||
        value > std::numeric_limits<int>::max()) {
      throw std::runtime_error(
          std::string("invalid DRAM command trace ") + field);
    }
    return static_cast<int>(value);
  }

  std::vector<CommandTraceRow> read_command_trace(
      std::uint32_t channel) const {
    const auto path =
        options_.output_dir /
        ("dramsim3ch_" + std::to_string(channel) + "cmd.trace");
    std::ifstream stream(path);
    if (!stream) {
      throw std::runtime_error(
          "missing G10 DRAM command trace for active channel");
    }
    std::vector<CommandTraceRow> rows;
    std::string line;
    while (std::getline(stream, line)) {
      std::istringstream fields(line);
      CommandTraceRow row;
      std::string row_text;
      std::string column_text;
      if (!(fields >> row.cycle >> row.command >> row.channel >>
            row.rank >> row.bankgroup >> row.bank >> row_text >>
            column_text)) {
        throw std::runtime_error("malformed G10 DRAM command trace");
      }
      std::string trailing;
      if (fields >> trailing) {
        throw std::runtime_error(
            "G10 DRAM command trace has trailing fields");
      }
      row.row = parse_trace_coordinate(row_text, "row");
      row.column = parse_trace_coordinate(column_text, "column");
      if (!rows.empty() && row.cycle < rows.back().cycle) {
        throw std::runtime_error(
            "G10 DRAM command trace cycles are not monotonic");
      }
      rows.push_back(std::move(row));
    }
    if (rows.empty()) {
      throw std::runtime_error("G10 DRAM command trace is empty");
    }
    return rows;
  }

  void validate_scheduler_against_command_traces() {
    using BankKey = std::tuple<int, int, int>;
    std::uint64_t traced_transactions = 0u;
    std::uint64_t audited_events = 0u;
    measured_channel_busy_cycles_.assign(kChannels, 0u);
    measured_channel_row_hits_.assign(kChannels, 0u);
    measured_channel_row_misses_.assign(kChannels, 0u);
    const auto measurement_end = dram_cycles_;
    if (measurement_end <= warmup_boundary_dram_cycle_) {
      throw std::logic_error("G10 DRAM measurement window is empty");
    }
    for (std::uint32_t channel = 0u; channel < kChannels; ++channel) {
      const auto trace = read_command_trace(channel);
      std::map<BankKey, int> open_rows;
      std::size_t trace_index = 0u;
      std::uint64_t channel_transactions = 0u;

      const auto apply = [&open_rows, &channel_transactions](
                             const CommandTraceRow& row) {
        const BankKey key{row.rank, row.bankgroup, row.bank};
        if (row.command == "activate") {
          open_rows[key] = row.row;
        } else if (
            row.command == "precharge" ||
            row.command == "refresh_bank" ||
            row.command == "read_p" ||
            row.command == "write_p") {
          open_rows.erase(key);
        } else if (
            row.command == "refresh" ||
            row.command == "self_refresh_enter") {
          for (auto it = open_rows.begin(); it != open_rows.end();) {
            if (std::get<0>(it->first) == row.rank) {
              it = open_rows.erase(it);
            } else {
              ++it;
            }
          }
        }
        if (row.command == "read" || row.command == "write" ||
            row.command == "read_p" || row.command == "write_p") {
          ++channel_transactions;
        }
      };

      for (const auto& event : scheduler_audit_events_) {
        if (event.channel != static_cast<int>(channel)) {
          continue;
        }
        while (trace_index < trace.size() &&
               trace[trace_index].cycle <= event.cycle) {
          apply(trace[trace_index]);
          ++trace_index;
        }
        const BankKey key{
            event.rank, event.bankgroup, event.bank};
        const auto open = open_rows.find(key);
        const bool reconstructed_valid = open != open_rows.end();
        const int reconstructed_row =
            reconstructed_valid ? open->second : -1;
        if (event.open_valid != reconstructed_valid ||
            event.open_row != reconstructed_row ||
            event.first_conflict !=
                (reconstructed_valid &&
                 reconstructed_row != event.target_row)) {
          throw std::logic_error(
              "G10 scheduler event disagrees with command-trace "
              "open-row reconstruction");
        }
        ++audited_events;
      }
      while (trace_index < trace.size()) {
        apply(trace[trace_index]);
        ++trace_index;
      }
      traced_transactions += channel_transactions;

      std::vector<std::pair<std::uint64_t, std::uint64_t>>
          data_intervals;
      for (const auto& row : trace) {
        const bool read =
            row.command == "read" || row.command == "read_p";
        const bool write =
            row.command == "write" || row.command == "write_p";
        if (!read && !write) {
          continue;
        }
        const auto start =
            row.cycle +
            (read ? locked_profile().read_latency
                  : locked_profile().write_latency);
        const auto end = start + 4u;
        const auto clipped_start =
            std::max(start, warmup_boundary_dram_cycle_);
        const auto clipped_end = std::min(end, measurement_end);
        if (clipped_start < clipped_end) {
          data_intervals.emplace_back(clipped_start, clipped_end);
        }
      }
      std::sort(data_intervals.begin(), data_intervals.end());
      std::uint64_t previous_end = warmup_boundary_dram_cycle_;
      for (const auto& interval : data_intervals) {
        if (interval.first < previous_end) {
          throw std::logic_error(
              "G10 DRAM data-bus intervals overlap");
        }
        measured_channel_busy_cycles_[channel] +=
            interval.second - interval.first;
        previous_end = interval.second;
      }
    }
    if (audited_events != scheduler_event_count_ ||
        traced_transactions != scheduler_event_count_ ||
        scheduler_measured_audit_events_.size() !=
            scheduler_measured_count_) {
      throw std::logic_error(
          "G10 command traces do not conserve scheduler transactions");
    }
    scheduler_trace_validated_ = true;
  }

  void validate_final_dram_stats() {
    std::ifstream stream(options_.output_dir / "dramsim3.json");
    if (!stream) {
      throw std::runtime_error("missing G10 DRAM final statistics");
    }
    nlohmann::json stats;
    stream >> stats;
    const auto measured_cycles =
        dram_cycles_ - warmup_boundary_dram_cycle_;
    if (!stats.is_object() || stats.size() != kChannels) {
      throw std::logic_error(
          "G10 DRAM final-stat channel inventory differs");
    }
    const auto counter = [](const nlohmann::json& channel_stats,
                            const char* name) -> std::uint64_t {
      if (!channel_stats.contains(name) ||
          !channel_stats.at(name).is_number_unsigned()) {
        throw std::logic_error(
            std::string("G10 DRAM final-stat counter differs: ") +
            name);
      }
      return channel_stats.at(name).get<std::uint64_t>();
    };
    for (std::size_t channel = 0u; channel < kChannels; ++channel) {
      const auto key = std::to_string(channel);
      if (!stats.contains(key) || !stats.at(key).is_object()) {
        throw std::logic_error(
            "G10 DRAM final-stat channel key differs");
      }
      const auto& item = stats.at(key);
      const auto reads = counter(item, "num_read_cmds");
      const auto writes = counter(item, "num_write_cmds");
      const auto hits =
          counter(item, "num_read_row_hits") +
          counter(item, "num_write_row_hits");
      const auto scheduled = static_cast<std::uint64_t>(
          std::count_if(
              scheduler_measured_audit_events_.begin(),
              scheduler_measured_audit_events_.end(),
              [channel](const dramsim3::SchedulerEvent& event) {
                return event.channel == static_cast<int>(channel);
              }));
      if (counter(item, "channel") != channel ||
          counter(item, "num_cycles") != measured_cycles ||
          reads + writes != scheduled || hits > reads + writes) {
        throw std::logic_error(
            "G10 DRAM final statistics differ from raw metrics");
      }
      measured_channel_row_hits_[channel] = hits;
      measured_channel_row_misses_[channel] = reads + writes - hits;
    }
    dram_final_stats_validated_ = true;
  }

  void drive_inputs() {
    const bool running = reset_released_;
    model_->io_currentEpoch =
        manager_.phase() <= RunPhase::kWarmupBoundary ? 0u : 1u;
    model_->io_measurementEnable =
        manager_.phase() >= RunPhase::kMeasurementOffering ? 1u : 0u;
    model_->io_prefetchDrain =
        manager_.prefetch_drain_requested() ? 1u : 0u;
    const auto& offer = manager_.offer();
    model_->io_request_valid = running && offer ? 1u : 0u;
    if (offer) {
      set_wide(
          model_->io_request_payload,
          varp::contract::pack(offer->request));
    }
    // The native bridge is finite: every accepted transaction occupies a slot
    // until its DRAMsim3 completion callback. Reserve the maximum two 64-byte
    // transactions carried by one 128-byte RTL command before asserting ready.
    model_->io_command_ready =
        running &&
                resident_native_transactions() + 2u <=
                    kNativeBridgeCapacity
            ? 1u
            : 0u;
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

  static void toggle(bool due, Clock& clock, CData& signal) {
    if (!due) {
      return;
    }
    clock.high = !clock.high;
    signal = clock.high;
    clock.next_edge_fs += clock.half_period_fs;
    if (clock.high) {
      ++clock.rising_cycles;
    }
  }

  CommandSnapshot snapshot_command() const {
    CommandSnapshot result;
    result.request = get_wide(model_->io_command_payload_request);
    const auto request = varp::contract::unpack_request(result.request);
    result.epoch = model_->io_command_payload_epoch;
    result.request_id = request.request_id;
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

  void accept_command(const CommandSnapshot& command) {
    if (command.operation != Operation::kRead) {
      throw std::runtime_error("G10 workload emitted a non-read command");
    }
    const auto request = varp::contract::unpack_request(command.request);
    const auto transactions =
        varp::g06::make_native_transactions(command, geometry_);
    aggregator_.begin(
        command, static_cast<std::uint32_t>(transactions.size()));
    if (!completion_semantics_
             .emplace(
                 key(command),
                 CompletionSemantics{
                     varp::g10::expected_payload_tag(
                         options_.seed,
                         request.address_bytes,
                         request.length_bytes),
                     request.flags})
             .second) {
      throw std::logic_error("G10 duplicate command semantics");
    }
    for (const auto& transaction : transactions) {
      issue_queues_.at(transaction.coordinate.channel)
          .push_back(PendingNative{command, transaction, time_fs_});
    }
    if (resident_native_transactions() > kNativeBridgeCapacity) {
      throw std::logic_error(
          "G10 native bridge capacity exceeded");
    }
  }

  bool issue_dram_transactions() {
    if (!reset_released_) {
      return false;
    }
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
      identity = callbacks_.enqueue(identity);
      if (!scheduler_expectations_
               .emplace(
                   identity.issue_serial,
                   SchedulerExpectation{
                       identity,
                       pending.transaction.coordinate,
                       pending.command.traffic_class})
               .second) {
        throw std::logic_error(
            "G10 duplicate scheduler instrumentation identity");
      }
      evidence_->native_issued(
          time_fs_,
          active_dram_cycle(),
          phase_value(),
          pending.command.traffic_class,
          identity,
          pending.transaction.coordinate);
      if (!memory_->AddInstrumentedTransaction(
              address,
              is_write,
              identity.issue_serial,
              pending.command.traffic_class)) {
        throw std::logic_error(
            "G10 instrumented AddTransaction failed after "
            "WillAcceptTransaction");
      }
      queue.pop_front();
      progress = true;
    }
    return progress;
  }

  std::uint64_t resident_native_transactions() const {
    std::uint64_t result = 0u;
    for (const auto& queue : issue_queues_) {
      result += queue.size();
    }
    return result + callbacks_.outstanding();
  }

  void accept_callback(const NativeIdentity& identity) {
    evidence_->native_callback(
        time_fs_, active_dram_cycle(), phase_value(), identity);
    auto completion = aggregator_.record(identity);
    if (!completion) {
      return;
    }
    const auto found = completion_semantics_.find(key(identity));
    if (found == completion_semantics_.end()) {
      throw std::logic_error("G10 callback lacks completion semantics");
    }
    completion->request_data_tag = found->second.data_tag;
    completion->flags = found->second.flags;
    completion_semantics_.erase(found);
    completion_queue_.push_back(
        CompletionEnvelope{*completion, time_fs_});
  }

  DrainState drain_state() const {
    std::uint64_t issue_entries = completion_queue_.size();
    for (const auto& queue : issue_queues_) {
      issue_entries += queue.size();
    }
    return DrainState{
        model_->io_memoryQueueOccupancy,
        model_->io_transportEmpty ? 0u : 1u,
        static_cast<std::uint64_t>(
            model_->io_outstandingOccupancy +
            model_->io_memoryReorderOccupancy
#if VARP_G10_LINKED
            + model_->io_memoryIngressOccupancy
#endif
            ),
        model_->io_tokenOccupancy,
        issue_entries + aggregator_.pending_commands(),
        callbacks_.captured(),
        callbacks_.outstanding(),
        model_->io_prefetchInFlightLines,
        model_->io_prefetchWaiterLines,
        model_->io_prefetchValidLines,
        model_->io_creditsBalanced != 0u,
    };
  }

  RtlMetricSnapshot rtl_metric_snapshot() const {
    return RtlMetricSnapshot{
        model_->io_acceptedRequests,
        model_->io_parentRequestsIssued,
        model_->io_internalBurstsIssued,
        model_->io_completedRequests,
        model_->io_deliveredPayloadBytes,
        model_->io_consumedPayloadBytes,
        model_->io_starvationMainCycles,
        model_->io_linkWaitMainCycles,
        model_->io_mainReorderWaitMainCycles,
        model_->io_memoryIngressReorderWaitCycles,
        model_->io_linkCycles,
        get_small_wide(model_->io_totalWireBytes),
        get_small_wide(model_->io_totalBusyBeats),
        get_small_wide(model_->io_totalCreditStallCycles),
        get_small_wide(model_->io_totalRxFifoStallCycles)};
  }

  static std::uint64_t metric_delta(
      std::uint64_t final_value,
      std::uint64_t baseline,
      const char* name) {
    if (final_value < baseline) {
      throw std::logic_error(
          std::string("G10 RTL metric counter regressed: ") + name);
    }
    return final_value - baseline;
  }

  bool advance_phase() {
    const auto state = drain_state();
    if (manager_.phase() == RunPhase::kWarmupBoundary &&
        state.fully_drained()) {
      rtl_metric_baseline_ = rtl_metric_snapshot();
      measurement_start_fs_ = time_fs_;
      memory_->ResetStats();
      manager_.confirm_warmup_boundary(
          state,
          varp::g10::DramBaseline{
              dram_cycles_,
              {callbacks_.accepted_count(), callbacks_.callback_count()}});
      warmup_boundary_dram_cycle_ = dram_cycles_;
      return true;
    }
    if (manager_.phase() == RunPhase::kMeasurementQuiescent &&
        state.quiescent_except_valid_prefetch()) {
      manager_.confirm_measurement_quiescent(state);
      return true;
    }
    if (manager_.phase() == RunPhase::kPrefetchDraining &&
        model_->io_prefetchDrainDone && state.fully_drained()) {
      manager_.confirm_prefetch_drained(state);
      return true;
    }
    return false;
  }

  void require_rtl_clean() const {
    if (model_->io_ordinalExhausted ||
        model_->io_measurementAccepted != manager_.measured_accepted() ||
        model_->io_measurementTerminal != manager_.measured_terminal() ||
        model_->io_measurementBufferedBytes != 0u ||
        !measurement_complete_seen_ ||
        !model_->io_transportEmpty ||
        !model_->io_creditsBalanced ||
        model_->io_memoryQueueOccupancy != 0u ||
        model_->io_memoryReorderOccupancy != 0u ||
        model_->io_outstandingOccupancy != 0u ||
        model_->io_tokenOccupancy != 0u ||
        model_->io_prefetchActiveTiles != 0u ||
        model_->io_prefetchInFlightLines != 0u ||
        model_->io_prefetchValidLines != 0u ||
        model_->io_prefetchWaiterLines != 0u) {
      std::ostringstream message;
      message
          << "G10 final RTL conservation failed"
          << " ordinal_exhausted="
          << static_cast<unsigned>(model_->io_ordinalExhausted)
          << " measurement_accepted=" << model_->io_measurementAccepted
          << " measurement_terminal=" << model_->io_measurementTerminal
          << " measurement_buffered="
          << model_->io_measurementBufferedBytes
          << " measurement_complete_seen="
          << measurement_complete_seen_
          << " transport_empty="
          << static_cast<unsigned>(model_->io_transportEmpty)
          << " credits_balanced="
          << static_cast<unsigned>(model_->io_creditsBalanced)
          << " memory_queue="
          << static_cast<unsigned>(model_->io_memoryQueueOccupancy)
          << " memory_reorder="
          << static_cast<unsigned>(model_->io_memoryReorderOccupancy)
          << " outstanding="
          << static_cast<unsigned>(model_->io_outstandingOccupancy)
          << " token="
          << static_cast<unsigned>(model_->io_tokenOccupancy)
          << " prefetch_active="
          << static_cast<unsigned>(model_->io_prefetchActiveTiles)
          << " prefetch_inflight="
          << static_cast<unsigned>(model_->io_prefetchInFlightLines)
          << " prefetch_valid="
          << static_cast<unsigned>(model_->io_prefetchValidLines)
          << " prefetch_waiters="
          << static_cast<unsigned>(model_->io_prefetchWaiterLines);
      throw std::logic_error(message.str());
    }
#if VARP_G10_LINKED
    if (model_->io_memoryIngressOccupancy != 0u ||
        model_->io_memoryIngressDuplicates != 0u ||
        model_->io_memoryIngressInvalidPackets != 0u ||
        model_->io_memoryIngressOldEpochPackets != 0u ||
        model_->io_mainDuplicateResponses != 0u ||
        model_->io_mainInvalidResponses != 0u ||
        model_->io_mainOldEpochResponses != 0u ||
        model_->io_prefetchErrors != 0u) {
      throw std::logic_error("G10 linked RTL reported a correctness error");
    }
#endif
    if (!completion_semantics_.empty() || !completion_queue_.empty()) {
      throw std::logic_error("G10 native completion state is not empty");
    }
  }

  void write_summary(
      std::uint64_t main_cycles,
      std::uint64_t link_cycles,
      std::uint64_t memory_cycles) const {
    if (!rtl_metric_baseline_) {
      throw std::logic_error("G10 RTL metric baseline was not captured");
    }
    const auto final_metrics = rtl_metric_snapshot();
    const auto& baseline = *rtl_metric_baseline_;
    std::ofstream stream(options_.summary);
    if (!stream) {
      throw std::runtime_error("cannot create G10 summary");
    }
    stream << "{\n"
           << "  \"status\": \"succeeded_component\",\n"
           << "  \"execution_case_id\": \""
           << options_.execution_case_id << "\",\n"
           << "  \"original_case_id\": \""
           << options_.original_case_id << "\",\n"
           << "  \"resolved_execution_config_sha256\": \""
           << options_.resolved_config_sha256 << "\",\n"
           << "  \"backend_elaboration_key_sha256\": \""
           << options_.elaboration_key_sha256 << "\",\n"
           << "  \"backend_runtime_key_sha256\": \""
           << options_.runtime_key_sha256 << "\",\n"
           << "  \"repetition\": " << options_.repetition << ",\n"
           << "  \"topology\": \"" << (kLinked ? "linked" : "direct")
           << "\",\n"
           << "  \"channels\": " << kChannels << ",\n"
           << "  \"profile_rate_mtps\": " << options_.profile_rate << ",\n"
           << "  \"config_sha256\": \"" << actual_config_sha256_ << "\",\n"
           << "  \"normalized_profile_sha256\": \""
           << normalized_config_sha256_ << "\",\n"
           << "  \"main_period_fs\": " << options_.main_period_fs << ",\n"
           << "  \"main_phase_fs\": " << options_.main_phase_fs << ",\n"
           << "  \"link_period_fs\": " << options_.link_period_fs << ",\n"
           << "  \"link_phase_fs\": " << options_.link_phase_fs << ",\n"
           << "  \"memory_period_fs\": " << options_.memory_period_fs << ",\n"
           << "  \"memory_phase_fs\": " << options_.memory_phase_fs << ",\n"
           << "  \"dram_period_fs\": " << dram_period_fs_ << ",\n"
           << "  \"dram_phase_fs\": " << options_.dram_phase_fs << ",\n"
           << "  \"workload\": \""
           << varp::g10::workload_name(options_.workload) << "\",\n"
           << "  \"seed\": " << options_.seed << ",\n"
           << "  \"max_in_flight\": " << options_.max_in_flight << ",\n"
           << "  \"native_bridge_capacity\": "
           << kNativeBridgeCapacity << ",\n"
           << "  \"memory_queue_depth\": "
           << static_cast<unsigned>(
                  model_->io_elaboratedMemoryQueueDepth)
           << ",\n"
           << "  \"consumer_numerator\": "
           << model_->io_elaboratedConsumerNumerator << ",\n"
           << "  \"consumer_denominator\": "
           << model_->io_elaboratedConsumerDenominator << ",\n"
           << "  \"consumer_fifo_depth\": "
           << static_cast<unsigned>(
                  model_->io_elaboratedConsumerFifoDepth)
           << ",\n"
           << "  \"reorder_depth\": "
           << static_cast<unsigned>(model_->io_elaboratedReorderDepth)
           << ",\n"
           << "  \"mapping_policy_id\": "
           << static_cast<unsigned>(
                  model_->io_elaboratedMappingPolicyId)
           << ",\n"
           << "  \"prefetch_policy_id\": "
           << static_cast<unsigned>(
                  model_->io_elaboratedPrefetchPolicyId)
           << ",\n"
           << "  \"prefetch_distance_tiles\": "
           << static_cast<unsigned>(
                  model_->io_elaboratedPrefetchDistance)
           << ",\n"
           << "  \"double_buffer_depth\": "
           << static_cast<unsigned>(
                  model_->io_elaboratedDoubleBufferDepth)
           << ",\n"
           << "  \"link_header_bytes\": "
           << static_cast<unsigned>(model_->io_elaboratedHeaderBytes)
           << ",\n"
           << "  \"link_crc_bytes\": "
           << static_cast<unsigned>(model_->io_elaboratedCrcBytes)
           << ",\n"
           << "  \"link_error_rate_ppm\": "
           << model_->io_elaboratedErrorRatePpm << ",\n"
           << "  \"link_error_seed\": "
           << model_->io_elaboratedErrorSeed << ",\n"
           << "  \"warmup_requests\": 1,\n"
           << "  \"measured_requests\": "
           << manager_.measured_terminal() << ",\n"
           << "  \"measured_payload_bytes\": "
           << manager_.measured_payload_bytes() << ",\n"
           << "  \"scheduler_warmup_transactions\": "
           << scheduler_warmup_count_ << ",\n"
           << "  \"scheduler_measured_transactions\": "
           << scheduler_measured_count_ << ",\n"
           << "  \"measured_bank_conflicts\": "
           << measured_bank_conflicts_ << ",\n"
           << "  \"scheduler_trace_validated\": "
           << (scheduler_trace_validated_ ? "true" : "false") << ",\n"
           << "  \"dram_final_stats_validated\": "
           << (dram_final_stats_validated_ ? "true" : "false")
           << ",\n"
           << "  \"warmup_boundary_dram_cycle\": "
           << warmup_boundary_dram_cycle_ << ",\n"
           << "  \"final_dram_cycle\": " << dram_cycles_ << ",\n"
           << "  \"measurement_start_fs\": "
           << measurement_start_fs_ << ",\n"
           << "  \"measurement_end_fs\": " << time_fs_ << ",\n"
           << "  \"measurement_main_cycles\": "
           << model_->io_measurementIntervalMainCycles << ",\n"
           << "  \"measurement_link_cycles\": "
           << metric_delta(
                  final_metrics.link_cycles,
                  baseline.link_cycles,
                  "link_cycles")
           << ",\n"
           << "  \"measurement_memory_fpga_cycles\": "
           << model_->io_memoryFpgaCycles << ",\n"
           << "  \"rtl_requests_accepted\": "
           << metric_delta(
                  final_metrics.accepted_requests,
                  baseline.accepted_requests,
                  "accepted_requests")
           << ",\n"
           << "  \"rtl_requests_issued\": "
           << metric_delta(
                  final_metrics.parent_requests_issued,
                  baseline.parent_requests_issued,
                  "parent_requests_issued")
           << ",\n"
           << "  \"rtl_internal_bursts_issued\": "
           << metric_delta(
                  final_metrics.internal_bursts_issued,
                  baseline.internal_bursts_issued,
                  "internal_bursts_issued")
           << ",\n"
           << "  \"rtl_requests_completed\": "
           << metric_delta(
                  final_metrics.completed_requests,
                  baseline.completed_requests,
                  "completed_requests")
           << ",\n"
           << "  \"rtl_delivered_payload_bytes\": "
           << metric_delta(
                  final_metrics.delivered_payload_bytes,
                  baseline.delivered_payload_bytes,
                  "delivered_payload_bytes")
           << ",\n"
           << "  \"rtl_consumed_payload_bytes\": "
           << metric_delta(
                  final_metrics.consumed_payload_bytes,
                  baseline.consumed_payload_bytes,
                  "consumed_payload_bytes")
           << ",\n"
           << "  \"consumer_active_main_cycles\": "
           << model_->io_measurementConsumerActiveMainCycles << ",\n"
           << "  \"rtl_npu_starvation_main_cycles\": "
           << metric_delta(
                  final_metrics.starvation_main_cycles,
                  baseline.starvation_main_cycles,
                  "starvation_main_cycles")
           << ",\n"
           << "  \"rtl_link_wait_main_cycles\": "
           << metric_delta(
                  final_metrics.link_wait_main_cycles,
                  baseline.link_wait_main_cycles,
                  "link_wait_main_cycles")
           << ",\n"
           << "  \"rtl_main_reorder_wait_main_cycles\": "
           << metric_delta(
                  final_metrics.main_reorder_wait_main_cycles,
                  baseline.main_reorder_wait_main_cycles,
                  "main_reorder_wait_main_cycles")
           << ",\n"
           << "  \"rtl_memory_ingress_reorder_wait_cycles\": "
           << metric_delta(
                  final_metrics.memory_ingress_reorder_wait_cycles,
                  baseline.memory_ingress_reorder_wait_cycles,
                  "memory_ingress_reorder_wait_cycles")
           << ",\n"
           << "  \"rtl_wire_bytes\": "
           << metric_delta(
                  final_metrics.wire_bytes,
                  baseline.wire_bytes,
                  "wire_bytes")
           << ",\n"
           << "  \"rtl_link_busy_beats\": "
           << metric_delta(
                  final_metrics.link_busy_beats,
                  baseline.link_busy_beats,
                  "link_busy_beats")
           << ",\n"
           << "  \"rtl_link_credit_stall_cycles\": "
           << metric_delta(
                  final_metrics.link_credit_stall_cycles,
                  baseline.link_credit_stall_cycles,
                  "link_credit_stall_cycles")
           << ",\n"
           << "  \"rtl_link_rx_fifo_stall_cycles\": "
           << metric_delta(
                  final_metrics.link_rx_fifo_stall_cycles,
                  baseline.link_rx_fifo_stall_cycles,
                  "link_rx_fifo_stall_cycles")
           << ",\n"
           << "  \"rtl_memory_command_wait_cycles\": "
           << model_->io_memoryCommandWaitCycles << ",\n"
           << "  \"rtl_memory_queue_occupancy_area\": "
           << get_small_wide(model_->io_memoryQueueOccupancyArea)
           << ",\n  \"dram_channel_busy_cycles\": [";
    for (std::size_t channel = 0u; channel < kChannels; ++channel) {
      stream << (channel == 0u ? "" : ", ")
             << measured_channel_busy_cycles_.at(channel);
    }
    stream << "],\n  \"dram_channel_row_hits\": [";
    for (std::size_t channel = 0u; channel < kChannels; ++channel) {
      stream << (channel == 0u ? "" : ", ")
             << measured_channel_row_hits_.at(channel);
    }
    stream << "],\n  \"dram_channel_row_misses\": [";
    for (std::size_t channel = 0u; channel < kChannels; ++channel) {
      stream << (channel == 0u ? "" : ", ")
             << measured_channel_row_misses_.at(channel);
    }
    stream << "],\n"
           << "  \"main_cycles\": " << main_cycles << ",\n"
           << "  \"link_cycles\": " << link_cycles << ",\n"
           << "  \"memory_cycles\": " << memory_cycles << "\n"
           << "}\n";
    stream.flush();
    if (!stream) {
      throw std::runtime_error("cannot flush G10 summary");
    }
  }

  Options options_;
  RunManagerCore manager_;
  DerivedGeometry geometry_;
  std::vector<std::deque<PendingNative>> issue_queues_;
  OrderedCallbackTable callbacks_;
  CompletionAggregator aggregator_;
  std::map<CommandKey, CompletionSemantics> completion_semantics_;
  std::map<std::uint64_t, SchedulerExpectation>
      scheduler_expectations_;
  std::vector<dramsim3::SchedulerEvent> scheduler_audit_events_;
  std::deque<CompletionEnvelope> completion_queue_;
  std::unique_ptr<VerilatedContext> context_;
  std::unique_ptr<VG10CosimTop> model_;
  std::unique_ptr<varp::g10::EvidenceWriter> evidence_;
  std::unique_ptr<dramsim3::MemorySystem> memory_;
  std::uint64_t time_fs_{};
  std::uint64_t dram_period_fs_{};
  std::uint64_t dram_cycles_{};
  std::uint64_t main_reset_baseline_{};
  std::uint64_t link_reset_baseline_{};
  std::uint64_t memory_reset_baseline_{};
  std::uint64_t dram_reset_baseline_{};
  std::uint64_t warmup_boundary_dram_cycle_{};
  std::uint64_t measurement_start_fs_{};
  std::optional<RtlMetricSnapshot> rtl_metric_baseline_;
  std::uint64_t scheduler_event_count_{};
  std::uint64_t scheduler_warmup_count_{};
  std::uint64_t scheduler_measured_count_{};
  std::uint64_t measured_bank_conflicts_{};
  std::vector<dramsim3::SchedulerEvent>
      scheduler_measured_audit_events_;
  std::vector<std::uint64_t> measured_channel_busy_cycles_;
  std::vector<std::uint64_t> measured_channel_row_hits_;
  std::vector<std::uint64_t> measured_channel_row_misses_;
  std::ofstream scheduler_warmup_;
  std::ofstream scheduler_measured_;
  bool scheduler_trace_validated_{};
  bool dram_final_stats_validated_{};
  std::string actual_config_sha256_;
  std::string normalized_config_sha256_;
  bool reset_released_{};
  bool measurement_complete_seen_{};
};

}  // namespace

int main(int argc, char** argv) {
  try {
    Simulation simulation(parse_options(argc, argv));
    return simulation.run();
  } catch (const std::exception& error) {
    std::cerr << "G10_COSIM_ERROR: " << error.what() << '\n';
    return 1;
  }
}
