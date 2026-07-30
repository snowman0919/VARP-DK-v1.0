package varp

import java.nio.charset.StandardCharsets
import java.nio.file.{Files, Paths}
import java.security.MessageDigest

import org.scalatest.funsuite.AnyFunSuite
import spinal.core.sim._
import varp.plugins._

object PolicyFixture {
  final case class MappingCase(
      policy: String,
      addressBytes: BigInt,
      tileId: Int,
      streamId: Int,
      burstIndex: Int,
      expected: Vector[Int]
  )
  final case class QueueCase(
      policy: String,
      now: Int,
      entries: Vector[(Int, Int, Int)],
      expected: Vector[Int]
  )
  final case class PrefetchCase(
      policy: String,
      observations: Vector[(BigInt, Int, Int, Int, Boolean, Int, Int)],
      expected: Vector[(BigInt, Int, Int, Int)],
      tileStrideBytes: BigInt,
      addressLimit: BigInt,
      distance: Int
  )

  val root = Paths.get("").toAbsolutePath.normalize()
  val path = root.resolve("plugins/golden/g03_policy_cases.jsonl")
  val hashPath = root.resolve("plugins/golden/g03_policy_cases.sha256")

  def sha256(bytes: Array[Byte]): String =
    MessageDigest
      .getInstance("SHA-256")
      .digest(bytes)
      .map(byte => f"${byte & 0xff}%02x")
      .mkString

  def field(line: String, name: String): String = {
    val pattern = ("\"" + name + "\":\"([^\"]*)\"").r
    pattern.findFirstMatchIn(line).get.group(1)
  }

  def number(line: String, name: String): BigInt = {
    val pattern = ("\"" + name + "\":([0-9]+)").r
    BigInt(pattern.findFirstMatchIn(line).get.group(1))
  }

  def optionalNumber(line: String, name: String, default: BigInt): BigInt = {
    val pattern = ("\"" + name + "\":([0-9]+)").r
    pattern.findFirstMatchIn(line).map(item => BigInt(item.group(1)))
      .getOrElse(default)
  }

  import scala.collection.JavaConverters._
  val lines: Vector[String] =
    Files.readAllLines(path, StandardCharsets.UTF_8).asScala.toVector

  val mapping: Vector[MappingCase] = lines
    .filter(_.contains("\"kind\":\"mapping\""))
    .map(line =>
      MappingCase(
        field(line, "policy"),
        number(line, "address_bytes"),
        optionalNumber(line, "tile_id", 0).toInt,
        optionalNumber(line, "stream_id", 0).toInt,
        optionalNumber(line, "burst_index", 0).toInt,
        field(line, "expected").split(":").map(_.toInt).toVector
      )
    )

  val queues: Vector[QueueCase] = lines
    .filter(_.contains("\"kind\":\"queue\""))
    .map { line =>
      QueueCase(
        field(line, "policy"),
        number(line, "now").toInt,
        field(line, "entries")
          .split(",")
          .map(value => {
            val fields = value.split(":").map(_.toInt)
            (fields(0), fields(1), fields(2))
          })
          .toVector,
        field(line, "expected").split(",").map(_.toInt).toVector
      )
    }

  val prefetch: Vector[PrefetchCase] = lines
    .filter(_.contains("\"kind\":\"prefetch\""))
    .map { line =>
      val expected = field(line, "expected")
      PrefetchCase(
        field(line, "policy"),
        field(line, "observations")
          .split(",")
          .map(value => {
            val fields = value.split(":")
            (
              BigInt(fields(0)),
              fields(1).toInt,
              fields(2).toInt,
              fields(3).toInt,
              fields(4) == "1",
              if (fields.length == 7) fields(5).toInt else 0,
              if (fields.length == 7) fields(6).toInt else 8
            )
          })
          .toVector,
        if (expected.isEmpty) Vector.empty
        else
          expected
            .split(",")
            .map(value => {
              val fields = value.split(":")
              (
                BigInt(fields(0)),
                fields(1).toInt,
                fields(2).toInt,
                fields(3).toInt
              )
            })
            .toVector,
        if (line.contains("\"tile_stride_bytes\""))
          number(line, "tile_stride_bytes")
        else BigInt(128),
        if (line.contains("\"address_limit\""))
          number(line, "address_limit")
        else BigInt(1) << 64,
        optionalNumber(line, "distance_tiles", 1).toInt
      )
    }
}

