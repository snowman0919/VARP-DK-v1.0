#include "g10_evidence_writer.hpp"

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>

namespace {

struct TempDirectory {
  std::filesystem::path path;

  explicit TempDirectory(const char* label) {
    const auto nonce = static_cast<std::uint64_t>(
        std::chrono::steady_clock::now().time_since_epoch().count());
    path = std::filesystem::temp_directory_path() /
           (std::string("varp-") + label + "-" + std::to_string(nonce));
    if (!std::filesystem::create_directory(path)) {
      throw std::runtime_error("cannot create evidence-writer test root");
    }
  }

  ~TempDirectory() {
    std::error_code error;
    std::filesystem::remove_all(path, error);
  }
};

void require(bool condition, const char* message) {
  if (!condition) {
    throw std::logic_error(message);
  }
}

template <typename Callable>
void require_throws(Callable&& callable, const char* message) {
  bool threw = false;
  try {
    callable();
  } catch (const std::exception&) {
    threw = true;
  }
  require(threw, message);
}

std::uint64_t line_count(const std::filesystem::path& path) {
  std::ifstream stream(path);
  std::uint64_t count = 0u;
  std::string line;
  while (std::getline(stream, line)) {
    ++count;
  }
  return count;
}

varp::contract::Request request(
    std::uint32_t request_id,
    std::uint32_t epoch) {
  return varp::contract::Request{
      request_id,
      request_id,
      0u,
      128u,
      0u,
      0u,
      0u,
      1u,
      0u,
      0u,
      static_cast<std::uint8_t>(epoch == 0u ? 1u : 0u),
      0u};
}

void emit_lifecycle(
    varp::g10::EvidenceWriter& writer,
    std::uint32_t epoch,
    std::uint32_t request_id,
    std::uint64_t native_id) {
  const auto req = request(request_id, epoch);
  constexpr std::uint64_t kTag = 99u;
  const auto run_phase = epoch == 0u ? 2u : 4u;
  writer.request_accepted(
      10u, 1u, epoch, run_phase, 0u, req, kTag);
  writer.queue_accepted(
      15u,
      2u,
      run_phase,
      varp::g10::QueueEventSnapshot{
          2u,
          epoch,
          req,
          0u,
          2u,
          0u,
          0u,
          0u,
          0u,
          1u,
          0u,
          true,
          false});
  writer.queue_selected(
      20u,
      3u,
      run_phase,
      varp::g10::QueueEventSnapshot{
          3u,
          epoch,
          req,
          0u,
          2u,
          1u,
          0u,
          1u,
          1u,
          0u,
          0u,
          false,
          true});
  writer.command_selected(
      20u,
      2u,
      run_phase,
      varp::g06::CommandSnapshot{
          varp::contract::pack(req),
          epoch,
          request_id,
          0u,
          1u,
          0u,
          128u,
          varp::g06::Operation::kRead,
          0u,
          0u,
          0u,
          0u,
          0u,
          0u});
  const varp::g06::NativeIdentity identity{
      epoch,
      request_id,
      0u,
      0u,
      1u,
      0u,
      varp::g06::Operation::kRead,
      0u,
      0u,
      false,
      native_id,
      0u,
      64u};
  const varp::g06::DramCoordinate coordinate{0u, 0u, 0u, 0u, 0u};
  writer.native_issued(
      30u, 3u, run_phase, 0u, identity, coordinate);
  writer.scheduler_selected(
      30u,
      3u,
      run_phase,
      dramsim3::SchedulerEvent{
          3u, native_id, 0u, 0, 0, 0, 0, 0, false, -1, false},
      identity);
  writer.native_callback(40u, 4u, run_phase, identity);
  writer.terminal(
      50u,
      5u,
      epoch,
      run_phase,
      0u,
      varp::contract::Response{
          request_id,
          request_id,
          0u,
          128u,
          kTag,
          0u,
          0u,
          req.flags,
          0u,
          0u});
}

}  // namespace

