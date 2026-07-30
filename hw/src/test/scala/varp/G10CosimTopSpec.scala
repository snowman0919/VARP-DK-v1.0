package varp

import java.nio.file.{Files, Paths}

import org.scalatest.funsuite.AnyFunSuite
import spinal.core.sim._
import varp.cosim._
import varp.link.MainLinkRequester

class G10CosimTopSpec extends AnyFunSuite {
  private def packedRequest(id: Int, address: BigInt): BigInt =
    BigInt(id & 0xffffffffL) |
      (BigInt(id & 0xffffffffL) << 32) |
      (address << 64) |
      (BigInt(128) << 128)

  test("direct G10 top elaborates a structural chip-link bypass") {
    val target = "build/g10-direct-top-spec"
    val report = GenerateG10DirectCosimTop.generate(
      G10DirectConfig(
        channels = 4,
        queueKey = "fifo",
        mapperKey = "linear",
        memoryQueueDepth = 8,
        tileStrideBytes = 4096,
        addressLimit = BigInt(1) << 64,
        consumerNumerator = 16,
        consumerDenominator = 1
      ),
      target
    )
    assert(report.toplevelName == "G10DirectCosimTop")
    val verilog =
      Files.readString(Paths.get(target, "G10DirectCosimTop.v"))
    assert(!verilog.contains("G05CdcTransport"))
    assert(!verilog.contains("ChipLinkEndpoint"))
    assert(
      verilog.contains("assign io_structuralLinkBypass = 1'b1;")
    )
    assert(verilog.contains("io_queueAcceptFire"))
    assert(verilog.contains("io_queueSelectFire"))
    assert(verilog.contains("io_queueSelectedAge"))
    assert(verilog.contains("io_queueOccupancyAfter"))
    assert(verilog.contains("io_prefetchCommandFire"))
    assert(verilog.contains("io_prefetchResultValid"))
  }

  test("linked G10 top consumes non-default matrix parameters") {
    val target = "build/g10-linked-top-spec"
    val report = GenerateG10LinkedCosimTop.generate(
      G10LinkedConfig(
        channels = 4,
        queueKey = "priority",
        mapperKey = "bank_aware",
        prefetchKey = "fixed_distance",
        prefetchDistanceTiles = 8,
        linkCount = 4,
        linkWidthBits = 256,
        fixedLatencyCycles = 8,
        linkFifoDepth = 16,
        creditDepth = 16,
        creditReturnCycles = 2,
        headerBytes = 8,
        crcBytes = 0,
        errorRatePpm = 0,
        errorSeed = 1,
        memoryQueueDepth = 32,
        tileStrideBytes = 4608,
        addressLimit = BigInt(1) << 64,
        consumerNumerator = 3,
        consumerDenominator = 2,
        workloadLineCount = 36,
        enableEPrefetchBuffer = true
      ),
      target
    )
    assert(report.toplevelName == "G10LinkedCosimTop")
    val verilog =
      Files.readString(Paths.get(target, "G10LinkedCosimTop.v"))
    assert(verilog.contains("requestCredits_3"))
    assert(verilog.contains("memoryQueueOccupancy"))
    assert(verilog.contains("PrefetchTileBuffer"))
    assert(verilog.contains("prefetchPeakTiles"))
    assert(verilog.contains("io_queueAcceptFire"))
    assert(verilog.contains("io_queueSelectFire"))
    assert(verilog.contains("io_queueSelectedAge"))
    assert(verilog.contains("io_queueOccupancyAfter"))
    assert(verilog.contains("io_prefetchCommandFire"))
    assert(verilog.contains("io_prefetchResultValid"))
    assert(
      verilog.contains("assign io_elaboratedLinkWidthBits = 9'h100;")
    )
    assert(verilog.contains("assign io_elaboratedCreditDepth = 6'h10;"))
    assert(
      verilog.contains(
        "assign io_elaboratedCreditReturnCycles = 16'h0002;"
      )
    )
  }

