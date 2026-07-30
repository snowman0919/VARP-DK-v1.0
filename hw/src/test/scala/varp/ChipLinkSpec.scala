package varp

import scala.collection.mutable.ArrayBuffer
import scala.util.Random

import org.scalatest.funsuite.AnyFunSuite
import spinal.core._
import spinal.core.sim._
import spinal.lib._
import varp.link._
import varp.memory._
import varp.plugins._

class CdcTransportProbe extends Component {
  val io = new Bundle {
    val mainClock = in Bool ()
    val mainReset = in Bool ()
    val linkClock = in Bool ()
    val linkReset = in Bool ()
    val memoryClock = in Bool ()
    val memoryReset = in Bool ()
    val request = slave Stream (LinkPacket())
    val response = master Stream (LinkPacket())
    val requestCredits = out Vec (UInt(2 bits), 2)
    val responseCredits = out Vec (UInt(2 bits), 2)
  }

  val mainClockDomain = ClockDomain(
    io.mainClock,
    io.mainReset,
    config = ClockDomainConfig(resetKind = ASYNC)
  )
  val linkClockDomain = ClockDomain(
    io.linkClock,
    io.linkReset,
    config = ClockDomainConfig(resetKind = ASYNC)
  )
  val memoryClockDomain = ClockDomain(
    io.memoryClock,
    io.memoryReset,
    config = ClockDomainConfig(resetKind = ASYNC)
  )
  val transport = new G05CdcTransport(
    linkCount = 2,
    widthBits = 64,
    fixedLatencyCycles = 2,
    fifoDepth = 4,
    creditDepth = 2,
    creditReturnCycles = 2,
    cdcDepth = 4,
    mainClock = mainClockDomain,
    linkClock = linkClockDomain,
    memoryClock = memoryClockDomain
  )
  transport.io.mainRequest << io.request
  transport.io.memoryResponse << transport.io.memoryRequest
  io.response << transport.io.mainResponse
  io.requestCredits := transport.io.requestCredits
  io.responseCredits := transport.io.responseCredits
}

class AsyncLinkSystemProbe extends Component {
  private val geometry = Geometry(2, 1, 2, 64, 4, 128)
  val io = new Bundle {
    val mainClock = in Bool ()
    val mainReset = in Bool ()
    val linkClock = in Bool ()
    val linkReset = in Bool ()
    val memoryClock = in Bool ()
    val memoryReset = in Bool ()
    val currentEpoch = in UInt (32 bits)
    val request = slave Stream (Bits(256 bits))
    val command = master Stream (DramCommand(1, 1, 1, 6, 2))
    val completion = slave Stream (DramCompletion())
    val terminal = master Stream (LinkPacket())
    val consumerEnable = in Bool ()
    val measurementEnable = in Bool ()
    val measurementComplete = out Bool ()
    val acceptedRequests = out UInt (32 bits)
    val parentRequestsIssued = out UInt (32 bits)
    val internalBurstsIssued = out UInt (32 bits)
    val completedRequests = out UInt (32 bits)
    val deliveredPayloadBytes = out UInt (64 bits)
    val consumedPayloadBytes = out UInt (64 bits)
    val starvationMainCycles = out UInt (64 bits)
    val linkWaitMainCycles = out UInt (64 bits)
    val mainReorderWaitMainCycles = out UInt (64 bits)
    val memoryIngressReorderWaitCycles = out UInt (64 bits)
    val outstandingOccupancy = out UInt (4 bits)
    val tokenPeakOccupancy = out UInt (4 bits)
    val tokenByteOccupancy = out UInt (64 bits)
    val requestCredits = out Vec (UInt(2 bits), 2)
    val responseCredits = out Vec (UInt(2 bits), 2)
    val requestWireBytes = out Vec (UInt(64 bits), 2)
    val responseWireBytes = out Vec (UInt(64 bits), 2)
    val requestBusyBeats = out Vec (UInt(64 bits), 2)
    val responseBusyBeats = out Vec (UInt(64 bits), 2)
    val requestCreditStallCycles = out Vec (UInt(64 bits), 2)
    val responseCreditStallCycles = out Vec (UInt(64 bits), 2)
    val requestRxFifoStallCycles = out Vec (UInt(64 bits), 2)
    val responseRxFifoStallCycles = out Vec (UInt(64 bits), 2)
    val memoryIngressDuplicates = out UInt (32 bits)
    val memoryIngressInvalidPackets = out UInt (32 bits)
    val memoryIngressOldEpochPackets = out UInt (32 bits)
    val mainDuplicateResponses = out UInt (32 bits)
    val mainInvalidResponses = out UInt (32 bits)
    val mainOldEpochResponses = out UInt (32 bits)
    val measurementAccepted = out UInt (32 bits)
    val measurementTerminal = out UInt (32 bits)
    val measurementBufferedBytes = out UInt (64 bits)
    val measurementIntervalMainCycles = out UInt (64 bits)
    val measurementConsumerActiveMainCycles = out UInt (64 bits)
    val linkCycles = out UInt (64 bits)
    val requestTxBeatValid = out Vec (Bool(), 2)
    val requestTxBeatPacket = out Vec (LinkPacket(), 2)
    val requestTxBeatIndex = out Vec (UInt(32 bits), 2)
    val responseTxBeatValid = out Vec (Bool(), 2)
    val responseTxBeatPacket = out Vec (LinkPacket(), 2)
    val responseTxBeatIndex = out Vec (UInt(32 bits), 2)
    val requestRxPacketValid = out Vec (Bool(), 2)
    val requestRxPacket = out Vec (LinkPacket(), 2)
    val responseRxPacketValid = out Vec (Bool(), 2)
    val responseRxPacket = out Vec (LinkPacket(), 2)
    val requestCreditDebitValid = out Vec (Bool(), 2)
    val requestCreditDebitPacket = out Vec (LinkPacket(), 2)
    val responseCreditDebitValid = out Vec (Bool(), 2)
    val responseCreditDebitPacket = out Vec (LinkPacket(), 2)
    val requestCreditReturnValid = out Vec (Bool(), 2)
    val requestCreditReturnPacket = out Vec (LinkPacket(), 2)
    val responseCreditReturnValid = out Vec (Bool(), 2)
    val responseCreditReturnPacket = out Vec (LinkPacket(), 2)
    val memoryReorderInsert = out Bool ()
    val memoryReorderRelease = out Bool ()
    val mainReorderInsert = out Bool ()
    val mainReorderRelease = out Bool ()
    val memoryIngressOccupancy = out UInt (4 bits)
    val memoryReorderInsertPacket = out (LinkPacket())
    val memoryReorderReleasePacket = out (LinkPacket())
    val mainReorderInsertPacket = out (LinkPacket())
    val mainReorderReleasePacket = out (LinkPacket())
    val consumeValid = out Bool ()
    val consumePacket = out (LinkPacket())
    val consumedThisCycle = out UInt (32 bits)
  }

  val mainClockDomain = ClockDomain(
    io.mainClock,
    io.mainReset,
    config = ClockDomainConfig(resetKind = ASYNC)
  )
  val linkClockDomain = ClockDomain(
    io.linkClock,
    io.linkReset,
    config = ClockDomainConfig(resetKind = ASYNC)
  )
  val memoryClockDomain = ClockDomain(
    io.memoryClock,
    io.memoryReset,
    config = ClockDomainConfig(resetKind = ASYNC)
  )
  val system = new G05AsyncLinkSystem(
    PolicyRegistry.queueProvider("fifo"),
    PolicyRegistry.mapperProvider("burst_interleaved"),
    PolicyRegistry.prefetchProvider("none"),
    geometry,
    linkCount = 2,
    widthBits = 64,
    fixedLatencyCycles = 1,
    fifoDepth = 4,
    creditDepth = 2,
    creditReturnCycles = 1,
    cdcDepth = 4,
    reorderDepth = 8,
    headerBytes = 8,
    crcBytes = 4,
    errorRatePpm = 0,
    errorSeed = 17,
    weightFifoDepth = 8,
    consumerNumerator = 16,
    consumerDenominator = 1,
    mainClock = mainClockDomain,
    linkClock = linkClockDomain,
    memoryClock = memoryClockDomain,
    memoryQueueDepth = 4
  )

