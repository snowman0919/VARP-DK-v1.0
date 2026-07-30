package varp.memory

import spinal.core._
import spinal.lib._
import varp.plugins._

case class AllocatedRequest() extends Bundle {
  val request = Bits(256 bits)
  val epoch = UInt(32 bits)
}

case class InternalBurst() extends Bundle {
  val request = Bits(256 bits)
  val epoch = UInt(32 bits)
  val internalBurstIndex = UInt(16 bits)
  val internalBurstCount = UInt(16 bits)
  val addressBytes = UInt(64 bits)
  val lengthBytes = UInt(32 bits)
}

case class DramCommand(
    channelWidth: Int,
    rankWidth: Int,
    bankWidth: Int,
    rowWidth: Int,
    columnWidth: Int
) extends Bundle {
  val request = Bits(256 bits)
  val epoch = UInt(32 bits)
  val internalBurstIndex = UInt(16 bits)
  val internalBurstCount = UInt(16 bits)
  val addressBytes = UInt(64 bits)
  val lengthBytes = UInt(32 bits)
  val operation = UInt(2 bits)
  val trafficClass = UInt(2 bits)
  val channel = UInt(channelWidth bits)
  val rank = UInt(rankWidth bits)
  val bank = UInt(bankWidth bits)
  val row = UInt(rowWidth bits)
  val column = UInt(columnWidth bits)
}

case class DramCompletion() extends Bundle {
  val requestId = UInt(32 bits)
  val epoch = UInt(32 bits)
  val internalBurstIndex = UInt(16 bits)
  val channel = UInt(8 bits)
  val status = UInt(4 bits)
  val flags = Bits(4 bits)
  val errorCode = UInt(8 bits)
  val requestDataTag = Bits(64 bits)
}

class BurstGenerator(burstBytes: Int = 128) extends Component {
  require(
    burstBytes >= 32 && burstBytes <= 4096 && burstBytes % 32 == 0,
    "burst bytes must be a 32-byte aligned value in [32, 4096]"
  )

  val io = new Bundle {
    val request = slave Stream (AllocatedRequest())
    val burst = master Stream (InternalBurst())
  }

  val active = Reg(Bool()) init (False)
  val storedRequest = Reg(Bits(256 bits)) init (0)
  val storedEpoch = Reg(UInt(32 bits)) init (0)
  val index = Reg(UInt(16 bits)) init (0)
  val count = Reg(UInt(16 bits)) init (1)

  val baseAddress = storedRequest(127 downto 64).asUInt
  val totalLength = storedRequest(159 downto 128).asUInt
  val offset = index.resize(64) * burstBytes
  val remaining = totalLength.resize(64) - offset
  val emittedLength = Mux(
    remaining > burstBytes,
    U(burstBytes, 64 bits),
    remaining
  )
  val last = index === count - 1

  io.burst.valid := active
  io.burst.payload.request := storedRequest
  io.burst.payload.epoch := storedEpoch
  io.burst.payload.internalBurstIndex := index
  io.burst.payload.internalBurstCount := count
  io.burst.payload.addressBytes :=
    (baseAddress + offset).resize(64)
  io.burst.payload.lengthBytes := emittedLength.resize(32)
  io.request.ready := !active || (io.burst.fire && last)

  when(io.request.fire) {
    storedRequest := io.request.payload.request
    storedEpoch := io.request.payload.epoch
    index := 0
    count := (
      (
        io.request.payload.request(159 downto 128).asUInt.resize(33) +
          (burstBytes - 1)
      ) / burstBytes
    ).resize(16)
    active := True
  } elsewhen (io.burst.fire) {
    when(last) {
      active := False
    } otherwise {
      index := index + 1
    }
  }
}