  test("non-E linked top structurally contains no tile buffer") {
    val target = "build/g10-linked-no-buffer-spec"
    GenerateG10LinkedCosimTop.generate(
      G10LinkedConfig(
        channels = 2,
        queueKey = "fifo",
        mapperKey = "burst_interleaved",
        prefetchKey = "none",
        prefetchDistanceTiles = 1,
        linkCount = 2,
        linkWidthBits = 64,
        fixedLatencyCycles = 2,
        linkFifoDepth = 4,
        creditDepth = 2,
        creditReturnCycles = 2,
        headerBytes = 8,
        crcBytes = 0,
        errorRatePpm = 0,
        errorSeed = 1,
        memoryQueueDepth = 8,
        tileStrideBytes = 4096,
        addressLimit = BigInt(1) << 64,
        consumerNumerator = 16,
        consumerDenominator = 1,
        workloadLineCount = 32,
        enableEPrefetchBuffer = false
      ),
      target
    )
    val verilog =
      Files.readString(Paths.get(target, "G10LinkedCosimTop.v"))
    assert(!verilog.contains("PrefetchTileBuffer"))
  }

  test("direct G10 top resets ordinals and classifies metrics by epoch") {
    val config = G10DirectConfig(
      channels = 1,
      queueKey = "fifo",
      mapperKey = "linear",
      memoryQueueDepth = 8,
      tileStrideBytes = 4096,
      addressLimit = BigInt(1) << 64,
      consumerNumerator = 16,
      consumerDenominator = 1
    )
    SimConfig.withVerilator
      .workspacePath("build/g10-direct-epoch-sim")
      .compile(new G10DirectCosimTop(config))
      .doSim(seed = 0x610) { dut =>
        dut.io.currentEpoch #= 0
        dut.io.request.valid #= false
        dut.io.request.payload #= 0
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
        dut.io.terminal.ready #= false
        dut.io.consumerEnable #= true
        dut.io.measurementEnable #= false
        dut.mainClockDomain.forkStimulus(period = 10)
        dut.mainClockDomain.waitSampling(3)

        def runOne(
            epoch: Int,
            id: Int,
            address: BigInt,
            expectedOrdinal: Int
        ): Unit = {
          dut.io.request.payload #= packedRequest(id, address)
          dut.io.request.valid #= true
          var guard = 0
          while (!dut.io.request.ready.toBoolean && guard < 100) {
            dut.mainClockDomain.waitSampling()
            sleep(1)
            guard += 1
          }
          assert(guard < 100)
          dut.mainClockDomain.waitSampling()
          dut.io.request.valid #= false

          guard = 0
          while (!dut.io.command.valid.toBoolean && guard < 100) {
            dut.mainClockDomain.waitSampling()
            sleep(1)
            guard += 1
          }
          assert(guard < 100)
          val commandId =
            (dut.io.command.payload.request.toBigInt & 0xffffffffL).toInt
          val commandIndex =
            dut.io.command.payload.internalBurstIndex.toBigInt.toInt
          val commandChannel =
            dut.io.command.payload.channel.toBigInt.toInt
          assert(commandId == id)
          dut.mainClockDomain.waitSampling()

          dut.io.completion.payload.requestId #= commandId
          dut.io.completion.payload.epoch #= epoch
          dut.io.completion.payload.internalBurstIndex #= commandIndex
          dut.io.completion.payload.channel #= commandChannel
          dut.io.completion.payload.requestDataTag #=
            (BigInt(id & 0xffffffffL) + 0x100)
          dut.io.completion.valid #= true
          dut.mainClockDomain.waitSampling()
          dut.io.completion.valid #= false

          guard = 0
          while (!dut.io.terminal.valid.toBoolean && guard < 200) {
            dut.mainClockDomain.waitSampling()
            sleep(1)
            guard += 1
          }
          assert(guard < 200)
          assert(dut.io.terminal.payload.epoch.toBigInt == epoch)
          assert(
            dut.io.terminal.payload.transportOrdinal.toBigInt ==
              expectedOrdinal
          )
          dut.io.terminal.ready #= true
          dut.mainClockDomain.waitSampling()
          dut.io.terminal.ready #= false
          guard = 0
          while (
            (
              dut.io.outstandingOccupancy.toBigInt != 0 ||
                dut.io.tokenOccupancy.toBigInt != 0
            ) && guard < 100
          ) {
            dut.mainClockDomain.waitSampling()
            guard += 1
          }
          assert(guard < 100)
        }

        runOne(0, 0x7fffffff, 0, expectedOrdinal = 0)
        assert(dut.io.measurementAccepted.toBigInt == 0)
        assert(dut.io.measurementTerminal.toBigInt == 0)

        dut.io.currentEpoch #= 1
        dut.io.measurementEnable #= true
        dut.mainClockDomain.waitSampling(2)
        runOne(1, 0, 0x1000, expectedOrdinal = 0)
        assert(dut.io.measurementAccepted.toBigInt == 1)
        assert(dut.io.measurementTerminal.toBigInt == 1)
        assert(dut.io.parentResponseEpoch.toBigInt == 1)
      }
  }