  system.io.currentEpoch := io.currentEpoch
  system.io.request << io.request
  io.command << system.io.command
  system.io.completion << io.completion
  io.terminal << system.io.terminal
  system.io.consumerEnable := io.consumerEnable
  system.io.measurementEnable := io.measurementEnable
  io.measurementComplete := system.io.measurementComplete
  io.acceptedRequests := system.io.acceptedRequests
  io.parentRequestsIssued := system.io.parentRequestsIssued
  io.internalBurstsIssued := system.io.internalBurstsIssued
  io.completedRequests := system.io.completedRequests
  io.deliveredPayloadBytes := system.io.deliveredPayloadBytes
  io.consumedPayloadBytes := system.io.consumedPayloadBytes
  io.starvationMainCycles := system.io.starvationMainCycles
  io.linkWaitMainCycles := system.io.linkWaitMainCycles
  io.mainReorderWaitMainCycles := system.io.mainReorderWaitMainCycles
  io.memoryIngressReorderWaitCycles :=
    system.io.memoryIngressReorderWaitCycles
  io.outstandingOccupancy := system.io.outstandingOccupancy
  io.tokenPeakOccupancy := system.io.tokenPeakOccupancy
  io.tokenByteOccupancy := system.io.tokenByteOccupancy
  io.requestCredits := system.io.requestCredits
  io.responseCredits := system.io.responseCredits
  io.requestWireBytes := system.io.requestWireBytes
  io.responseWireBytes := system.io.responseWireBytes
  io.requestBusyBeats := system.io.requestBusyBeats
  io.responseBusyBeats := system.io.responseBusyBeats
  io.requestCreditStallCycles := system.io.requestCreditStallCycles
  io.responseCreditStallCycles := system.io.responseCreditStallCycles
  io.requestRxFifoStallCycles := system.io.requestRxFifoStallCycles
  io.responseRxFifoStallCycles := system.io.responseRxFifoStallCycles
  io.memoryIngressDuplicates := system.io.memoryIngressDuplicates
  io.memoryIngressInvalidPackets := system.io.memoryIngressInvalidPackets
  io.memoryIngressOldEpochPackets := system.io.memoryIngressOldEpochPackets
  io.mainDuplicateResponses := system.io.mainDuplicateResponses
  io.mainInvalidResponses := system.io.mainInvalidResponses
  io.mainOldEpochResponses := system.io.mainOldEpochResponses
  io.measurementAccepted := system.io.measurementAccepted
  io.measurementTerminal := system.io.measurementTerminal
  io.measurementBufferedBytes := system.io.measurementBufferedBytes
  io.measurementIntervalMainCycles :=
    system.io.measurementIntervalMainCycles
  io.measurementConsumerActiveMainCycles :=
    system.io.measurementConsumerActiveMainCycles
  io.linkCycles := system.io.linkCycles
  io.requestTxBeatValid := system.io.requestTxBeatValid
  io.requestTxBeatPacket := system.io.requestTxBeatPacket
  io.requestTxBeatIndex := system.io.requestTxBeatIndex
  io.responseTxBeatValid := system.io.responseTxBeatValid
  io.responseTxBeatPacket := system.io.responseTxBeatPacket
  io.responseTxBeatIndex := system.io.responseTxBeatIndex
  io.requestRxPacketValid := system.io.requestRxPacketValid
  io.requestRxPacket := system.io.requestRxPacket
  io.responseRxPacketValid := system.io.responseRxPacketValid
  io.responseRxPacket := system.io.responseRxPacket
  io.requestCreditDebitValid := system.io.requestCreditDebitValid
  io.requestCreditDebitPacket := system.io.requestCreditDebitPacket
  io.responseCreditDebitValid := system.io.responseCreditDebitValid
  io.responseCreditDebitPacket := system.io.responseCreditDebitPacket
  io.requestCreditReturnValid := system.io.requestCreditReturnValid
  io.requestCreditReturnPacket := system.io.requestCreditReturnPacket
  io.responseCreditReturnValid := system.io.responseCreditReturnValid
  io.responseCreditReturnPacket := system.io.responseCreditReturnPacket
  io.memoryReorderInsert := system.io.memoryReorderInsert
  io.memoryReorderRelease := system.io.memoryReorderRelease
  io.mainReorderInsert := system.io.mainReorderInsert
  io.mainReorderRelease := system.io.mainReorderRelease
  io.memoryIngressOccupancy := system.io.memoryIngressOccupancy
  io.memoryReorderInsertPacket := system.io.memoryReorderInsertPacket
  io.memoryReorderReleasePacket := system.io.memoryReorderReleasePacket
  io.mainReorderInsertPacket := system.io.mainReorderInsertPacket
  io.mainReorderReleasePacket := system.io.mainReorderReleasePacket
  io.consumeValid := system.io.consumeValid
  io.consumePacket := system.io.consumePacket
  io.consumedThisCycle := system.io.consumedThisCycle
}

class ChipLinkSpec extends AnyFunSuite {
  private def packedRequest(
      requestId: Int,
      sequenceId: Int,
      address: BigInt,
      length: Int
  ): BigInt =
    BigInt(requestId & 0xffffffffL) |
      (BigInt(sequenceId & 0xffffffffL) << 32) |
      (address << 64) |
      (BigInt(length) << 128) |
      (BigInt(1) << 224)

  private def drivePacket(
      packet: LinkPacket,
      record: BigInt,
      epoch: Long,
      ordinal: Long,
      payloadBytes: Int,
      crcBad: Boolean,
      wireBytes: Int
  ): Unit = {
    packet.record #= record
    packet.epoch #= epoch
    packet.transportOrdinal #= ordinal
    packet.payloadBytes #= payloadBytes
    packet.crcBad #= crcBad
    packet.wireBytes #= wireBytes
  }

