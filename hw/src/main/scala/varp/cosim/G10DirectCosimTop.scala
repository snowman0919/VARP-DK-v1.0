package varp.cosim

import spinal.core._
import spinal.lib._
import varp.link.{LinkPacket, MeasurementTracker, WeightTokenConsumer}
import varp.memory.{DramCommand, DramCompletion, MemoryFpgaPipeline}
import varp.plugins.{Geometry, PolicyRegistry}

final case class G10DirectConfig(
    channels: Int,
    queueKey: String,
    mapperKey: String,
    memoryQueueDepth: Int,
    tileStrideBytes: BigInt,
    addressLimit: BigInt,
    consumerNumerator: Int,
    consumerDenominator: Int,
    reorderDepth: Int = 16,
    consumerFifoDepth: Int = 16
) {
  require(Set(1, 2, 4).contains(channels))
  require(Set(4, 8, 16, 32).contains(memoryQueueDepth))
  require(tileStrideBytes > 0 && tileStrideBytes % 128 == 0)
  require(addressLimit > tileStrideBytes && addressLimit <= (BigInt(1) << 64))
  require(consumerNumerator > 0 && consumerDenominator > 0)
  require(reorderDepth >= 16)
  require(consumerFifoDepth >= 1)
}

/** Structurally link-free A/B execution top.
  *
  * The request, memory queue/mapper/reorder, response, and consumer all live in
  * the main clock domain. No chip-link or memory-FPGA transport component is
  * elaborated, so generated-Verilog inspection can prove the direct bypass.
  */
class G10DirectCosimTop(config: G10DirectConfig) extends Component {
  private val geometry = Geometry(
    channels = config.channels,
    ranks = G06CosimTop.Ranks,
    banks = G06CosimTop.Banks,
    rows = G06CosimTop.Rows,
    columns = G06CosimTop.InternalColumns,
    burstBytes = G06CosimTop.BurstBytes
  )
  private val channelWidth = scala.math.max(1, log2Up(config.channels))
  private val rankWidth = scala.math.max(1, log2Up(G06CosimTop.Ranks))
  private val bankWidth = scala.math.max(1, log2Up(G06CosimTop.Banks))
  private val rowWidth = scala.math.max(1, log2Up(G06CosimTop.Rows))
  private val columnWidth =
    scala.math.max(1, log2Up(G06CosimTop.InternalColumns))
  private val queueOccupancyWidth = log2Up(config.memoryQueueDepth + 1)
  private val reorderOccupancyWidth = log2Up(config.reorderDepth + 1)
  private val tokenOccupancyWidth = log2Up(config.consumerFifoDepth + 1)

  val io = new Bundle {
    val mainClock = in Bool ()
    val mainReset = in Bool ()
    val currentEpoch = in UInt (32 bits)
    val request = slave Stream (Bits(256 bits))
    val command = master Stream (
      DramCommand(
        channelWidth,
        rankWidth,
        bankWidth,
        rowWidth,
        columnWidth
      )
    )
    val completion = slave Stream (DramCompletion())
    val terminal = master Stream (LinkPacket())
    val consumerEnable = in Bool ()
    val measurementEnable = in Bool ()

    val elaboratedChannels = out UInt (3 bits)
    val structuralLinkBypass = out Bool ()
    val measurementComplete = out Bool ()
    val ordinalExhausted = out Bool ()
    val acceptedRequests = out UInt (32 bits)
    val parentRequestsIssued = out UInt (32 bits)
    val internalBurstsIssued = out UInt (32 bits)
    val completedRequests = out UInt (32 bits)
    val deliveredPayloadBytes = out UInt (64 bits)
    val consumedPayloadBytes = out UInt (64 bits)
    val starvationMainCycles = out UInt (64 bits)
    val outstandingOccupancy = out UInt (reorderOccupancyWidth bits)
    val tokenOccupancy = out UInt (tokenOccupancyWidth bits)
    val tokenPeakOccupancy = out UInt (tokenOccupancyWidth bits)
    val tokenByteOccupancy = out UInt (64 bits)
    val measurementAccepted = out UInt (32 bits)
    val measurementTerminal = out UInt (32 bits)
    val measurementBufferedBytes = out UInt (64 bits)
    val measurementIntervalMainCycles = out UInt (64 bits)
    val measurementConsumerActiveMainCycles = out UInt (64 bits)
    val memoryQueueOccupancy = out UInt (queueOccupancyWidth bits)
    val memoryQueuePeakOccupancy = out UInt (queueOccupancyWidth bits)

    val parentRequestFire = out Bool ()
    val parentRequestRecord = out Bits (256 bits)
    val parentResponseFire = out Bool ()
    val parentResponseRecord = out Bits (256 bits)
    val consumeValid = out Bool ()
    val consumePacket = out (LinkPacket())
    val consumedThisCycle = out UInt (32 bits)
  }

  val mainClockDomain = ClockDomain(
    io.mainClock,
    io.mainReset,
    config = ClockDomainConfig(resetKind = ASYNC)
  )