class InternalBurstMapper(
    provider: MapperProvider,
    geometry: Geometry
) extends Component {
  private val channelWidth =
    scala.math.max(1, log2Up(geometry.channels))
  private val rankWidth = scala.math.max(1, log2Up(geometry.ranks))
  private val bankWidth = scala.math.max(1, log2Up(geometry.banks))
  private val rowWidth = scala.math.max(1, log2Up(geometry.rows))
  private val columnWidth =
    scala.math.max(1, log2Up(geometry.columns))

  val io = new Bundle {
    val burst = slave Stream (InternalBurst())
    val command = master Stream (
      DramCommand(
        channelWidth,
        rankWidth,
        bankWidth,
        rowWidth,
        columnWidth
      )
    )
  }

  val burstNumber = io.burst.payload.addressBytes / geometry.burstBytes
  val coordinateIndex =
    provider.rtlCoordinateIndex(burstNumber, geometry)
  val column = coordinateIndex % geometry.columns
  val afterColumn = coordinateIndex / geometry.columns
  val bank = afterColumn % geometry.banks
  val afterBank = afterColumn / geometry.banks
  val rank = afterBank % geometry.ranks
  val row = (afterBank / geometry.ranks) % geometry.rows

  io.command.valid := io.burst.valid
  io.burst.ready := io.command.ready
  io.command.payload.request := io.burst.payload.request
  io.command.payload.epoch := io.burst.payload.epoch
  io.command.payload.internalBurstIndex :=
    io.burst.payload.internalBurstIndex
  io.command.payload.internalBurstCount :=
    io.burst.payload.internalBurstCount
  io.command.payload.addressBytes := io.burst.payload.addressBytes
  io.command.payload.lengthBytes := io.burst.payload.lengthBytes
  io.command.payload.operation :=
    io.burst.payload.request(241 downto 240).asUInt
  io.command.payload.trafficClass :=
    io.burst.payload.request(243 downto 242).asUInt
  io.command.payload.channel :=
    provider
      .rtlChannelForRequest(
        burstNumber,
        geometry,
        io.burst.payload.request
      )
      .resize(channelWidth)
  io.command.payload.rank := rank.resize(rankWidth)
  io.command.payload.bank := bank.resize(bankWidth)
  io.command.payload.row := row.resize(rowWidth)
  io.command.payload.column := column.resize(columnWidth)
}