class PolicyRtlSpec extends AnyFunSuite {
  private def packedRequest(
      id: Int,
      address: BigInt,
      length: Int = 128,
      tile: Int = 0,
      stream: Int = 0,
      burstIndex: Int = 0
  ): BigInt =
    BigInt(id) |
      (BigInt(id) << 32) |
      (address << 64) |
      (BigInt(length) << 128) |
      (BigInt(tile) << 160) |
      (BigInt(stream) << 192) |
      (BigInt(burstIndex) << 208) |
      (BigInt(math.max(1, burstIndex + 1)) << 224)

  test("manifest providers match the complete canonical RTL fixture") {
    val bytes = Files.readAllBytes(PolicyFixture.path)
    val fixtureHash = PolicyFixture.sha256(bytes)
    val expectedHash = Files
      .readString(PolicyFixture.hashPath, StandardCharsets.UTF_8)
      .trim
      .split("\\s+")
      .head
    assert(fixtureHash == expectedHash)

    val geometry = Geometry(4, 1, 2, 64, 4, 128)
    PolicyFixture.mapping.groupBy(_.policy).foreach {
      case (name, cases) =>
        SimConfig.withVerilator
          .compile(
            new MapperDut(PolicyRegistry.mapperProvider(name), geometry)
          )
          .doSim { dut =>
            dut.clockDomain.forkStimulus(period = 10)
            dut.io.request.valid #= false
            dut.io.mapped.ready #= true
            dut.clockDomain.waitSampling()
            cases.foreach { item =>
              val packed = packedRequest(
                0,
                item.addressBytes,
                tile = item.tileId,
                stream = item.streamId,
                burstIndex = item.burstIndex
              )
              dut.io.request.payload #= packed
              dut.io.request.valid #= true
              sleep(1)
              assert(dut.io.mapped.valid.toBoolean)
              val actual = Vector(
                dut.io.mapped.payload.channel.toBigInt.toInt,
                dut.io.mapped.payload.rank.toBigInt.toInt,
                dut.io.mapped.payload.bank.toBigInt.toInt,
                dut.io.mapped.payload.row.toBigInt.toInt,
                dut.io.mapped.payload.column.toBigInt.toInt
              )
              assert(actual == item.expected)
              assert(dut.io.mapped.payload.request.toBigInt == packed)
              dut.clockDomain.waitSampling()
            }
            dut.io.request.valid #= false
          }
    }

    PolicyFixture.queues.foreach { item =>
      SimConfig.withVerilator
        .compile(
          new QueuePolicyDut(
            PolicyRegistry.queueProvider(item.policy),
            depth = 4
          )
        )
        .doSim { dut =>
          dut.clockDomain.forkStimulus(period = 10)
          dut.io.now #= item.now
          dut.io.outputEnable #= false
          dut.io.push.valid #= false
          dut.io.pop.ready #= false
          dut.clockDomain.waitSampling()
          item.entries.foreach {
            case (id, acceptedAt, priority) =>
              dut.io.push.payload.request #= packedRequest(id, 0)
              dut.io.push.payload.acceptedAt #= acceptedAt
              dut.io.push.payload.priority #= priority
              dut.io.push.valid #= true
              sleep(1)
              assert(dut.io.push.ready.toBoolean)
              dut.clockDomain.waitSampling()
              dut.io.push.valid #= false
          }
          sleep(1)
          assert(dut.io.occupancy.toInt == item.entries.size)
          dut.io.outputEnable #= true
          item.expected.foreach { expectedId =>
            sleep(1)
            assert(dut.io.pop.valid.toBoolean)
            val requestId =
              (dut.io.pop.payload.request.toBigInt & 0xffffffffL).toInt
            assert(requestId == expectedId)
            dut.io.pop.ready #= true
            dut.clockDomain.waitSampling()
            dut.io.pop.ready #= false
          }
          sleep(1)
          assert(dut.io.occupancy.toInt == 0)
        }
    }

    PolicyFixture.prefetch.foreach { item =>
      SimConfig.withVerilator
        .compile(
          new PrefetchDut(
            PolicyRegistry.prefetchProviderConfigured(
              item.policy,
              item.distance
            ),
            item.tileStrideBytes,
            item.addressLimit
          )
        )
        .doSim { dut =>
          dut.clockDomain.forkStimulus(period = 10)
          dut.io.observe.valid #= false
          dut.io.candidate.ready #= false
          dut.io.observe.payload.memoryQueueOccupancy #= 0
          dut.io.observe.payload.memoryQueueDepth #= 8
          dut.clockDomain.waitSampling()
          var produced = Vector.empty[(BigInt, Int, Int, Int)]
          item.observations.foreach {
            case (
                  address,
                  length,
                  tile,
                  stream,
                  isPrefetch,
                  occupancy,
                  depth
                ) =>
              dut.io.observe.payload.request #=
                packedRequest(tile, address, length, tile, stream)
              dut.io.observe.payload.isPrefetch #= isPrefetch
              dut.io.observe.payload.memoryQueueOccupancy #= occupancy
              dut.io.observe.payload.memoryQueueDepth #= depth
              dut.io.observe.valid #= true
              sleep(1)
              assert(dut.io.observe.ready.toBoolean)
              dut.clockDomain.waitSampling()
              dut.io.observe.valid #= false
              sleep(1)
              if (dut.io.candidate.valid.toBoolean) {
                produced :+= (
                  dut.io.candidate.payload.addressBytes.toBigInt,
                  dut.io.candidate.payload.lengthBytes.toBigInt.toInt,
                  dut.io.candidate.payload.tileId.toBigInt.toInt,
                  dut.io.candidate.payload.streamId.toBigInt.toInt
                )
                dut.io.candidate.ready #= true
                dut.clockDomain.waitSampling()
                dut.io.candidate.ready #= false
              }
          }
          assert(produced == item.expected)
        }
    }

    println(
      s"G03_PLUGIN_RTL PASS fixture_sha256=$fixtureHash " +
        s"mapping_cases=${PolicyFixture.mapping.size} " +
        s"queue_cases=${PolicyFixture.queues.size} " +
        s"prefetch_cases=${PolicyFixture.prefetch.size}"
    )
  }

