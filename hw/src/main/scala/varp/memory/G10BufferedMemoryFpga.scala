package varp.memory

import spinal.core._
import spinal.lib._
import varp.plugins._

/**
  * E-only MemoryFpga integration for the exact two-slot prefetch buffer.
  *
  * The adapter serializes one logical memory edge as callback, demand lookup,
  * and candidate commands. G04/G06 continue to elaborate MemoryFpgaPipeline.
  */
class G10BufferedMemoryFpgaPipeline(
    queueProvider: QueueProvider,
    mapperProvider: MapperProvider,
    prefetchProvider: PrefetchProvider,
    geometry: Geometry,
    lineCount: Int,
    queueDepth: Int = 8,
    reorderDepth: Int = 16,
    burstBytes: Int = 128,
    tileStrideBytes: BigInt = 128,
    addressLimit: BigInt = BigInt(1) << 64,
    prefetchIdStart: BigInt = 0
) extends MemoryFpgaPipelineBase(geometry, queueDepth, reorderDepth) {
  require(lineCount == 32 || lineCount == 36)
  require(burstBytes == 128, "G10 buffered lines are exactly 128 bytes")
  require(
    prefetchIdStart >= 0 && prefetchIdStart < (BigInt(1) << 31)
  )

  private val queueOccupancyWidth = log2Up(queueDepth + 1)
  private val channelWidth =
    scala.math.max(1, log2Up(geometry.channels))
  private val rankWidth = scala.math.max(1, log2Up(geometry.ranks))
  private val bankWidth = scala.math.max(1, log2Up(geometry.banks))
  private val rowWidth = scala.math.max(1, log2Up(geometry.rows))
  private val columnWidth =
    scala.math.max(1, log2Up(geometry.columns))
  private val scoreIndexWidth = log2Up(reorderDepth)

  val cycle = Reg(UInt(32 bits)) init (0)
  cycle := cycle + 1
  val accepted = Reg(UInt(32 bits)) init (0)
  val acceptedPrefetch = Reg(UInt(32 bits)) init (0)
  val issued = Reg(UInt(32 bits)) init (0)
  val completed = Reg(UInt(32 bits)) init (0)
  val queuePeak = Reg(UInt(queueOccupancyWidth bits)) init (0)
  val nextPrefetchId =
    Reg(UInt(31 bits)) init (U(prefetchIdStart, 31 bits))
  val idsExhausted = Reg(Bool()) init (False)

  val queue = new QueuePolicyDut(queueProvider, queueDepth)
  val reorder = new ResponseReorder(reorderDepth, burstBytes)
  val burst = new BurstGenerator(burstBytes)
  val mapper = new InternalBurstMapper(mapperProvider, geometry)
  val prefetch = new PrefetchDut(
    prefetchProvider,
    tileStrideBytes,
    addressLimit
  )
  val prefetchCandidates =
    StreamFifo(PrefetchCandidatePayload(), depth = 2)
  prefetchCandidates.io.push << prefetch.io.candidate
  val buffer = new PrefetchTileBuffer(lineCount)

  // Every accepted demand remains in this scoreboard through parent response.
  // It covers queued, issued/in-flight, selected, hit, and joined demands.
  val demandValid = Vec.fill(reorderDepth)(Reg(Bool()) init (False))
  val demandRequest =
    Vec.fill(reorderDepth)(Reg(Bits(256 bits)) init (0))
  val demandFreeBits = Bits(reorderDepth bits)
  for (entry <- 0 until reorderDepth) {
    demandFreeBits(entry) := !demandValid(entry)
  }
  val demandFree = demandFreeBits.orR
  val demandFreeIndex =
    OHToUInt(OHMasking.first(demandFreeBits)).resize(scoreIndexWidth)

  // An accepted prefetch maps its reserved ID back to the generation-safe
  // buffer fill token until its reordered completion is retired.
  val mapValid = Vec.fill(reorderDepth)(Reg(Bool()) init (False))
  val mapProcessed = Vec.fill(reorderDepth)(Reg(Bool()) init (False))
  val mapId = Vec.fill(reorderDepth)(Reg(UInt(32 bits)) init (0))
  val mapStream = Vec.fill(reorderDepth)(Reg(UInt(16 bits)) init (0))
  val mapTile = Vec.fill(reorderDepth)(Reg(UInt(32 bits)) init (0))
  val mapAddress = Vec.fill(reorderDepth)(Reg(UInt(64 bits)) init (0))
  val mapLength = Vec.fill(reorderDepth)(Reg(UInt(32 bits)) init (0))
  val mapLine = Vec.fill(reorderDepth)(Reg(UInt(6 bits)) init (0))
  val mapSlot = Vec.fill(reorderDepth)(Reg(UInt(1 bits)) init (0))
  val mapGeneration =
    Vec.fill(reorderDepth)(Reg(UInt(32 bits)) init (0))
  val mapFreeBits = Bits(reorderDepth bits)
  for (entry <- 0 until reorderDepth) {
    mapFreeBits(entry) := !mapValid(entry)
  }
  val mapFree = mapFreeBits.orR
  val mapFreeIndex =
    OHToUInt(OHMasking.first(mapFreeBits)).resize(scoreIndexWidth)

  val physicalCompletions =
    StreamFifo(DramCompletion(), reorderDepth)
  physicalCompletions.io.push << io.completion
  val syntheticCompletions =
    StreamFifo(DramCompletion(), reorderDepth)

  val demandLookupBusy = Reg(Bool()) init (False)
  val candidateLookupBusy = Reg(Bool()) init (False)
  val demandMissPending = Reg(Bool()) init (False)
  val demandMissRequest = Reg(Bits(256 bits)) init (0)
  val demandMissEpoch = Reg(UInt(32 bits)) init (0)
  val candidatePending = Reg(Bool()) init (False)
  val candidateToken = Reg(PrefetchTileBufferFillToken())
  val candidateBurstIndex = Reg(UInt(16 bits)) init (0)
  val candidateBurstCount = Reg(UInt(16 bits)) init (1)
  val candidateOperation = Reg(UInt(2 bits)) init (0)
  val candidateFlags = Reg(Bits(4 bits)) init (0)
  val fillBusy = Reg(Bool()) init (False)
  val fillMapIndex = Reg(UInt(scoreIndexWidth bits)) init (0)
  val drainIssued = Reg(Bool()) init (False)
  val drainBusy = Reg(Bool()) init (False)

  val demandLiveBits = Bits(reorderDepth bits)
  val mapLiveBits = Bits(reorderDepth bits)
  for (entry <- 0 until reorderDepth) {
    demandLiveBits(entry) := demandValid(entry)
    mapLiveBits(entry) := mapValid(entry)
  }

  val physical = physicalCompletions.io.pop
  var physicalMapHitExpr = False
  var physicalMapIndexExpr = U(0, scoreIndexWidth bits)
  for (entry <- 0 until reorderDepth) {
    val hit = mapValid(entry) && mapId(entry) === physical.payload.requestId
    physicalMapHitExpr = physicalMapHitExpr || hit
    physicalMapIndexExpr =
      Mux(hit, U(entry, scoreIndexWidth bits), physicalMapIndexExpr)
  }
  val physicalMapHit = physicalMapHitExpr
  val physicalMapIndex = physicalMapIndexExpr
  val physicalIsPrefetch = physical.payload.requestId(31)
  val prefetchCallbackReady =
    !fillBusy && physicalMapHit
  val unknownPrefetchCallback =
    physical.valid && physicalIsPrefetch && !physicalMapHit

  val candidateDemandDuplicateBits = Bits(reorderDepth bits)
  for (entry <- 0 until reorderDepth) {
    candidateDemandDuplicateBits(entry) :=
      demandValid(entry) &&
        demandRequest(entry)(207 downto 192).asUInt ===
          prefetchCandidates.io.pop.payload.streamId &&
        demandRequest(entry)(191 downto 160).asUInt ===
          prefetchCandidates.io.pop.payload.tileId &&
        demandRequest(entry)(127 downto 64).asUInt ===
          prefetchCandidates.io.pop.payload.addressBytes &&
        demandRequest(entry)(159 downto 128).asUInt ===
          prefetchCandidates.io.pop.payload.lengthBytes
  }
  val candidateDemandDuplicate = candidateDemandDuplicateBits.orR

  val noAdapterWork =
    !demandLookupBusy &&
      !candidateLookupBusy &&
      !demandMissPending &&
      !candidatePending &&
      !drainBusy
  val drainCanStart =
    io.prefetchDrain &&
      !drainIssued &&
      noAdapterWork &&
      !physical.valid &&
      !io.completion.valid &&
      !prefetchCandidates.io.pop.valid &&
      !demandLiveBits.orR &&
      !mapLiveBits.orR &&
      queue.io.occupancy === 0 &&
      reorder.io.occupancy === 0
  val demandCanStart =
    noAdapterWork &&
      !io.prefetchDrain &&
      demandFree &&
      reorder.io.allocate.ready &&
      syntheticCompletions.io.push.ready &&
      (io.runEpoch =/= 1 || prefetch.io.observe.ready)
  val candidateCanStart =
    noAdapterWork &&
      !io.prefetchDrain &&
      mapFree &&
      queue.io.push.ready &&
      reorder.io.allocate.ready

  val prefetchCallbackCommand =
    physical.valid && physicalIsPrefetch && prefetchCallbackReady
  val externalDemandSelected =
    io.request.valid && !io.request.payload(31)
  val demandCommand =
    !prefetchCallbackCommand &&
      !drainCanStart &&
      externalDemandSelected &&
      demandCanStart
  val candidateCommand =
    !prefetchCallbackCommand &&
      !drainCanStart &&
      !demandCommand &&
      prefetchCandidates.io.pop.valid &&
      candidateCanStart

  buffer.io.command.valid :=
    prefetchCallbackCommand ||
      drainCanStart ||
      demandCommand ||
      candidateCommand
  buffer.io.command.payload.operation := PrefetchTileBufferOp.Candidate
  buffer.io.command.payload.streamId :=
    prefetchCandidates.io.pop.payload.streamId
  buffer.io.command.payload.tileId :=
    prefetchCandidates.io.pop.payload.tileId
  buffer.io.command.payload.addressBytes :=
    prefetchCandidates.io.pop.payload.addressBytes
  buffer.io.command.payload.lengthBytes :=
    prefetchCandidates.io.pop.payload.lengthBytes
  buffer.io.command.payload.lineIndex :=
    prefetchCandidates.io.pop.payload.burstIndex.resize(6)
  buffer.io.command.payload.slotId := 0
  buffer.io.command.payload.generation := 0
  buffer.io.command.payload.memoryEdge := cycle
  buffer.io.command.payload.demandRequest := B(0, 256 bits)
  buffer.io.command.payload.epoch := io.runEpoch
  buffer.io.command.payload.dataTag := B(0, 64 bits)
  buffer.io.command.payload.idExhausted := idsExhausted
  buffer.io.command.payload.externalDeduplicate := candidateDemandDuplicate

  when(drainCanStart) {
    buffer.io.command.payload.operation := PrefetchTileBufferOp.Drain
    buffer.io.command.payload.idExhausted := False
    buffer.io.command.payload.externalDeduplicate := False
  }

  when(demandCommand) {
    buffer.io.command.payload.operation := PrefetchTileBufferOp.Demand
    buffer.io.command.payload.streamId :=
      io.request.payload(207 downto 192).asUInt
    buffer.io.command.payload.tileId :=
      io.request.payload(191 downto 160).asUInt
    buffer.io.command.payload.addressBytes :=
      io.request.payload(127 downto 64).asUInt
    buffer.io.command.payload.lengthBytes :=
      io.request.payload(159 downto 128).asUInt
    buffer.io.command.payload.lineIndex :=
      io.request.payload(223 downto 208).asUInt.resize(6)
    buffer.io.command.payload.demandRequest := io.request.payload
    buffer.io.command.payload.idExhausted := False
    buffer.io.command.payload.externalDeduplicate := False
  }
  when(prefetchCallbackCommand) {
    buffer.io.command.payload.operation := PrefetchTileBufferOp.Fill
    buffer.io.command.payload.streamId := mapStream(physicalMapIndex)
    buffer.io.command.payload.tileId := mapTile(physicalMapIndex)
    buffer.io.command.payload.addressBytes := mapAddress(physicalMapIndex)
    buffer.io.command.payload.lengthBytes := mapLength(physicalMapIndex)
    buffer.io.command.payload.lineIndex := mapLine(physicalMapIndex)
    buffer.io.command.payload.slotId := mapSlot(physicalMapIndex)
    buffer.io.command.payload.generation :=
      mapGeneration(physicalMapIndex)
    buffer.io.command.payload.dataTag :=
      physical.payload.requestDataTag
    buffer.io.command.payload.idExhausted := False
    buffer.io.command.payload.externalDeduplicate := False
  }

  io.request.ready :=
    demandCanStart &&
      !prefetchCallbackCommand &&
      !io.request.payload(31)
  val demandFire = io.request.fire
  prefetchCandidates.io.pop.ready :=
    candidateCommand && buffer.io.command.ready

  prefetch.io.observe.valid :=
    demandFire && io.runEpoch === 1
  prefetch.io.observe.payload.request := io.request.payload
  prefetch.io.observe.payload.isPrefetch := False
  prefetch.io.observe.payload.memoryQueueOccupancy :=
    queue.io.occupancy.resize(16)
  prefetch.io.observe.payload.memoryQueueDepth := U(queueDepth, 16 bits)

  when(demandFire) {
    demandLookupBusy := True
    demandValid(demandFreeIndex) := True
    demandRequest(demandFreeIndex) := io.request.payload
    accepted := accepted + 1
  }
  when(candidateCommand && buffer.io.command.fire) {
    candidateLookupBusy := True
    candidateBurstIndex :=
      prefetchCandidates.io.pop.payload.burstIndex
    candidateBurstCount :=
      prefetchCandidates.io.pop.payload.burstCount
    candidateOperation :=
      prefetchCandidates.io.pop.payload.operation
    candidateFlags := prefetchCandidates.io.pop.payload.flags
  }
  when(prefetchCallbackCommand && buffer.io.command.fire) {
    fillBusy := True
    fillMapIndex := physicalMapIndex
  }
  when(drainCanStart && buffer.io.command.fire) {
    drainIssued := True
    drainBusy := True
  }
  when(!io.prefetchDrain) {
    drainIssued := False
  }

  syntheticCompletions.io.push.valid :=
    buffer.io.result.valid &&
      (
        (
          buffer.io.result.payload.operation ===
            PrefetchTileBufferOp.Demand &&
            buffer.io.result.payload.hit
        ) ||
          (
            buffer.io.result.payload.operation ===
              PrefetchTileBufferOp.Fill &&
              buffer.io.result.payload.useful
          )
      )
  syntheticCompletions.io.push.payload.requestId :=
    buffer.io.result.payload.demandRequest(31 downto 0).asUInt
  syntheticCompletions.io.push.payload.epoch :=
    buffer.io.result.payload.epoch
  syntheticCompletions.io.push.payload.internalBurstIndex := 0
  syntheticCompletions.io.push.payload.channel := 0
  syntheticCompletions.io.push.payload.status := 0
  syntheticCompletions.io.push.payload.flags :=
    buffer.io.result.payload.demandRequest(247 downto 244)
  syntheticCompletions.io.push.payload.errorCode := 0
  syntheticCompletions.io.push.payload.requestDataTag :=
    buffer.io.result.payload.dataTag
  when(syntheticCompletions.io.push.valid) {
    // Each synthetic completion owns one live demand-scoreboard entry, so
    // a reorderDepth FIFO cannot fill before all further producers stop.
    assert(syntheticCompletions.io.push.ready)
  }

  when(buffer.io.result.valid) {
    when(
      buffer.io.result.payload.operation === PrefetchTileBufferOp.Demand
    ) {
      demandLookupBusy := False
      when(buffer.io.result.payload.miss) {
        demandMissPending := True
        demandMissRequest := buffer.io.result.payload.demandRequest
        demandMissEpoch := buffer.io.result.payload.epoch
      }
    }
    when(
      buffer.io.result.payload.operation === PrefetchTileBufferOp.Candidate
    ) {
      candidateLookupBusy := False
      when(buffer.io.result.payload.accepted) {
        candidatePending := True
        candidateToken.streamId :=
          buffer.io.fillToken.payload.streamId
        candidateToken.tileId := buffer.io.fillToken.payload.tileId
        candidateToken.addressBytes :=
          buffer.io.fillToken.payload.addressBytes
        candidateToken.lengthBytes :=
          buffer.io.fillToken.payload.lengthBytes
        candidateToken.lineIndex :=
          buffer.io.fillToken.payload.lineIndex
        candidateToken.slotId := buffer.io.fillToken.payload.slotId
        candidateToken.generation :=
          buffer.io.fillToken.payload.generation
      }
    }
    when(
      buffer.io.result.payload.operation === PrefetchTileBufferOp.Fill
    ) {
      fillBusy := False
      mapProcessed(fillMapIndex) := True
    }
    when(
      buffer.io.result.payload.operation === PrefetchTileBufferOp.Drain
    ) {
      drainBusy := False
    }
  }

  val prefetchRequest = Bits(256 bits)
  prefetchRequest := B(0, 256 bits)
  prefetchRequest(31 downto 0) :=
    (U(1, 1 bits) ## nextPrefetchId.asBits)
  prefetchRequest(63 downto 32) :=
    (U(1, 1 bits) ## nextPrefetchId.asBits)
  prefetchRequest(127 downto 64) := candidateToken.addressBytes.asBits
  prefetchRequest(159 downto 128) := candidateToken.lengthBytes.asBits
  prefetchRequest(191 downto 160) := candidateToken.tileId.asBits
  prefetchRequest(207 downto 192) := candidateToken.streamId.asBits
  prefetchRequest(223 downto 208) := candidateBurstIndex.asBits
  prefetchRequest(239 downto 224) := candidateBurstCount.asBits
  prefetchRequest(241 downto 240) := candidateOperation.asBits
  prefetchRequest(243 downto 242) := B(1, 2 bits)
  prefetchRequest(247 downto 244) := candidateFlags

  val prefetchEnqueue =
    candidatePending && queue.io.push.ready && reorder.io.allocate.ready
  val demandEnqueue = demandMissPending && !candidatePending
  val ingressValid = prefetchEnqueue || demandEnqueue
  val ingressRequest =
    Mux(prefetchEnqueue, prefetchRequest, demandMissRequest)
  val ingressEpoch =
    Mux(prefetchEnqueue, io.runEpoch, demandMissEpoch)

  queue.io.now := cycle
  // Selection is a fire-time policy decision.  Do not expose and lock a
  // lower-priority head while the burst splitter is backpressured, because a
  // higher-priority request may be accepted before the actual selection edge.
  queue.io.outputEnable := burst.io.request.ready
  queue.io.push.valid := ingressValid
  queue.io.push.payload.request := ingressRequest
  queue.io.push.payload.acceptedAt := cycle
  queue.io.push.payload.priority :=
    ingressRequest(223 downto 208).asUInt.resize(8)

  reorder.io.allocate.valid := demandFire || prefetchEnqueue
  reorder.io.allocate.payload.request :=
    Mux(demandFire, io.request.payload, prefetchRequest)
  reorder.io.allocate.payload.epoch := io.runEpoch

  when(queue.io.push.fire) {
    when(prefetchEnqueue) {
      candidatePending := False
      acceptedPrefetch := acceptedPrefetch + 1
      mapValid(mapFreeIndex) := True
      mapProcessed(mapFreeIndex) := False
      mapId(mapFreeIndex) :=
        (U(1, 1 bits) ## nextPrefetchId.asBits).asUInt
      mapStream(mapFreeIndex) := candidateToken.streamId
      mapTile(mapFreeIndex) := candidateToken.tileId
      mapAddress(mapFreeIndex) := candidateToken.addressBytes
      mapLength(mapFreeIndex) := candidateToken.lengthBytes
      mapLine(mapFreeIndex) := candidateToken.lineIndex
      mapSlot(mapFreeIndex) := candidateToken.slotId
      mapGeneration(mapFreeIndex) := candidateToken.generation
      when(nextPrefetchId === U(0x7fffffffL, 31 bits)) {
        idsExhausted := True
      } otherwise {
        nextPrefetchId := nextPrefetchId + 1
      }
    } otherwise {
      demandMissPending := False
    }
  }

  burst.io.request.valid := queue.io.pop.valid
  burst.io.request.payload.request := queue.io.pop.payload.request
  burst.io.request.payload.epoch := io.runEpoch
  queue.io.pop.ready := burst.io.request.ready
  mapper.io.burst << burst.io.burst
  io.command.valid := mapper.io.command.valid
  io.command.payload := mapper.io.command.payload
  mapper.io.command.ready := io.command.ready

  val knownPhysicalSelected =
    physical.valid &&
      (!physicalIsPrefetch || prefetchCallbackReady)
  reorder.io.completion.valid :=
    knownPhysicalSelected ||
      (!physical.valid && syntheticCompletions.io.pop.valid)
  reorder.io.completion.payload :=
    Mux(
      knownPhysicalSelected,
      physical.payload,
      syntheticCompletions.io.pop.payload
    )
  physical.ready :=
    Mux(
      unknownPrefetchCallback,
      True,
      knownPhysicalSelected && reorder.io.completion.ready
    )
  syntheticCompletions.io.pop.ready :=
    !physical.valid && reorder.io.completion.ready

  var responseMapHitExpr = False
  var responseMapIndexExpr = U(0, scoreIndexWidth bits)
  for (entry <- 0 until reorderDepth) {
    val hit =
      mapValid(entry) && mapId(entry) === reorder.io.responseRequestId
    responseMapHitExpr = responseMapHitExpr || hit
    responseMapIndexExpr =
      Mux(hit, U(entry, scoreIndexWidth bits), responseMapIndexExpr)
  }
  val responseMapHit = responseMapHitExpr
  val responseMapIndex = responseMapIndexExpr
  val prefetchResponseReady =
    responseMapHit && mapProcessed(responseMapIndex)
  io.response.valid :=
    reorder.io.response.valid && !reorder.io.responseIsPrefetch
  io.response.payload := reorder.io.response.payload
  reorder.io.response.ready :=
    Mux(
      reorder.io.responseIsPrefetch,
      prefetchResponseReady,
      io.response.ready
    )

  when(reorder.io.response.fire && reorder.io.responseIsPrefetch) {
    mapValid(responseMapIndex) := False
    mapProcessed(responseMapIndex) := False
  }
  when(io.response.fire) {
    completed := completed + 1
    for (entry <- 0 until reorderDepth) {
      when(
        demandValid(entry) &&
          demandRequest(entry)(31 downto 0).asUInt ===
            io.response.payload(31 downto 0).asUInt
      ) {
        demandValid(entry) := False
      }
    }
  }
  when(io.command.fire) {
    issued := issued + 1
  }
  when(queue.io.occupancy > queuePeak) {
    queuePeak := queue.io.occupancy
  }

  io.queueOccupancy := queue.io.occupancy
  io.reorderOccupancy := reorder.io.occupancy
  io.queuePeakOccupancy := queuePeak
  io.queueCycle := cycle
  io.queueAcceptFire := queue.io.push.fire
  io.queueAcceptRequest := queue.io.push.payload.request
  io.queueAcceptIndex := queue.io.pushIndex
  io.queueAcceptPriority := queue.io.push.payload.priority
  io.queueSelectFire := queue.io.pop.fire
  io.queueSelectRequest := queue.io.pop.payload.request
  io.queueSelectAcceptedCycle := queue.io.pop.payload.acceptedAt
  io.queueSelectedIndex := queue.io.selectedIndex
  io.queueSelectedAge := queue.io.selectedAge
  io.queueSelectedPriority := queue.io.pop.payload.priority
  io.queueEligibleCount := queue.io.eligibleCount
  io.queueOccupancyBefore := queue.io.occupancy
  io.queueOccupancyAfter :=
    (
      queue.io.occupancy.resize(queueOccupancyWidth + 1) +
        queue.io.push.fire.asUInt -
        queue.io.pop.fire.asUInt
    ).resize(queueOccupancyWidth)
  io.queuePolicyId := queue.io.policyId
  io.prefetchCommandFire := buffer.io.command.fire
  io.prefetchCommandOperation := buffer.io.command.payload.operation
  io.prefetchCommandStreamId := buffer.io.command.payload.streamId
  io.prefetchCommandTileId := buffer.io.command.payload.tileId
  io.prefetchCommandAddressBytes :=
    buffer.io.command.payload.addressBytes
  io.prefetchCommandLengthBytes :=
    buffer.io.command.payload.lengthBytes
  io.prefetchCommandLineIndex := buffer.io.command.payload.lineIndex
  io.prefetchCommandSlotId := buffer.io.command.payload.slotId
  io.prefetchCommandGeneration :=
    buffer.io.command.payload.generation
  io.prefetchCommandMemoryEdge := buffer.io.command.payload.memoryEdge
  io.prefetchCommandDemandRequest :=
    buffer.io.command.payload.demandRequest
  io.prefetchCommandEpoch := buffer.io.command.payload.epoch
  io.prefetchCommandDataTag := buffer.io.command.payload.dataTag
  io.prefetchCommandIdExhausted :=
    buffer.io.command.payload.idExhausted
  io.prefetchCommandExternalDeduplicate :=
    buffer.io.command.payload.externalDeduplicate
  io.prefetchCommandRequestId :=
    Mux(prefetchCallbackCommand, mapId(physicalMapIndex), U(0, 32 bits))
  io.prefetchResultValid := buffer.io.result.valid
  io.prefetchResultOperation := buffer.io.result.payload.operation
  io.prefetchResultAccepted := buffer.io.result.payload.accepted
  io.prefetchResultDeduplicated :=
    buffer.io.result.payload.deduplicated
  io.prefetchResultNoSlot := buffer.io.result.payload.noSlot
  io.prefetchResultInvalid := buffer.io.result.payload.invalid
  io.prefetchResultHit := buffer.io.result.payload.hit
  io.prefetchResultJoined := buffer.io.result.payload.joined
  io.prefetchResultMiss := buffer.io.result.payload.miss
  io.prefetchResultUseful := buffer.io.result.payload.useful
  io.prefetchResultIdExhausted :=
    buffer.io.result.payload.idExhausted
  io.prefetchResultDrainViolation :=
    buffer.io.result.payload.drainViolation
  io.prefetchResultWastedLines :=
    buffer.io.result.payload.wastedLines
  io.prefetchResultSlotId := buffer.io.result.payload.slotId
  io.prefetchResultGeneration := buffer.io.result.payload.generation
  io.prefetchResultDemandRequest :=
    buffer.io.result.payload.demandRequest
  io.prefetchResultEpoch := buffer.io.result.payload.epoch
  io.prefetchResultDataTag := buffer.io.result.payload.dataTag
  io.acceptedRequests := accepted
  io.acceptedPrefetches := acceptedPrefetch
  io.prefetchIdsExhausted := idsExhausted
  io.issuedBursts := issued
  io.completedRequests := completed
  io.duplicateResponses := reorder.io.duplicateResponses
  io.invalidResponses := reorder.io.invalidResponses
  io.tagMismatches := reorder.io.tagMismatches
  io.prefetchUseful := buffer.io.prefetchUseful
  io.prefetchWasted := buffer.io.prefetchWasted
  io.prefetchDeduplicated := buffer.io.prefetchDeduplicated
  io.prefetchNoSlot := buffer.io.prefetchNoSlot
  io.prefetchIdExhausted := buffer.io.prefetchIdExhausted
  io.prefetchPeakTiles := buffer.io.peakTiles
  io.prefetchActiveTiles := buffer.io.activeTiles
  io.prefetchInFlightLines := buffer.io.inFlightLines
  io.prefetchValidLines := buffer.io.validLines
  io.prefetchWaiterLines := buffer.io.waiterLines
  val adapterErrors = Reg(UInt(32 bits)) init (0)
  when(physical.fire && unknownPrefetchCallback) {
    adapterErrors := adapterErrors + 1
  }
  io.prefetchErrors := buffer.io.correctnessErrors + adapterErrors
  io.prefetchDrainDone := drainIssued && !drainBusy
}