class ResponseReorder(
    depth: Int = 8,
    burstBytes: Int = 128
) extends Component {
  require(depth >= 2, "reorder depth must be at least two")
  require(
    burstBytes >= 32 && burstBytes <= 4096 && burstBytes % 32 == 0
  )
  private val slotWidth = scala.math.max(1, log2Up(depth))
  private val occupancyWidth = log2Up(depth + 1)
  private val maxBursts = (4096 + burstBytes - 1) / burstBytes
  private val burstSlotWidth =
    scala.math.max(1, log2Up(maxBursts))
  private val burstCountWidth = log2Up(maxBursts + 1)

  val io = new Bundle {
    val allocate = slave Stream (AllocatedRequest())
    val completion = slave Stream (DramCompletion())
    val response = master Stream (Bits(256 bits))
    val responseIsPrefetch = out Bool ()
    val responseRequestId = out UInt (32 bits)
    val occupancy = out UInt (occupancyWidth bits)
    val duplicateResponses = out UInt (32 bits)
    val invalidResponses = out UInt (32 bits)
    val tagMismatches = out UInt (32 bits)
  }

  val valid = Vec(Reg(Bool()) init (False), depth)
  val complete = Vec(Reg(Bool()) init (False), depth)
  val requests = Vec(Reg(Bits(256 bits)) init (0), depth)
  val epochs = Vec(Reg(UInt(32 bits)) init (0), depth)
  val expected = Vec(
    Reg(UInt(burstCountWidth bits)) init (0),
    depth
  )
  val received = Vec(
    Reg(UInt(burstCountWidth bits)) init (0),
    depth
  )
  val receivedMask = Vec(Reg(Bits(maxBursts bits)) init (0), depth)
  val dataTags = Vec(Reg(Bits(64 bits)) init (0), depth)
  val dataTagValid = Vec(Reg(Bool()) init (False), depth)
  val dataTagBurstIndices =
    Vec(Reg(UInt(16 bits)) init (65535), depth)
  val tagMismatchSeen = Vec(Reg(Bool()) init (False), depth)
  val firstChannels = Vec(Reg(UInt(8 bits)) init (0), depth)
  val statuses = Vec(Reg(UInt(4 bits)) init (0), depth)
  val statusBurstIndices =
    Vec(Reg(UInt(16 bits)) init (65535), depth)
  val flags = Vec(Reg(Bits(4 bits)) init (0), depth)
  val errorCodes = Vec(Reg(UInt(8 bits)) init (0), depth)

  val head = Reg(UInt(slotWidth bits)) init (0)
  val tail = Reg(UInt(slotWidth bits)) init (0)
  val count = Reg(UInt(occupancyWidth bits)) init (0)
  val duplicateCount = Reg(UInt(32 bits)) init (0)
  val invalidCount = Reg(UInt(32 bits)) init (0)
  val tagMismatchCount = Reg(UInt(32 bits)) init (0)

  io.allocate.ready := count =/= depth
  val allocatedBursts = (
    (
      io.allocate.payload.request(159 downto 128).asUInt.resize(33) +
        (burstBytes - 1)
    ) / burstBytes
  ).resize(burstCountWidth)

  when(io.allocate.fire) {
    valid(tail) := True
    complete(tail) := False
    requests(tail) := io.allocate.payload.request
    epochs(tail) := io.allocate.payload.epoch
    expected(tail) := allocatedBursts
    received(tail) := U(0, burstCountWidth bits)
    receivedMask(tail) := B(0, maxBursts bits)
    dataTags(tail) := B(0, 64 bits)
    dataTagValid(tail) := False
    dataTagBurstIndices(tail) := U(65535, 16 bits)
    tagMismatchSeen(tail) := False
    firstChannels(tail) := U(0, 8 bits)
    statuses(tail) := U(0, 4 bits)
    statusBurstIndices(tail) := U(65535, 16 bits)
    flags(tail) := B(0, 4 bits)
    errorCodes(tail) := U(0, 8 bits)
    tail := Mux(tail === depth - 1, U(0, slotWidth bits), tail + 1)
  }

  var hitExpr = False
  var hitIndexExpr = U(0, slotWidth bits)
  for (slot <- 0 until depth) {
    val matches =
      valid(slot) &&
        epochs(slot) === io.completion.payload.epoch &&
        requests(slot)(31 downto 0).asUInt ===
          io.completion.payload.requestId
    hitIndexExpr = Mux(
      matches,
      U(slot, slotWidth bits),
      hitIndexExpr
    )
    hitExpr = hitExpr || matches
  }
  val hit = hitExpr
  val hitIndex = hitIndexExpr
  io.completion.ready := True
  val burstInRange =
    io.completion.payload.internalBurstIndex <
      expected(hitIndex).resize(16)
  val maskIndex =
    io.completion.payload.internalBurstIndex.resize(burstSlotWidth)
  val alreadyReceived = receivedMask(hitIndex)(maskIndex)
  val tagMatches =
    !dataTagValid(hitIndex) ||
      dataTags(hitIndex) === io.completion.payload.requestDataTag
  val statusIsHigher =
    io.completion.payload.status > statuses(hitIndex)
  val statusTieIsEarlier =
    io.completion.payload.status === statuses(hitIndex) &&
      io.completion.payload.status =/= 0 &&
      io.completion.payload.internalBurstIndex <
        statusBurstIndices(hitIndex)

  when(io.completion.fire) {
    when(!hit || !burstInRange) {
      invalidCount := invalidCount + 1
    } elsewhen (alreadyReceived) {
      duplicateCount := duplicateCount + 1
    } otherwise {
      receivedMask(hitIndex)(maskIndex) := True
      received(hitIndex) := received(hitIndex) + 1
      when(
        !dataTagValid(hitIndex) ||
          io.completion.payload.internalBurstIndex <
            dataTagBurstIndices(hitIndex)
      ) {
        dataTags(hitIndex) := io.completion.payload.requestDataTag
        dataTagValid(hitIndex) := True
        dataTagBurstIndices(hitIndex) :=
          io.completion.payload.internalBurstIndex
      }
      when(!tagMatches) {
        tagMismatchCount := tagMismatchCount + 1
        tagMismatchSeen(hitIndex) := True
      }
      when(io.completion.payload.internalBurstIndex === 0) {
        firstChannels(hitIndex) := io.completion.payload.channel
      }
      flags(hitIndex) :=
        flags(hitIndex) | io.completion.payload.flags
      when(statusIsHigher || statusTieIsEarlier) {
        statuses(hitIndex) := io.completion.payload.status
        statusBurstIndices(hitIndex) :=
          io.completion.payload.internalBurstIndex
        errorCodes(hitIndex) := io.completion.payload.errorCode
      }
      when(received(hitIndex) + 1 === expected(hitIndex)) {
        complete(hitIndex) := True
      }
    }
  }

  io.response.valid := count =/= 0 && valid(head) && complete(head)
  io.response.payload := B(0, 256 bits)
  io.response.payload(31 downto 0) := requests(head)(31 downto 0)
  io.response.payload(63 downto 32) := requests(head)(63 downto 32)
  io.response.payload(127 downto 64) := requests(head)(127 downto 64)
  io.response.payload(159 downto 128) :=
    requests(head)(159 downto 128)
  io.response.payload(223 downto 160) := dataTags(head)
  io.response.payload(231 downto 224) := firstChannels(head).asBits
  val mismatchOverridesStatus =
    tagMismatchSeen(head) && statuses(head) <= 2
  io.response.payload(235 downto 232) :=
    Mux(
      tagMismatchSeen(head) && statuses(head) < 2,
      U(2, 4 bits),
      statuses(head)
    ).asBits
  io.response.payload(239 downto 236) := flags(head)
  io.response.payload(247 downto 240) :=
    Mux(
      mismatchOverridesStatus,
      U(1, 8 bits),
      errorCodes(head)
    ).asBits
  io.response.payload(255 downto 248) := B(0, 8 bits)
  io.responseIsPrefetch :=
    requests(head)(243 downto 242).asUInt === 1
  io.responseRequestId := requests(head)(31 downto 0).asUInt

  when(io.response.fire) {
    valid(head) := False
    complete(head) := False
    head := Mux(head === depth - 1, U(0, slotWidth bits), head + 1)
  }
  count := count + io.allocate.fire.asUInt - io.response.fire.asUInt

  io.occupancy := count
  io.duplicateResponses := duplicateCount
  io.invalidResponses := invalidCount
  io.tagMismatches := tagMismatchCount
}

