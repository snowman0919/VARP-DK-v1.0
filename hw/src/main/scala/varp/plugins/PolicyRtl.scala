package varp.plugins

import spinal.core._
import spinal.lib._

case class QueuePayload() extends Bundle {
  val request = Bits(256 bits)
  val acceptedAt = UInt(32 bits)
  val priority = UInt(8 bits)
}

class QueuePolicyDut(provider: QueueProvider, depth: Int = 4)
    extends Component {
  require(depth >= 2, "queue depth must be at least two")
  private val indexWidth = log2Up(depth)
  private val occupancyWidth = log2Up(depth + 1)

  val io = new Bundle {
    val now = in UInt (32 bits)
    val outputEnable = in Bool ()
    val push = slave Stream (QueuePayload())
    val pop = master Stream (QueuePayload())
    val occupancy = out UInt (occupancyWidth bits)
    val selectedAge = out UInt (32 bits)
    val selectedIndex = out UInt (indexWidth bits)
    val pushIndex = out UInt (indexWidth bits)
    val eligibleCount = out UInt (occupancyWidth bits)
    val policyId = out UInt (2 bits)
  }

  val count = Reg(UInt(occupancyWidth bits)) init (0)
  val requests = Vec(Reg(Bits(256 bits)) init (0), depth)
  val acceptedAts = Vec(Reg(UInt(32 bits)) init (0), depth)
  val priorities = Vec(Reg(UInt(8 bits)) init (0), depth)

  var selectedExpr = U(0, indexWidth bits)
  if (provider.rtlMode != 0) {
    for (candidate <- 1 until depth) {
      val candidateValid = U(candidate, occupancyWidth bits) < count
      val selectedAccepted = acceptedAts(selectedExpr)
      val candidateOlder = acceptedAts(candidate) < selectedAccepted
      val sameAge =
        acceptedAts(candidate) === selectedAccepted
      val candidateId = requests(candidate)(31 downto 0).asUInt
      val selectedId = requests(selectedExpr)(31 downto 0).asUInt
      val lowerId = candidateId < selectedId
      val ageBetter = candidateOlder || (sameAge && lowerId)
      val priorityBetter =
        priorities(candidate) > priorities(selectedExpr) ||
          (priorities(candidate) === priorities(selectedExpr) && ageBetter)
      val better =
        if (provider.rtlMode == 2) priorityBetter else ageBetter
      selectedExpr = Mux(
        candidateValid && better,
        U(candidate, indexWidth bits),
        selectedExpr
      )
    }
  }
  val locked = Reg(Bool()) init (False)
  val lockedIndex = Reg(UInt(indexWidth bits)) init (0)
  val selected = Mux(locked, lockedIndex, selectedExpr)

  io.pop.valid := count =/= 0 && io.outputEnable
  io.pop.payload.request := requests(selected)
  io.pop.payload.acceptedAt := acceptedAts(selected)
  io.pop.payload.priority := priorities(selected)
  io.selectedAge := io.now - acceptedAts(selected)
  io.selectedIndex := selected
  io.pushIndex := (count - io.pop.fire.asUInt).resize(indexWidth)
  io.eligibleCount := count
  io.policyId := U(provider.rtlMode, 2 bits)

  val popFire = io.pop.fire
  val pushFire = io.push.fire
  io.push.ready := (count =/= depth) || popFire

  when(io.pop.valid && !io.pop.ready && !locked) {
    locked := True
    lockedIndex := selectedExpr
  }
  when(popFire) {
    locked := False
  }

  when(popFire) {
    for (index <- 0 until depth - 1) {
      when(
        U(index, indexWidth bits) >= selected &&
          U(index + 1, occupancyWidth bits) < count
      ) {
        requests(index) := requests(index + 1)
        acceptedAts(index) := acceptedAts(index + 1)
        priorities(index) := priorities(index + 1)
      }
    }
  }

  when(pushFire) {
    val insertIndex = (count - popFire.asUInt).resize(indexWidth)
    requests(insertIndex) := io.push.payload.request
    acceptedAts(insertIndex) := io.push.payload.acceptedAt
    priorities(insertIndex) := io.push.payload.priority
  }

  count := count + pushFire.asUInt - popFire.asUInt
  io.occupancy := count
}

case class MappingResult(
    channelWidth: Int,
    rankWidth: Int,
    bankWidth: Int,
    rowWidth: Int,
    columnWidth: Int
) extends Bundle {
  val request = Bits(256 bits)
  val channel = UInt(channelWidth bits)
  val rank = UInt(rankWidth bits)
  val bank = UInt(bankWidth bits)
  val row = UInt(rowWidth bits)
  val column = UInt(columnWidth bits)
}

