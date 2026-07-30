package varp

import scala.collection.mutable.ArrayBuffer
import scala.util.Random

import org.scalatest.funsuite.AnyFunSuite
import spinal.core.sim._
import varp.memory._
import varp.plugins._

object MemoryFpgaSpec {
  final case class SeenCommand(
      request: BigInt,
      epoch: Long,
      index: Int,
      count: Int,
      address: BigInt,
      length: Int,
      channel: Int
  ) {
    val requestId: Int = (request & 0xffffffffL).toInt
  }
}

class MemoryFpgaSpec extends AnyFunSuite {
  import MemoryFpgaSpec.SeenCommand
  private def packedRequest(
      id: Int,
      sequence: Int,
      address: BigInt,
      length: Int,
      originalBurstIndex: Int = 0,
      originalBurstCount: Int = 1,
      trafficClass: Int = 0,
      tile: Int = 0,
      stream: Int = 0
  ): BigInt =
    BigInt(id & 0xffffffffL) |
      (BigInt(sequence & 0xffffffffL) << 32) |
      (address << 64) |
      (BigInt(length) << 128) |
      (BigInt(tile) << 160) |
      (BigInt(stream) << 192) |
      (BigInt(originalBurstIndex) << 208) |
      (BigInt(originalBurstCount) << 224) |
      (BigInt(trafficClass) << 242)

  private def initialize(dut: MemoryFpgaPipeline, epoch: Long = 1): Unit = {
    dut.io.runEpoch #= epoch
    dut.io.request.valid #= false
    dut.io.command.ready #= false
    dut.io.completion.valid #= false
    dut.io.completion.payload.requestId #= 0
    dut.io.completion.payload.epoch #= 0
    dut.io.completion.payload.internalBurstIndex #= 0
    dut.io.completion.payload.channel #= 0
    dut.io.completion.payload.status #= 0
    dut.io.completion.payload.flags #= 0
    dut.io.completion.payload.errorCode #= 0
    dut.io.completion.payload.requestDataTag #= 0
    dut.io.response.ready #= false
    dut.clockDomain.forkStimulus(period = 10)
    dut.clockDomain.waitSampling()
  }

  private def offer(dut: MemoryFpgaPipeline, request: BigInt): Unit = {
    dut.io.request.valid #= false
    dut.io.request.payload #= request
    var guard = 0
    while (!dut.io.request.ready.toBoolean && guard < 1000) {
      dut.clockDomain.waitSampling()
      sleep(1)
      guard += 1
    }
    assert(guard < 1000, "request admission timed out")
    dut.io.request.valid #= true
    dut.clockDomain.waitSampling()
    dut.io.request.valid #= false
  }

  private def seen(dut: MemoryFpgaPipeline): SeenCommand =
    SeenCommand(
      dut.io.command.payload.request.toBigInt,
      dut.io.command.payload.epoch.toBigInt.toLong,
      dut.io.command.payload.internalBurstIndex.toBigInt.toInt,
      dut.io.command.payload.internalBurstCount.toBigInt.toInt,
      dut.io.command.payload.addressBytes.toBigInt,
      dut.io.command.payload.lengthBytes.toBigInt.toInt,
      dut.io.command.payload.channel.toBigInt.toInt
    )

  private def collectCommands(
      dut: MemoryFpgaPipeline,
      count: Int
  ): Vector[SeenCommand] = {
    val result = ArrayBuffer.empty[SeenCommand]
    dut.io.command.ready #= true
    var guard = 0
    while (result.size < count && guard < 5000) {
      sleep(1)
      if (
        dut.io.command.valid.toBoolean &&
        dut.io.command.ready.toBoolean
      ) {
        result += seen(dut)
      }
      dut.clockDomain.waitSampling()
      guard += 1
    }
    assert(result.size == count, "command collection timed out")
    result.toVector
  }

  private def complete(
      dut: MemoryFpgaPipeline,
      command: SeenCommand,
      tag: BigInt,
      status: Int = 0,
      errorCode: Int = 0
  ): Unit = {
    dut.io.completion.payload.requestId #= command.requestId
    dut.io.completion.payload.epoch #= command.epoch
    dut.io.completion.payload.internalBurstIndex #= command.index
    dut.io.completion.payload.channel #= command.channel
    dut.io.completion.payload.status #= status
    dut.io.completion.payload.flags #= 0
    dut.io.completion.payload.errorCode #= errorCode
    dut.io.completion.payload.requestDataTag #= tag
    dut.io.completion.valid #= true
    dut.clockDomain.waitSampling()
    dut.io.completion.valid #= false
  }

