#include "g06_adapter.hpp"

#include <algorithm>
#include <cstdint>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace {

using varp::g06::CallbackIdentityTable;
using varp::g06::CommandSnapshot;
using varp::g06::CompletionAggregator;
using varp::g06::DerivedGeometry;
using varp::g06::DramCoordinate;
using varp::g06::NativeIdentity;
using varp::g06::NativeTransaction;
using varp::g06::Operation;

class Tests {
 public:
  void check(bool condition, const std::string& message) {
    if (!condition) {
      ++failures_;
      std::cerr << "G06_ADAPTER_TEST FAIL " << message << '\n';
    }
    ++checks_;
  }

  template <typename Exception, typename Function>
  void expect_throw(Function&& function, const std::string& message) {
    bool caught = false;
    try {
      std::forward<Function>(function)();
    } catch (const Exception&) {
      caught = true;
    } catch (...) {
      check(false, message + " wrong-exception");
      return;
    }
    check(caught, message);
  }

  int finish() const {
    if (failures_ != 0) {
      std::cerr << "G06_ADAPTER_TEST FAILED checks=" << checks_
                << " failures=" << failures_ << '\n';
      return 1;
    }
    std::cout << "G06_ADAPTER_TEST PASS contract="
              << varp::g06::kContractVersion << " checks=" << checks_
              << '\n';
    return 0;
  }

 private:
  int checks_{};
  int failures_{};
};

CommandSnapshot command(
    std::uint64_t address,
    std::uint32_t length,
    Operation operation = Operation::kRead) {
  CommandSnapshot value{};
  for (std::size_t index = 0u; index < value.request.size(); ++index) {
    value.request[index] = static_cast<std::uint8_t>(index);
  }
  value.epoch = 7u;
  value.request_id = 41u;
  value.internal_burst_index = 2u;
  value.internal_burst_count = 4u;
  value.address_bytes = address;
  value.length_bytes = length;
  value.operation = operation;
  value.channel = 0u;
  value.rank = 0u;
  value.bank = 0u;
  value.row = 0u;
  value.column = 0u;
  return value;
}

NativeIdentity identity(
    const CommandSnapshot& source,
    const NativeTransaction& transaction) {
  NativeIdentity result{};
  result.epoch = source.epoch;
  result.request_id = source.request_id;
  result.internal_burst_index = source.internal_burst_index;
  result.native_index = transaction.line.index;
  result.native_count = transaction.line.count;
  result.channel = transaction.coordinate.channel;
  result.operation = source.operation;
  result.logical_line_address_bytes =
      transaction.line.logical_line_address_bytes;
  result.dram_address_bytes = transaction.dram_address_bytes;
  result.is_write = transaction.is_write;
  return result;
}

void test_splits(Tests& tests) {
  struct Case {
    std::uint64_t address;
    std::uint32_t length;
    std::vector<std::uint32_t> useful;
    std::vector<std::uint32_t> offsets;
  };
  const std::vector<Case> cases{
      {0x1000u, 32u, {32u}, {0u}},
      {0x1000u, 64u, {64u}, {0u}},
      {0x1000u, 96u, {64u, 32u}, {0u, 0u}},
      {0x1000u, 128u, {64u, 64u}, {0u, 0u}},
      {0x1020u, 32u, {32u}, {32u}},
      {0x1020u, 64u, {32u, 32u}, {32u, 0u}},
      {0x1020u, 96u, {32u, 64u}, {32u, 0u}},
      {0x1020u, 128u, {32u, 64u, 32u}, {32u, 0u, 0u}},
  };

  for (const auto& item : cases) {
    const auto lines =
        varp::g06::split_native_lines(command(item.address, item.length));
    tests.check(lines.size() == item.useful.size(), "native split count");
    std::uint32_t total = 0u;
    for (std::size_t index = 0u; index < lines.size(); ++index) {
      tests.check(
          lines[index].index == index &&
              lines[index].count == lines.size(),
          "native split identity");
      tests.check(
          lines[index].logical_line_address_bytes % 64u == 0u,
          "native split alignment");
      tests.check(
          lines[index].useful_bytes == item.useful[index],
          "native split useful bytes");
      tests.check(
          lines[index].useful_offset_bytes == item.offsets[index],
          "native split useful offset");
      total += lines[index].useful_bytes;
    }
    tests.check(total == item.length, "native split byte conservation");
  }

  tests.check(
      varp::g06::split_native_lines(
          command(0x1000u, 32u, Operation::kFence))
          .empty(),
      "fence creates no native transaction");
  tests.expect_throw<std::invalid_argument>(
      [] { (void)varp::g06::split_native_lines(command(0x1001u, 32u)); },
      "misaligned command rejected");
  tests.expect_throw<std::invalid_argument>(
      [] { (void)varp::g06::split_native_lines(command(0x1000u, 48u)); },
      "non-32-byte length rejected");
  tests.expect_throw<std::invalid_argument>(
      [] { (void)varp::g06::split_native_lines(command(0x1000u, 160u)); },
      "oversized command rejected");
  tests.expect_throw<std::invalid_argument>(
      [] { (void)varp::g06::split_native_lines(command(0x1000u, 4096u)); },
      "RequestV1-sized forged DramCommand rejected");

  const auto boundary = varp::g06::split_native_lines(
      command(std::numeric_limits<std::uint64_t>::max() - 31u, 32u));
  tests.check(
      boundary.size() == 1u && boundary.front().useful_offset_bytes == 32u &&
          boundary.front().useful_bytes == 32u,
      "maximum inclusive byte range supported");
  tests.expect_throw<std::overflow_error>(
      [] {
        (void)varp::g06::split_native_lines(
            command(std::numeric_limits<std::uint64_t>::max() - 31u, 64u));
      },
      "overflowing byte range rejected");
}