case class MemoryFpgaPipelineIo(
    geometry: Geometry,
    queueDepth: Int,
    reorderDepth: Int
) extends Bundle {
  private val channelWidth =
    scala.math.max(1, log2Up(geometry.channels))
  private val rankWidth = scala.math.max(1, log2Up(geometry.ranks))
  private val bankWidth = scala.math.max(1, log2Up(geometry.banks))
  private val rowWidth = scala.math.max(1, log2Up(geometry.rows))
  private val columnWidth =
    scala.math.max(1, log2Up(geometry.columns))
  private val queueOccupancyWidth = log2Up(queueDepth + 1)
  private val reorderOccupancyWidth = log2Up(reorderDepth + 1)

  val runEpoch = in UInt (32 bits)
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
  val response = master Stream (Bits(256 bits))
  val queueOccupancy = out UInt (queueOccupancyWidth bits)
  val reorderOccupancy = out UInt (reorderOccupancyWidth bits)
  val queuePeakOccupancy = out UInt (queueOccupancyWidth bits)
  val queueCycle = out UInt (32 bits)
  val queueAcceptFire = out Bool ()
  val queueAcceptRequest = out Bits (256 bits)
  val queueAcceptIndex =
    out UInt (scala.math.max(1, log2Up(queueDepth)) bits)
  val queueAcceptPriority = out UInt (8 bits)
  val queueSelectFire = out Bool ()
  val queueSelectRequest = out Bits (256 bits)
  val queueSelectAcceptedCycle = out UInt (32 bits)
  val queueSelectedIndex =
    out UInt (scala.math.max(1, log2Up(queueDepth)) bits)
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
  val acceptedRequests = out UInt (32 bits)
  val acceptedPrefetches = out UInt (32 bits)
  val prefetchIdsExhausted = out Bool ()
  val issuedBursts = out UInt (32 bits)
  val completedRequests = out UInt (32 bits)
  val duplicateResponses = out UInt (32 bits)
  val invalidResponses = out UInt (32 bits)
  val tagMismatches = out UInt (32 bits)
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
}

abstract class MemoryFpgaPipelineBase(
    geometry: Geometry,
    queueDepth: Int,
    reorderDepth: Int
) extends Component {
  val io = MemoryFpgaPipelineIo(geometry, queueDepth, reorderDepth)
}

