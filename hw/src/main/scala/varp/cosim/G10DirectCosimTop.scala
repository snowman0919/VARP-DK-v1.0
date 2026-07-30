package varp.cosim

import spinal.core._
import spinal.lib._
import varp.link.{LinkPacket, MeasurementTracker, WeightTokenConsumer}
import varp.memory.{DramCommand, DramCompletion, MemoryFpgaPipeline}
import varp.plugins.{Geometry, PolicyRegistry}

case class G10DirectRequestIdentity() extends Bundle {
  val epoch = UInt(32 bits)
  val ordinal = UInt(32 bits)
}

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
  private val queueIndexWidth =
    scala.math.max(1, log2Up(config.memoryQueueDepth))
  private val reorderOccupancyWidth = log2Up(config.reorderDepth + 1)
  private val tokenOccupancyWidth = log2Up(config.consumerFifoDepth + 1)
  private val maxLinks = G06CosimTop.MaxLinks

  val io = new Bundle {
    val mainClock = in Bool ()
    val mainReset = in Bool ()
    val linkClock = in Bool ()
    val linkReset = in Bool ()
    val memoryClock = in Bool ()
    val memoryReset = in Bool ()
    val currentEpoch = in UInt (32 bits)
    val prefetchDrain = in Bool ()
    val prefetchDrainDone = out Bool ()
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
    val elaboratedLinkCount = out UInt (3 bits)
    val elaboratedLinkWidthBits = out UInt (9 bits)
    val elaboratedFixedLatencyCycles = out UInt (16 bits)
    val elaboratedLinkFifoDepth = out UInt (6 bits)
    val elaboratedCreditDepth = out UInt (6 bits)
    val elaboratedCreditReturnCycles = out UInt (16 bits)
    val elaboratedHeaderBytes = out UInt (8 bits)
    val elaboratedCrcBytes = out UInt (4 bits)
    val elaboratedErrorRatePpm = out UInt (32 bits)
    val elaboratedErrorSeed = out UInt (64 bits)
    val elaboratedMemoryQueueDepth = out UInt (6 bits)
    val elaboratedConsumerNumerator = out UInt (32 bits)
    val elaboratedConsumerDenominator = out UInt (32 bits)
    val elaboratedConsumerFifoDepth = out UInt (6 bits)
    val elaboratedReorderDepth = out UInt (6 bits)
    val elaboratedMappingPolicyId = out UInt (3 bits)
    val elaboratedPrefetchPolicyId = out UInt (2 bits)
    val elaboratedPrefetchDistance = out UInt (4 bits)
    val elaboratedDoubleBufferDepth = out UInt (2 bits)
    val measurementComplete = out Bool ()
    val ordinalExhausted = out Bool ()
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
    val outstandingOccupancy = out UInt (reorderOccupancyWidth bits)
    val memoryReorderOccupancy =
      out UInt (reorderOccupancyWidth bits)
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
    val memoryFpgaCycles = out UInt (64 bits)
    val memoryCommandWaitCycles = out UInt (64 bits)
    val memoryQueueOccupancyArea = out UInt (68 bits)
    val queueCycle = out UInt (32 bits)
    val queueAcceptFire = out Bool ()
    val queueAcceptRequest = out Bits (256 bits)
    val queueAcceptIndex = out UInt (queueIndexWidth bits)
    val queueAcceptPriority = out UInt (8 bits)
    val queueSelectFire = out Bool ()
    val queueSelectRequest = out Bits (256 bits)
    val queueSelectAcceptedCycle = out UInt (32 bits)
    val queueSelectedIndex = out UInt (queueIndexWidth bits)
    val queueSelectedAge = out UInt (32 bits)
    val queueSelectedPriority = out UInt (8 bits)
    val queueEligibleCount = out UInt (queueOccupancyWidth bits)
    val queueOccupancyBefore = out UInt (queueOccupancyWidth bits)
    val queueOccupancyAfter = out UInt (queueOccupancyWidth bits)
    val queuePolicyId = out UInt (2 bits)
    val prefetchCommandFire = out Bool ()
    val prefetchCommandOperation = out UInt (2 bits)
    val prefetchCommandStreamId = out UInt (16 bits)
    val prefetchCommandTileId = out UInt (32 bits)
    val prefetchCommandAddressBytes = out UInt (64 bits)
    val prefetchCommandLengthBytes = out UInt (32 bits)
    val prefetchCommandLineIndex = out UInt (6 bits)
    val prefetchCommandSlotId = out UInt (1 bits)
    val prefetchCommandGeneration = out UInt (32 bits)
    val prefetchCommandMemoryEdge = out UInt (32 bits)
    val prefetchCommandDemandRequest = out Bits (256 bits)
    val prefetchCommandEpoch = out UInt (32 bits)
    val prefetchCommandDataTag = out Bits (64 bits)
    val prefetchCommandIdExhausted = out Bool ()
    val prefetchCommandExternalDeduplicate = out Bool ()
    val prefetchCommandRequestId = out UInt (32 bits)
    val prefetchResultValid = out Bool ()
    val prefetchResultOperation = out UInt (2 bits)
    val prefetchResultAccepted = out Bool ()
    val prefetchResultDeduplicated = out Bool ()
    val prefetchResultNoSlot = out Bool ()
    val prefetchResultInvalid = out Bool ()
    val prefetchResultHit = out Bool ()
    val prefetchResultJoined = out Bool ()
    val prefetchResultMiss = out Bool ()
    val prefetchResultUseful = out Bool ()
    val prefetchResultIdExhausted = out Bool ()
    val prefetchResultDrainViolation = out Bool ()
    val prefetchResultWastedLines = out UInt (7 bits)
    val prefetchResultSlotId = out UInt (1 bits)
    val prefetchResultGeneration = out UInt (32 bits)
    val prefetchResultDemandRequest = out Bits (256 bits)
    val prefetchResultEpoch = out UInt (32 bits)
    val prefetchResultDataTag = out Bits (64 bits)
    val prefetchActiveTiles = out UInt (2 bits)
    val prefetchInFlightLines = out UInt (7 bits)
    val prefetchValidLines = out UInt (7 bits)
    val prefetchWaiterLines = out UInt (7 bits)
    val creditsBalanced = out Bool ()
    val transportEmpty = out Bool ()
    val linkCycles = out UInt (64 bits)
    val requestWireBytes = out UInt (65 bits)
    val responseWireBytes = out UInt (65 bits)
    val totalWireBytes = out UInt (66 bits)
    val requestBusyBeats = out UInt (65 bits)
    val responseBusyBeats = out UInt (65 bits)
    val totalBusyBeats = out UInt (66 bits)
    val requestCreditStallCycles = out UInt (65 bits)
    val responseCreditStallCycles = out UInt (65 bits)
    val totalCreditStallCycles = out UInt (66 bits)
    val requestRxFifoStallCycles = out UInt (65 bits)
    val responseRxFifoStallCycles = out UInt (65 bits)
    val totalRxFifoStallCycles = out UInt (66 bits)
    val requestTxBeatValid = out Vec (Bool(), maxLinks)
    val requestTxBeatPacket = out Vec (LinkPacket(), maxLinks)
    val requestTxBeatIndex = out Vec (UInt(32 bits), maxLinks)
    val responseTxBeatValid = out Vec (Bool(), maxLinks)
    val responseTxBeatPacket = out Vec (LinkPacket(), maxLinks)
    val responseTxBeatIndex = out Vec (UInt(32 bits), maxLinks)
    val requestRxPacketValid = out Vec (Bool(), maxLinks)
    val requestRxPacket = out Vec (LinkPacket(), maxLinks)
    val responseRxPacketValid = out Vec (Bool(), maxLinks)
    val responseRxPacket = out Vec (LinkPacket(), maxLinks)
    val requestRxDequeueValid = out Vec (Bool(), maxLinks)
    val requestRxDequeuePacket = out Vec (LinkPacket(), maxLinks)
    val responseRxDequeueValid = out Vec (Bool(), maxLinks)
    val responseRxDequeuePacket = out Vec (LinkPacket(), maxLinks)
    val requestCreditDebitValid = out Vec (Bool(), maxLinks)
    val requestCreditDebitPacket = out Vec (LinkPacket(), maxLinks)
    val responseCreditDebitValid = out Vec (Bool(), maxLinks)
    val responseCreditDebitPacket = out Vec (LinkPacket(), maxLinks)
    val requestCreditReturnValid = out Vec (Bool(), maxLinks)
    val requestCreditReturnPacket = out Vec (LinkPacket(), maxLinks)
    val responseCreditReturnValid = out Vec (Bool(), maxLinks)
    val responseCreditReturnPacket = out Vec (LinkPacket(), maxLinks)
    val requestCredits = out Vec (UInt(6 bits), maxLinks)
    val responseCredits = out Vec (UInt(6 bits), maxLinks)
    val requestRxFifoOccupancy = out Vec (UInt(6 bits), maxLinks)
    val responseRxFifoOccupancy = out Vec (UInt(6 bits), maxLinks)

    val parentRequestFire = out Bool ()
    val parentRequestRecord = out Bits (256 bits)
    val parentRequestEpoch = out UInt (32 bits)
    val parentResponseFire = out Bool ()
    val parentResponseRecord = out Bits (256 bits)
    val parentResponseEpoch = out UInt (32 bits)
    val consumeValid = out Bool ()
    val consumePacket = out (LinkPacket())
    val consumedThisCycle = out UInt (32 bits)
  }

  val mainClockDomain = ClockDomain(
    io.mainClock,
    io.mainReset,
    config = ClockDomainConfig(resetKind = ASYNC)
  )

  val mapperProvider = PolicyRegistry.mapperProvider(config.mapperKey)
  val mainArea = new ClockingArea(mainClockDomain) {
    val memory = new MemoryFpgaPipeline(
      PolicyRegistry.queueProvider(config.queueKey),
      mapperProvider,
      PolicyRegistry.prefetchProvider("none"),
      geometry,
      queueDepth = config.memoryQueueDepth,
      reorderDepth = config.reorderDepth,
      burstBytes = G06CosimTop.BurstBytes,
      tileStrideBytes = config.tileStrideBytes,
      addressLimit = config.addressLimit
    )
    val identities =
      StreamFifo(G10DirectRequestIdentity(), config.reorderDepth)
    val consumer = new WeightTokenConsumer(
      config.consumerFifoDepth,
      config.consumerNumerator,
      config.consumerDenominator
    )
    val measurement = new MeasurementTracker
    val nextOrdinal = Reg(UInt(32 bits)) init (0)
    val ordinalExhausted = Reg(Bool()) init (False)
    val ordinalEpoch = Reg(UInt(32 bits)) init (0)
    val epochChanging = io.currentEpoch =/= ordinalEpoch
    assert(io.measurementEnable === (io.currentEpoch === 1))

    // Epoch changes are legal only at the contract's fully drained boundary.
    // Block admission for the transition edge, then restart transport
    // ordinals at zero for the new logical epoch.
    when(epochChanging) {
      assert(identities.io.occupancy === 0)
      assert(memory.io.reorderOccupancy === 0)
      assert(consumer.io.tokenOccupancy === 0)
      ordinalEpoch := io.currentEpoch
      nextOrdinal := 0
      ordinalExhausted := False
    }

    memory.io.runEpoch := io.currentEpoch
    memory.io.prefetchDrain := False
    memory.io.request.valid :=
      io.request.valid &&
        identities.io.push.ready &&
        !ordinalExhausted &&
        !epochChanging
    memory.io.request.payload := io.request.payload
    io.request.ready :=
      memory.io.request.ready &&
        identities.io.push.ready &&
        !ordinalExhausted &&
        !epochChanging
    identities.io.push.valid := io.request.fire
    identities.io.push.payload.epoch := io.currentEpoch
    identities.io.push.payload.ordinal := nextOrdinal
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
    response.valid := memory.io.response.valid && identities.io.pop.valid
    response.payload.record := memory.io.response.payload
    response.payload.epoch := identities.io.pop.payload.epoch
    response.payload.transportOrdinal :=
      identities.io.pop.payload.ordinal
    response.payload.payloadBytes := payloadBytes
    response.payload.wireBytes := 0
    response.payload.crcBad := False
    memory.io.response.ready := response.ready && identities.io.pop.valid
    identities.io.pop.ready := response.ready && memory.io.response.valid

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
    val acceptedMeasured =
      io.request.fire && io.currentEpoch === 1
    val terminalMeasured =
      consumer.io.completion.fire &&
        consumer.io.completion.payload.epoch === 1
    val consumedMeasured =
      consumer.io.consumeValid &&
        consumer.io.consumePacket.epoch === 1
    measurement.io.acceptedMeasured := acceptedMeasured
    measurement.io.terminalMeasured :=
      terminalMeasured
    measurement.io.deliveredMeasuredBytes :=
      Mux(terminalMeasured, terminalDelivered, U(0, 32 bits))
    measurement.io.consumedMeasuredBytes :=
      Mux(
        consumedMeasured,
        consumer.io.consumedThisCycle,
        U(0, 32 bits)
      )
    measurement.io.consumerEnable :=
      io.currentEpoch === 1 && io.consumerEnable

    val accepted = Reg(UInt(32 bits)) init (0)
    val measuredMemoryCycles = Reg(UInt(64 bits)) init (0)
    val measuredCommandWaitCycles = Reg(UInt(64 bits)) init (0)
    val measuredQueueOccupancyArea = Reg(UInt(68 bits)) init (0)
    when(io.measurementEnable) {
      measuredMemoryCycles := measuredMemoryCycles + 1
      when(memory.io.command.valid && !memory.io.command.ready) {
        measuredCommandWaitCycles := measuredCommandWaitCycles + 1
      }
      measuredQueueOccupancyArea :=
        measuredQueueOccupancyArea +
          memory.io.queueOccupancy.resize(68)
    }
    when(io.request.fire) {
      accepted := accepted + 1
    }
  }

  io.elaboratedChannels := config.channels
  io.structuralLinkBypass := True
  io.elaboratedLinkCount := 0
  io.elaboratedLinkWidthBits := 0
  io.elaboratedFixedLatencyCycles := 0
  io.elaboratedLinkFifoDepth := 0
  io.elaboratedCreditDepth := 0
  io.elaboratedCreditReturnCycles := 0
  io.elaboratedHeaderBytes := 0
  io.elaboratedCrcBytes := 0
  io.elaboratedErrorRatePpm := 0
  io.elaboratedErrorSeed := 0
  io.elaboratedMemoryQueueDepth := config.memoryQueueDepth
  io.elaboratedConsumerNumerator := config.consumerNumerator
  io.elaboratedConsumerDenominator := config.consumerDenominator
  io.elaboratedConsumerFifoDepth := config.consumerFifoDepth
  io.elaboratedReorderDepth := config.reorderDepth
  io.elaboratedMappingPolicyId := mapperProvider.rtlMode
  io.elaboratedPrefetchPolicyId := 0
  io.elaboratedPrefetchDistance := 0
  io.elaboratedDoubleBufferDepth := 0
  io.prefetchDrainDone := io.prefetchDrain
  io.prefetchActiveTiles := 0
  io.prefetchInFlightLines := 0
  io.prefetchValidLines := 0
  io.prefetchWaiterLines := 0
  io.creditsBalanced := True
  io.transportEmpty := True
  io.linkCycles := 0
  io.requestWireBytes := 0
  io.responseWireBytes := 0
  io.totalWireBytes := 0
  io.requestBusyBeats := 0
  io.responseBusyBeats := 0
  io.totalBusyBeats := 0
  io.requestCreditStallCycles := 0
  io.responseCreditStallCycles := 0
  io.totalCreditStallCycles := 0
  io.requestRxFifoStallCycles := 0
  io.responseRxFifoStallCycles := 0
  io.totalRxFifoStallCycles := 0
  for (lane <- 0 until maxLinks) {
    io.requestTxBeatValid(lane) := False
    io.requestTxBeatPacket(lane) := LinkPacket().getZero
    io.requestTxBeatIndex(lane) := 0
    io.responseTxBeatValid(lane) := False
    io.responseTxBeatPacket(lane) := LinkPacket().getZero
    io.responseTxBeatIndex(lane) := 0
    io.requestRxPacketValid(lane) := False
    io.requestRxPacket(lane) := LinkPacket().getZero
    io.responseRxPacketValid(lane) := False
    io.responseRxPacket(lane) := LinkPacket().getZero
    io.requestRxDequeueValid(lane) := False
    io.requestRxDequeuePacket(lane) := LinkPacket().getZero
    io.responseRxDequeueValid(lane) := False
    io.responseRxDequeuePacket(lane) := LinkPacket().getZero
    io.requestCreditDebitValid(lane) := False
    io.requestCreditDebitPacket(lane) := LinkPacket().getZero
    io.responseCreditDebitValid(lane) := False
    io.responseCreditDebitPacket(lane) := LinkPacket().getZero
    io.requestCreditReturnValid(lane) := False
    io.requestCreditReturnPacket(lane) := LinkPacket().getZero
    io.responseCreditReturnValid(lane) := False
    io.responseCreditReturnPacket(lane) := LinkPacket().getZero
    io.requestCredits(lane) := 0
    io.responseCredits(lane) := 0
    io.requestRxFifoOccupancy(lane) := 0
    io.responseRxFifoOccupancy(lane) := 0
  }
  io.memoryReorderOccupancy := mainArea.memory.io.reorderOccupancy
  io.measurementComplete := mainArea.measurement.io.intervalComplete
  io.ordinalExhausted := mainArea.ordinalExhausted
  io.acceptedRequests := mainArea.accepted
  io.parentRequestsIssued := mainArea.memory.io.acceptedRequests
  io.internalBurstsIssued := mainArea.memory.io.issuedBursts
  io.completedRequests := mainArea.consumer.io.completedRequests
  io.deliveredPayloadBytes := mainArea.consumer.io.deliveredPayloadBytes
  io.consumedPayloadBytes := mainArea.consumer.io.consumedPayloadBytes
  io.starvationMainCycles := mainArea.consumer.io.starvationMainCycles
  io.linkWaitMainCycles := 0
  io.mainReorderWaitMainCycles := 0
  io.memoryIngressReorderWaitCycles := 0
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
  io.memoryFpgaCycles := mainArea.measuredMemoryCycles
  io.memoryCommandWaitCycles := mainArea.measuredCommandWaitCycles
  io.memoryQueueOccupancyArea :=
    mainArea.measuredQueueOccupancyArea
  io.queueCycle := mainArea.memory.io.queueCycle
  io.queueAcceptFire := mainArea.memory.io.queueAcceptFire
  io.queueAcceptRequest := mainArea.memory.io.queueAcceptRequest
  io.queueAcceptIndex := mainArea.memory.io.queueAcceptIndex
  io.queueAcceptPriority := mainArea.memory.io.queueAcceptPriority
  io.queueSelectFire := mainArea.memory.io.queueSelectFire
  io.queueSelectRequest := mainArea.memory.io.queueSelectRequest
  io.queueSelectAcceptedCycle :=
    mainArea.memory.io.queueSelectAcceptedCycle
  io.queueSelectedIndex := mainArea.memory.io.queueSelectedIndex
  io.queueSelectedAge := mainArea.memory.io.queueSelectedAge
  io.queueSelectedPriority :=
    mainArea.memory.io.queueSelectedPriority
  io.queueEligibleCount := mainArea.memory.io.queueEligibleCount
  io.queueOccupancyBefore := mainArea.memory.io.queueOccupancyBefore
  io.queueOccupancyAfter := mainArea.memory.io.queueOccupancyAfter
  io.queuePolicyId := mainArea.memory.io.queuePolicyId
  io.prefetchCommandFire := mainArea.memory.io.prefetchCommandFire
  io.prefetchCommandOperation :=
    mainArea.memory.io.prefetchCommandOperation
  io.prefetchCommandStreamId := mainArea.memory.io.prefetchCommandStreamId
  io.prefetchCommandTileId := mainArea.memory.io.prefetchCommandTileId
  io.prefetchCommandAddressBytes :=
    mainArea.memory.io.prefetchCommandAddressBytes
  io.prefetchCommandLengthBytes :=
    mainArea.memory.io.prefetchCommandLengthBytes
  io.prefetchCommandLineIndex :=
    mainArea.memory.io.prefetchCommandLineIndex
  io.prefetchCommandSlotId := mainArea.memory.io.prefetchCommandSlotId
  io.prefetchCommandGeneration :=
    mainArea.memory.io.prefetchCommandGeneration
  io.prefetchCommandMemoryEdge :=
    mainArea.memory.io.prefetchCommandMemoryEdge
  io.prefetchCommandDemandRequest :=
    mainArea.memory.io.prefetchCommandDemandRequest
  io.prefetchCommandEpoch := mainArea.memory.io.prefetchCommandEpoch
  io.prefetchCommandDataTag := mainArea.memory.io.prefetchCommandDataTag
  io.prefetchCommandIdExhausted :=
    mainArea.memory.io.prefetchCommandIdExhausted
  io.prefetchCommandExternalDeduplicate :=
    mainArea.memory.io.prefetchCommandExternalDeduplicate
  io.prefetchCommandRequestId :=
    mainArea.memory.io.prefetchCommandRequestId
  io.prefetchResultValid := mainArea.memory.io.prefetchResultValid
  io.prefetchResultOperation := mainArea.memory.io.prefetchResultOperation
  io.prefetchResultAccepted := mainArea.memory.io.prefetchResultAccepted
  io.prefetchResultDeduplicated :=
    mainArea.memory.io.prefetchResultDeduplicated
  io.prefetchResultNoSlot := mainArea.memory.io.prefetchResultNoSlot
  io.prefetchResultInvalid := mainArea.memory.io.prefetchResultInvalid
  io.prefetchResultHit := mainArea.memory.io.prefetchResultHit
  io.prefetchResultJoined := mainArea.memory.io.prefetchResultJoined
  io.prefetchResultMiss := mainArea.memory.io.prefetchResultMiss
  io.prefetchResultUseful := mainArea.memory.io.prefetchResultUseful
  io.prefetchResultIdExhausted :=
    mainArea.memory.io.prefetchResultIdExhausted
  io.prefetchResultDrainViolation :=
    mainArea.memory.io.prefetchResultDrainViolation
  io.prefetchResultWastedLines :=
    mainArea.memory.io.prefetchResultWastedLines
  io.prefetchResultSlotId := mainArea.memory.io.prefetchResultSlotId
  io.prefetchResultGeneration :=
    mainArea.memory.io.prefetchResultGeneration
  io.prefetchResultDemandRequest :=
    mainArea.memory.io.prefetchResultDemandRequest
  io.prefetchResultEpoch := mainArea.memory.io.prefetchResultEpoch
  io.prefetchResultDataTag := mainArea.memory.io.prefetchResultDataTag
  io.parentRequestFire := io.request.fire
  io.parentRequestRecord := io.request.payload
  io.parentRequestEpoch := io.currentEpoch
  io.parentResponseFire := mainArea.memory.io.response.fire
  io.parentResponseRecord := mainArea.memory.io.response.payload
  io.parentResponseEpoch :=
    mainArea.identities.io.pop.payload.epoch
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