void test_geometry(Tests& tests) {
  tests.expect_throw<std::invalid_argument>(
      [] { (void)DerivedGeometry(3u); },
      "non-power matrix channel count rejected");

  for (const std::uint32_t channels : {1u, 2u, 4u}) {
    const DerivedGeometry geometry(channels);
    tests.check(
        geometry.system_capacity_bytes() ==
            static_cast<std::uint64_t>(channels) *
                varp::g06::kChannelCapacityBytes,
        "derived total system capacity");
    tests.check(
        geometry.lines_per_channel() * varp::g06::kNativeBytes ==
            varp::g06::kChannelCapacityBytes,
        "derived per-channel geometry capacity");
    for (std::uint32_t channel = 0u; channel < channels; ++channel) {
      const DramCoordinate sample{
          channel,
          channel % varp::g06::kRanks,
          (channel * 3u + 1u) % varp::g06::kBanks,
          1234u + channel,
          17u + channel,
      };
      tests.check(
          geometry.decode(geometry.pack(sample)) == sample,
          "channel address round trip");
    }

    const DramCoordinate maximum{
        channels - 1u,
        varp::g06::kRanks - 1u,
        varp::g06::kBanks - 1u,
        varp::g06::kRows - 1u,
        varp::g06::kNativeColumns - 1u,
    };
    tests.check(
        geometry.pack(maximum) ==
            geometry.system_capacity_bytes() - varp::g06::kNativeBytes,
        "maximum coordinate packs to final native line");
    tests.check(
        geometry.decode(geometry.pack(maximum)) == maximum,
        "maximum coordinate round trip");
    tests.expect_throw<std::overflow_error>(
        [&geometry, maximum] { (void)geometry.advance(maximum, 1u); },
        "coordinate carry overflow rejected");
    tests.expect_throw<std::out_of_range>(
        [&geometry] {
          (void)geometry.decode(geometry.system_capacity_bytes());
        },
        "system capacity endpoint rejected");
  }

  const DerivedGeometry geometry(4u);
  const DramCoordinate before{2u, 0u, 7u, 1u, 127u};
  const DramCoordinate after{2u, 1u, 0u, 1u, 0u};
  tests.check(
      geometry.advance(before, 1u) == after,
      "coordinate carry column-bank-rank");

  auto mapped = command(0x1060u, 128u);
  mapped.channel = 3u;
  mapped.rank = 0u;
  mapped.bank = 7u;
  mapped.row = 5u;
  mapped.column = 63u;
  const auto transactions =
      varp::g06::make_native_transactions(mapped, geometry);
  tests.check(transactions.size() == 3u, "unaligned mapped native count");
  const std::vector<DramCoordinate> expected{
      {3u, 0u, 7u, 5u, 127u},
      {3u, 1u, 0u, 5u, 0u},
      {3u, 1u, 0u, 5u, 1u},
  };
  for (std::size_t index = 0u; index < transactions.size(); ++index) {
    tests.check(
        transactions[index].coordinate == expected[index],
        "native coordinate carry");
    tests.check(
        geometry.decode(transactions[index].dram_address_bytes) ==
            expected[index],
        "native packed address round trip");
  }
}