int main() {
  try {
    TempDirectory complete("g10-evidence-writer-complete");
    {
      varp::g10::EvidenceWriter writer(complete.path);
      writer.clock_edge(1u, "main", 0u, 0u, 1u);
      emit_lifecycle(writer, 0u, 0x7fffffffu, 0u);
      writer.clock_edge(2u, "main", 1u, 1u, 4u);
      writer.occupancy(
          2u,
          "main",
          1u,
          1u,
          4u,
          varp::g10::OccupancySnapshot{
              1u, 2u, 3u, 4u, 5u, 6u, 7u, 8u, true, false});
      emit_lifecycle(writer, 1u, 0u, 1u);
      writer.prefetch_command(
          60u,
          6u,
          4u,
          varp::g10::PrefetchCommandSnapshot{
              6u, 1u, 0u, 0u, 1u, 128u, 128u, 1u,
              0u, 0u, 6u, {}, 0u, false, true, 0u});
      writer.prefetch_result(
          70u,
          7u,
          4u,
          varp::g10::PrefetchResultSnapshot{
              0u, false, true, false, false, false, false, false,
              false, false, false, 0u, 0u, 0u, {}, 0u, 0u});
      const auto link_packet = varp::g10::LinkPacketSnapshot{
          varp::contract::pack(request(0u, 1u)),
          1u,
          0u,
          0u,
          false,
          24u};
      const auto link_event = varp::g10::LinkEventSnapshot{
          link_packet,
          0u,
          0u,
          0u,
          1u,
          1u,
          0u,
          0u,
          1u,
          64u,
          2u,
          4u,
          2u,
          1u};
      writer.link_event("beat", 80u, 8u, 4u, link_event);
      auto invalid_link_event = link_event;
      invalid_link_event.beat_index = 3u;
      require_throws(
          [&writer, &invalid_link_event]() {
            writer.link_event(
                "beat", 81u, 9u, 4u, invalid_link_event);
          },
          "invalid link beat was not rejected");
      writer.require_conserved(1u);
      require(
          line_count(complete.path / "response_events.csv") == 2u &&
              line_count(complete.path / "clock_events.csv") == 2u,
          "conservation did not flush evidence before success");
    }
    require(
        line_count(complete.path / "warmup_events.csv") == 8u,
        "warmup lifecycle row count mismatch");
    require(
        line_count(complete.path / "demand_ledger.csv") == 2u &&
            line_count(complete.path / "burst_events.csv") == 2u &&
            line_count(complete.path / "mapping_events.csv") == 2u &&
            line_count(complete.path / "dram_events.csv") == 4u &&
            line_count(complete.path / "response_events.csv") == 2u &&
            line_count(complete.path / "consumer_events.csv") == 2u &&
            line_count(complete.path / "clock_events.csv") == 2u &&
            line_count(complete.path / "occupancy_events.csv") == 2u &&
            line_count(complete.path / "queue_warmup_events.csv") == 3u &&
            line_count(complete.path / "queue_events.csv") == 3u &&
            line_count(complete.path / "prefetch_warmup_events.csv") == 1u &&
            line_count(complete.path / "prefetch_events.csv") == 3u &&
            line_count(complete.path / "link_warmup_events.csv") == 1u &&
            line_count(complete.path / "link_events.csv") == 2u,
        "measured lifecycle row count mismatch");

    TempDirectory duplicate("g10-evidence-writer-duplicate");
    {
      varp::g10::EvidenceWriter writer(duplicate.path);
      const auto req = request(1u, 1u);
      writer.request_accepted(1u, 1u, 1u, 4u, 0u, req, 7u);
      require_throws(
          [&writer, &req]() {
            writer.request_accepted(
                2u, 2u, 1u, 4u, 0u, req, 7u);
          },
          "duplicate demand acceptance was not rejected");
      require_throws(
          [&writer]() { writer.require_conserved(1u); },
          "incomplete demand lifecycle was not rejected");
    }

    std::cout
        << "G10_EVIDENCE_WRITER PASS warmup_events=7 "
        << "measured_demand=1 measured_native=1 clocks=1 "
        << "occupancy=1 queue_events=2 prefetch_events=2 link_events=1 "
        << "mutations=3\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "G10_EVIDENCE_WRITER FAIL: " << error.what() << '\n';
    return 1;
  }
}