  test("queue and prefetch Streams preserve backpressure invariants") {
    SimConfig.withVerilator
      .compile(
        new QueuePolicyDut(PolicyRegistry.queueProvider("fifo"), depth = 2)
      )
      .doSim { dut =>
        dut.clockDomain.forkStimulus(period = 10)
        dut.io.now #= 20
        dut.io.outputEnable #= true
        dut.io.pop.ready #= false
        dut.io.push.valid #= false
        dut.clockDomain.waitSampling()
        for (id <- 1 to 2) {
          dut.io.push.payload.request #= packedRequest(id, id * 128)
          dut.io.push.payload.acceptedAt #= id
          dut.io.push.payload.priority #= 0
          dut.io.push.valid #= true
          dut.clockDomain.waitSampling()
          dut.io.push.valid #= false
        }
        dut.io.push.payload.request #= packedRequest(3, 384)
        dut.io.push.payload.acceptedAt #= 20
        dut.io.push.payload.priority #= 0
        dut.io.push.valid #= true
        sleep(1)
        val stalled = dut.io.pop.payload.request.toBigInt
        assert(!dut.io.push.ready.toBoolean)
        assert(dut.io.selectedIndex.toInt == 0)
        assert(dut.io.eligibleCount.toInt == 2)
        assert(dut.io.selectedAge.toBigInt == 19)
        assert(dut.io.policyId.toInt == 0)
        dut.clockDomain.waitSampling(2)
        assert(dut.io.pop.payload.request.toBigInt == stalled)
        dut.io.pop.ready #= true
        sleep(1)
        assert(dut.io.push.ready.toBoolean)
        assert(dut.io.selectedIndex.toInt == 0)
        assert(dut.io.pushIndex.toInt == 1)
        assert(dut.io.eligibleCount.toInt == 2)
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.occupancy.toInt == 2)
      }

    SimConfig.withVerilator
      .compile(
        new PrefetchDut(
          PolicyRegistry.prefetchProvider("sequential_next_tile")
        )
      )
      .doSim { dut =>
        dut.clockDomain.forkStimulus(period = 10)
        dut.io.candidate.ready #= false
        dut.io.observe.valid #= false
        dut.io.observe.payload.memoryQueueOccupancy #= 0
        dut.io.observe.payload.memoryQueueDepth #= 8
        dut.clockDomain.waitSampling()
        dut.io.observe.payload.request #=
          packedRequest(7, 0x2000, 128, 7, 2)
        dut.io.observe.payload.isPrefetch #= false
        dut.io.observe.valid #= true
        dut.clockDomain.waitSampling()
        dut.io.observe.valid #= false
        sleep(1)
        val stable = dut.io.candidate.payload.addressBytes.toBigInt
        dut.io.observe.payload.request #=
          packedRequest(8, 0x3000, 128, 8, 2)
        dut.io.observe.valid #= true
        sleep(1)
        assert(!dut.io.observe.ready.toBoolean)
        dut.clockDomain.waitSampling(2)
        assert(dut.io.candidate.payload.addressBytes.toBigInt == stable)
      }
  }
}
