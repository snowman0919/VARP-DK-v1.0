package varp

import scala.collection.mutable.ArrayBuffer

import org.scalatest.funsuite.AnyFunSuite
import spinal.core.sim._
import varp.memory._
import varp.plugins._

class G10BufferedMemoryFpgaSpec extends AnyFunSuite {
  final case class SeenCommand(
      request: BigInt,
      epoch: Long,
      burst: Int,
      channel: Int,
      address: BigInt
  ) {
    val requestId: Long = (request & 0xffffffffL).toLong
  }

  private def request(
      id: Int,
      sequence: Int,
      address: BigInt,
      tile: Int,
      stream: Int,
      line: Int = 0,
      chunks: Int = 32,
      flags: Int = 0
  ): BigInt =
    BigInt(id & 0xffffffffL) |
      (BigInt(sequence & 0xffffffffL) << 32) |
      (address << 64) |
      (BigInt(128) << 128) |
      (BigInt(tile) << 160) |
      (BigInt(stream) << 192) |
      (BigInt(line) << 208) |
      (BigInt(chunks) << 224) |
      (BigInt(flags) << 244)

  private def initialize(dut: G10BufferedMemoryFpgaPipeline): Unit = {
    dut.io.runEpoch #= 1
    dut.io.prefetchDrain #= false
    dut.io.request.valid #= false
    dut.io.command.ready #= true
    dut.io.completion.valid #= false
    dut.io.completion.payload.requestId #= 0
    dut.io.completion.payload.epoch #= 0
    dut.io.completion.payload.internalBurstIndex #= 0
    dut.io.completion.payload.channel #= 0
    dut.io.completion.payload.status #= 0
    dut.io.completion.payload.flags #= 0
    dut.io.completion.payload.errorCode #= 0
    dut.io.completion.payload.requestDataTag #= 0
    dut.io.response.ready #= true
    dut.clockDomain.forkStimulus(period = 10)
    dut.clockDomain.waitSampling(2)
  }

  private def offer(
      dut: G10BufferedMemoryFpgaPipeline,
      packed: BigInt
  ): Unit = {
    dut.io.request.payload #= packed
    dut.io.request.valid #= true
    var guard = 0
    while (!dut.io.request.ready.toBoolean && guard < 200) {
      dut.clockDomain.waitSampling()
      sleep(1)
      guard += 1
    }
    assert(guard < 200, "buffered demand admission timed out")
    dut.clockDomain.waitSampling()
    dut.io.request.valid #= false
  }

  private def complete(
      dut: G10BufferedMemoryFpgaPipeline,
      command: SeenCommand,
      tag: BigInt
  ): Unit = {
    dut.io.completion.payload.requestId #= command.requestId
    dut.io.completion.payload.epoch #= command.epoch
    dut.io.completion.payload.internalBurstIndex #= command.burst
    dut.io.completion.payload.channel #= command.channel
    dut.io.completion.payload.status #= 0
    dut.io.completion.payload.flags #= 0
    dut.io.completion.payload.errorCode #= 0
    dut.io.completion.payload.requestDataTag #= tag
    dut.io.completion.valid #= true
    var guard = 0
    while (!dut.io.completion.ready.toBoolean && guard < 200) {
      dut.clockDomain.waitSampling()
      sleep(1)
      guard += 1
    }
    assert(guard < 200, "completion admission timed out")
    dut.clockDomain.waitSampling()
    dut.io.completion.valid #= false
  }

