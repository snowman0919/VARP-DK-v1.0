package varp.cosim

import java.nio.file.Path
import java.nio.file.Paths

import spinal.core._
import spinal.lib._
import varp.link._
import varp.memory._
import varp.plugins._

object G06CosimTop {
  val SupportedChannels: Vector[Int] = Vector(1, 2, 4)
  val Ranks = 2
  val Banks = 8
  val Rows = 65536
  val InternalColumns = 64
  val BurstBytes = 128
  val LinkCount = 2
  val MaxLinks = 4
  val LinkWidthBits = 64
  val MemoryQueueDepth = 8
  val ReorderDepth = 16
  val WeightFifoDepth = 16

  def geometry(channels: Int): Geometry = {
    require(
      SupportedChannels.contains(channels),
      s"G06 supports 1, 2, or 4 channels, not $channels"
    )
    Geometry(
      channels,
      Ranks,
      Banks,
      Rows,
      InternalColumns,
      BurstBytes
    )
  }
}

/** Verilator-facing G06 top at the G05 DramCommand/DramCompletion boundary.
  *
  * The three clocks and resets are explicit ports. G05AsyncLinkSystem owns all
  * CDC FIFOs; the counters below are observations only and do not create new
  * functional clock-domain crossings.
  */
class G06CosimTop(
    val channels: Int,
    queueProvider: QueueProvider = PolicyRegistry.queueProvider("fifo"),
    mapperProvider: MapperProvider =
      PolicyRegistry.mapperProvider("burst_interleaved"),
    prefetchProvider: PrefetchProvider =
      PolicyRegistry.prefetchProvider("none"),
    linkCount: Int = G06CosimTop.LinkCount,
    linkWidthBits: Int = G06CosimTop.LinkWidthBits,
    fixedLatencyCycles: Int = 1,
    linkFifoDepth: Int = 4,
    creditDepth: Int = 2,
    creditReturnCycles: Int = 1,
    headerBytes: Int = 8,
    crcBytes: Int = 4,
    errorRatePpm: Int = 0,
    errorSeed: BigInt = 0,
    memoryQueueDepth: Int = G06CosimTop.MemoryQueueDepth,
    tileStrideBytes: BigInt = 128,
    addressLimit: BigInt = BigInt(1) << 64,
    prefetchIdStart: BigInt = 0,
    prefetchBufferLines: Int = 0,
    g10EpochContract: Boolean = false,
    consumerNumerator: Int = 16,
    consumerDenominator: Int = 1
) extends Component {
  import G06CosimTop._

  require(
    SupportedChannels.contains(channels),
    s"G06 supports 1, 2, or 4 channels, not $channels"
  )

  private val runtimeGeometry = geometry(channels)
  private val channelWidth = scala.math.max(1, log2Up(channels))
  private val rankWidth = scala.math.max(1, log2Up(Ranks))
  private val bankWidth = scala.math.max(1, log2Up(Banks))
  private val rowWidth = scala.math.max(1, log2Up(Rows))
  private val columnWidth = scala.math.max(1, log2Up(InternalColumns))
  private val reorderOccupancyWidth = log2Up(ReorderDepth + 1)
  private val tokenOccupancyWidth = log2Up(WeightFifoDepth + 1)
  private val memoryQueueOccupancyWidth = log2Up(memoryQueueDepth + 1)
  private val memoryQueueIndexWidth =
    scala.math.max(1, log2Up(memoryQueueDepth))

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

    val measurementComplete = out Bool ()
    val ordinalExhausted = out Bool ()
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
    val outstandingOccupancy =
      out UInt (reorderOccupancyWidth bits)
    val memoryIngressOccupancy =
      out UInt (reorderOccupancyWidth bits)
    val memoryReorderOccupancy =
      out UInt (reorderOccupancyWidth bits)
    val tokenOccupancy = out UInt (tokenOccupancyWidth bits)
    val tokenPeakOccupancy = out UInt (tokenOccupancyWidth bits)
    val tokenByteOccupancy = out UInt (64 bits)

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
    val requestTxBeatValid = out Vec (Bool(), MaxLinks)
    val requestTxBeatPacket = out Vec (LinkPacket(), MaxLinks)
    val requestTxBeatIndex = out Vec (UInt(32 bits), MaxLinks)
    val responseTxBeatValid = out Vec (Bool(), MaxLinks)
    val responseTxBeatPacket = out Vec (LinkPacket(), MaxLinks)
    val responseTxBeatIndex = out Vec (UInt(32 bits), MaxLinks)
    val requestRxPacketValid = out Vec (Bool(), MaxLinks)
    val requestRxPacket = out Vec (LinkPacket(), MaxLinks)
    val responseRxPacketValid = out Vec (Bool(), MaxLinks)
    val responseRxPacket = out Vec (LinkPacket(), MaxLinks)
    val requestRxDequeueValid = out Vec (Bool(), MaxLinks)
    val requestRxDequeuePacket = out Vec (LinkPacket(), MaxLinks)
    val responseRxDequeueValid = out Vec (Bool(), MaxLinks)
    val responseRxDequeuePacket = out Vec (LinkPacket(), MaxLinks)
    val requestCreditDebitValid = out Vec (Bool(), MaxLinks)
    val requestCreditDebitPacket = out Vec (LinkPacket(), MaxLinks)
    val responseCreditDebitValid = out Vec (Bool(), MaxLinks)
    val responseCreditDebitPacket = out Vec (LinkPacket(), MaxLinks)
    val requestCreditReturnValid = out Vec (Bool(), MaxLinks)
    val requestCreditReturnPacket = out Vec (LinkPacket(), MaxLinks)
    val responseCreditReturnValid = out Vec (Bool(), MaxLinks)
    val responseCreditReturnPacket = out Vec (LinkPacket(), MaxLinks)
    val requestCredits = out Vec (UInt(6 bits), MaxLinks)
    val responseCredits = out Vec (UInt(6 bits), MaxLinks)
    val requestRxFifoOccupancy = out Vec (UInt(6 bits), MaxLinks)
    val responseRxFifoOccupancy = out Vec (UInt(6 bits), MaxLinks)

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

    val memoryQueueOccupancy =
      out UInt (memoryQueueOccupancyWidth bits)
    val memoryQueuePeakOccupancy =
      out UInt (memoryQueueOccupancyWidth bits)
    val memoryFpgaCycles = out UInt (64 bits)
    val memoryCommandWaitCycles = out UInt (64 bits)
    val memoryQueueOccupancyArea = out UInt (68 bits)
    val queueCycle = out UInt (32 bits)
    val queueAcceptFire = out Bool ()
    val queueAcceptRequest = out Bits (256 bits)
    val queueAcceptIndex = out UInt (memoryQueueIndexWidth bits)
    val queueAcceptPriority = out UInt (8 bits)
    val queueSelectFire = out Bool ()
    val queueSelectRequest = out Bits (256 bits)
    val queueSelectAcceptedCycle = out UInt (32 bits)
    val queueSelectedIndex = out UInt (memoryQueueIndexWidth bits)
    val queueSelectedAge = out UInt (32 bits)
    val queueSelectedPriority = out UInt (8 bits)
    val queueEligibleCount =
      out UInt (memoryQueueOccupancyWidth bits)
    val queueOccupancyBefore =
      out UInt (memoryQueueOccupancyWidth bits)
    val queueOccupancyAfter =
      out UInt (memoryQueueOccupancyWidth bits)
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

    val parentRequestFire = out Bool ()
    val parentRequestRecord = out Bits (256 bits)
    val parentRequestEpoch = out UInt (32 bits)
    val parentResponseFire = out Bool ()
    val parentResponseRecord = out Bits (256 bits)
    val parentResponseEpoch = out UInt (32 bits)

    val memoryReorderInsert = out Bool ()
    val memoryReorderRelease = out Bool ()
    val memoryReorderInsertPacket = out (LinkPacket())
    val memoryReorderReleasePacket = out (LinkPacket())
    val mainReorderInsert = out Bool ()
    val mainReorderRelease = out Bool ()
    val mainReorderInsertPacket = out (LinkPacket())
    val mainReorderReleasePacket = out (LinkPacket())
    val consumeValid = out Bool ()
    val consumePacket = out (LinkPacket())
    val consumedThisCycle = out UInt (32 bits)
    val prefetchUseful = out UInt (32 bits)
    val prefetchWasted = out UInt (32 bits)
    val prefetchDeduplicated = out UInt (32 bits)
    val prefetchNoSlot = out UInt (32 bits)
    val prefetchIdExhausted = out UInt (32 bits)
    val prefetchPeakTiles = out UInt (2 bits)
    val prefetchErrors = out UInt (32 bits)
    val prefetchActiveTiles = out UInt (2 bits)
    val prefetchInFlightLines = out UInt (7 bits)
    val prefetchValidLines = out UInt (7 bits)
    val prefetchWaiterLines = out UInt (7 bits)
    val creditsBalanced = out Bool ()
    val transportEmpty = out Bool ()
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
    queueProvider,
    mapperProvider,
    prefetchProvider,
    runtimeGeometry,
    linkCount = linkCount,
    widthBits = linkWidthBits,
    fixedLatencyCycles = fixedLatencyCycles,
    fifoDepth = linkFifoDepth,
    creditDepth = creditDepth,
    creditReturnCycles = creditReturnCycles,
    cdcDepth = 4,
    reorderDepth = ReorderDepth,
    headerBytes = headerBytes,
    crcBytes = crcBytes,
    errorRatePpm = errorRatePpm,
    errorSeed = errorSeed,
    weightFifoDepth = WeightFifoDepth,
    consumerNumerator = consumerNumerator,
    consumerDenominator = consumerDenominator,
    mainClock = mainClockDomain,
    linkClock = linkClockDomain,
    memoryClock = memoryClockDomain,
    memoryQueueDepth = memoryQueueDepth,
    burstBytes = BurstBytes,
    tileStrideBytes = tileStrideBytes,
    addressLimit = addressLimit,
    prefetchIdStart = prefetchIdStart,
    prefetchBufferLines = prefetchBufferLines,
    g10EpochContract = g10EpochContract
  )

  system.io.currentEpoch := io.currentEpoch
  system.io.prefetchDrain := io.prefetchDrain
  system.io.request << io.request
  io.command << system.io.command
  system.io.completion << io.completion
  io.terminal << system.io.terminal
  system.io.consumerEnable := io.consumerEnable
  system.io.measurementEnable := io.measurementEnable

  io.measurementComplete := system.io.measurementComplete
  io.ordinalExhausted := system.io.ordinalExhausted
  io.elaboratedChannels := channels
  io.structuralLinkBypass := False
  io.elaboratedLinkCount := linkCount
  io.elaboratedLinkWidthBits := linkWidthBits
  io.elaboratedFixedLatencyCycles := fixedLatencyCycles
  io.elaboratedLinkFifoDepth := linkFifoDepth
  io.elaboratedCreditDepth := creditDepth
  io.elaboratedCreditReturnCycles := creditReturnCycles
  io.elaboratedHeaderBytes := headerBytes
  io.elaboratedCrcBytes := crcBytes
  io.elaboratedErrorRatePpm := errorRatePpm
  io.elaboratedErrorSeed := errorSeed
  io.elaboratedMemoryQueueDepth := memoryQueueDepth
  io.elaboratedConsumerNumerator := consumerNumerator
  io.elaboratedConsumerDenominator := consumerDenominator
  io.elaboratedConsumerFifoDepth := WeightFifoDepth
  io.elaboratedReorderDepth := ReorderDepth
  io.elaboratedMappingPolicyId := mapperProvider.rtlMode
  io.elaboratedPrefetchPolicyId := prefetchProvider.rtlMode
  io.elaboratedPrefetchDistance :=
    (if (prefetchProvider.rtlEnabled) prefetchProvider.rtlDistance else 0)
  io.elaboratedDoubleBufferDepth :=
    (if (prefetchBufferLines > 0) 2 else 0)
  io.acceptedRequests := system.io.acceptedRequests
  io.parentRequestsIssued := system.io.parentRequestsIssued
  io.internalBurstsIssued := system.io.internalBurstsIssued
  io.completedRequests := system.io.completedRequests
  io.deliveredPayloadBytes := system.io.deliveredPayloadBytes
  io.consumedPayloadBytes := system.io.consumedPayloadBytes
  io.starvationMainCycles := system.io.starvationMainCycles
  io.linkWaitMainCycles := system.io.linkWaitMainCycles
  io.mainReorderWaitMainCycles :=
    system.io.mainReorderWaitMainCycles
  io.memoryIngressReorderWaitCycles :=
    system.io.memoryIngressReorderWaitCycles
  io.outstandingOccupancy := system.io.outstandingOccupancy
  io.memoryIngressOccupancy := system.io.memoryIngressOccupancy
  io.memoryReorderOccupancy := system.io.memoryReorderOccupancy
  io.tokenOccupancy := system.io.tokenOccupancy
  io.tokenPeakOccupancy := system.io.tokenPeakOccupancy
  io.tokenByteOccupancy := system.io.tokenByteOccupancy
  io.linkCycles := system.io.linkCycles

  private def directionalSum(values: Vec[UInt]): UInt =
    values.map(_.resize(65)).reduce(_ +^ _).resize(65)

  private def duplexSum(request: UInt, response: UInt): UInt =
    request.resize(66) + response.resize(66)

  io.requestWireBytes := directionalSum(system.io.requestWireBytes)
  io.responseWireBytes := directionalSum(system.io.responseWireBytes)
  io.totalWireBytes :=
    duplexSum(io.requestWireBytes, io.responseWireBytes)
  io.requestBusyBeats := directionalSum(system.io.requestBusyBeats)
  io.responseBusyBeats := directionalSum(system.io.responseBusyBeats)
  io.totalBusyBeats :=
    duplexSum(io.requestBusyBeats, io.responseBusyBeats)
  io.requestCreditStallCycles :=
    directionalSum(system.io.requestCreditStallCycles)
  io.responseCreditStallCycles :=
    directionalSum(system.io.responseCreditStallCycles)
  io.totalCreditStallCycles :=
    duplexSum(
      io.requestCreditStallCycles,
      io.responseCreditStallCycles
    )
  io.requestRxFifoStallCycles :=
    directionalSum(system.io.requestRxFifoStallCycles)
  io.responseRxFifoStallCycles :=
    directionalSum(system.io.responseRxFifoStallCycles)
  io.totalRxFifoStallCycles :=
    duplexSum(
      io.requestRxFifoStallCycles,
      io.responseRxFifoStallCycles
    )
  for (lane <- 0 until MaxLinks) {
    if (lane < linkCount) {
      io.requestTxBeatValid(lane) :=
        system.io.requestTxBeatValid(lane)
      io.requestTxBeatPacket(lane) :=
        system.io.requestTxBeatPacket(lane)
      io.requestTxBeatIndex(lane) :=
        system.io.requestTxBeatIndex(lane)
      io.responseTxBeatValid(lane) :=
        system.io.responseTxBeatValid(lane)
      io.responseTxBeatPacket(lane) :=
        system.io.responseTxBeatPacket(lane)
      io.responseTxBeatIndex(lane) :=
        system.io.responseTxBeatIndex(lane)
      io.requestRxPacketValid(lane) :=
        system.io.requestRxPacketValid(lane)
      io.requestRxPacket(lane) :=
        system.io.requestRxPacket(lane)
      io.responseRxPacketValid(lane) :=
        system.io.responseRxPacketValid(lane)
      io.responseRxPacket(lane) :=
        system.io.responseRxPacket(lane)
      io.requestRxDequeueValid(lane) :=
        system.io.requestRxDequeueValid(lane)
      io.requestRxDequeuePacket(lane) :=
        system.io.requestRxDequeuePacket(lane)
      io.responseRxDequeueValid(lane) :=
        system.io.responseRxDequeueValid(lane)
      io.responseRxDequeuePacket(lane) :=
        system.io.responseRxDequeuePacket(lane)
      io.requestCreditDebitValid(lane) :=
        system.io.requestCreditDebitValid(lane)
      io.requestCreditDebitPacket(lane) :=
        system.io.requestCreditDebitPacket(lane)
      io.responseCreditDebitValid(lane) :=
        system.io.responseCreditDebitValid(lane)
      io.responseCreditDebitPacket(lane) :=
        system.io.responseCreditDebitPacket(lane)
      io.requestCreditReturnValid(lane) :=
        system.io.requestCreditReturnValid(lane)
      io.requestCreditReturnPacket(lane) :=
        system.io.requestCreditReturnPacket(lane)
      io.responseCreditReturnValid(lane) :=
        system.io.responseCreditReturnValid(lane)
      io.responseCreditReturnPacket(lane) :=
        system.io.responseCreditReturnPacket(lane)
      io.requestCredits(lane) :=
        system.io.requestCredits(lane).resize(6)
      io.responseCredits(lane) :=
        system.io.responseCredits(lane).resize(6)
      io.requestRxFifoOccupancy(lane) :=
        system.io.requestRxFifoOccupancy(lane).resize(6)
      io.responseRxFifoOccupancy(lane) :=
        system.io.responseRxFifoOccupancy(lane).resize(6)
    } else {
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
  }

  io.memoryIngressDuplicates := system.io.memoryIngressDuplicates
  io.memoryIngressInvalidPackets :=
    system.io.memoryIngressInvalidPackets
  io.memoryIngressOldEpochPackets :=
    system.io.memoryIngressOldEpochPackets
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

  // Pull observations through the G05 boundary so Spinal creates legal
  // pass-through ports on the intermediate component hierarchy.
  val observedMemoryQueueOccupancy =
    system.memoryArea.memory.io.queueOccupancy.pull()
  val observedMemoryQueuePeakOccupancy =
    system.memoryArea.memory.io.queuePeakOccupancy.pull()
  val observedParentRequestValid =
    system.memoryArea.memory.io.request.valid.pull()
  val observedParentRequestReady =
    system.memoryArea.memory.io.request.ready.pull()
  val observedParentRequestRecord =
    system.memoryArea.memory.io.request.payload.pull()
  val observedParentResponseValid =
    system.memoryArea.memory.io.response.valid.pull()
  val observedParentResponseReady =
    system.memoryArea.memory.io.response.ready.pull()
  val observedParentResponseRecord =
    system.memoryArea.memory.io.response.payload.pull()
  val observedParentEpoch =
    system.memoryArea.memory.io.runEpoch.pull()
  val observedQueueCycle =
    system.memoryArea.memory.io.queueCycle.pull()
  val observedQueueAcceptFire =
    system.memoryArea.memory.io.queueAcceptFire.pull()
  val observedQueueAcceptRequest =
    system.memoryArea.memory.io.queueAcceptRequest.pull()
  val observedQueueAcceptIndex =
    system.memoryArea.memory.io.queueAcceptIndex.pull()
  val observedQueueAcceptPriority =
    system.memoryArea.memory.io.queueAcceptPriority.pull()
  val observedQueueSelectFire =
    system.memoryArea.memory.io.queueSelectFire.pull()
  val observedQueueSelectRequest =
    system.memoryArea.memory.io.queueSelectRequest.pull()
  val observedQueueSelectAcceptedCycle =
    system.memoryArea.memory.io.queueSelectAcceptedCycle.pull()
  val observedQueueSelectedIndex =
    system.memoryArea.memory.io.queueSelectedIndex.pull()
  val observedQueueSelectedAge =
    system.memoryArea.memory.io.queueSelectedAge.pull()
  val observedQueueSelectedPriority =
    system.memoryArea.memory.io.queueSelectedPriority.pull()
  val observedQueueEligibleCount =
    system.memoryArea.memory.io.queueEligibleCount.pull()
  val observedQueueOccupancyBefore =
    system.memoryArea.memory.io.queueOccupancyBefore.pull()
  val observedQueueOccupancyAfter =
    system.memoryArea.memory.io.queueOccupancyAfter.pull()
  val observedQueuePolicyId =
    system.memoryArea.memory.io.queuePolicyId.pull()
  val observedPrefetchCommand =
    system.memoryArea.memory.io.prefetchCommandFire.pull()
  val observedPrefetchResult =
    system.memoryArea.memory.io.prefetchResultValid.pull()

  val memoryMetrics = new ClockingArea(memoryClockDomain) {
    val cycles = Reg(UInt(64 bits)) init (0)
    val commandWait = Reg(UInt(64 bits)) init (0)
    val queueArea = Reg(UInt(68 bits)) init (0)

    when(io.measurementEnable) {
      cycles := cycles + 1
      when(system.io.command.valid && !system.io.command.ready) {
        commandWait := commandWait + 1
      }
      queueArea :=
        queueArea +
          observedMemoryQueueOccupancy.resize(68)
    }
  }

  io.memoryQueueOccupancy :=
    observedMemoryQueueOccupancy
  io.memoryQueuePeakOccupancy :=
    observedMemoryQueuePeakOccupancy
  io.memoryFpgaCycles := memoryMetrics.cycles
  io.memoryCommandWaitCycles := memoryMetrics.commandWait
  io.memoryQueueOccupancyArea := memoryMetrics.queueArea
  io.queueCycle := observedQueueCycle
  io.queueAcceptFire := observedQueueAcceptFire
  io.queueAcceptRequest := observedQueueAcceptRequest
  io.queueAcceptIndex := observedQueueAcceptIndex
  io.queueAcceptPriority := observedQueueAcceptPriority
  io.queueSelectFire := observedQueueSelectFire
  io.queueSelectRequest := observedQueueSelectRequest
  io.queueSelectAcceptedCycle := observedQueueSelectAcceptedCycle
  io.queueSelectedIndex := observedQueueSelectedIndex
  io.queueSelectedAge := observedQueueSelectedAge
  io.queueSelectedPriority := observedQueueSelectedPriority
  io.queueEligibleCount := observedQueueEligibleCount
  io.queueOccupancyBefore := observedQueueOccupancyBefore
  io.queueOccupancyAfter := observedQueueOccupancyAfter
  io.queuePolicyId := observedQueuePolicyId
  io.prefetchCommandFire := observedPrefetchCommand
  io.prefetchCommandOperation :=
    system.memoryArea.memory.io.prefetchCommandOperation.pull()
  io.prefetchCommandStreamId :=
    system.memoryArea.memory.io.prefetchCommandStreamId.pull()
  io.prefetchCommandTileId :=
    system.memoryArea.memory.io.prefetchCommandTileId.pull()
  io.prefetchCommandAddressBytes :=
    system.memoryArea.memory.io.prefetchCommandAddressBytes.pull()
  io.prefetchCommandLengthBytes :=
    system.memoryArea.memory.io.prefetchCommandLengthBytes.pull()
  io.prefetchCommandLineIndex :=
    system.memoryArea.memory.io.prefetchCommandLineIndex.pull()
  io.prefetchCommandSlotId :=
    system.memoryArea.memory.io.prefetchCommandSlotId.pull()
  io.prefetchCommandGeneration :=
    system.memoryArea.memory.io.prefetchCommandGeneration.pull()
  io.prefetchCommandMemoryEdge :=
    system.memoryArea.memory.io.prefetchCommandMemoryEdge.pull()
  io.prefetchCommandDemandRequest :=
    system.memoryArea.memory.io.prefetchCommandDemandRequest.pull()
  io.prefetchCommandEpoch :=
    system.memoryArea.memory.io.prefetchCommandEpoch.pull()
  io.prefetchCommandDataTag :=
    system.memoryArea.memory.io.prefetchCommandDataTag.pull()
  io.prefetchCommandIdExhausted :=
    system.memoryArea.memory.io.prefetchCommandIdExhausted.pull()
  io.prefetchCommandExternalDeduplicate :=
    system.memoryArea.memory.io.prefetchCommandExternalDeduplicate.pull()
  io.prefetchCommandRequestId :=
    system.memoryArea.memory.io.prefetchCommandRequestId.pull()
  io.prefetchResultValid := observedPrefetchResult
  io.prefetchResultOperation :=
    system.memoryArea.memory.io.prefetchResultOperation.pull()
  io.prefetchResultAccepted :=
    system.memoryArea.memory.io.prefetchResultAccepted.pull()
  io.prefetchResultDeduplicated :=
    system.memoryArea.memory.io.prefetchResultDeduplicated.pull()
  io.prefetchResultNoSlot :=
    system.memoryArea.memory.io.prefetchResultNoSlot.pull()
  io.prefetchResultInvalid :=
    system.memoryArea.memory.io.prefetchResultInvalid.pull()
  io.prefetchResultHit :=
    system.memoryArea.memory.io.prefetchResultHit.pull()
  io.prefetchResultJoined :=
    system.memoryArea.memory.io.prefetchResultJoined.pull()
  io.prefetchResultMiss :=
    system.memoryArea.memory.io.prefetchResultMiss.pull()
  io.prefetchResultUseful :=
    system.memoryArea.memory.io.prefetchResultUseful.pull()
  io.prefetchResultIdExhausted :=
    system.memoryArea.memory.io.prefetchResultIdExhausted.pull()
  io.prefetchResultDrainViolation :=
    system.memoryArea.memory.io.prefetchResultDrainViolation.pull()
  io.prefetchResultWastedLines :=
    system.memoryArea.memory.io.prefetchResultWastedLines.pull()
  io.prefetchResultSlotId :=
    system.memoryArea.memory.io.prefetchResultSlotId.pull()
  io.prefetchResultGeneration :=
    system.memoryArea.memory.io.prefetchResultGeneration.pull()
  io.prefetchResultDemandRequest :=
    system.memoryArea.memory.io.prefetchResultDemandRequest.pull()
  io.prefetchResultEpoch :=
    system.memoryArea.memory.io.prefetchResultEpoch.pull()
  io.prefetchResultDataTag :=
    system.memoryArea.memory.io.prefetchResultDataTag.pull()

  io.parentRequestFire :=
    observedParentRequestValid && observedParentRequestReady
  io.parentRequestRecord := observedParentRequestRecord
  io.parentRequestEpoch := observedParentEpoch
  io.parentResponseFire :=
    observedParentResponseValid && observedParentResponseReady
  io.parentResponseRecord := observedParentResponseRecord
  io.parentResponseEpoch := observedParentEpoch

  io.memoryReorderInsert := system.io.memoryReorderInsert
  io.memoryReorderRelease := system.io.memoryReorderRelease
  io.memoryReorderInsertPacket :=
    system.io.memoryReorderInsertPacket
  io.memoryReorderReleasePacket :=
    system.io.memoryReorderReleasePacket
  io.mainReorderInsert := system.io.mainReorderInsert
  io.mainReorderRelease := system.io.mainReorderRelease
  io.mainReorderInsertPacket := system.io.mainReorderInsertPacket
  io.mainReorderReleasePacket :=
    system.io.mainReorderReleasePacket
  io.consumeValid := system.io.consumeValid
  io.consumePacket := system.io.consumePacket
  io.consumedThisCycle := system.io.consumedThisCycle
  io.prefetchUseful := system.io.prefetchUseful
  io.prefetchWasted := system.io.prefetchWasted
  io.prefetchDeduplicated := system.io.prefetchDeduplicated
  io.prefetchNoSlot := system.io.prefetchNoSlot
  io.prefetchIdExhausted := system.io.prefetchIdExhausted
  io.prefetchPeakTiles := system.io.prefetchPeakTiles
  io.prefetchErrors := system.io.prefetchErrors
  io.prefetchActiveTiles := system.io.prefetchActiveTiles
  io.prefetchInFlightLines := system.io.prefetchInFlightLines
  io.prefetchValidLines := system.io.prefetchValidLines
  io.prefetchWaiterLines := system.io.prefetchWaiterLines
  io.creditsBalanced := system.io.creditsBalanced
  io.transportEmpty := system.io.transportEmpty
  io.prefetchDrainDone := system.io.prefetchDrainDone
}

object GenerateG06CosimTop {
  private def outputRoot(args: Array[String]): Path =
    args match {
      case Array(path) => Paths.get(path)
      case Array("--output", path) => Paths.get(path)
      case _ =>
        throw new IllegalArgumentException(
          "usage: GenerateG06CosimTop [--output] <output-root>"
        )
    }

  def generateAll(root: Path): Vector[SpinalReport[G06CosimTop]] =
    G06CosimTop.SupportedChannels.map { channels =>
      SpinalConfig(
        targetDirectory = root.resolve(s"ch$channels").toString,
        headerWithRepoHash = false
      ).generateVerilog(new G06CosimTop(channels))
    }

  def main(args: Array[String]): Unit = {
    generateAll(outputRoot(args))
  }
}