void test_identity_fifo(Tests& tests) {
  const DerivedGeometry geometry(2u);
  auto source = command(0x1000u, 64u);
  source.channel = 1u;
  const auto transactions =
      varp::g06::make_native_transactions(source, geometry);
  tests.check(transactions.size() == 1u, "identity fixture native count");

  auto first = identity(source, transactions.front());
  auto second = first;
  second.request_id = 42u;

  CallbackIdentityTable table;
  const auto accepted_first = table.enqueue(first);
  const auto accepted_second = table.enqueue(second);
  tests.check(
      accepted_first.issue_serial == 0u &&
          accepted_second.issue_serial == 1u,
      "issue serials are contiguous");
  tests.check(table.outstanding() == 2u, "duplicate key queued twice");

  tests.expect_throw<std::logic_error>(
      [&table, &first] {
        (void)table.callback(true, first.dram_address_bytes);
      },
      "wrong callback kind rejected");
  tests.expect_throw<std::logic_error>(
      [&table, &first] {
        (void)table.callback(false, first.dram_address_bytes + 64u);
      },
      "wrong callback address rejected");
  tests.check(
      table.callback_count() == 0u && table.outstanding() == 2u,
      "wrong callback preserves state");

  const auto callback_first =
      table.callback(false, first.dram_address_bytes);
  const auto callback_second =
      table.callback(false, first.dram_address_bytes);
  tests.check(
      callback_first.identity.request_id == 41u &&
          callback_second.identity.request_id == 42u,
      "same-address callback is FIFO");
  tests.check(
      callback_first.callback_serial == 0u &&
          callback_second.callback_serial == 1u,
      "callback serials are contiguous");
  tests.check(table.conserved(), "identity table conserves");
  table.require_conserved();
  tests.expect_throw<std::logic_error>(
      [&table, &first] {
        (void)table.callback(false, first.dram_address_bytes);
      },
      "duplicate callback rejected");

  CallbackIdentityTable incomplete;
  (void)incomplete.enqueue(first);
  tests.expect_throw<std::logic_error>(
      [&incomplete] { incomplete.require_conserved(); },
      "leftover identity rejected");
}

void test_aggregation_and_tag(Tests& tests) {
  const DerivedGeometry geometry(4u);
  auto source = command(0x1020u, 128u);
  source.channel = 2u;
  source.request_id = 99u;
  const auto transactions =
      varp::g06::make_native_transactions(source, geometry);
  tests.check(transactions.size() == 3u, "aggregation fixture native count");
  tests.check(
      varp::g06::fnv1a_request_tag(source.epoch, source.request) ==
          0xc93e5fd83e34e6bfull,
      "request tag golden value");

  std::vector<NativeIdentity> identities;
  for (const auto& transaction : transactions) {
    identities.push_back(identity(source, transaction));
  }

  CompletionAggregator aggregator;
  aggregator.begin(source, static_cast<std::uint32_t>(identities.size()));
  tests.check(
      !aggregator.record(identities[2]).has_value(),
      "out-of-order callback waits");
  tests.check(
      !aggregator.record(identities[0]).has_value(),
      "partial aggregation waits");
  const auto completion = aggregator.record(identities[1]);
  tests.check(completion.has_value(), "last unique callback completes");
  tests.check(
      completion->key.epoch == source.epoch &&
          completion->key.request_id == source.request_id &&
          completion->key.internal_burst_index ==
              source.internal_burst_index &&
          completion->channel == source.channel,
      "completion identity preserved");
  tests.check(
      completion->request_data_tag ==
              varp::g06::fnv1a_request_tag(source.epoch, source.request) &&
          completion->status == 0u && completion->flags == 0u &&
          completion->error_code == 0u,
      "completion success payload");
  tests.check(
      aggregator.completed_commands() == 1u &&
          aggregator.pending_commands() == 0u,
      "aggregation completes exactly once");
  aggregator.require_drained();
  tests.expect_throw<std::logic_error>(
      [&aggregator, &identities] {
        (void)aggregator.record(identities[1]);
      },
      "post-completion duplicate rejected");
  tests.expect_throw<std::logic_error>(
      [&aggregator, &source, &identities] {
        aggregator.begin(
            source, static_cast<std::uint32_t>(identities.size()));
      },
      "completed command cannot be aggregated again");

  CompletionAggregator channel_duplicate;
  channel_duplicate.begin(
      source, static_cast<std::uint32_t>(identities.size()));
  auto same_triple_other_channel = source;
  same_triple_other_channel.channel = 3u;
  tests.expect_throw<std::logic_error>(
      [&channel_duplicate,
       &same_triple_other_channel,
       &identities] {
        channel_duplicate.begin(
            same_triple_other_channel,
            static_cast<std::uint32_t>(identities.size()));
      },
      "same command triple on another channel rejected");
  auto wrong_channel_identity = identities.front();
  wrong_channel_identity.channel = 3u;
  tests.expect_throw<std::logic_error>(
      [&channel_duplicate, &wrong_channel_identity] {
        (void)channel_duplicate.record(wrong_channel_identity);
      },
      "callback channel mismatch rejected");

  CompletionAggregator missing;
  tests.expect_throw<std::logic_error>(
      [&missing, &identities] { (void)missing.record(identities[0]); },
      "missing aggregation rejected");

  CompletionAggregator duplicate;
  duplicate.begin(source, static_cast<std::uint32_t>(identities.size()));
  (void)duplicate.record(identities[0]);
  tests.expect_throw<std::logic_error>(
      [&duplicate, &identities] {
        (void)duplicate.record(identities[0]);
      },
      "duplicate native aggregation rejected");
  tests.expect_throw<std::logic_error>(
      [&duplicate] { duplicate.require_drained(); },
      "missing native callback detected at drain");
}

}  // namespace

int main() {
  Tests tests;
  test_splits(tests);
  test_geometry(tests);
  test_identity_fifo(tests);
  test_aggregation_and_tag(tests);
  return tests.finish();
}