  test("E buffer serves a valid hit and an in-flight join without demand DRAM") {
    val geometry = Geometry(2, 2, 8, 65536, 64, 128)
    SimConfig.withVerilator
      .compile(
        new G10BufferedMemoryFpgaPipeline(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("sequential_next_tile"),
          geometry,
          lineCount = 32,
          queueDepth = 8,
          reorderDepth = 16,
          tileStrideBytes = 4096,
          addressLimit = 65536
        )
      )
      .doSim(seed = 0x520) { dut =>
        initialize(dut)
        val commands = ArrayBuffer.empty[SeenCommand]
        val responses = ArrayBuffer.empty[BigInt]
        var monitor = true
        fork {
          while (monitor) {
            sleep(1)
            if (dut.io.command.valid.toBoolean) {
              commands += SeenCommand(
                dut.io.command.payload.request.toBigInt,
                dut.io.command.payload.epoch.toBigInt.toLong,
                dut.io.command.payload.internalBurstIndex.toBigInt.toInt,
                dut.io.command.payload.channel.toBigInt.toInt,
                dut.io.command.payload.addressBytes.toBigInt
              )
            }
            if (dut.io.response.valid.toBoolean) {
              responses += dut.io.response.payload.toBigInt
            }
            dut.clockDomain.waitSampling()
          }
        }

        def waitUntil(predicate: => Boolean, clue: String): Unit = {
          var guard = 0
          while (!predicate && guard < 500) {
            dut.clockDomain.waitSampling()
            sleep(1)
            guard += 1
          }
          assert(guard < 500, clue)
        }

        val demandA = request(1, 101, 0x1000, tile = 4, stream = 2)
        offer(dut, demandA)
        waitUntil(commands.size >= 2, "initial demand/prefetch did not issue")
        val commandA = commands.find(_.requestId == 1).get
        val prefetchB =
          commands.find(command => (command.requestId & 0x80000000L) != 0).get
        assert(prefetchB.requestId == 0x80000000L)
        assert(prefetchB.address == 0x2000)

        complete(dut, commandA, tag = 0xa1)
        complete(dut, prefetchB, tag = 0xb2)
        waitUntil(
          responses.exists(record => (record & 0xffffffffL) == 1),
          "demand A response missing"
        )

        val demandB =
          request(2, 102, 0x2000, tile = 5, stream = 2, flags = 0xa)
        offer(dut, demandB)
        waitUntil(
          responses.exists(record => (record & 0xffffffffL) == 2),
          "valid prefetch hit did not respond"
        )
        val responseB =
          responses.find(record => (record & 0xffffffffL) == 2).get
        assert(((responseB >> 32) & 0xffffffffL) == 102)
        assert(((responseB >> 160) & ((BigInt(1) << 64) - 1)) == 0xb2)
        assert(((responseB >> 236) & 0xf) == 0xa)
        assert(!commands.exists(_.requestId == 2))

        waitUntil(
          commands.exists(_.requestId == 0x80000001L),
          "next-tile prefetch C did not issue"
        )
        val prefetchC = commands.find(_.requestId == 0x80000001L).get
        assert(prefetchC.address == 0x3000)

        val demandC =
          request(3, 103, 0x3000, tile = 6, stream = 2, flags = 5)
        offer(dut, demandC)
        dut.clockDomain.waitSampling(5)
        assert(!commands.exists(_.requestId == 3))
        complete(dut, prefetchC, tag = 0xc3)
        waitUntil(
          responses.exists(record => (record & 0xffffffffL) == 3),
          "in-flight demand join did not respond on fill"
        )
        val responseC =
          responses.find(record => (record & 0xffffffffL) == 3).get
        assert(((responseC >> 32) & 0xffffffffL) == 103)
        assert(((responseC >> 160) & ((BigInt(1) << 64) - 1)) == 0xc3)
        assert(((responseC >> 236) & 0xf) == 5)

        assert(dut.io.acceptedPrefetches.toBigInt >= 2)
        assert(dut.io.prefetchUseful.toBigInt == 2)
        assert(dut.io.prefetchPeakTiles.toBigInt == 2)
        assert(dut.io.prefetchErrors.toBigInt == 0)
        assert(!dut.io.prefetchIdsExhausted.toBoolean)
        monitor = false
      }
  }

  test("E prefetch ID allocator uses ffffffff once and never wraps") {
    val geometry = Geometry(1, 2, 8, 65536, 64, 128)
    SimConfig.withVerilator
      .compile(
        new G10BufferedMemoryFpgaPipeline(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("sequential_next_tile"),
          geometry,
          lineCount = 32,
          queueDepth = 8,
          reorderDepth = 16,
          tileStrideBytes = 4096,
          addressLimit = 65536,
          prefetchIdStart = 0x7fffffffL
        )
      )
      .doSim(seed = 0x521) { dut =>
        initialize(dut)
        val requestIds = ArrayBuffer.empty[Long]
        var monitor = true
        fork {
          while (monitor) {
            sleep(1)
            if (dut.io.command.valid.toBoolean) {
              requestIds +=
                (dut.io.command.payload.request.toBigInt & 0xffffffffL).toLong
            }
            dut.clockDomain.waitSampling()
          }
        }

        def waitUntil(predicate: => Boolean): Unit = {
          var guard = 0
          while (!predicate && guard < 300) {
            dut.clockDomain.waitSampling()
            sleep(1)
            guard += 1
          }
          assert(guard < 300)
        }

        offer(dut, request(10, 110, 0x1000, tile = 1, stream = 1))
        waitUntil(requestIds.contains(0xffffffffL))
        waitUntil(dut.io.prefetchIdsExhausted.toBoolean)
        assert(requestIds.count(id => (id & 0x80000000L) != 0) == 1)

        offer(dut, request(11, 111, 0x5000, tile = 20, stream = 1))
        waitUntil(requestIds.contains(11))
        dut.clockDomain.waitSampling(20)
        assert(requestIds.count(id => (id & 0x80000000L) != 0) == 1)
        assert(dut.io.acceptedPrefetches.toBigInt == 1)
        assert(dut.io.prefetchIdExhausted.toBigInt == 1)
        assert(dut.io.prefetchIdsExhausted.toBoolean)
        monitor = false
      }
  }