class MapperDut(provider: MapperProvider, geometry: Geometry)
    extends Component {
  private val channelWidth = scala.math.max(1, log2Up(geometry.channels))
  private val rankWidth = scala.math.max(1, log2Up(geometry.ranks))
  private val bankWidth = scala.math.max(1, log2Up(geometry.banks))
  private val rowWidth = scala.math.max(1, log2Up(geometry.rows))
  private val columnWidth = scala.math.max(1, log2Up(geometry.columns))
  val io = new Bundle {
    val request = slave Stream (Bits(256 bits))
    val mapped = master Stream (
      MappingResult(
        channelWidth,
        rankWidth,
        bankWidth,
        rowWidth,
        columnWidth
      )
    )
  }

  val addressBytes = io.request.payload(127 downto 64).asUInt
  val burst = addressBytes / geometry.burstBytes
  val coordinateIndex = provider.rtlCoordinateIndex(burst, geometry)
  val column = coordinateIndex % geometry.columns
  val afterColumn = coordinateIndex / geometry.columns
  val bank = afterColumn % geometry.banks
  val afterBank = afterColumn / geometry.banks
  val rank = afterBank % geometry.ranks
  val row = (afterBank / geometry.ranks) % geometry.rows
  io.mapped.valid := io.request.valid
  io.request.ready := io.mapped.ready
  io.mapped.payload.request := io.request.payload
  io.mapped.payload.channel :=
    provider
      .rtlChannelForRequest(burst, geometry, io.request.payload)
      .resize(channelWidth)
  io.mapped.payload.rank := rank.resize(rankWidth)
  io.mapped.payload.bank := bank.resize(bankWidth)
  io.mapped.payload.row := row.resize(rowWidth)
  io.mapped.payload.column := column.resize(columnWidth)
}

case class PrefetchObservation() extends Bundle {
  val request = Bits(256 bits)
  val isPrefetch = Bool()
  val memoryQueueOccupancy = UInt(16 bits)
  val memoryQueueDepth = UInt(16 bits)
}

case class PrefetchCandidatePayload() extends Bundle {
  val addressBytes = UInt(64 bits)
  val lengthBytes = UInt(32 bits)
  val tileId = UInt(32 bits)
  val streamId = UInt(16 bits)
  val burstIndex = UInt(16 bits)
  val burstCount = UInt(16 bits)
  val operation = UInt(2 bits)
  val flags = Bits(4 bits)
}

class PrefetchDut(
    provider: PrefetchProvider,
    tileStrideBytes: BigInt = 128,
    addressLimit: BigInt = BigInt(1) << 64
) extends Component {
  require(tileStrideBytes > 0, "tile stride must be positive")
  require(addressLimit > 0 && addressLimit <= (BigInt(1) << 64))

  val io = new Bundle {
    val observe = slave Stream (PrefetchObservation())
    val candidate = master Stream (PrefetchCandidatePayload())
  }

  val pending = Reg(Bool()) init (False)
  val pendingAddress = Reg(UInt(64 bits)) init (0)
  val pendingLength = Reg(UInt(32 bits)) init (0)
  val pendingTile = Reg(UInt(32 bits)) init (0)
  val pendingStream = Reg(UInt(16 bits)) init (0)
  val pendingBurstIndex = Reg(UInt(16 bits)) init (0)
  val pendingBurstCount = Reg(UInt(16 bits)) init (1)
  val pendingOperation = Reg(UInt(2 bits)) init (0)
  val pendingFlags = Reg(Bits(4 bits)) init (0)
  val lastValid = Reg(Bool()) init (False)
  val lastAddress = Reg(UInt(64 bits)) init (0)
  val lastLength = Reg(UInt(32 bits)) init (0)

  io.candidate.valid := pending
  io.candidate.payload.addressBytes := pendingAddress
  io.candidate.payload.lengthBytes := pendingLength
  io.candidate.payload.tileId := pendingTile
  io.candidate.payload.streamId := pendingStream
  io.candidate.payload.burstIndex := pendingBurstIndex
  io.candidate.payload.burstCount := pendingBurstCount
  io.candidate.payload.operation := pendingOperation
  io.candidate.payload.flags := pendingFlags

  val canReplace = !pending || io.candidate.ready
  io.observe.ready := canReplace
  val observedAddress =
    io.observe.payload.request(127 downto 64).asUInt
  val observedLength =
    io.observe.payload.request(159 downto 128).asUInt
  val observedTile =
    io.observe.payload.request(191 downto 160).asUInt
  val observedStream =
    io.observe.payload.request(207 downto 192).asUInt
  val observedBurstIndex =
    io.observe.payload.request(223 downto 208).asUInt
  val observedBurstCount =
    io.observe.payload.request(239 downto 224).asUInt
  val observedOperation =
    io.observe.payload.request(241 downto 240).asUInt
  val observedFlags =
    io.observe.payload.request(247 downto 244)
  val distanceBytes = tileStrideBytes * provider.rtlDistance
  val nextAddressWide =
    observedAddress.resize(65) + U(distanceBytes, 65 bits)
  val endAddressWide =
    nextAddressWide + observedLength.resize(65)
  val duplicate =
    lastValid &&
      lastAddress === nextAddressWide.resize(64) &&
      lastLength === observedLength
  val eligible =
    Bool(provider.rtlEnabled) &&
      !io.observe.payload.isPrefetch &&
      endAddressWide <= U(addressLimit, 65 bits) &&
      (
        !Bool(provider.rtlAdaptiveThreshold) ||
          (
            io.observe.payload.memoryQueueOccupancy.resize(17) * 2 <=
              io.observe.payload.memoryQueueDepth.resize(17)
          )
      ) &&
      !duplicate

  when(io.candidate.fire) {
    pending := False
    lastValid := True
    lastAddress := pendingAddress
    lastLength := pendingLength
  }

  when(io.observe.fire && eligible) {
    pending := True
    pendingAddress := nextAddressWide.resize(64)
    pendingLength := observedLength
    pendingTile := observedTile + provider.rtlDistance
    pendingStream := observedStream
    pendingBurstIndex := observedBurstIndex
    pendingBurstCount := observedBurstCount
    pendingOperation := observedOperation
    pendingFlags := observedFlags
  }
}