  val mainArea = new ClockingArea(mainClockDomain) {
    val memory = new MemoryFpgaPipeline(
      PolicyRegistry.queueProvider(config.queueKey),
      PolicyRegistry.mapperProvider(config.mapperKey),
      PolicyRegistry.prefetchProvider("none"),
      geometry,
      queueDepth = config.memoryQueueDepth,
      reorderDepth = config.reorderDepth,
      burstBytes = G06CosimTop.BurstBytes,
      tileStrideBytes = config.tileStrideBytes,
      addressLimit = config.addressLimit
    )
    val ordinals = StreamFifo(UInt(32 bits), config.reorderDepth)
    val consumer = new WeightTokenConsumer(
      config.consumerFifoDepth,
      config.consumerNumerator,
      config.consumerDenominator
    )
    val measurement = new MeasurementTracker
    val nextOrdinal = Reg(UInt(32 bits)) init (0)
    val ordinalExhausted = Reg(Bool()) init (False)

    memory.io.runEpoch := io.currentEpoch
    memory.io.request.valid :=
      io.request.valid && ordinals.io.push.ready && !ordinalExhausted
    memory.io.request.payload := io.request.payload
    io.request.ready :=
      memory.io.request.ready && ordinals.io.push.ready && !ordinalExhausted
    ordinals.io.push.valid := io.request.fire
    ordinals.io.push.payload := nextOrdinal
    when(io.request.fire) {
      when(nextOrdinal === U(BigInt("ffffffff", 16), 32 bits)) {
        ordinalExhausted := True
      } otherwise {
        nextOrdinal := nextOrdinal + 1
      }
    }

    io.command << memory.io.command
    memory.io.completion << io.completion

    val response = Stream(LinkPacket())
    val responseStatus = memory.io.response.payload(235 downto 232).asUInt
    val responseOperation =
      memory.io.response.payload(241 downto 240).asUInt
    val payloadBytes = Mux(
      responseStatus === 0 && responseOperation === 0,
      memory.io.response.payload(159 downto 128).asUInt,
      U(0, 32 bits)
    )
    response.valid := memory.io.response.valid && ordinals.io.pop.valid
    response.payload.record := memory.io.response.payload
    response.payload.epoch := io.currentEpoch
    response.payload.transportOrdinal := ordinals.io.pop.payload
    response.payload.payloadBytes := payloadBytes
    response.payload.wireBytes := 0
    response.payload.crcBad := False
    memory.io.response.ready := response.ready && ordinals.io.pop.valid
    ordinals.io.pop.ready := response.ready && memory.io.response.valid

    consumer.io.response << response
    consumer.io.consumerEnable := io.consumerEnable
    io.terminal << consumer.io.completion

    val terminalStatus =
      consumer.io.completion.payload.record(235 downto 232).asUInt
    val terminalDelivered = Mux(
      consumer.io.completion.fire && terminalStatus === 0,
      consumer.io.completion.payload.payloadBytes,
      U(0, 32 bits)
    )
    measurement.io.acceptedMeasured :=
      io.measurementEnable && io.request.fire
    measurement.io.terminalMeasured :=
      io.measurementEnable && consumer.io.completion.fire
    measurement.io.deliveredMeasuredBytes :=
      Mux(io.measurementEnable, terminalDelivered, U(0, 32 bits))
    measurement.io.consumedMeasuredBytes :=
      Mux(
        io.measurementEnable,
        consumer.io.consumedThisCycle,
        U(0, 32 bits)
      )
    measurement.io.consumerEnable :=
      io.measurementEnable && io.consumerEnable

    val accepted = Reg(UInt(32 bits)) init (0)
    when(io.request.fire) {
      accepted := accepted + 1
    }
  }

  io.elaboratedChannels := config.channels
  io.structuralLinkBypass := True
  io.measurementComplete := mainArea.measurement.io.intervalComplete
  io.ordinalExhausted := mainArea.ordinalExhausted
  io.acceptedRequests := mainArea.accepted
  io.parentRequestsIssued := mainArea.memory.io.acceptedRequests
  io.internalBurstsIssued := mainArea.memory.io.issuedBursts
  io.completedRequests := mainArea.consumer.io.completedRequests
  io.deliveredPayloadBytes := mainArea.consumer.io.deliveredPayloadBytes
  io.consumedPayloadBytes := mainArea.consumer.io.consumedPayloadBytes
  io.starvationMainCycles := mainArea.consumer.io.starvationMainCycles
  io.outstandingOccupancy := mainArea.memory.io.reorderOccupancy
  io.tokenOccupancy := mainArea.consumer.io.tokenOccupancy
  io.tokenPeakOccupancy := mainArea.consumer.io.tokenPeakOccupancy
  io.tokenByteOccupancy := mainArea.consumer.io.byteOccupancy
  io.measurementAccepted := mainArea.measurement.io.acceptedCount
  io.measurementTerminal := mainArea.measurement.io.terminalCount
  io.measurementBufferedBytes :=
    mainArea.measurement.io.bufferedMeasuredBytes
  io.measurementIntervalMainCycles :=
    mainArea.measurement.io.intervalMainCycles
  io.measurementConsumerActiveMainCycles :=
    mainArea.measurement.io.consumerActiveMainCycles
  io.memoryQueueOccupancy := mainArea.memory.io.queueOccupancy
  io.memoryQueuePeakOccupancy :=
    mainArea.memory.io.queuePeakOccupancy
  io.parentRequestFire := io.request.fire
  io.parentRequestRecord := io.request.payload
  io.parentResponseFire := mainArea.memory.io.response.fire
  io.parentResponseRecord := mainArea.memory.io.response.payload
  io.consumeValid := mainArea.consumer.io.consumeValid
  io.consumePacket := mainArea.consumer.io.consumePacket
  io.consumedThisCycle := mainArea.consumer.io.consumedThisCycle
}

object GenerateG10DirectCosimTop {
  def generate(config: G10DirectConfig, targetDirectory: String) =
    SpinalConfig(
      targetDirectory = targetDirectory,
      headerWithRepoHash = false
    ).generateVerilog(new G10DirectCosimTop(config))
}