  test("ordinal lanes, packet credits, latency, and return are exact") {
    SimConfig.withVerilator
      .compile(
        new PacketCreditLink(
          linkCount = 2,
          widthBits = 32,
          fixedLatencyCycles = 2,
          fifoDepth = 2,
          creditDepth = 1,
          creditReturnCycles = 1,
          laneFromOrdinal = true
        )
      )
      .doSim(seed = 0x501) { dut =>
        dut.io.packetIn.valid #= false
        dut.io.packetOut.ready #= false
        drivePacket(dut.io.packetIn.payload, 0, 1, 0, 0, false, 40)
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()

        def offer(ordinal: Int): Long = {
          drivePacket(
            dut.io.packetIn.payload,
            packedRequest(ordinal + 1, ordinal + 10, 0x1000 + ordinal * 32, 32),
            1,
            ordinal,
            0,
            crcBad = false,
            wireBytes = 40
          )
          var guard = 0
          while (!dut.io.packetIn.ready.toBoolean && guard < 100) {
            dut.clockDomain.waitSampling()
            guard += 1
          }
          assert(guard < 100)
          val admittedAt = dut.io.linkCycles.toBigInt.toLong
          dut.io.packetIn.valid #= true
          dut.clockDomain.waitSampling()
          dut.io.packetIn.valid #= false
          admittedAt
        }

        val admitted0 = offer(0)
        val admitted1 = offer(1)
        sleep(1)
        assert(admitted1 == admitted0 + 1)
        assert(dut.io.credits(0).toBigInt == 0)
        assert(dut.io.credits(1).toBigInt == 0)
        drivePacket(
          dut.io.packetIn.payload,
          packedRequest(3, 12, 0x1040, 32),
          1,
          2,
          0,
          crcBad = false,
          wireBytes = 40
        )
        dut.io.packetIn.valid #= true

        while (dut.io.busyBeats(0).toBigInt < 10) {
          dut.clockDomain.waitSampling()
          sleep(1)
        }
        val lastBeat0 = dut.io.linkCycles.toBigInt.toLong
        var guard = 0
        while (!dut.io.packetOut.valid.toBoolean && guard < 100) {
          dut.clockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(guard < 100)
        val visible0 = dut.io.linkCycles.toBigInt.toLong
        assert(visible0 == lastBeat0 + 2 + 1)
        assert(dut.io.packetOut.payload.linkId.toBigInt == 0)
        assert(
          dut.io.packetOut.payload.packet.transportOrdinal.toBigInt == 0
        )
        assert(dut.io.busyBeats(0).toBigInt == 10)
        assert(dut.io.busyBeats(1).toBigInt == 10)
        assert(dut.io.wireBytes(0).toBigInt == 40)
        assert(dut.io.wireBytes(1).toBigInt == 40)
        assert(!dut.io.packetIn.ready.toBoolean)
        assert(
          (0 until 2)
            .map(dut.io.creditStallCycles(_).toBigInt)
            .sum > 0
        )
        dut.io.packetIn.valid #= false

        val dequeueAt = dut.io.linkCycles.toBigInt.toLong
        dut.io.packetOut.ready #= true
        dut.clockDomain.waitSampling()
        dut.io.packetOut.ready #= false
        assert(dut.io.credits(0).toBigInt == 0)
        while (dut.io.credits(0).toBigInt == 0) {
          dut.clockDomain.waitSampling()
        }
        val returnedAt = dut.io.linkCycles.toBigInt.toLong
        assert(returnedAt == dequeueAt + 1 + 1)

        assert(dut.io.packetOut.valid.toBoolean)
        assert(dut.io.packetOut.payload.linkId.toBigInt == 1)
        assert(
          dut.io.packetOut.payload.packet.transportOrdinal.toBigInt == 1
        )
      }
  }

  test("random saturation is lossless under output backpressure") {
    SimConfig.withVerilator
      .compile(
        new PacketCreditLink(
          linkCount = 4,
          widthBits = 32,
          fixedLatencyCycles = 4,
          fifoDepth = 4,
          creditDepth = 2,
          creditReturnCycles = 3
        )
      )
      .doSim(seed = 0x509) { dut =>
        val random = new Random(0x509L)
        val packetCount = 64
        val received = ArrayBuffer.empty[Int]
        dut.io.packetIn.valid #= false
        dut.io.packetOut.ready #= false
        drivePacket(dut.io.packetIn.payload, 0, 11, 0, 0, false, 40)
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()
        var offered = 0
        var guard = 0
        var outputBackpressureCycles = 0
        var stalledPayload:
          Option[(BigInt, BigInt, BigInt, BigInt, Boolean, BigInt, BigInt)] =
          None
        while (received.size < packetCount && guard < 20000) {
          if (offered < packetCount) {
            drivePacket(
              dut.io.packetIn.payload,
              packedRequest(
                offered + 1,
                offered + 100,
                BigInt(offered) * 32,
                32
              ),
              11,
              offered,
              0,
              crcBad = false,
              wireBytes = 40 + (offered % 5) * 4
            )
            dut.io.packetIn.valid #= true
          } else {
            dut.io.packetIn.valid #= false
          }
          dut.io.packetOut.ready #= random.nextInt(4) != 0
          sleep(1)
          val inputFire =
            dut.io.packetIn.valid.toBoolean &&
              dut.io.packetIn.ready.toBoolean
          val outputFire =
            dut.io.packetOut.valid.toBoolean &&
              dut.io.packetOut.ready.toBoolean
          val currentPayload = (
            dut.io.packetOut.payload.packet.record.toBigInt,
            dut.io.packetOut.payload.packet.epoch.toBigInt,
            dut.io.packetOut.payload.packet.transportOrdinal.toBigInt,
            dut.io.packetOut.payload.packet.payloadBytes.toBigInt,
            dut.io.packetOut.payload.packet.crcBad.toBoolean,
            dut.io.packetOut.payload.packet.wireBytes.toBigInt,
            dut.io.packetOut.payload.linkId.toBigInt
          )
          stalledPayload.foreach { held =>
            assert(dut.io.packetOut.valid.toBoolean)
            assert(currentPayload == held)
          }
          if (
            dut.io.packetOut.valid.toBoolean &&
            !dut.io.packetOut.ready.toBoolean
          ) {
            outputBackpressureCycles += 1
            stalledPayload = Some(currentPayload)
          } else if (outputFire) {
            stalledPayload = None
          }
          val outputOrdinal =
            dut.io.packetOut.payload.packet.transportOrdinal.toBigInt.toInt
          dut.clockDomain.waitSampling()
          if (inputFire) {
            offered += 1
          }
          if (outputFire) {
            received += outputOrdinal
          }
          guard += 1
        }
        assert(offered == packetCount)
        assert(received.sorted.toVector == (0 until packetCount).toVector)
        assert(received.distinct.size == packetCount)
        assert(outputBackpressureCycles > 0)
        dut.io.packetIn.valid #= false
        dut.io.packetOut.ready #= true
        dut.clockDomain.waitSampling(10)
        sleep(1)
        assert((0 until 4).forall(dut.io.credits(_).toBigInt == 2))
        assert(
          (0 until 4)
            .map(dut.io.rxFifoStallCycles(_).toBigInt)
            .sum == 0
        )
      }
  }

  test("reset flushes in-flight packets and restores exact credits") {
    SimConfig.withVerilator
      .compile(
        new PacketCreditLink(
          linkCount = 2,
          widthBits = 64,
          fixedLatencyCycles = 8,
          fifoDepth = 4,
          creditDepth = 2,
          creditReturnCycles = 4
        )
      )
      .doSim(seed = 0x50a) { dut =>
        dut.io.packetIn.valid #= false
        dut.io.packetOut.ready #= false
        drivePacket(dut.io.packetIn.payload, 0, 4, 0, 0, false, 104)
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()
        dut.io.packetIn.valid #= true
        dut.clockDomain.waitSampling()
        dut.io.packetIn.valid #= false
        dut.clockDomain.waitSampling(3)
        assert(dut.io.credits(0).toBigInt == 1)
        assert(dut.io.busyBeats(0).toBigInt > 0)

        dut.clockDomain.waitFallingEdge()
        dut.clockDomain.assertReset()
        sleep(20)
        dut.clockDomain.deassertReset()
        dut.clockDomain.waitSampling()
        sleep(1)
        assert((0 until 2).forall(lane => dut.io.credits(lane).toBigInt == 2))
        assert((0 until 2).forall(lane => dut.io.busyBeats(lane).toBigInt == 0))
        assert((0 until 2).forall(lane => dut.io.wireBytes(lane).toBigInt == 0))
        assert(!dut.io.packetOut.valid.toBoolean)

        drivePacket(
          dut.io.packetIn.payload,
          packedRequest(2, 2, 0x2000, 32),
          5,
          0,
          0,
          crcBad = false,
          wireBytes = 40
        )
        dut.io.packetIn.valid #= true
        dut.clockDomain.waitSampling()
        dut.io.packetIn.valid #= false
        dut.io.packetOut.ready #= true
        var guard = 0
        while (!dut.io.packetOut.valid.toBoolean && guard < 100) {
          dut.clockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(guard < 100)
        assert(
          dut.io.packetOut.payload.packet.transportOrdinal.toBigInt == 0
        )
        assert(dut.io.packetOut.payload.packet.epoch.toBigInt == 5)
      }
  }

  test("link sweep axes elaborate for every count and width") {
    val counts = Vector(1, 2, 4)
    val widths = Vector(32, 64, 128, 256)
    val latencies = Vector(1, 2, 4, 8)
    val fifoDepths = Vector(2, 4, 8)
    val generated = SpinalConfig(
      targetDirectory = "build/g05-sweep-elaboration"
    ).generateVerilog(
      new Component {
        counts.zipWithIndex.foreach { case (count, countIndex) =>
          widths.zipWithIndex.foreach { case (width, widthIndex) =>
            val index = countIndex * widths.size + widthIndex
            val link = new PacketCreditLink(
              linkCount = count,
              widthBits = width,
              fixedLatencyCycles = latencies(index % latencies.size),
              fifoDepth = fifoDepths(index % fifoDepths.size),
              creditDepth = 1,
              creditReturnCycles = index % 4
            )
            link.io.packetIn.valid := False
            link.io.packetIn.payload.assignDontCare()
            link.io.packetOut.ready := True
          }
        }
        val contractBoundary = new G05LinkSystem(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("none"),
          Geometry(2, 1, 2, 64, 4, 128),
          linkCount = 1,
          widthBits = 64,
          fixedLatencyCycles = 0,
          fifoDepth = 1,
          creditDepth = 1,
          creditReturnCycles = 0,
          reorderDepth = 4,
          headerBytes = 8,
          crcBytes = 0,
          errorRatePpm = 0,
          errorSeed = 0,
          weightFifoDepth = 1,
          consumerNumerator = 1,
          consumerDenominator = 1,
          memoryQueueDepth = 8
        )
        contractBoundary.io.currentEpoch := 0
        contractBoundary.io.request.valid := False
        contractBoundary.io.request.payload := 0
        contractBoundary.io.command.ready := True
        contractBoundary.io.completion.valid := False
        contractBoundary.io.completion.payload.assignDontCare()
        contractBoundary.io.terminal.ready := True
        contractBoundary.io.consumerEnable := True
        contractBoundary.io.measurementEnable := False
      }
    )
    assert(generated.toplevelName.nonEmpty)
  }

  test("link count and width sweep records RTL saturation counters") {
    val countWidthMatrix =
      for {
        linkCount <- Vector(1, 2, 4)
        widthBits <- Vector(32, 64, 128, 256)
      } yield (0, linkCount, widthBits, 1, 2, 1, 4)
    val latencySensitivity =
      Vector(1, 2, 4, 8).map(latency =>
        (1, 2, 64, latency, 4, 4, 4)
      )
    val fifoSensitivity =
      Vector(2, 4, 8).map(depth =>
        (2, 2, 64, 2, depth, depth, 4)
      )
    val configurations =
      countWidthMatrix ++ latencySensitivity ++ fifoSensitivity

    configurations.zipWithIndex.foreach {
      case (
            (
              sweepAxis,
              linkCount,
              widthBits,
              fixedLatencyCycles,
              fifoDepth,
              creditDepth,
              creditReturnCycles
            ),
            configurationIndex
          ) =>
        val beatBytes = widthBits / 8
        val unpaddedBytes = 8 + 32 + 128 + 4
        val packetWireBytes =
          ((unpaddedBytes + beatBytes - 1) / beatBytes) * beatBytes
        val packetCount = 32
        SimConfig.withVerilator
          .compile(
            new PacketCreditLink(
              linkCount = linkCount,
              widthBits = widthBits,
              fixedLatencyCycles = fixedLatencyCycles,
              fifoDepth = fifoDepth,
              creditDepth = creditDepth,
              creditReturnCycles = creditReturnCycles
            )
          )
          .doSim(seed = 0x520 + configurationIndex) { dut =>
            dut.io.packetIn.valid #= false
            dut.io.packetOut.ready #= true
            drivePacket(
              dut.io.packetIn.payload,
              0,
              17,
              0,
              128,
              crcBad = false,
              wireBytes = packetWireBytes
            )
            dut.clockDomain.forkStimulus(period = 10)
            dut.clockDomain.waitSampling()
            val startCycle = dut.io.linkCycles.toBigInt
            val received = ArrayBuffer.empty[Int]
            var monitorDone = false
            val monitor = fork {
              while (!monitorDone) {
                sleep(1)
                if (
                  dut.io.packetOut.valid.toBoolean &&
                  dut.io.packetOut.ready.toBoolean
                ) {
                  received +=
                    dut.io.packetOut.payload.packet.transportOrdinal
                      .toBigInt
                      .toInt
                }
                dut.clockDomain.waitSampling()
              }
            }

            def driveSweepPacket(ordinal: Int): Unit = {
              drivePacket(
                dut.io.packetIn.payload,
                packedRequest(
                  ordinal + 1,
                  ordinal + 1000,
                  BigInt(ordinal) * 128,
                  128
                ),
                17,
                ordinal,
                128,
                crcBad = false,
                wireBytes = packetWireBytes
              )
            }
            driveSweepPacket(0)
            dut.io.packetIn.valid #= true
            var sent = 0
            var sendGuard = 0
            while (sent < packetCount && sendGuard < 100000) {
              sleep(1)
              val fireOnNextEdge = dut.io.packetIn.ready.toBoolean
              dut.clockDomain.waitSampling()
              if (fireOnNextEdge) {
                sent += 1
                if (sent < packetCount) {
                  driveSweepPacket(sent)
                }
              }
              sendGuard += 1
            }
            assert(sendGuard < 100000)
            dut.io.packetIn.valid #= false

            var guard = 0
            while (received.size < packetCount && guard < 10000) {
              dut.clockDomain.waitSampling()
              guard += 1
            }
            assert(
              guard < 10000,
              s"sweep timeout links=$linkCount width=$widthBits " +
                s"received=${received.size} " +
                s"cycles=${dut.io.linkCycles.toBigInt}"
            )
            sleep(1)
            val observedCycles =
              dut.io.linkCycles.toBigInt - startCycle
            val busyBeats =
              (0 until linkCount)
                .map(dut.io.busyBeats(_).toBigInt)
                .sum
            val wireBytes =
              (0 until linkCount)
                .map(dut.io.wireBytes(_).toBigInt)
                .sum
            val creditStalls =
              (0 until linkCount)
                .map(dut.io.creditStallCycles(_).toBigInt)
                .sum
            val rxFifoStalls =
              (0 until linkCount)
                .map(dut.io.rxFifoStallCycles(_).toBigInt)
                .sum
            assert(received.toVector == (0 until packetCount).toVector)
            assert(
              busyBeats == BigInt(packetCount * packetWireBytes / beatBytes)
            )
            assert(wireBytes == BigInt(packetCount * packetWireBytes))
            assert(rxFifoStalls == 0)
            println(
              s"G05_LINK_SWEEP links=$linkCount width_bits=$widthBits " +
                s"sweep_axis=$sweepAxis " +
                s"fixed_latency_cycles=$fixedLatencyCycles " +
                s"fifo_depth=$fifoDepth credit_depth=$creditDepth " +
                s"credit_return_cycles=$creditReturnCycles " +
                s"packets=$packetCount " +
                s"observed_link_cycles=$observedCycles " +
                s"busy_beats=$busyBeats wire_bytes=$wireBytes " +
                s"credit_stall_cycles=$creditStalls " +
                s"rx_fifo_stall_cycles=$rxFifoStalls"
            )
            monitorDone = true
            monitor.join()
          }
    }
  }

  test("asynchronous endpoint FIFOs preserve packets across three clocks") {
    SimConfig.withVerilator
      .compile(new CdcTransportProbe)
      .doSim(seed = 0x50b) { dut =>
        dut.io.request.valid #= false
        dut.io.response.ready #= true
        drivePacket(dut.io.request.payload, 0, 13, 0, 0, false, 40)
        dut.mainClockDomain.forkStimulus(period = 10)
        dut.linkClockDomain.forkStimulus(period = 14)
        dut.memoryClockDomain.forkStimulus(period = 22)
        dut.mainClockDomain.waitSampling()

        val received = ArrayBuffer.empty[Int]
        val monitor = fork {
          while (received.size < 16) {
            sleep(1)
            if (
              dut.io.response.valid.toBoolean &&
              dut.io.response.ready.toBoolean
            ) {
              received +=
                dut.io.response.payload.transportOrdinal.toBigInt.toInt
            }
            dut.mainClockDomain.waitSampling()
          }
        }

        for (ordinal <- 0 until 16) {
          drivePacket(
            dut.io.request.payload,
            packedRequest(
              ordinal + 1,
              ordinal + 200,
              BigInt(ordinal) * 32,
              32
            ),
            13,
            ordinal,
            0,
            crcBad = false,
            wireBytes = 40 + (ordinal % 3) * 8
          )
          dut.io.request.valid #= true
          var guard = 0
          var fired = false
          while (!fired && guard < 2000) {
            sleep(1)
            fired = dut.io.request.ready.toBoolean
            dut.mainClockDomain.waitSampling()
            guard += 1
          }
          assert(guard < 2000)
          dut.io.request.valid #= false
        }
        monitor.join()
        assert(received.sorted.toVector == (0 until 16).toVector)
        assert(received.distinct.size == 16)

        dut.io.response.ready #= false
        drivePacket(
          dut.io.request.payload,
          packedRequest(99, 299, 0x9900, 32),
          13,
          99,
          0,
          crcBad = false,
          wireBytes = 40
        )
        dut.io.request.valid #= true
        var guard = 0
        while (!dut.io.request.ready.toBoolean && guard < 2000) {
          dut.mainClockDomain.waitSampling()
          guard += 1
        }
        assert(guard < 2000)
        dut.mainClockDomain.waitSampling()
        dut.io.request.valid #= false
        sleep(35)

        dut.mainClockDomain.assertReset()
        dut.linkClockDomain.assertReset()
        dut.memoryClockDomain.assertReset()
        sleep(100)
        assert((0 until 2).forall(dut.io.requestCredits(_).toBigInt == 2))
        assert((0 until 2).forall(dut.io.responseCredits(_).toBigInt == 2))
        dut.mainClockDomain.deassertReset()
        dut.linkClockDomain.deassertReset()
        dut.memoryClockDomain.deassertReset()
        sleep(100)

        drivePacket(
          dut.io.request.payload,
          packedRequest(1, 300, 0xa000, 32),
          14,
          0,
          0,
          crcBad = false,
          wireBytes = 40
        )
        dut.io.response.ready #= true
        dut.io.request.valid #= true
        guard = 0
        while (!dut.io.request.ready.toBoolean && guard < 2000) {
          dut.mainClockDomain.waitSampling()
          guard += 1
        }
        assert(guard < 2000)
        dut.mainClockDomain.waitSampling()
        dut.io.request.valid #= false
        guard = 0
        while (!dut.io.response.valid.toBoolean && guard < 2000) {
          dut.mainClockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(guard < 2000)
        assert(dut.io.response.payload.epoch.toBigInt == 14)
        assert(dut.io.response.payload.transportOrdinal.toBigInt == 0)
        dut.mainClockDomain.waitSampling()
        dut.mainClockDomain.waitSampling(20)
        sleep(1)
        assert(!dut.io.response.valid.toBoolean)
      }
  }

  test("transport ordinal accepts u32 max once and never wraps") {
    SimConfig.withVerilator
      .compile(
        new MainLinkRequester(
          widthBits = 64,
          headerBytes = 8,
          crcBytes = 0,
          errorRatePpm = 0,
          errorSeed = 0,
          ordinalStart = 0xffffffffL
        )
      )
      .doSim(seed = 0x50c) { dut =>
        dut.io.currentEpoch #= 21
        dut.io.request.valid #= false
        dut.io.request.payload #=
          packedRequest(1, 1, 0x1000, 32)
        dut.io.packet.ready #= true
        dut.io.reservation.ready #= true
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()
        assert(dut.io.nextOrdinal.toBigInt == 0xffffffffL)
        dut.io.request.valid #= true
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.acceptedRequests.toBigInt == 1)
        assert(dut.io.ordinalExhausted.toBoolean)
        assert(dut.io.nextOrdinal.toBigInt == 0xffffffffL)
        assert(!dut.io.request.ready.toBoolean)
        dut.clockDomain.waitSampling(8)
        assert(dut.io.acceptedRequests.toBigInt == 1)
        assert(dut.io.nextOrdinal.toBigInt == 0xffffffffL)
      }
  }

  test("transport and main resequencers restore ordinals and reconstruct CRC") {
    SimConfig.withVerilator
      .compile(new TransportResequencer(depth = 4))
      .doSim(seed = 0x502) { dut =>
        dut.io.currentEpoch #= 7
        dut.io.packetIn.valid #= false
        dut.io.packetOut.ready #= false
        drivePacket(dut.io.packetIn.payload, 0, 7, 0, 0, false, 40)
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()

        def push(ordinal: Int, epoch: Int = 7): Unit = {
          drivePacket(
            dut.io.packetIn.payload,
            packedRequest(ordinal + 1, ordinal + 11, 0x2000 + ordinal * 32, 32),
            epoch,
            ordinal,
            0,
            crcBad = false,
            wireBytes = 40
          )
          dut.io.packetIn.valid #= true
          dut.clockDomain.waitSampling()
          dut.io.packetIn.valid #= false
        }

        push(1)
        dut.clockDomain.waitSampling(2)
        assert(dut.io.reorderWaitCycles.toBigInt == 1)
        push(0)
        sleep(1)
        assert(dut.io.reorderWaitCycles.toBigInt == 3)
        dut.io.packetOut.ready #= true
        val seen = ArrayBuffer.empty[Int]
        var guard = 0
        while (seen.size < 2 && guard < 20) {
          sleep(1)
          if (dut.io.packetOut.valid.toBoolean) {
            seen +=
              dut.io.packetOut.payload.transportOrdinal.toBigInt.toInt
          }
          dut.clockDomain.waitSampling()
          guard += 1
        }
        assert(seen.toVector == Vector(0, 1))
        push(1)
        push(2, epoch = 6)
        sleep(1)
        assert(dut.io.duplicates.toBigInt == 1)
        assert(dut.io.oldEpochPackets.toBigInt == 1)

        dut.io.currentEpoch #= 8
        dut.clockDomain.waitSampling(2)
        push(0, epoch = 8)
        sleep(1)
        assert(dut.io.packetOut.valid.toBoolean)
        assert(dut.io.packetOut.payload.epoch.toBigInt == 8)
        assert(dut.io.packetOut.payload.transportOrdinal.toBigInt == 0)
      }

    SimConfig.withVerilator
      .compile(new MainOutstandingReorder(depth = 4))
      .doSim(seed = 0x503) { dut =>
        dut.io.currentEpoch #= 9
        dut.io.reserve.valid #= false
        dut.io.response.valid #= false
        dut.io.release.ready #= false
        drivePacket(dut.io.reserve.payload, 0, 9, 0, 0, false, 40)
        drivePacket(dut.io.response.payload, 0, 9, 0, 0, false, 40)
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()

        val requests = Vector(
          packedRequest(21, 31, 0x3000, 64),
          packedRequest(22, 32, 0x4000, 32)
        )
        requests.zipWithIndex.foreach { case (request, ordinal) =>
          drivePacket(
            dut.io.reserve.payload,
            request,
            9,
            ordinal,
            0,
            crcBad = false,
            wireBytes = 40
          )
          dut.io.reserve.valid #= true
          dut.clockDomain.waitSampling()
          dut.io.reserve.valid #= false
        }

        def respond(ordinal: Int, crcBad: Boolean): Unit = {
          drivePacket(
            dut.io.response.payload,
            BigInt("deadbeef", 16),
            9,
            ordinal,
            if (ordinal == 0) 64 else 32,
            crcBad,
            wireBytes = 104
          )
          dut.io.response.valid #= true
          dut.clockDomain.waitSampling()
          dut.io.response.valid #= false
        }

        respond(1, crcBad = false)
        dut.clockDomain.waitSampling(2)
        assert(dut.io.reorderWaitMainCycles.toBigInt == 1)
        respond(0, crcBad = true)
        sleep(1)
        assert(dut.io.reorderWaitMainCycles.toBigInt == 3)
        assert(dut.io.release.valid.toBoolean)
        val reconstructed = dut.io.release.payload.record.toBigInt
        assert((reconstructed & 0xffffffffL) == 21)
        assert(((reconstructed >> 32) & 0xffffffffL) == 31)
        assert(((reconstructed >> 232) & 0xf) == 3)
        assert(((reconstructed >> 240) & 0xff) == 2)
        assert(dut.io.release.payload.payloadBytes.toBigInt == 0)
        dut.io.release.ready #= true
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.release.valid.toBoolean)
        assert(dut.io.release.payload.transportOrdinal.toBigInt == 1)
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.occupancy.toBigInt == 0)

        dut.io.currentEpoch #= 10
        dut.clockDomain.waitSampling(2)
        val restarted = packedRequest(23, 33, 0x5000, 32)
        drivePacket(
          dut.io.reserve.payload,
          restarted,
          10,
          0,
          0,
          crcBad = false,
          wireBytes = 40
        )
        dut.io.reserve.valid #= true
        dut.clockDomain.waitSampling()
        dut.io.reserve.valid #= false
        drivePacket(
          dut.io.response.payload,
          restarted,
          10,
          0,
          32,
          crcBad = false,
          wireBytes = 72
        )
        dut.io.response.valid #= true
        dut.clockDomain.waitSampling()
        dut.io.response.valid #= false
        sleep(1)
        assert(dut.io.release.valid.toBoolean)
        assert(dut.io.release.payload.epoch.toBigInt == 10)
        assert(dut.io.release.payload.transportOrdinal.toBigInt == 0)
      }
  }

