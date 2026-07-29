#include "generated/varp_contract.hpp"

#include <iomanip>
#include <iostream>
#include <sstream>

namespace {

std::string hex(const varp::contract::PackedRecord& bytes) {
  std::ostringstream output;
  output << std::hex << std::setfill('0');
  for (const auto byte : bytes) {
    output << std::setw(2) << static_cast<unsigned>(byte);
  }
  return output.str();
}

}  // namespace

int main() {
  using varp::contract::Request;
  using varp::contract::Response;

  const Request request{
      1u, 2u, 0x1000u, 128u, 3u, 4u, 0u, 1u, 0u, 0u, 3u, 0u};
  const Request invalid_request{
      1u, 2u, 0x1001u, 128u, 3u, 4u, 1u, 1u, 0u, 0u, 3u, 0u};
  const Request boundary_request{
      4u, 5u, UINT64_MAX - 31u, 32u, 6u, 7u, 0u, 1u, 0u, 0u, 0u, 0u};
  const Response response{
      1u, 2u, 0x1000u, 128u, 0x1122334455667788u, 3u, 0u, 0u, 0u, 0u};
  const Response invalid_response{
      1u, 2u, 0x1000u, 128u, 0u, 3u, 9u, 0u, 0u, 0u};

  const auto request_bytes = varp::contract::pack(request);
  const auto boundary_request_bytes = varp::contract::pack(boundary_request);
  const auto response_bytes = varp::contract::pack(response);
  const auto request_roundtrip = varp::contract::unpack_request(request_bytes);
  const auto response_roundtrip =
      varp::contract::unpack_response(response_bytes);

  if (!varp::contract::valid(request) ||
      varp::contract::valid(invalid_request) ||
      !varp::contract::valid(boundary_request) ||
      !varp::contract::valid(response) ||
      varp::contract::valid(invalid_response) ||
      varp::contract::pack(request_roundtrip) != request_bytes ||
      varp::contract::pack(
          varp::contract::unpack_request(boundary_request_bytes)) !=
          boundary_request_bytes ||
      varp::contract::pack(response_roundtrip) != response_bytes) {
    std::cerr << "G02_CONTRACT_CPP FAILED validation-or-roundtrip\n";
    return 1;
  }
  if (varp::contract::kRequestFields.size() != 12u ||
      varp::contract::kResponseFields.size() != 10u ||
      varp::contract::kMetricFields.size() != 40u) {
    std::cerr << "G02_CONTRACT_CPP FAILED field-count\n";
    return 1;
  }

  std::cout << "G02_CONTRACT_CPP PASS"
            << " version=" << varp::contract::kSchemaVersion
            << " sha256=" << varp::contract::kContractSha256
            << " request_hex=" << hex(request_bytes)
            << " boundary_request_hex=" << hex(boundary_request_bytes)
            << " response_hex=" << hex(response_bytes)
            << " request_fields=" << varp::contract::kRequestFields.size()
            << " response_fields=" << varp::contract::kResponseFields.size()
            << " metric_fields=" << varp::contract::kMetricFields.size()
            << '\n';
  return 0;
}