  test("unknown reserved callback is consumed and reported without deadlock") {
    val geometry = Geometry(1, 2, 8, 65536, 64, 128)
    SimConfig.withVerilator
      .compile(
        new G10BufferedMemoryFpgaPipeline(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("sequential_next_tile"),
          geometry,
          lineCount = 32,
          queueDepth = 8,
          reorderDepth = 16,
          tileStrideBytes = 4096,
          addressLimit = 65536
        )
      )
      .doSim(seed = 0x522) { dut =>
        initialize(dut)
        dut.io.completion.payload.requestId #= 0x80001234L
        dut.io.completion.payload.epoch #= 1
        dut.io.completion.valid #= true
        dut.clockDomain.waitSampling()
        dut.io.completion.valid #= false

        var guard = 0
        while (dut.io.prefetchErrors.toBigInt == 0 && guard < 30) {
          dut.clockDomain.waitSampling()
          guard += 1
        }
        assert(guard < 30)
        assert(dut.io.prefetchErrors.toBigInt == 1)

        offer(dut, request(12, 112, 0x1000, tile = 1, stream = 1))
        guard = 0
        while (!dut.io.command.valid.toBoolean && guard < 100) {
          dut.clockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(guard < 100, "unknown callback blocked later demand")
      }
  }

  test("warmup epoch demand never produces a prefetch candidate") {
    val geometry = Geometry(1, 2, 8, 65536, 64, 128)
    SimConfig.withVerilator
      .compile(
        new G10BufferedMemoryFpgaPipeline(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("sequential_next_tile"),
          geometry,
          lineCount = 32,
          queueDepth = 8,
          reorderDepth = 16,
          tileStrideBytes = 4096,
          addressLimit = 65536
        )
      )
      .doSim(seed = 0x523) { dut =>
        initialize(dut)
        dut.io.runEpoch #= 0
        offer(dut, request(0x7fffffff, 0x7fffffff, 0, 0, 0))
        var demandSeen = false
        var reservedSeen = false
        for (_ <- 0 until 50) {
          sleep(1)
          if (dut.io.command.valid.toBoolean) {
            val id =
              dut.io.command.payload.request.toBigInt & 0xffffffffL
            demandSeen = demandSeen || id == 0x7fffffffL
            reservedSeen = reservedSeen || (id & 0x80000000L) != 0
          }
          dut.clockDomain.waitSampling()
        }
        assert(demandSeen)
        assert(!reservedSeen)
        assert(dut.io.acceptedPrefetches.toBigInt == 0)
      }
  }

  test("integration drain terminalizes every unused accepted prefetch") {
    val geometry = Geometry(1, 2, 8, 65536, 64, 128)
    SimConfig.withVerilator
      .compile(
        new G10BufferedMemoryFpgaPipeline(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("sequential_next_tile"),
          geometry,
          lineCount = 32,
          queueDepth = 8,
          reorderDepth = 16,
          tileStrideBytes = 4096,
          addressLimit = 65536
        )
      )
      .doSim(seed = 0x524) { dut =>
        initialize(dut)
        val commands = ArrayBuffer.empty[SeenCommand]
        var monitor = true
        fork {
          while (monitor) {
            sleep(1)
            if (dut.io.command.valid.toBoolean) {
              commands += SeenCommand(
                dut.io.command.payload.request.toBigInt,
                dut.io.command.payload.epoch.toBigInt.toLong,
                dut.io.command.payload.internalBurstIndex.toBigInt.toInt,
                dut.io.command.payload.channel.toBigInt.toInt,
                dut.io.command.payload.addressBytes.toBigInt
              )
            }
            dut.clockDomain.waitSampling()
          }
        }

        offer(dut, request(20, 120, 0x1000, tile = 1, stream = 1))
        var guard = 0
        while (commands.size < 2 && guard < 300) {
          dut.clockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(guard < 300)
        val demand = commands.find(_.requestId == 20).get
        val prefetch =
          commands.find(command => (command.requestId & 0x80000000L) != 0).get
        complete(dut, demand, 0x20)
        complete(dut, prefetch, 0x21)

        guard = 0
        while (
          (
            dut.io.reorderOccupancy.toBigInt != 0 ||
              dut.io.queueOccupancy.toBigInt != 0
          ) && guard < 300
        ) {
          dut.clockDomain.waitSampling()
          guard += 1
        }
        assert(guard < 300)
        assert(dut.io.prefetchActiveTiles.toBigInt == 1)
        assert(dut.io.prefetchInFlightLines.toBigInt == 0)
        assert(dut.io.prefetchValidLines.toBigInt == 1)
        assert(dut.io.prefetchWaiterLines.toBigInt == 0)
        dut.io.prefetchDrain #= true
        guard = 0
        while (!dut.io.prefetchDrainDone.toBoolean && guard < 100) {
          dut.clockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(guard < 100)
        assert(dut.io.acceptedPrefetches.toBigInt == 1)
        assert(dut.io.prefetchUseful.toBigInt == 0)
        assert(dut.io.prefetchWasted.toBigInt == 1)
        assert(
          dut.io.acceptedPrefetches.toBigInt ==
            dut.io.prefetchUseful.toBigInt +
              dut.io.prefetchWasted.toBigInt
        )
        assert(dut.io.prefetchErrors.toBigInt == 0)
        assert(dut.io.prefetchActiveTiles.toBigInt == 0)
        assert(dut.io.prefetchInFlightLines.toBigInt == 0)
        assert(dut.io.prefetchValidLines.toBigInt == 0)
        assert(dut.io.prefetchWaiterLines.toBigInt == 0)
        monitor = false
      }
  }
}