  test("linked G10 requester blocks the epoch edge and restarts ordinal zero") {
    SimConfig.withVerilator
      .compile(
        new MainLinkRequester(
          widthBits = 64,
          headerBytes = 8,
          crcBytes = 4,
          errorRatePpm = 0,
          errorSeed = 0,
          resetOrdinalOnEpoch = true
        )
      )
      .doSim(seed = 0x611) { dut =>
        dut.io.currentEpoch #= 0
        dut.io.request.valid #= false
        dut.io.request.payload #= packedRequest(1, 0)
        dut.io.packet.ready #= true
        dut.io.reservation.ready #= true
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling(2)

        dut.io.request.valid #= true
        assert(dut.io.request.ready.toBoolean)
        assert(dut.io.packet.payload.epoch.toBigInt == 0)
        assert(dut.io.packet.payload.transportOrdinal.toBigInt == 0)
        dut.clockDomain.waitSampling()
        dut.io.request.valid #= false

        dut.io.currentEpoch #= 1
        dut.io.request.payload #= packedRequest(2, 0x1000)
        dut.io.request.valid #= true
        sleep(1)
        assert(dut.io.epochTransition.toBoolean)
        assert(!dut.io.request.ready.toBoolean)
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(!dut.io.epochTransition.toBoolean)
        assert(dut.io.request.ready.toBoolean)
        assert(dut.io.packet.payload.epoch.toBigInt == 1)
        assert(dut.io.packet.payload.transportOrdinal.toBigInt == 0)
        dut.clockDomain.waitSampling()
        dut.io.request.valid #= false
        sleep(1)
        assert(dut.io.acceptedRequests.toBigInt == 2)
      }
  }

