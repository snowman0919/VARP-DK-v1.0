#if defined(__GNUC__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-parameter"
#endif
#include "memory_system.h"
#if defined(__GNUC__)
#pragma GCC diagnostic pop
#endif

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

struct TempDirectory {
  std::filesystem::path path;

  explicit TempDirectory(const std::filesystem::path& base) {
    const auto nonce = static_cast<std::uint64_t>(
        std::chrono::steady_clock::now().time_since_epoch().count());
    for (std::uint32_t attempt = 0u; attempt < 100u; ++attempt) {
      path = base /
             ("varp-g10-dramsim-instrumentation-" +
              std::to_string(nonce) + "-" + std::to_string(attempt));
      if (std::filesystem::create_directory(path)) {
        return;
      }
    }
    throw std::runtime_error(
        "cannot create instrumentation test directory");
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

void run_until_callbacks(
    dramsim3::MemorySystem& memory,
    std::uint64_t expected,
    const std::uint64_t& callbacks) {
  for (std::uint32_t cycle = 0u;
       cycle < 10000u && callbacks < expected;
       ++cycle) {
    memory.ClockTick();
  }
  require(callbacks == expected, "DRAM callback timeout");
}

}  // namespace

int main(int argc, char** argv) {
  try {
    if (argc != 2) {
      throw std::invalid_argument(
          "usage: g10_dramsim_instrumentation_test PROFILE.ini");
    }
    TempDirectory output(std::filesystem::temp_directory_path());
    std::uint64_t callbacks = 0u;
    std::vector<dramsim3::SchedulerEvent> events;
    {
      dramsim3::MemorySystem memory(
          argv[1],
          output.path.string(),
          [&callbacks](std::uint64_t) { ++callbacks; },
          [&callbacks](std::uint64_t) { ++callbacks; });
      memory.RegisterSchedulerCallback(
          [&events](const dramsim3::SchedulerEvent& event) {
            events.push_back(event);
          });

      require(
          memory.WillAcceptTransaction(0u, false),
          "first transaction was not accepted");
      require(
          memory.AddInstrumentedTransaction(0u, false, 17u, 0u),
          "first instrumented transaction failed");
      run_until_callbacks(memory, 1u, callbacks);

      // For the locked one-channel geometry, bit 17 is row bit zero.
      constexpr std::uint64_t kRowOneAddress = 1u << 17u;
      require(
          memory.WillAcceptTransaction(kRowOneAddress, false),
          "conflicting transaction was not accepted");
      require(
          memory.AddInstrumentedTransaction(
              kRowOneAddress, false, 23u, 1u),
          "conflicting instrumented transaction failed");
      run_until_callbacks(memory, 2u, callbacks);

      require(
          memory.WillAcceptTransaction(0u, false),
          "legacy transaction was not accepted");
      require(
          memory.AddTransaction(0u, false),
          "legacy transaction failed");
      run_until_callbacks(memory, 3u, callbacks);
    }

    require(events.size() == 2u, "instrumentation event count mismatch");
    const auto& first = events.at(0u);
    require(
        first.native_transaction_id == 17u &&
            first.traffic_class == 0u && first.channel == 0 &&
            first.rank == 0 && first.bankgroup == 0 &&
            first.bank == 0 && first.target_row == 0 &&
            !first.open_valid && first.open_row == -1 &&
            !first.first_conflict,
        "first scheduler event mismatch");
    const auto& conflict = events.at(1u);
    require(
        conflict.native_transaction_id == 23u &&
            conflict.traffic_class == 1u && conflict.channel == 0 &&
            conflict.rank == 0 && conflict.bankgroup == 0 &&
            conflict.bank == 0 && conflict.target_row == 1 &&
            conflict.open_valid && conflict.open_row == 0 &&
            conflict.first_conflict &&
            conflict.cycle > first.cycle,
        "row-conflict scheduler event mismatch");

    std::cout
        << "G10_DRAMSIM_INSTRUMENTATION PASS events=2 "
        << "first_conflicts=1 legacy_events=0\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "G10_DRAMSIM_INSTRUMENTATION FAIL: "
              << error.what() << '\n';
    return 1;
  }
}