  test("weight consumer crosses tokens and starvation preserves phase") {
    SimConfig.withVerilator
      .compile(
        new WeightTokenConsumer(
          depth = 4,
          bytesPerCycleNumerator = 48,
          bytesPerCycleDenominator = 1
        )
      )
      .doSim(seed = 0x504) { dut =>
        dut.io.response.valid #= false
        dut.io.completion.ready #= true
        dut.io.consumerEnable #= false
        drivePacket(dut.io.response.payload, 0, 1, 0, 32, false, 72)
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()

        def enqueue(ordinal: Int, bytes: Int): Unit = {
          val response =
            packedRequest(ordinal + 1, ordinal + 1, 0x5000, bytes)
          drivePacket(
            dut.io.response.payload,
            response,
            1,
            ordinal,
            bytes,
            crcBad = false,
            wireBytes = 40 + bytes
          )
          dut.io.response.valid #= true
          dut.clockDomain.waitSampling()
          dut.io.response.valid #= false
        }

        enqueue(0, 32)
        enqueue(1, 32)
        sleep(1)
        assert(dut.io.tokenOccupancy.toBigInt == 2)
        assert(dut.io.byteOccupancy.toBigInt == 64)
        dut.io.consumerEnable #= true
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.consumedPayloadBytes.toBigInt == 48)
        assert(dut.io.byteOccupancy.toBigInt == 16)
        assert(dut.io.tokenOccupancy.toBigInt == 1)
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.starvationMainCycles.toBigInt == 0)
        assert(dut.io.consumedPayloadBytes.toBigInt == 64)
        assert(dut.io.tokenOccupancy.toBigInt == 0)
        assert(dut.io.phase.toBigInt == 0)
        dut.io.consumerEnable #= false
        enqueue(2, 32)
        sleep(1)
        assert(dut.io.byteOccupancy.toBigInt == 32)
        dut.io.consumerEnable #= true
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.byteOccupancy.toBigInt == 0)
        assert(dut.io.tokenOccupancy.toBigInt == 0)
        assert(dut.io.consumedPayloadBytes.toBigInt == 96)
        assert(dut.io.deliveredPayloadBytes.toBigInt == 96)
      }
  }

  test("fractional weight rate advances and holds exact rational phase") {
    SimConfig.withVerilator
      .compile(
        new WeightTokenConsumer(
          depth = 4,
          bytesPerCycleNumerator = 3,
          bytesPerCycleDenominator = 2
        )
      )
      .doSim(seed = 0x51c) { dut =>
        dut.io.response.valid #= false
        dut.io.completion.ready #= true
        dut.io.consumerEnable #= false
        drivePacket(dut.io.response.payload, 0, 1, 0, 0, false, 40)
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()
        dut.io.consumerEnable #= true
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.starvationMainCycles.toBigInt == 1)
        assert(dut.io.phase.toBigInt == 0)

        dut.io.consumerEnable #= false
        val response = packedRequest(1, 1, 0x1000, 5)
        drivePacket(
          dut.io.response.payload,
          response,
          1,
          0,
          5,
          crcBad = false,
          wireBytes = 45
        )
        dut.io.response.valid #= true
        dut.clockDomain.waitSampling()
        dut.io.response.valid #= false
        dut.io.consumerEnable #= true
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.consumedPayloadBytes.toBigInt == 1)
        assert(dut.io.phase.toBigInt == 1)
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.consumedPayloadBytes.toBigInt == 3)
        assert(dut.io.phase.toBigInt == 0)
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.consumedPayloadBytes.toBigInt == 4)
        assert(dut.io.phase.toBigInt == 1)
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.consumedPayloadBytes.toBigInt == 5)
        assert(dut.io.tokenOccupancy.toBigInt == 0)
        assert(dut.io.phase.toBigInt == 0)
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.starvationMainCycles.toBigInt == 2)
        assert(dut.io.phase.toBigInt == 0)
      }
  }

  test("measurement waits for every successful measured token after final error") {
    SimConfig.withVerilator
      .compile(new MeasurementTracker)
      .doSim(seed = 0x505) { dut =>
        dut.io.acceptedMeasured #= false
        dut.io.terminalMeasured #= false
        dut.io.deliveredMeasuredBytes #= 0
        dut.io.consumedMeasuredBytes #= 0
        dut.io.consumerEnable #= true
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()

        dut.io.acceptedMeasured #= true
        dut.clockDomain.waitSampling()
        dut.io.acceptedMeasured #= true
        dut.clockDomain.waitSampling()
        dut.io.acceptedMeasured #= false

        dut.io.terminalMeasured #= true
        dut.io.deliveredMeasuredBytes #= 32
        dut.clockDomain.waitSampling()
        dut.io.deliveredMeasuredBytes #= 0
        dut.clockDomain.waitSampling()
        dut.io.terminalMeasured #= false
        sleep(1)
        assert(dut.io.terminalCount.toBigInt == 2)
        assert(dut.io.bufferedMeasuredBytes.toBigInt == 32)
        assert(!dut.io.intervalComplete.toBoolean)
        assert(dut.io.intervalActive.toBoolean)

        dut.io.consumedMeasuredBytes #= 16
        dut.clockDomain.waitSampling()
        assert(!dut.io.intervalComplete.toBoolean)
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.intervalComplete.toBoolean)
        assert(dut.io.bufferedMeasuredBytes.toBigInt == 0)
        assert(dut.io.intervalMainCycles.toBigInt == 6)
        assert(dut.io.consumerActiveMainCycles.toBigInt == 6)
      }
  }

  test("integrated main-link-memory loop is lossless with a fixed-latency stub") {
    SimConfig.withWave
      .withVerilator
      .workspacePath("build/g05-simWorkspace")
      .compile(new AsyncLinkSystemProbe)
      .doSim(seed = 0x506) { dut =>
        dut.io.currentEpoch #= 3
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
        dut.io.terminal.ready #= true
        dut.io.consumerEnable #= false
        dut.io.measurementEnable #= true
        dut.mainClockDomain.forkStimulus(period = 10)
        dut.linkClockDomain.forkStimulus(period = 14)
        dut.memoryClockDomain.forkStimulus(period = 22)
        dut.mainClockDomain.waitSampling()

        final case class DueCompletion(
            due: Long,
            requestId: Int,
            epoch: Long,
            burstIndex: Int,
            channel: Int
        )
        val scheduled = ArrayBuffer.empty[DueCompletion]
        val terminalSequences = ArrayBuffer.empty[Int]
        var stubCycle = 0L
        var stopStub = false
        val stub = fork {
          while (!stopStub) {
            dut.io.completion.valid #= false
            scheduled.headOption
              .filter(_.due <= stubCycle)
              .foreach { item =>
                dut.io.completion.payload.requestId #= item.requestId
                dut.io.completion.payload.epoch #= item.epoch
                dut.io.completion.payload.internalBurstIndex #=
                  item.burstIndex
                dut.io.completion.payload.channel #= item.channel
                dut.io.completion.payload.status #= 0
                dut.io.completion.payload.flags #= 0
                dut.io.completion.payload.errorCode #= 0
                dut.io.completion.payload.requestDataTag #=
                  (BigInt("1000000000000000", 16) + item.requestId)
                dut.io.completion.valid #= true
              }
            sleep(1)
            if (
              dut.io.command.valid.toBoolean &&
              dut.io.command.ready.toBoolean
            ) {
              val record = dut.io.command.payload.request.toBigInt
              scheduled += DueCompletion(
                stubCycle + 3,
                (record & 0xffffffffL).toInt,
                dut.io.command.payload.epoch.toBigInt.toLong,
                dut.io.command.payload.internalBurstIndex.toBigInt.toInt,
                dut.io.command.payload.channel.toBigInt.toInt
              )
            }
            if (
              dut.io.completion.valid.toBoolean &&
              dut.io.completion.ready.toBoolean
            ) {
              scheduled.remove(0)
            }
            dut.memoryClockDomain.waitSampling()
            stubCycle += 1
          }
        }
        val terminalMonitor = fork {
          while (!stopStub) {
            sleep(1)
            if (
              dut.io.terminal.valid.toBoolean &&
              dut.io.terminal.ready.toBoolean
            ) {
              terminalSequences +=
                ((dut.io.terminal.payload.record.toBigInt >> 32) &
                  0xffffffffL).toInt
            }
            dut.mainClockDomain.waitSampling()
          }
        }
        val linkRawMonitor = fork {
          while (!stopStub) {
            sleep(1)
            val timeFs = simTime() * 1000
            val cycle = dut.io.linkCycles.toBigInt
            for (lane <- 0 until 2) {
              val directions = Vector(
                (
                  "request",
                  dut.io.requestTxBeatValid(lane),
                  dut.io.requestTxBeatPacket(lane),
                  dut.io.requestTxBeatIndex(lane),
                  dut.io.requestRxPacketValid(lane),
                  dut.io.requestRxPacket(lane),
                  dut.io.requestCreditDebitValid(lane),
                  dut.io.requestCreditDebitPacket(lane),
                  dut.io.requestCreditReturnValid(lane),
                  dut.io.requestCreditReturnPacket(lane),
                  dut.io.requestCredits(lane)
                ),
                (
                  "response",
                  dut.io.responseTxBeatValid(lane),
                  dut.io.responseTxBeatPacket(lane),
                  dut.io.responseTxBeatIndex(lane),
                  dut.io.responseRxPacketValid(lane),
                  dut.io.responseRxPacket(lane),
                  dut.io.responseCreditDebitValid(lane),
                  dut.io.responseCreditDebitPacket(lane),
                  dut.io.responseCreditReturnValid(lane),
                  dut.io.responseCreditReturnPacket(lane),
                  dut.io.responseCredits(lane)
                )
              )
              directions.foreach {
                case (
                      direction,
                      txValid,
                      txPacket,
                      txIndex,
                      rxValid,
                      rxPacket,
                      debitValid,
                      debitPacket,
                      returnValid,
                      returnPacket,
                      credits
                    ) =>
                  if (txValid.toBoolean) {
                    println(
                      s"G05_RAW event_type=link_tx sim_time_fs=$timeFs " +
                        s"domain=link domain_cycle=$cycle " +
                        s"direction=$direction " +
                        s"epoch=${txPacket.epoch.toBigInt} " +
                        s"ordinal=${txPacket.transportOrdinal.toBigInt} " +
                        s"link_id=$lane beat_index=${txIndex.toBigInt} " +
                        "wire_bytes=8"
                    )
                  }
                  if (rxValid.toBoolean) {
                    println(
                      s"G05_RAW event_type=link_rx sim_time_fs=$timeFs " +
                        s"domain=link domain_cycle=$cycle " +
                        s"direction=$direction " +
                        s"epoch=${rxPacket.epoch.toBigInt} " +
                        s"ordinal=${rxPacket.transportOrdinal.toBigInt} " +
                        s"link_id=$lane wire_bytes=${rxPacket.wireBytes.toBigInt}"
                    )
                  }
                  val postCredit =
                    credits.toBigInt -
                      (if (debitValid.toBoolean) 1 else 0) +
                      (if (returnValid.toBoolean) 1 else 0)
                  if (debitValid.toBoolean) {
                    println(
                      s"G05_RAW event_type=credit_debit sim_time_fs=$timeFs " +
                        s"domain=link domain_cycle=$cycle " +
                        s"direction=$direction " +
                        s"epoch=${debitPacket.epoch.toBigInt} " +
                        s"ordinal=${debitPacket.transportOrdinal.toBigInt} " +
                        s"link_id=$lane credit_available=$postCredit"
                    )
                  }
                  if (returnValid.toBoolean) {
                    println(
                      s"G05_RAW event_type=credit_return sim_time_fs=$timeFs " +
                        s"domain=link domain_cycle=$cycle " +
                        s"direction=$direction " +
                        s"epoch=${returnPacket.epoch.toBigInt} " +
                        s"ordinal=${returnPacket.transportOrdinal.toBigInt} " +
                        s"link_id=$lane credit_available=$postCredit"
                    )
                  }
              }
            }
            dut.linkClockDomain.waitSampling()
          }
        }
        val memoryRawMonitor = fork {
          while (!stopStub) {
            sleep(1)
            val timeFs = simTime() * 1000
            val cycle = BigInt(simTime() / 22)
            val insert = dut.io.memoryReorderInsert.toBoolean
            val release = dut.io.memoryReorderRelease.toBoolean
            val postOccupancy =
              dut.io.memoryIngressOccupancy.toBigInt +
                (if (insert) 1 else 0) - (if (release) 1 else 0)
            if (insert) {
              val packet = dut.io.memoryReorderInsertPacket
              println(
                s"G05_RAW event_type=reorder_insert sim_time_fs=$timeFs " +
                  s"domain=memory_fpga domain_cycle=$cycle direction=request " +
                  s"epoch=${packet.epoch.toBigInt} " +
                  s"ordinal=${packet.transportOrdinal.toBigInt} " +
                  s"occupancy=$postOccupancy"
              )
            }
            if (release) {
              val packet = dut.io.memoryReorderReleasePacket
              println(
                s"G05_RAW event_type=reorder_release sim_time_fs=$timeFs " +
                  s"domain=memory_fpga domain_cycle=$cycle direction=request " +
                  s"epoch=${packet.epoch.toBigInt} " +
                  s"ordinal=${packet.transportOrdinal.toBigInt} " +
                  s"occupancy=$postOccupancy"
              )
            }
            dut.memoryClockDomain.waitSampling()
          }
        }
        val mainRawMonitor = fork {
          var observedConsumed = BigInt(0)
          var consumeOrdinal = 0
          val consumeRemaining = Array(64, 128, 32)
          val consumeRequestIds = Array(1, 2, 3)
          while (!stopStub) {
            sleep(1)
            val timeFs = simTime() * 1000
            val cycle = BigInt(simTime() / 10)
            val insert = dut.io.mainReorderInsert.toBoolean
            val release = dut.io.mainReorderRelease.toBoolean
            val postOccupancy =
              dut.io.outstandingOccupancy.toBigInt -
                (if (release) 1 else 0)
            if (insert) {
              val packet = dut.io.mainReorderInsertPacket
              println(
                s"G05_RAW event_type=reorder_insert sim_time_fs=$timeFs " +
                  s"domain=main domain_cycle=$cycle direction=response " +
                  s"epoch=${packet.epoch.toBigInt} " +
                  s"ordinal=${packet.transportOrdinal.toBigInt} " +
                  s"occupancy=$postOccupancy"
              )
            }
            if (release) {
              val packet = dut.io.mainReorderReleasePacket
              println(
                s"G05_RAW event_type=reorder_release sim_time_fs=$timeFs " +
                  s"domain=main domain_cycle=$cycle direction=response " +
                  s"epoch=${packet.epoch.toBigInt} " +
                  s"ordinal=${packet.transportOrdinal.toBigInt} " +
                  s"occupancy=$postOccupancy"
              )
            }
            var consumeDelta =
              (dut.io.consumedPayloadBytes.toBigInt - observedConsumed).toInt
            observedConsumed = dut.io.consumedPayloadBytes.toBigInt
            while (consumeDelta > 0) {
              while (
                consumeOrdinal < consumeRemaining.length &&
                consumeRemaining(consumeOrdinal) == 0
              ) {
                consumeOrdinal += 1
              }
              assert(consumeOrdinal < consumeRemaining.length)
              val bytes = scala.math.min(
                consumeDelta,
                consumeRemaining(consumeOrdinal)
              )
              println(
                s"G05_RAW event_type=consumed sim_time_fs=$timeFs " +
                  s"domain=main domain_cycle=$cycle " +
                  s"epoch=3 ordinal=$consumeOrdinal " +
                  s"request_id=${consumeRequestIds(consumeOrdinal)} " +
                  s"wire_bytes=$bytes"
              )
              consumeRemaining(consumeOrdinal) -= bytes
              consumeDelta -= bytes
            }
            dut.mainClockDomain.waitSampling()
          }
        }

        def offer(
            requestId: Int,
            sequenceId: Int,
            address: BigInt,
            length: Int
        ): Unit = {
          dut.io.request.payload #=
            packedRequest(requestId, sequenceId, address, length)
          val acceptedBefore = dut.io.acceptedRequests.toBigInt
          dut.io.request.valid #= true
          var guard = 0
          while (
            dut.io.acceptedRequests.toBigInt == acceptedBefore &&
            guard < 1000
          ) {
            dut.mainClockDomain.waitSampling()
            sleep(1)
            guard += 1
          }
          assert(guard < 1000)
          println(
            s"G05_RAW event_type=accepted sim_time_fs=${simTime() * 1000} " +
              s"domain=main domain_cycle=${simTime() / 10} " +
              s"direction=request epoch=3 ordinal=$acceptedBefore " +
              s"request_id=$requestId sequence_id=$sequenceId " +
              s"address_bytes=$address length_bytes=$length"
          )
          dut.io.request.valid #= false
        }

        offer(1, 101, 0x1000, 64)
        offer(2, 102, 0x2000, 128)
        offer(3, 103, 0x3000, 32)
        var guard = 0
        while (terminalSequences.size < 3 && guard < 5000) {
          dut.mainClockDomain.waitSampling()
          guard += 1
        }
        assert(
          guard < 5000,
          s"terminal timeout accepted=${dut.io.acceptedRequests.toBigInt} " +
            s"parent=${dut.io.parentRequestsIssued.toBigInt} " +
            s"bursts=${dut.io.internalBurstsIssued.toBigInt} " +
            s"completed=${dut.io.completedRequests.toBigInt} " +
            s"outstanding=${dut.io.outstandingOccupancy.toBigInt} " +
            s"scheduled=${scheduled.size} terminals=${terminalSequences.size}"
        )
        sleep(1)
        assert(terminalSequences.toVector == Vector(101, 102, 103))
        assert(dut.io.acceptedRequests.toBigInt == 3)
        assert(dut.io.parentRequestsIssued.toBigInt == 3)
        assert(dut.io.internalBurstsIssued.toBigInt == 3)
        assert(dut.io.completedRequests.toBigInt == 3)
        assert(dut.io.deliveredPayloadBytes.toBigInt == 224)
        assert(dut.io.tokenByteOccupancy.toBigInt == 224)
        assert(!dut.io.measurementComplete.toBoolean)

        dut.mainClockDomain.waitFallingEdge()
        dut.io.consumerEnable #= true
        guard = 0
        var measurementCompleted = false
        while (!measurementCompleted && guard < 5000) {
          dut.mainClockDomain.waitSampling()
          sleep(1)
          measurementCompleted = dut.io.measurementComplete.toBoolean
          guard += 1
        }
        assert(measurementCompleted)
        assert(dut.io.consumedPayloadBytes.toBigInt == 224)
        assert(dut.io.tokenByteOccupancy.toBigInt == 0)
        assert(dut.io.outstandingOccupancy.toBigInt == 0)
        assert(
          (0 until 2).map(dut.io.requestWireBytes(_).toBigInt).sum == 144
        )
        assert(
          (0 until 2).map(dut.io.responseWireBytes(_).toBigInt).sum == 368
        )
        assert(
          (0 until 2).map(dut.io.requestBusyBeats(_).toBigInt).sum == 18
        )
        assert(
          (0 until 2).map(dut.io.responseBusyBeats(_).toBigInt).sum == 46
        )
        println(
          "G05_INTEGRATION_COUNTERS " +
            s"link_cycles=${dut.io.linkCycles.toBigInt} " +
            s"measurement_cycles=${dut.io.measurementIntervalMainCycles.toBigInt} " +
            s"consumer_active_cycles=${dut.io.measurementConsumerActiveMainCycles.toBigInt} " +
            s"accepted=${dut.io.measurementAccepted.toBigInt} " +
            s"terminal=${dut.io.measurementTerminal.toBigInt} " +
            s"buffered=${dut.io.measurementBufferedBytes.toBigInt} " +
            s"delivered=${dut.io.deliveredPayloadBytes.toBigInt} " +
            s"consumed=${dut.io.consumedPayloadBytes.toBigInt} " +
            s"token_peak=${dut.io.tokenPeakOccupancy.toBigInt} " +
            s"starvation=${dut.io.starvationMainCycles.toBigInt} " +
            s"link_wait=${dut.io.linkWaitMainCycles.toBigInt} " +
            s"main_reorder_wait=${dut.io.mainReorderWaitMainCycles.toBigInt} " +
            s"ingress_reorder_wait=${dut.io.memoryIngressReorderWaitCycles.toBigInt} " +
            s"request_wire=144 response_wire=368 request_busy=18 response_busy=46 " +
            s"request_credit_stall=${(0 until 2).map(dut.io.requestCreditStallCycles(_).toBigInt).sum} " +
            s"response_credit_stall=${(0 until 2).map(dut.io.responseCreditStallCycles(_).toBigInt).sum} " +
            s"rx_fifo_stall=${(0 until 2).map(lane => dut.io.requestRxFifoStallCycles(lane).toBigInt + dut.io.responseRxFifoStallCycles(lane).toBigInt).sum} " +
            s"ingress_duplicates=${dut.io.memoryIngressDuplicates.toBigInt} " +
            s"ingress_invalid=${dut.io.memoryIngressInvalidPackets.toBigInt} " +
            s"ingress_old_epoch=${dut.io.memoryIngressOldEpochPackets.toBigInt} " +
            s"main_duplicates=${dut.io.mainDuplicateResponses.toBigInt} " +
            s"main_invalid=${dut.io.mainInvalidResponses.toBigInt} " +
            s"main_old_epoch=${dut.io.mainOldEpochResponses.toBigInt}"
        )
        stopStub = true
        stub.join()
        terminalMonitor.join()
        linkRawMonitor.join()
        memoryRawMonitor.join()
        mainRawMonitor.join()
      }
  }

  test("request CRC failure is terminal exactly once without memory issue") {
    val geometry = Geometry(2, 1, 2, 64, 4, 128)
    SimConfig.withVerilator
      .compile(
        new G05LinkSystem(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("none"),
          geometry,
          linkCount = 1,
          widthBits = 128,
          fixedLatencyCycles = 1,
          fifoDepth = 2,
          creditDepth = 1,
          creditReturnCycles = 1,
          reorderDepth = 4,
          headerBytes = 8,
          crcBytes = 4,
          errorRatePpm = 0,
          errorSeed = 1,
          weightFifoDepth = 4,
          consumerNumerator = 16,
          consumerDenominator = 1,
          memoryQueueDepth = 2
        )
      )
      .doSim(seed = 0x507) { dut =>
        dut.io.currentEpoch #= 5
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
        dut.io.terminal.ready #= false
        dut.io.consumerEnable #= true
        dut.io.measurementEnable #= true
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()

        val forceCrc =
          packedRequest(7, 77, 0x7000, 64) | (BigInt(4) << 244)
        dut.io.request.payload #= forceCrc
        dut.io.request.valid #= true
        while (dut.io.acceptedRequests.toBigInt == 0) {
          dut.clockDomain.waitSampling()
          sleep(1)
        }
        dut.io.request.valid #= false
        var guard = 0
        while (!dut.io.terminal.valid.toBoolean && guard < 1000) {
          assert(!dut.io.command.valid.toBoolean)
          dut.clockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(guard < 1000)
        val response = dut.io.terminal.payload.record.toBigInt
        assert((response & 0xffffffffL) == 7)
        assert(((response >> 32) & 0xffffffffL) == 77)
        assert(((response >> 232) & 0xf) == 3)
        assert(((response >> 240) & 0xff) == 2)
        assert(dut.io.terminal.payload.payloadBytes.toBigInt == 0)
        dut.io.terminal.ready #= true
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.parentRequestsIssued.toBigInt == 0)
        assert(dut.io.internalBurstsIssued.toBigInt == 0)
        assert(dut.io.completedRequests.toBigInt == 1)
        assert(dut.io.deliveredPayloadBytes.toBigInt == 0)
        assert(dut.io.tokenOccupancy.toBigInt == 0)
        assert(dut.io.requestWireBytes(0).toBigInt == 48)
        assert(dut.io.responseWireBytes(0).toBigInt == 48)
        dut.clockDomain.waitSampling(10)
        assert(dut.io.completedRequests.toBigInt == 1)
      }
  }

  test("return CRC failure reconstructs identity from main outstanding state") {
    val geometry = Geometry(2, 1, 2, 64, 4, 128)
    SimConfig.withVerilator
      .compile(
        new G05LinkSystem(
          PolicyRegistry.queueProvider("fifo"),
          PolicyRegistry.mapperProvider("burst_interleaved"),
          PolicyRegistry.prefetchProvider("none"),
          geometry,
          linkCount = 1,
          widthBits = 128,
          fixedLatencyCycles = 1,
          fifoDepth = 2,
          creditDepth = 1,
          creditReturnCycles = 1,
          reorderDepth = 4,
          headerBytes = 8,
          crcBytes = 4,
          errorRatePpm = 500000,
          errorSeed = 0,
          weightFifoDepth = 4,
          consumerNumerator = 16,
          consumerDenominator = 1,
          memoryQueueDepth = 2
        )
      )
      .doSim(seed = 0x508) { dut =>
        dut.io.currentEpoch #= 3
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
        dut.io.terminal.ready #= false
        dut.io.consumerEnable #= true
        dut.io.measurementEnable #= true
        dut.clockDomain.forkStimulus(period = 10)
        dut.clockDomain.waitSampling()

        dut.io.request.payload #= packedRequest(8, 88, 0x8000, 64)
        dut.io.request.valid #= true
        while (dut.io.acceptedRequests.toBigInt == 0) {
          dut.clockDomain.waitSampling()
          sleep(1)
        }
        dut.io.request.valid #= false
        var guard = 0
        while (!dut.io.command.valid.toBoolean && guard < 1000) {
          dut.clockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(guard < 1000)
        val commandEpoch = dut.io.command.payload.epoch.toBigInt
        val commandIndex =
          dut.io.command.payload.internalBurstIndex.toBigInt
        val commandChannel = dut.io.command.payload.channel.toBigInt
        dut.clockDomain.waitSampling()
        dut.io.completion.payload.requestId #= 8
        dut.io.completion.payload.epoch #= commandEpoch
        dut.io.completion.payload.internalBurstIndex #= commandIndex
        dut.io.completion.payload.channel #= commandChannel
        dut.io.completion.payload.status #= 0
        dut.io.completion.payload.flags #= 0
        dut.io.completion.payload.errorCode #= 0
        dut.io.completion.payload.requestDataTag #=
          BigInt("abcdef0123456789", 16)
        dut.io.completion.valid #= true
        dut.clockDomain.waitSampling()
        dut.io.completion.valid #= false

        guard = 0
        while (!dut.io.terminal.valid.toBoolean && guard < 1000) {
          dut.clockDomain.waitSampling()
          sleep(1)
          guard += 1
        }
        assert(guard < 1000)
        val response = dut.io.terminal.payload.record.toBigInt
        assert((response & 0xffffffffL) == 8)
        assert(((response >> 32) & 0xffffffffL) == 88)
        assert(((response >> 64) & ((BigInt(1) << 64) - 1)) == 0x8000)
        assert(((response >> 128) & 0xffffffffL) == 64)
        assert(((response >> 160) & ((BigInt(1) << 64) - 1)) == 0)
        assert(((response >> 232) & 0xf) == 3)
        assert(((response >> 240) & 0xff) == 2)
        assert(dut.io.terminal.payload.payloadBytes.toBigInt == 0)
        dut.io.terminal.ready #= true
        dut.clockDomain.waitSampling()
        sleep(1)
        assert(dut.io.parentRequestsIssued.toBigInt == 1)
        assert(dut.io.internalBurstsIssued.toBigInt == 1)
        assert(dut.io.completedRequests.toBigInt == 1)
        assert(dut.io.deliveredPayloadBytes.toBigInt == 0)
        assert(dut.io.tokenOccupancy.toBigInt == 0)
        println(
          "G05_LINK_RTL PASS no_loss=1 backpressure=1 reorder=1 " +
            "request_crc=1 response_crc=1 reset=1 multi_clock=1 " +
            "ordinal_nonwrap=1 rational_consumer=1 measurement=1 " +
            "sweep_cases=19"
        )
      }
  }
}