  test("unified generator emits VG10CosimTop for direct and linked forms") {
    val directTarget = "build/g10-unified-direct-spec"
    val direct = GenerateG10CosimTop.direct(
      G10DirectConfig(
        channels = 1,
        queueKey = "fifo",
        mapperKey = "linear",
        memoryQueueDepth = 8,
        tileStrideBytes = 4096,
        addressLimit = 1 << 20,
        consumerNumerator = 16,
        consumerDenominator = 1
      ),
      directTarget
    )
    assert(direct.toplevelName == "G10CosimTop")
    val directVerilog =
      Files.readString(Paths.get(directTarget, "G10CosimTop.v"))
    assert(directVerilog.contains("module G10CosimTop"))
    assert(directVerilog.contains("io_linkClock"))
    assert(directVerilog.contains("io_memoryClock"))
    assert(directVerilog.contains("io_prefetchDrain"))
    assert(directVerilog.contains("io_prefetchValidLines"))
    assert(directVerilog.contains("io_elaboratedMemoryQueueDepth"))
    assert(directVerilog.contains("io_elaboratedConsumerNumerator"))
    assert(directVerilog.contains("io_elaboratedReorderDepth"))
    assert(directVerilog.contains("io_elaboratedMappingPolicyId"))
    assert(directVerilog.contains("io_elaboratedPrefetchPolicyId"))
    assert(directVerilog.contains("io_creditsBalanced"))
    assert(directVerilog.contains("io_transportEmpty"))
    assert(directVerilog.contains("io_memoryReorderOccupancy"))
    assert(directVerilog.contains("io_requestRxDequeueValid_3"))
    assert(directVerilog.contains("io_responseCreditReturnPacket_3"))
    assert(directVerilog.contains("io_requestRxFifoOccupancy_3"))
    assert(
      directVerilog.contains(
        "assign io_elaboratedLinkCount = 3'b000;"
      )
    )
    assert(!directVerilog.contains("PacketCreditLink"))

    val linkedTarget = "build/g10-unified-linked-spec"
    val linked = GenerateG10CosimTop.linked(
      G10LinkedConfig(
        channels = 4,
        queueKey = "fifo",
        mapperKey = "linear",
        prefetchKey = "none",
        prefetchDistanceTiles = 1,
        linkCount = 2,
        linkWidthBits = 128,
        fixedLatencyCycles = 2,
        linkFifoDepth = 16,
        creditDepth = 16,
        creditReturnCycles = 2,
        headerBytes = 8,
        crcBytes = 0,
        errorRatePpm = 0,
        errorSeed = 1,
        memoryQueueDepth = 8,
        tileStrideBytes = 4096,
        addressLimit = 1 << 20,
        consumerNumerator = 16,
        consumerDenominator = 1,
        workloadLineCount = 32,
        enableEPrefetchBuffer = false
      ),
      linkedTarget
    )
    assert(linked.toplevelName == "G10CosimTop")
    val linkedVerilog =
      Files.readString(Paths.get(linkedTarget, "G10CosimTop.v"))
    assert(linkedVerilog.contains("module G10CosimTop"))
    assert(!linkedVerilog.contains("PrefetchTileBuffer"))
    assert(
      linkedVerilog.contains(
        "assign io_structuralLinkBypass = 1'b0;"
      )
    )
    assert(linkedVerilog.contains("io_prefetchDrainDone"))
    assert(linkedVerilog.contains("io_prefetchInFlightLines"))
    assert(linkedVerilog.contains("io_prefetchWaiterLines"))
    assert(linkedVerilog.contains("io_elaboratedMemoryQueueDepth"))
    assert(linkedVerilog.contains("io_elaboratedConsumerNumerator"))
    assert(linkedVerilog.contains("io_elaboratedReorderDepth"))
    assert(linkedVerilog.contains("io_elaboratedMappingPolicyId"))
    assert(linkedVerilog.contains("io_elaboratedPrefetchPolicyId"))
    assert(
      linkedVerilog.contains("assign io_elaboratedChannels = 3'b100;")
    )
    assert(
      linkedVerilog.contains("assign io_elaboratedLinkWidthBits = 9'h080;")
    )
    assert(
      linkedVerilog.contains("assign io_elaboratedCreditDepth = 6'h10;")
    )
    assert(
      linkedVerilog.contains("assign io_elaboratedHeaderBytes = 8'h08;")
    )
    assert(
      linkedVerilog.contains("assign io_elaboratedCrcBytes = 4'b0000;")
    )
    assert(
      linkedVerilog.contains(
        "assign io_elaboratedErrorSeed = 64'h0000000000000001;"
      )
    )
    assert(linkedVerilog.contains("io_creditsBalanced"))
    assert(linkedVerilog.contains("io_transportEmpty"))
    assert(linkedVerilog.contains("io_memoryReorderOccupancy"))
    assert(linkedVerilog.contains("io_requestRxDequeueValid_3"))
    assert(linkedVerilog.contains("io_responseCreditReturnPacket_3"))
    assert(linkedVerilog.contains("io_requestRxFifoOccupancy_3"))
    assert(
      linkedVerilog.contains(
        "assign io_elaboratedLinkCount = 3'b010;"
      )
    )
    assert(
      linkedVerilog.contains(
        "assign io_elaboratedFixedLatencyCycles = 16'h0002;"
      )
    )
  }
}