  test(
    "internal bursts preserve RequestV1 and reorder unique completions"
  ) {
    val geometry = Geometry(4, 1, 2, 64, 4, 128)
    SimConfig.withWave
      .withVerilator
      .workspacePath("build/g04-simWorkspace")
      .compile(
        new MemoryFpgaPipeline(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("none"),
          geometry,
          queueDepth = 4,
          reorderDepth = 8
        )
      )
      .doSim(seed = 0x401) { dut =>
        initialize(dut, epoch = 7)
        val first = packedRequest(
          1,
          101,
          0x1000,
          320,
          originalBurstIndex = 3,
          originalBurstCount = 7
        )
        val second = packedRequest(2, 102, 0x2000, 128)
        offer(dut, first)
        offer(dut, second)
        val commands = collectCommands(dut, 4)
        assert(commands.take(3).map(_.request) == Vector.fill(3)(first))
        assert(commands.last.request == second)
        assert(commands.take(3).map(_.index) == Vector(0, 1, 2))
        assert(commands.take(3).map(_.count) == Vector(3, 3, 3))
        assert(
          commands.take(3).map(_.address) ==
            Vector(BigInt(0x1000), BigInt(0x1080), BigInt(0x1100))
        )
        assert(commands.take(3).map(_.length) == Vector(128, 128, 64))
        assert(
          commands.map(_.channel) ==
            commands.map(item => ((item.address / 128) % 4).toInt)
        )
        assert(commands.forall(_.epoch == 7))

        val tag1 = BigInt("1122334455667788", 16)
        val tag2 = BigInt("8877665544332211", 16)
        complete(dut, commands(3), tag2)
        complete(dut, commands(2), tag1)
        complete(dut, commands(2), tag1)
        complete(dut, commands(0), tag1)
        sleep(1)
        assert(!dut.io.response.valid.toBoolean)
        complete(dut, commands(1), tag1)
        sleep(1)
        assert(dut.io.response.valid.toBoolean)
        val response1 = dut.io.response.payload.toBigInt
        assert((response1 & 0xffffffffL) == 1)
        assert(((response1 >> 32) & 0xffffffffL) == 101)
        assert(((response1 >> 64) & ((BigInt(1) << 64) - 1)) == 0x1000)
        assert(((response1 >> 128) & 0xffffffffL) == 320)
        assert(((response1 >> 160) & ((BigInt(1) << 64) - 1)) == tag1)
        assert(((response1 >> 224) & 0xff) == commands.head.channel)
        dut.io.response.ready #= true
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.response.valid.toBoolean)
        assert((dut.io.response.payload.toBigInt & 0xffffffffL) == 2)
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.duplicateResponses.toBigInt == 1)
        assert(dut.io.invalidResponses.toBigInt == 0)
        assert(dut.io.completedRequests.toBigInt == 2)
      }
  }

  test("queue full, command backpressure, reset epoch, and late response") {
    val geometry = Geometry(2, 1, 2, 64, 4, 128)
    SimConfig.withVerilator
      .compile(
        new MemoryFpgaPipeline(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("none"),
          geometry,
          queueDepth = 2,
          reorderDepth = 4
        )
      )
      .doSim(seed = 0x402) { dut =>
        initialize(dut, epoch = 11)
        val requests = (1 to 4).map(id =>
          packedRequest(id, id, BigInt(id) * 0x1000, 128)
        )
        requests.take(3).foreach(offer(dut, _))
        dut.clockDomain.waitSampling(2)
        assert(dut.io.queueOccupancy.toBigInt == 2)
        assert(dut.io.queuePeakOccupancy.toBigInt == 2)
        dut.io.request.payload #= requests(3)
        dut.io.request.valid #= true
        sleep(1)
        assert(!dut.io.request.ready.toBoolean)
        assert(dut.io.command.valid.toBoolean)
        val stable = seen(dut)
        dut.clockDomain.waitSampling(3)
        assert(seen(dut) == stable)
        dut.io.request.valid #= false

        dut.clockDomain.assertReset()
        sleep(25)
        dut.io.runEpoch #= 12
        dut.clockDomain.deassertReset()
        sleep(25)
        assert(dut.io.queueOccupancy.toBigInt == 0)
        assert(dut.io.reorderOccupancy.toBigInt == 0)
        assert(dut.io.acceptedRequests.toBigInt == 0)
        assert(!dut.io.command.valid.toBoolean)
        assert(!dut.io.response.valid.toBoolean)

        dut.io.completion.payload.requestId #= 1
        dut.io.completion.payload.epoch #= 11
        dut.io.completion.payload.internalBurstIndex #= 0
        dut.io.completion.payload.channel #= 0
        dut.io.completion.payload.status #= 0
        dut.io.completion.payload.flags #= 0
        dut.io.completion.payload.errorCode #= 0
        dut.io.completion.payload.requestDataTag #= 1
        dut.io.completion.valid #= true
        dut.clockDomain.waitSampling()
        dut.io.completion.valid #= false
        sleep(1)
        assert(dut.io.invalidResponses.toBigInt == 1)

        offer(dut, requests.head)
        val command = collectCommands(dut, 1).head
        assert(command.epoch == 12)
        complete(dut, command, tag = 0x55)
        dut.io.response.ready #= false
        sleep(1)
        assert(dut.io.response.valid.toBoolean)
        assert((dut.io.response.payload.toBigInt & 0xffffffffL) == 1)
      }
  }

  test("random traffic is lossless and ordered under backpressure") {
    val geometry = Geometry(4, 1, 4, 128, 8, 128)
    SimConfig.withVerilator
      .compile(
        new MemoryFpgaPipeline(
          PolicyRegistry.queueProvider("age_aware_fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("none"),
          geometry,
          queueDepth = 8,
          reorderDepth = 64
        )
      )
      .doSim(seed = 0x403) { dut =>
        initialize(dut, epoch = 21)
        val random = new Random(0x403L)
        val requests = (0 until 32).map { index =>
          val length = (1 + random.nextInt(16)) * 32
          packedRequest(
            index + 1,
            index + 1000,
            BigInt(index) * 0x1000,
            length
          )
        }.toVector
        val expectedBursts = requests.map(request =>
          ((((request >> 128) & 0xffffffffL).toInt + 127) / 128)
        ).sum
        val commands = ArrayBuffer.empty[SeenCommand]
        var offered = 0
        var guard = 0
        while (
          (offered < requests.size || commands.size < expectedBursts) &&
          guard < 20000
        ) {
          if (offered < requests.size) {
            dut.io.request.payload #= requests(offered)
            dut.io.request.valid #= true
          } else {
            dut.io.request.valid #= false
          }
          dut.io.command.ready #= random.nextBoolean()
          sleep(1)
          if (
            dut.io.request.valid.toBoolean &&
            dut.io.request.ready.toBoolean
          ) {
            offered += 1
          }
          if (
            dut.io.command.valid.toBoolean &&
            dut.io.command.ready.toBoolean
          ) {
            commands += seen(dut)
          }
          dut.clockDomain.waitSampling()
          guard += 1
        }
        dut.io.request.valid #= false
        assert(offered == requests.size)
        assert(commands.size == expectedBursts)
        assert(
          commands.groupBy(_.requestId).values.forall(group =>
            group.map(_.index).sorted == (0 until group.size)
          )
        )

        val completions = random.shuffle(commands.toVector)
        val duplicates = completions.take(5)
        val responseIds = ArrayBuffer.empty[Int]
        dut.io.command.ready #= true
        (completions ++ duplicates).foreach { command =>
          dut.io.response.ready #= random.nextBoolean()
          sleep(1)
          if (
            dut.io.response.valid.toBoolean &&
            dut.io.response.ready.toBoolean
          ) {
            responseIds +=
              (dut.io.response.payload.toBigInt & 0xffffffffL).toInt
          }
          complete(
            dut,
            command,
            tag = BigInt("1000000000000000", 16) + command.requestId
          )
        }
        dut.io.response.ready #= true
        guard = 0
        while (responseIds.size < requests.size && guard < 10000) {
          sleep(1)
          if (dut.io.response.valid.toBoolean) {
            responseIds +=
              (dut.io.response.payload.toBigInt & 0xffffffffL).toInt
          }
          dut.clockDomain.waitSampling()
          guard += 1
        }
        assert(responseIds.toVector == (1 to 32).toVector)
        sleep(1)
        assert(dut.io.duplicateResponses.toBigInt == duplicates.size)
        assert(dut.io.invalidResponses.toBigInt == 0)
        assert(dut.io.completedRequests.toBigInt == 32)
      }
  }

  test("response aggregation is deterministic under completion reordering") {
    SimConfig.withVerilator
      .compile(new ResponseReorder(depth = 4, burstBytes = 128))
      .doSim(seed = 0x404) { dut =>
        dut.io.allocate.valid #= false
        dut.io.completion.valid #= false
        dut.io.response.ready #= false
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()

        def allocate(requestId: Int, sequenceId: Int): Unit = {
          dut.io.allocate.payload.request #=
            packedRequest(requestId, sequenceId, 0x4000, 384)
          dut.io.allocate.payload.epoch #= 5
          dut.io.allocate.valid #= true
          dut.clockDomain.waitSampling()
          dut.io.allocate.valid #= false
        }
        allocate(9, 19)
        allocate(10, 20)
        allocate(11, 21)
        allocate(12, 22)

        def push(
            requestId: Int,
            index: Int,
            channel: Int,
            status: Int,
            error: Int,
            flags: Int,
            tag: BigInt
        ): Unit = {
          dut.io.completion.payload.requestId #= requestId
          dut.io.completion.payload.epoch #= 5
          dut.io.completion.payload.internalBurstIndex #= index
          dut.io.completion.payload.channel #= channel
          dut.io.completion.payload.status #= status
          dut.io.completion.payload.flags #= flags
          dut.io.completion.payload.errorCode #= error
          dut.io.completion.payload.requestDataTag #= tag
          dut.io.completion.valid #= true
          dut.clockDomain.waitSampling()
          dut.io.completion.valid #= false
        }

        val higherIndexTag = BigInt("9999999999999999", 16)
        val canonicalTag = BigInt("1111111111111111", 16)
        push(
          9,
          64,
          7,
          status = 3,
          error = 99,
          flags = 8,
          tag = higherIndexTag
        )
        push(
          9,
          2,
          3,
          status = 2,
          error = 9,
          flags = 1,
          tag = higherIndexTag
        )
        push(
          9,
          1,
          2,
          status = 3,
          error = 7,
          flags = 2,
          tag = canonicalTag
        )
        push(
          9,
          0,
          1,
          status = 3,
          error = 5,
          flags = 4,
          tag = canonicalTag
        )
        push(
          10,
          0,
          1,
          status = 3,
          error = 5,
          flags = 4,
          tag = canonicalTag
        )
        push(
          10,
          1,
          2,
          status = 3,
          error = 7,
          flags = 2,
          tag = canonicalTag
        )
        push(
          10,
          2,
          3,
          status = 2,
          error = 9,
          flags = 1,
          tag = higherIndexTag
        )
        push(
          11,
          0,
          1,
          status = 2,
          error = 7,
          flags = 1,
          tag = canonicalTag
        )
        push(
          11,
          1,
          2,
          status = 0,
          error = 0,
          flags = 2,
          tag = higherIndexTag
        )
        push(
          11,
          2,
          3,
          status = 0,
          error = 0,
          flags = 4,
          tag = canonicalTag
        )
        push(
          12,
          2,
          3,
          status = 0,
          error = 0,
          flags = 4,
          tag = higherIndexTag
        )
        push(
          12,
          1,
          2,
          status = 0,
          error = 0,
          flags = 2,
          tag = canonicalTag
        )
        push(
          12,
          0,
          1,
          status = 2,
          error = 7,
          flags = 1,
          tag = canonicalTag
        )

        def aggregate(response: BigInt): (BigInt, Int, Int, Int, Int) =
          (
            (response >> 160) & ((BigInt(1) << 64) - 1),
            ((response >> 224) & 0xff).toInt,
            ((response >> 232) & 0xf).toInt,
            ((response >> 236) & 0xf).toInt,
            ((response >> 240) & 0xff).toInt
          )

        sleep(1)
        assert(dut.io.response.valid.toBoolean)
        val reverseOrder = aggregate(dut.io.response.payload.toBigInt)
        dut.io.response.ready #= true
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.response.valid.toBoolean)
        val forwardOrder = aggregate(dut.io.response.payload.toBigInt)
        val expected = (canonicalTag, 1, 3, 7, 5)
        assert(reverseOrder == expected)
        assert(forwardOrder == expected)
        assert(reverseOrder == forwardOrder)
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.response.valid.toBoolean)
        val mismatchOnly = aggregate(dut.io.response.payload.toBigInt)
        assert(mismatchOnly == (canonicalTag, 1, 2, 7, 1))
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.response.valid.toBoolean)
        val mismatchOnlyReverse =
          aggregate(dut.io.response.payload.toBigInt)
        assert(mismatchOnlyReverse == mismatchOnly)
        assert(dut.io.tagMismatches.toBigInt == 4)
        assert(dut.io.invalidResponses.toBigInt == 1)
      }
  }

  test("integrated burst mapping covers one, two, and four channels") {
    for (channels <- Vector(1, 2, 4)) {
      val geometry = Geometry(channels, 1, 2, 64, 4, 128)
      SimConfig.withVerilator
        .compile(
          new MemoryFpgaPipeline(
            PolicyRegistry.queueProvider("fifo"),
            PolicyRegistry.mapperProvider("burst_interleaved"),
            PolicyRegistry.prefetchProvider("none"),
            geometry,
            queueDepth = 4,
            reorderDepth = 8
          )
        )
        .doSim(seed = 0x410 + channels) { dut =>
          initialize(dut, epoch = channels)
          offer(
            dut,
            packedRequest(1, 1, 0, channels * 128)
          )
          val commands = collectCommands(dut, channels)
          assert(commands.map(_.channel) == (0 until channels).toVector)
        }
    }
  }

  test("full prefetch FIFO never backpressures a held demand stream") {
    val geometry = Geometry(2, 1, 2, 64, 4, 128)
    SimConfig.withVerilator
      .compile(
        new MemoryFpgaPipeline(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("sequential_next_tile"),
          geometry,
          queueDepth = 8,
          reorderDepth = 8,
          tileStrideBytes = 4096,
          addressLimit = 131072
        )
      )
      .doSim(seed = 0x407) { dut =>
        initialize(dut, epoch = 33)
        dut.io.command.ready #= false

        val demandCount = 5
        def demand(index: Int): BigInt =
          packedRequest(
            id = 20 + index,
            sequence = 30 + index,
            address = 0x2000 + index * 0x2000,
            length = 128,
            tile = index,
            stream = 3
          )

        var offered = 0
        var guard = 0
        dut.io.request.payload #= demand(offered)
        dut.io.request.valid #= true
        while (offered < demandCount && guard < 50) {
          sleep(1)
          val fire = dut.io.request.ready.toBoolean
          dut.clockDomain.waitSampling()
          if (fire) {
            offered += 1
            if (offered < demandCount) {
              dut.io.request.payload #= demand(offered)
            }
          }
          guard += 1
        }

        assert(
          offered == demandCount,
          "a full prefetch FIFO backpressured the held demand stream"
        )
        sleep(1)
        assert(dut.io.acceptedRequests.toBigInt == demandCount)
        assert(
          dut.io.acceptedPrefetches.toBigInt == 0,
          "prefetch must not overtake a continuously valid demand"
        )

        dut.io.request.valid #= false
        guard = 0
        while (
          dut.io.acceptedPrefetches.toBigInt < 3 && guard < 50
        ) {
          dut.clockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(
          dut.io.acceptedPrefetches.toBigInt == 3,
          "the regression did not fill the two-entry prefetch FIFO"
        )
      }
  }

  test(
    "prefetch stalls safely, reenters once, and exhausts IDs without wrap"
  ) {
    val geometry = Geometry(2, 1, 2, 64, 4, 128)
    SimConfig.withVerilator
      .compile(
        new MemoryFpgaPipeline(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("sequential_next_tile"),
          geometry,
          queueDepth = 2,
          reorderDepth = 2,
          tileStrideBytes = 4096,
          addressLimit = 65536
        )
      )
      .doSim(seed = 0x405) { dut =>
        initialize(dut, epoch = 31)
        val first =
          packedRequest(7, 9, 0x2000, 128, tile = 3, stream = 2)
        val second =
          packedRequest(8, 10, 0x4000, 128, tile = 4, stream = 2)
        offer(dut, first)
        offer(dut, second)

        dut.io.command.ready #= true
        sleep(1)
        assert(dut.io.command.valid.toBoolean)
        val demand = seen(dut)
        dut.clockDomain.waitSampling()
        dut.io.command.ready #= false
        assert(demand.requestId == 7)

        var guard = 0
        sleep(1)
        while (
          (
            !dut.io.command.valid.toBoolean ||
              seen(dut).requestId != 8
          ) && guard < 100
        ) {
          dut.clockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(guard < 100)
        val stalledSecond = seen(dut)
        assert(stalledSecond.requestId == 8)
        dut.io.request.payload #= packedRequest(9, 11, 0x5000, 128)
        dut.io.request.valid #= true
        dut.clockDomain.waitSampling(4)
        sleep(1)
        assert(!dut.io.request.ready.toBoolean)
        assert(seen(dut) == stalledSecond)
        assert(dut.io.acceptedPrefetches.toBigInt == 0)
        assert(dut.io.reorderOccupancy.toBigInt == 2)
        dut.io.request.valid #= false

        dut.io.response.ready #= true
        complete(dut, demand, tag = 0x71)
        guard = 0
        while (
          dut.io.acceptedPrefetches.toBigInt == 0 && guard < 100
        ) {
          dut.clockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(guard < 100)

        val released = collectCommands(dut, 2)
        val releasedDemand = released.head
        val prefetched = released(1)
        assert(releasedDemand == stalledSecond)
        assert((prefetched.requestId & 0x80000000) != 0)
        assert(prefetched.address == 0x3000)
        assert(prefetched.length == 128)
        assert(((prefetched.request >> 242) & 0x3) == 1)
        assert(((prefetched.request >> 208) & 0xffff) == 0)
        assert(((prefetched.request >> 224) & 0xffff) == 1)
        assert(dut.io.acceptedPrefetches.toBigInt == 1)
        dut.clockDomain.waitSampling(5)
        assert(dut.io.acceptedPrefetches.toBigInt == 1)
        assert(!dut.io.prefetchIdsExhausted.toBoolean)
      }

    SimConfig.withVerilator
      .compile(
        new MemoryFpgaPipeline(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("sequential_next_tile"),
          geometry,
          queueDepth = 4,
          reorderDepth = 8,
          tileStrideBytes = 4096,
          addressLimit = 65536,
          prefetchIdStart = (BigInt(1) << 31) - 1
        )
      )
      .doSim(seed = 0x406) { dut =>
        initialize(dut, epoch = 32)
        offer(
          dut,
          packedRequest(7, 9, 0x2000, 128, tile = 3, stream = 2)
        )
        val firstPair = collectCommands(dut, 2)
        assert(firstPair.head.requestId == 7)
        assert(
          (firstPair(1).request & 0xffffffffL) == 0xffffffffL
        )
        assert(dut.io.acceptedPrefetches.toBigInt == 1)
        assert(dut.io.prefetchIdsExhausted.toBoolean)

        offer(
          dut,
          packedRequest(8, 10, 0x4000, 128, tile = 4, stream = 2)
        )
        val laterDemand = collectCommands(dut, 1).head
        assert(laterDemand.requestId == 8)
        dut.clockDomain.waitSampling(5)
        assert(dut.io.acceptedPrefetches.toBigInt == 1)
        assert(!dut.io.command.valid.toBoolean)
        println(
          "G04_MEMORY_RTL PASS " +
            "no_loss=1 no_duplicate=1 ordering=1 backpressure=1 " +
            "reset_epoch=1 random_requests=32 queue_full=1 " +
            "aggregation=1 out_of_range=1 channels=1,2,4 " +
            "prefetch_reinject=1 prefetch_stall=1 id_exhaustion=1"
        )
      }
  }
}
