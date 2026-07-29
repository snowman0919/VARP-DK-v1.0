package varp

import org.scalatest.funsuite.AnyFunSuite
import varp.generated.VarpContract

class ContractParitySpec extends AnyFunSuite {
  private def hex(bytes: Vector[Int]): String =
    bytes.map(byte => f"$byte%02x").mkString

  test("generated Scala contract packs and validates the shared vectors") {
    val request = VarpContract.Request(
      request_id = 1,
      sequence_id = 2,
      address_bytes = BigInt(0x1000),
      length_bytes = 128,
      tile_id = 3,
      stream_id = 4,
      burst_index = 0,
      burst_count = 1,
      operation = 0,
      traffic_class = 0,
      flags = 3,
      reserved = 0
    )
    val invalidRequest = request.copy(burst_index = 1)
    val boundaryRequest = request.copy(
      request_id = 4,
      sequence_id = 5,
      address_bytes = (BigInt(1) << 64) - 32,
      length_bytes = 32,
      tile_id = 6,
      stream_id = 7,
      flags = 0
    )
    val response = VarpContract.Response(
      request_id = 1,
      sequence_id = 2,
      address_bytes = BigInt(0x1000),
      length_bytes = 128,
      data_tag = BigInt("1122334455667788", 16),
      channel_id = 3,
      status = 0,
      flags = 0,
      error_code = 0,
      reserved = 0
    )
    val invalidResponse = response.copy(status = 9)
    val requestBytes = VarpContract.pack(request)
    val boundaryRequestBytes = VarpContract.pack(boundaryRequest)
    val responseBytes = VarpContract.pack(response)

    assert(VarpContract.valid(request))
    assert(!VarpContract.valid(invalidRequest))
    assert(VarpContract.valid(boundaryRequest))
    assert(VarpContract.valid(response))
    assert(!VarpContract.valid(invalidResponse))
    assert(VarpContract.pack(VarpContract.unpackRequest(requestBytes)) == requestBytes)
    assert(
      VarpContract.pack(VarpContract.unpackRequest(boundaryRequestBytes)) ==
        boundaryRequestBytes
    )
    assert(VarpContract.pack(VarpContract.unpackResponse(responseBytes)) == responseBytes)
    assert(VarpContract.RequestFields.size == 12)
    assert(VarpContract.ResponseFields.size == 10)
    assert(VarpContract.MetricFields.size == 40)
    println(
      s"G02_CONTRACT_SCALA PASS version=${VarpContract.SchemaVersion} " +
        s"sha256=${VarpContract.ContractSha256} " +
        s"request_hex=${hex(requestBytes)} " +
        s"boundary_request_hex=${hex(boundaryRequestBytes)} " +
        s"response_hex=${hex(responseBytes)} " +
        s"request_fields=${VarpContract.RequestFields.size} " +
        s"response_fields=${VarpContract.ResponseFields.size} " +
        s"metric_fields=${VarpContract.MetricFields.size}"
    )
  }
}