class MemoryFpgaPipeline(
    queueProvider: QueueProvider,
    mapperProvider: MapperProvider,
    prefetchProvider: PrefetchProvider,
    geometry: Geometry,
    queueDepth: Int = 8,
    reorderDepth: Int = 8,
    burstBytes: Int = 128,
    tileStrideBytes: BigInt = 128,
    addressLimit: BigInt = BigInt(1) << 64,
    prefetchIdStart: BigInt = 0
) extends MemoryFpgaPipelineBase(geometry, queueDepth, reorderDepth) {
  require(
    burstBytes == geometry.burstBytes,
    "internal burst bytes must match mapper geometry burst bytes"
  )
  require(
    prefetchIdStart >= 0 && prefetchIdStart < (BigInt(1) << 31),
    "prefetch ID start must fit the reserved 31-bit namespace"
  )
  private val channelWidth =
    scala.math.max(1, log2Up(geometry.channels))
  private val rankWidth = scala.math.max(1, log2Up(geometry.ranks))
  private val bankWidth = scala.math.max(1, log2Up(geometry.banks))
  private val rowWidth = scala.math.max(1, log2Up(geometry.rows))
  private val columnWidth =
    scala.math.max(1, log2Up(geometry.columns))
  private val queueOccupancyWidth = log2Up(queueDepth + 1)
  private val reorderOccupancyWidth = log2Up(reorderDepth + 1)

  val cycle = Reg(UInt(32 bits)) init (0)
  cycle := cycle + 1
  val accepted = Reg(UInt(32 bits)) init (0)
  val acceptedPrefetch = Reg(UInt(32 bits)) init (0)
  val issued = Reg(UInt(32 bits)) init (0)
  val completed = Reg(UInt(32 bits)) init (0)
  val queuePeak = Reg(UInt(queueOccupancyWidth bits)) init (0)
  val nextPrefetchId =
    Reg(UInt(31 bits)) init (U(prefetchIdStart, 31 bits))
  val prefetchIdsExhausted = Reg(Bool()) init (False)

  val queue = new QueuePolicyDut(queueProvider, queueDepth)
  val reorder = new ResponseReorder(reorderDepth, burstBytes)
  val burst = new BurstGenerator(burstBytes)
  val mapper = new InternalBurstMapper(mapperProvider, geometry)
  val prefetch = new PrefetchDut(
    prefetchProvider,
    tileStrideBytes,
    addressLimit
  )
  val prefetchQueue =
    StreamFifo(PrefetchCandidatePayload(), depth = 2)
  prefetchQueue.io.push << prefetch.io.candidate

  val prefetchRequest = Bits(256 bits)
  prefetchRequest := B(0, 256 bits)
  prefetchRequest(31 downto 0) :=
    (U(1, 1 bits) ## nextPrefetchId.asBits)
  prefetchRequest(63 downto 32) :=
    (U(1, 1 bits) ## nextPrefetchId.asBits)
  prefetchRequest(127 downto 64) :=
    prefetchQueue.io.pop.payload.addressBytes.asBits
  prefetchRequest(159 downto 128) :=
    prefetchQueue.io.pop.payload.lengthBytes.asBits
  prefetchRequest(191 downto 160) :=
    prefetchQueue.io.pop.payload.tileId.asBits
  prefetchRequest(207 downto 192) :=
    prefetchQueue.io.pop.payload.streamId.asBits
  prefetchRequest(223 downto 208) :=
    prefetchQueue.io.pop.payload.burstIndex.asBits
  prefetchRequest(239 downto 224) :=
    prefetchQueue.io.pop.payload.burstCount.asBits
  prefetchRequest(241 downto 240) :=
    prefetchQueue.io.pop.payload.operation.asBits
  prefetchRequest(243 downto 242) := B(1, 2 bits)
  prefetchRequest(247 downto 244) :=
    prefetchQueue.io.pop.payload.flags
  prefetchRequest(255 downto 248) := B(0, 8 bits)

  val externalIdIsDemandNamespace = !io.request.payload(31)
  val externalSelected =
    io.request.valid && externalIdIsDemandNamespace
  val prefetchSelected =
    prefetchQueue.io.pop.valid &&
      !prefetchIdsExhausted &&
      !externalSelected
  val ingressValid =
    prefetchSelected ||
      externalSelected
  val ingressPayload = Mux(
    prefetchSelected,
    prefetchRequest,
    io.request.payload
  )
  val ingressReady =
    queue.io.push.ready &&
      reorder.io.allocate.ready
  prefetchQueue.io.pop.ready :=
    Mux(
      prefetchIdsExhausted,
      True,
      !externalSelected && ingressReady
    )
  io.request.ready :=
    !prefetchSelected && ingressReady && externalIdIsDemandNamespace
  val acceptedPrefetchFire =
    prefetchSelected && ingressReady
  val acceptedExternalFire =
    externalSelected && ingressReady

  queue.io.now := cycle
  // Select only on an edge where the burst splitter can accept the request.
  // This keeps priority and age policies defined over the complete eligible
  // population at the recorded selection/fire edge.
  queue.io.outputEnable := burst.io.request.ready
  queue.io.push.valid := ingressValid && reorder.io.allocate.ready
  queue.io.push.payload.request := ingressPayload
  queue.io.push.payload.acceptedAt := cycle
  queue.io.push.payload.priority :=
    ingressPayload(223 downto 208).asUInt.resize(8)
  reorder.io.allocate.valid := ingressValid && queue.io.push.ready
  reorder.io.allocate.payload.request := ingressPayload
  reorder.io.allocate.payload.epoch := io.runEpoch

  burst.io.request.valid := queue.io.pop.valid
  burst.io.request.payload.request := queue.io.pop.payload.request
  burst.io.request.payload.epoch := io.runEpoch
  queue.io.pop.ready := burst.io.request.ready

  mapper.io.burst << burst.io.burst

  io.command.valid := mapper.io.command.valid
  io.command.payload := mapper.io.command.payload
  // Prefetch is advisory: a blocked observation may be suppressed, but it
  // must never backpressure an accepted demand request.
  prefetch.io.observe.valid :=
    acceptedExternalFire &&
      !prefetchIdsExhausted &&
      prefetch.io.observe.ready
  prefetch.io.observe.payload.request := io.request.payload
  prefetch.io.observe.payload.isPrefetch := False
  prefetch.io.observe.payload.memoryQueueOccupancy :=
    (
      queue.io.occupancy.resize(queueOccupancyWidth + 1) +
        queue.io.push.fire.asUInt -
        queue.io.pop.fire.asUInt
    ).resize(16)
  prefetch.io.observe.payload.memoryQueueDepth := U(queueDepth, 16 bits)
  mapper.io.command.ready := io.command.ready

  reorder.io.completion << io.completion
  val reorderedIsPrefetch = reorder.io.responseIsPrefetch
  io.response.valid :=
    reorder.io.response.valid && !reorderedIsPrefetch
  io.response.payload := reorder.io.response.payload
  reorder.io.response.ready :=
    Mux(reorderedIsPrefetch, True, io.response.ready)

  when(acceptedExternalFire) {
    accepted := accepted + 1
  }
  when(acceptedPrefetchFire) {
    acceptedPrefetch := acceptedPrefetch + 1
    when(nextPrefetchId === U((BigInt(1) << 31) - 1, 31 bits)) {
      prefetchIdsExhausted := True
    } otherwise {
      nextPrefetchId := nextPrefetchId + 1
    }
  }
  when(io.command.fire) {
    issued := issued + 1
  }
  when(io.response.fire) {
    completed := completed + 1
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
  io.prefetchCommandFire := False
  io.prefetchCommandOperation := 0
  io.prefetchCommandStreamId := 0
  io.prefetchCommandTileId := 0
  io.prefetchCommandAddressBytes := 0
  io.prefetchCommandLengthBytes := 0
  io.prefetchCommandLineIndex := 0
  io.prefetchCommandSlotId := 0
  io.prefetchCommandGeneration := 0
  io.prefetchCommandMemoryEdge := 0
  io.prefetchCommandDemandRequest := 0
  io.prefetchCommandEpoch := 0
  io.prefetchCommandDataTag := 0
  io.prefetchCommandIdExhausted := False
  io.prefetchCommandExternalDeduplicate := False
  io.prefetchCommandRequestId := 0
  io.prefetchResultValid := False
  io.prefetchResultOperation := 0
  io.prefetchResultAccepted := False
  io.prefetchResultDeduplicated := False
  io.prefetchResultNoSlot := False
  io.prefetchResultInvalid := False
  io.prefetchResultHit := False
  io.prefetchResultJoined := False
  io.prefetchResultMiss := False
  io.prefetchResultUseful := False
  io.prefetchResultIdExhausted := False
  io.prefetchResultDrainViolation := False
  io.prefetchResultWastedLines := 0
  io.prefetchResultSlotId := 0
  io.prefetchResultGeneration := 0
  io.prefetchResultDemandRequest := 0
  io.prefetchResultEpoch := 0
  io.prefetchResultDataTag := 0
  io.acceptedRequests := accepted
  io.acceptedPrefetches := acceptedPrefetch
  io.prefetchIdsExhausted := prefetchIdsExhausted
  io.issuedBursts := issued
  io.completedRequests := completed
  io.duplicateResponses := reorder.io.duplicateResponses
  io.invalidResponses := reorder.io.invalidResponses
  io.tagMismatches := reorder.io.tagMismatches
  io.prefetchUseful := 0
  io.prefetchWasted := 0
  io.prefetchDeduplicated := 0
  io.prefetchNoSlot := 0
  io.prefetchIdExhausted := 0
  io.prefetchPeakTiles := 0
  io.prefetchErrors := 0
  io.prefetchActiveTiles := 0
  io.prefetchInFlightLines := 0
  io.prefetchValidLines := 0
  io.prefetchWaiterLines := 0
  io.prefetchDrainDone := io.prefetchDrain
}
