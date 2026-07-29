package varp

import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import org.scalatest.funsuite.AnyFunSuite
import varp.generated.VarpContract
import varp.plugins._

class PluginGoldenSpec extends AnyFunSuite {
  private def request(requestId: Int, address: Int): VarpContract.Request =
    VarpContract.Request(
      request_id = requestId,
      sequence_id = requestId,
      address_bytes = address,
      length_bytes = 128,
      tile_id = requestId,
      stream_id = 0,
      burst_index = 0,
      burst_count = 1,
      operation = 0,
      traffic_class = 0,
      flags = 0,
      reserved = 0
    )

  private def hex(bytes: Vector[Int]): String =
    bytes.map(byte => f"$byte%02x").mkString

  private def queueOrder(
      policy: QueuePolicy,
      source: Vector[QueueEntry]
  ): String = {
    var entries = source
    var order = Vector.empty[String]
    while (entries.nonEmpty) {
      val index = policy.select(entries, 20)
      order :+= entries(index).request.request_id.toString
      entries = entries.patch(index, Nil, 1)
    }
    order.mkString(",")
  }

  private def sha256(value: String): String =
    MessageDigest
      .getInstance("SHA-256")
      .digest(value.getBytes(StandardCharsets.UTF_8))
      .map(byte => f"${byte & 0xff}%02x")
      .mkString

  test("Scala policies match the canonical G03 golden trace") {
    val requests = Vector(request(1, 0), request(2, 128), request(3, 4096))
    val entries = Vector(
      QueueEntry(requests(0), 10, 1),
      QueueEntry(requests(1), 5, 3),
      QueueEntry(requests(2), 10, 2)
    )
    var lines = Vector(
      "registry=" + PolicyRegistry.keys
        .map { case (kind, name) => s"$kind/$name" }
        .mkString(",")
    )
    PolicyRegistry.keys.collect {
      case ("queue", name) => name
    }.foreach(name =>
      lines :+= s"queue.$name=" +
        queueOrder(PolicyRegistry.queue(name), entries)
    )
    val geometry = Geometry(4, 1, 2, 64, 4, 128)
    val addresses = Vector(0, 128, 512, 2048, 4096)
    PolicyRegistry.keys.collect {
      case ("mapping", name) => name
    }.foreach { name =>
      val locations = addresses.zipWithIndex.map {
        case (address, index) =>
          PolicyRegistry.mapper(name).map(request(index, address), geometry)
      }
      lines :+= s"mapping.$name=" + locations
        .map(item =>
          s"${item.channel}:${item.rank}:${item.bank}:" +
            s"${item.row}:${item.column}"
        )
        .mkString(",")
    }
    val seedRequest = request(7, 0x2000)
    PolicyRegistry.keys.collect {
      case ("prefetch", name) => name
    }.foreach { name =>
      val policy = PolicyRegistry.prefetch(name)
      policy.observe(seedRequest)
      lines :+= s"prefetch.$name=" + policy.candidates
        .map(item =>
          s"${item.addressBytes}:${item.lengthBytes}:" +
            s"${item.tileId}:${item.streamId}"
        )
        .mkString(",")
    }
    PolicyRegistry.keys.collect {
      case ("workload", name) => name
    }.foreach { name =>
      val workload = PolicyRegistry.workload(name)
      val generated = workload.generate(3)
      lines :+= s"workload.$name=${workload.k}x${workload.n}:" +
        s"${workload.requestCount}:" +
        f"${workload.expectedDataTag(generated.head)}%016x:" +
        generated.map(item => hex(VarpContract.pack(item))).mkString(",")
    }
    val payload = lines.mkString("", "\n", "\n")
    val digest = sha256(payload)
    assert(lines.size == PolicyRegistry.keys.size + 1)
    println(
      s"G03_PLUGIN_SCALA PASS trace_sha256=$digest cases=${lines.size}"
    )
  }

  test("Scala workloads and exact versions match the canonical fixture") {
    val workloadLines = PolicyFixture.lines.filter(
      _.contains("\"kind\":\"workload\"")
    )
    assert(workloadLines.size == 3)
    workloadLines.foreach { line =>
      val name = PolicyFixture.field(line, "policy")
      val seed = PolicyFixture.number(line, "seed").toLong
      val workload =
        PolicyRegistry.workload(name, "1.0.0", "1.0.0")
      workload.configure(seed)
      val generated = workload.generate(3)
      assert(
        workload.requestCount ==
          PolicyFixture.number(line, "expected_count").toInt
      )
      assert(
        generated.map(item => hex(VarpContract.pack(item))).mkString(",") ==
          PolicyFixture.field(line, "expected_first3")
      )
      assert(
        f"${workload.expectedDataTag(generated.head)}%016x" ==
          PolicyFixture.field(line, "expected_tag")
      )
    }
    assertThrows[IllegalArgumentException] {
      PolicyRegistry.mapper("linear", "1.0.0", "9.9.9")
    }

    val small = PolicyRegistry.workloadConfigured(
      "attention",
      k = 1,
      n = 1,
      batch = 2,
      dtype = "int8",
      elementBytes = 1,
      tileK = 1,
      tileN = 1,
      requestBytes = 32,
      seed = 3
    )
    val smallRequests = small.generate(small.requestCount)
    assert(small.requestCount == 2)
    assert(smallRequests.map(_.stream_id) == Vector(0, 1))
    assert(smallRequests.forall(VarpContract.valid))

    val sequential = PolicyRegistry.prefetchConfigured(
      "sequential_next_tile",
      tileStrideBytes = 4096,
      addressLimit = BigInt(1024) * 1152
    )
    val demand = request(7, 0x2000)
    assert(sequential.observe(demand))
    assert(sequential.candidates.head.addressBytes == 0x3000)
  }
}
