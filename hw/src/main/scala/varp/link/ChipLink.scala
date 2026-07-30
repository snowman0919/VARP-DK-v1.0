package varp.link

import spinal.core._
import spinal.lib._
import varp.memory._
import varp.plugins._

object ChipLinkMath {
  def errorSelected(
      epoch: UInt,
      ordinal: UInt,
      errorSeed: BigInt,
      errorRatePpm: Int,
      responseDirection: Boolean
  ): Bool = {
    require(errorSeed >= 0 && errorSeed < (BigInt(1) << 53))
    require(errorRatePpm >= 0 && errorRatePpm <= 1000000)
    val seedFold =
      (errorSeed & 0xffffffffL) ^ ((errorSeed >> 32) & 0xffffffffL)
    val direction =
      if (responseDirection) BigInt("85ebca6b", 16)
      else BigInt("9e3779b9", 16)
    val x0 =
      epoch ^ ordinal ^ U(seedFold ^ direction, 32 bits)
    val x1Input = x0 ^ (x0 >> 16).resize(32)
    val x1 =
      (x1Input.resize(64) * U(BigInt("7feb352d", 16), 64 bits))
        .resize(32)
    val x2Input = x1 ^ (x1 >> 15).resize(32)
    val x2 =
      (x2Input.resize(64) * U(BigInt("846ca68b", 16), 64 bits))
        .resize(32)
    val hash = x2 ^ (x2 >> 16).resize(32)
    if (errorRatePpm == 0) {
      False
    } else if (errorRatePpm == 1000000) {
      True
    } else {
      (hash % 1000000) < errorRatePpm
    }
  }

  def paddedWireBytes(
      payloadBytes: UInt,
      headerBytes: Int,
      crcBytes: Int,
      widthBits: Int
  ): UInt = {
    val beatBytes = widthBits / 8
    val unpadded =
      payloadBytes.resize(33) + headerBytes + 32 + crcBytes
    (((unpadded + beatBytes - 1) / beatBytes) * beatBytes).resize(32)
  }

  def canonicalCrcResponse(
      request: LinkPacket,
      responseCrcBad: Bool,
      responseWireBytes: UInt
  ): LinkPacket = {
    val response = LinkPacket()
    response.record := 0
    response.record(31 downto 0) := request.record(31 downto 0)
    response.record(63 downto 32) := request.record(63 downto 32)
    response.record(127 downto 64) := request.record(127 downto 64)
    response.record(159 downto 128) := request.record(159 downto 128)
    response.record(235 downto 232) := B(3, 4 bits)
    response.record(247 downto 240) := B(2, 8 bits)
    response.epoch := request.epoch
    response.transportOrdinal := request.transportOrdinal
    response.payloadBytes := 0
    response.crcBad := responseCrcBad
    response.wireBytes := responseWireBytes
    response
  }
}

case class LinkPacket() extends Bundle {
  val record = Bits(256 bits)
  val epoch = UInt(32 bits)
  val transportOrdinal = UInt(32 bits)
  val payloadBytes = UInt(32 bits)
  val crcBad = Bool()
  val wireBytes = UInt(32 bits)
}

case class TimedLinkPacket() extends Bundle {
  val packet = LinkPacket()
  val dueCycle = UInt(64 bits)
}

case class LinkDelivery(linkCount: Int) extends Bundle {
  private val linkWidth = scala.math.max(1, log2Up(linkCount))
  val packet = LinkPacket()
  val linkId = UInt(linkWidth bits)
}

class MainLinkRequester(
    widthBits: Int,
    headerBytes: Int,
    crcBytes: Int,
    errorRatePpm: Int,
    errorSeed: BigInt,
    ordinalStart: BigInt = 0,
    resetOrdinalOnEpoch: Boolean = false
) extends Component {
  require(Set(32, 64, 128, 256).contains(widthBits))
  require(headerBytes >= 8)
  require(Set(0, 4).contains(crcBytes))
  require(errorRatePpm >= 0 && errorRatePpm <= 1000000)
  require(crcBytes != 0 || errorRatePpm == 0)
  require(ordinalStart >= 0 && ordinalStart <= 0xffffffffL)

  val io = new Bundle {
    val currentEpoch = in UInt (32 bits)
    val request = slave Stream (Bits(256 bits))
    val packet = master Stream (LinkPacket())
    val reservation = master Stream (LinkPacket())
    val nextOrdinal = out UInt (32 bits)
    val ordinalExhausted = out Bool ()
    val epochTransition = out Bool ()
    val acceptedRequests = out UInt (32 bits)
    val linkWaitMainCycles = out UInt (64 bits)
  }

  val ordinal = Reg(UInt(32 bits)) init (ordinalStart)
  val ordinalEpoch = Reg(UInt(32 bits)) init (0)
  val exhausted = Reg(Bool()) init (False)
  val accepted = Reg(UInt(32 bits)) init (0)
  val waitCycles = Reg(UInt(64 bits)) init (0)
  val operation = io.request.payload(241 downto 240).asUInt
  val trafficClass = io.request.payload(243 downto 242).asUInt
  val forceError = io.request.payload(246)
  val supported =
    trafficClass === 0 && (operation === 0 || operation === 2)
  val injectLegal = if (crcBytes == 4) True else !forceError
  val epochChanging =
    if (resetOrdinalOnEpoch) io.currentEpoch =/= ordinalEpoch
    else False
  val canOffer =
    supported && injectLegal && !exhausted && !epochChanging

  when(epochChanging) {
    ordinalEpoch := io.currentEpoch
    ordinal := U(ordinalStart, 32 bits)
    exhausted := False
  }

  val packet = LinkPacket()
  packet.record := io.request.payload
  packet.epoch := io.currentEpoch
  packet.transportOrdinal := ordinal
  packet.payloadBytes := 0
  packet.crcBad :=
    (if (crcBytes == 4) {
       forceError ||
         ChipLinkMath.errorSelected(
           io.currentEpoch,
           ordinal,
           errorSeed,
           errorRatePpm,
           responseDirection = false
         )
     } else {
       False
     })
  packet.wireBytes :=
    ChipLinkMath.paddedWireBytes(
      U(0, 32 bits),
      headerBytes,
      crcBytes,
      widthBits
    )

  io.packet.valid :=
    io.request.valid && canOffer && io.reservation.ready
  io.reservation.valid :=
    io.request.valid && canOffer && io.packet.ready
  io.packet.payload := packet
  io.reservation.payload := packet
  io.request.ready :=
    canOffer && io.packet.ready && io.reservation.ready

  when(io.request.valid) {
    assert(supported)
    assert(injectLegal)
  }
  when(io.request.fire) {
    accepted := accepted + 1
    when(ordinal === U(0xffffffffL, 32 bits)) {
      exhausted := True
    } otherwise {
      ordinal := ordinal + 1
    }
  }
  when(io.request.valid && !io.request.ready) {
    waitCycles := waitCycles + 1
  }

  io.nextOrdinal := ordinal
  io.ordinalExhausted := exhausted
  io.epochTransition := epochChanging
  io.acceptedRequests := accepted
  io.linkWaitMainCycles := waitCycles
}

class PacketCreditLink(
    linkCount: Int,
    widthBits: Int,
    fixedLatencyCycles: Int,
    fifoDepth: Int,
    creditDepth: Int,
    creditReturnCycles: Int,
    laneFromOrdinal: Boolean = false
) extends Component {
  require(Set(1, 2, 4).contains(linkCount))
  require(Set(32, 64, 128, 256).contains(widthBits))
  require(fixedLatencyCycles >= 0)
  require(fifoDepth >= 1)
  require(creditDepth >= 1 && creditDepth <= fifoDepth)
  require(creditReturnCycles >= 0)

  private val beatBytes = widthBits / 8
  private val maxPacketBytes = 8 + 32 + 4096 + 4 + beatBytes - 1
  private val maxBeats = maxPacketBytes / beatBytes
  private val beatCountWidth = scala.math.max(1, log2Up(maxBeats + 1))
  private val linkWidth = scala.math.max(1, log2Up(linkCount))
  private val creditWidth = log2Up(creditDepth + 1)
  private val receiverOccupancyWidth = log2Up(fifoDepth + 1)

  val io = new Bundle {
    val packetIn = slave Stream (LinkPacket())
    val packetOut = master Stream (LinkDelivery(linkCount))
    val credits = out Vec (UInt(creditWidth bits), linkCount)
    val busyBeats = out Vec (UInt(64 bits), linkCount)
    val wireBytes = out Vec (UInt(64 bits), linkCount)
    val creditStallCycles = out Vec (UInt(64 bits), linkCount)
    val rxFifoStallCycles = out Vec (UInt(64 bits), linkCount)
    val txBeatValid = out Vec (Bool(), linkCount)
    val txBeatPacket = out Vec (LinkPacket(), linkCount)
    val txBeatIndex = out Vec (UInt(32 bits), linkCount)
    val rxPacketValid = out Vec (Bool(), linkCount)
    val rxPacket = out Vec (LinkPacket(), linkCount)
    val rxDequeueValid = out Vec (Bool(), linkCount)
    val rxDequeuePacket = out Vec (LinkPacket(), linkCount)
    val rxFifoOccupancy =
      out Vec (UInt(receiverOccupancyWidth bits), linkCount)
    val creditDebitValid = out Vec (Bool(), linkCount)
    val creditDebitPacket = out Vec (LinkPacket(), linkCount)
    val creditReturnValid = out Vec (Bool(), linkCount)
    val creditReturnPacket = out Vec (LinkPacket(), linkCount)
    val linkCycles = out UInt (64 bits)
  }

  val cycle = Reg(UInt(64 bits)) init (0)
  cycle := cycle + 1
  val resetInactive = !ClockDomain.current.isResetActive

  val roundRobin = Reg(UInt(linkWidth bits)) init (0)
  val serializerBusy = Vec(Reg(Bool()) init (False), linkCount)
  val serializerPacket =
    Vec(Reg(LinkPacket()) init (LinkPacket().getZero), linkCount)
  val beatsRemaining =
    Vec(Reg(UInt(beatCountWidth bits)) init (0), linkCount)
  val beatIndices =
    Vec(Reg(UInt(32 bits)) init (0), linkCount)
  val busyBeatCounts = Vec(Reg(UInt(64 bits)) init (0), linkCount)
  val wireByteCounts = Vec(Reg(UInt(64 bits)) init (0), linkCount)
  val creditStallCounts =
    Vec(Reg(UInt(64 bits)) init (0), linkCount)
  val rxFifoStallCounts =
    Vec(Reg(UInt(64 bits)) init (0), linkCount)
  val creditCounts = Vec(
    Reg(UInt(creditWidth bits)) init (creditDepth),
    linkCount
  )

  val latencyFifos =
    Array.fill(linkCount)(StreamFifo(TimedLinkPacket(), creditDepth))
  val receiverFifos =
    Array.fill(linkCount)(StreamFifo(LinkPacket(), fifoDepth))
  val returnFifos =
    Array.fill(linkCount)(StreamFifo(TimedLinkPacket(), creditDepth))

  val available = Bits(linkCount bits)
  for (lane <- 0 until linkCount) {
    available(lane) :=
      !serializerBusy(lane) && creditCounts(lane) =/= 0
  }

  val selectedOH = Bits(linkCount bits)
  selectedOH := 0
  if (laneFromOrdinal) {
    if (linkCount == 1) {
      selectedOH(0) := available(0)
    } else {
      val ordinalLane =
        io.packetIn.payload.transportOrdinal(linkWidth - 1 downto 0)
      for (lane <- 0 until linkCount) {
        when(ordinalLane === lane && available(lane)) {
          selectedOH(lane) := True
        }
      }
    }
  } else {
    for (start <- 0 until linkCount) {
      when(roundRobin === start) {
        var earlierAvailable: Bool = False
        for (offset <- 0 until linkCount) {
          val lane = (start + offset) % linkCount
          when(!earlierAvailable && available(lane)) {
            selectedOH(lane) := True
          }
          earlierAvailable = earlierAvailable || available(lane)
        }
      }
    }
  }
  val selected = OHToUInt(selectedOH).resize(linkWidth)
  io.packetIn.ready := selectedOH.orR

  val roundedBeatCount =
    (
      io.packetIn.payload.wireBytes.resize(33) + (beatBytes - 1)
    ) / beatBytes

  when(io.packetIn.fire) {
    when(resetInactive) {
      assert(io.packetIn.payload.wireBytes =/= 0)
    }
    if (linkCount == 1) {
      serializerBusy(0) := True
      serializerPacket(0) := io.packetIn.payload
      beatsRemaining(0) := roundedBeatCount.resize(beatCountWidth)
      beatIndices(0) := U(0, 32 bits)
      roundRobin := 0
    } else {
      serializerBusy(selected) := True
      serializerPacket(selected) := io.packetIn.payload
      beatsRemaining(selected) := roundedBeatCount.resize(beatCountWidth)
      beatIndices(selected) := U(0, 32 bits)
      roundRobin := Mux(
        selected === linkCount - 1,
        U(0, linkWidth bits),
        selected + 1
      )
    }
  }

  val arbiter =
    StreamArbiterFactory.roundRobin.transactionLock
      .build(LinkPacket(), linkCount)

  for (lane <- 0 until linkCount) {
    val latency = latencyFifos(lane)
    val receiver = receiverFifos(lane)
    val returned = returnFifos(lane)
    val debit = io.packetIn.fire && selectedOH(lane)
    val finalBeat = serializerBusy(lane) && beatsRemaining(lane) === 1

    io.txBeatValid(lane) := serializerBusy(lane)
    io.txBeatPacket(lane) := serializerPacket(lane)
    io.txBeatIndex(lane) := beatIndices(lane)
    io.rxPacketValid(lane) := receiver.io.push.fire
    io.rxPacket(lane) := receiver.io.push.payload
    io.rxDequeueValid(lane) := receiver.io.pop.fire
    io.rxDequeuePacket(lane) := receiver.io.pop.payload
    io.rxFifoOccupancy(lane) := receiver.io.occupancy
    io.creditDebitValid(lane) := debit
    io.creditDebitPacket(lane) := io.packetIn.payload
    io.creditReturnValid(lane) := returned.io.pop.fire
    io.creditReturnPacket(lane) := returned.io.pop.payload.packet

    latency.io.push.valid := finalBeat
    latency.io.push.payload.packet := serializerPacket(lane)
    // The receiver FIFO registers the transfer on the following edge, which
    // supplies the contract's final +1 visibility cycle.
    latency.io.push.payload.dueCycle :=
      cycle + fixedLatencyCycles

    when(serializerBusy(lane)) {
      when(resetInactive) {
        assert(beatsRemaining(lane) =/= 0)
      }
      when(finalBeat) {
        when(resetInactive) {
          assert(latency.io.push.ready)
        }
        when(latency.io.push.ready) {
          serializerBusy(lane) := False
          beatsRemaining(lane) := 0
        }
      } otherwise {
        beatsRemaining(lane) := beatsRemaining(lane) - 1
      }
      beatIndices(lane) := beatIndices(lane) + 1
      busyBeatCounts(lane) := busyBeatCounts(lane) + 1
      wireByteCounts(lane) := wireByteCounts(lane) + beatBytes
    }

    val propagationDue =
      latency.io.pop.valid && cycle >= latency.io.pop.payload.dueCycle
    receiver.io.push.valid := propagationDue
    receiver.io.push.payload := latency.io.pop.payload.packet
    latency.io.pop.ready := propagationDue && receiver.io.push.ready
    when(propagationDue && !receiver.io.push.ready) {
      rxFifoStallCounts(lane) := rxFifoStallCounts(lane) + 1
    }

    arbiter.io.inputs(lane) << receiver.io.pop

    returned.io.push.valid := receiver.io.pop.fire
    // The registered return FIFO contributes the contract's final +1 edge.
    returned.io.push.payload.packet := receiver.io.pop.payload
    returned.io.push.payload.dueCycle := cycle + creditReturnCycles
    when(receiver.io.pop.fire && resetInactive) {
      assert(returned.io.push.ready)
    }
    returned.io.pop.ready :=
      returned.io.pop.valid && cycle >= returned.io.pop.payload.dueCycle
    val creditReturn = returned.io.pop.fire

    creditCounts(lane) :=
      creditCounts(lane) + creditReturn.asUInt - debit.asUInt
    when(resetInactive) {
      assert(creditCounts(lane) <= creditDepth)
    }

    val noLaneAvailable = !available.orR
    when(
      io.packetIn.valid &&
        noLaneAvailable &&
        !serializerBusy(lane) &&
        creditCounts(lane) === 0
    ) {
      creditStallCounts(lane) := creditStallCounts(lane) + 1
    }

    io.credits(lane) := creditCounts(lane)
    io.busyBeats(lane) := busyBeatCounts(lane)
    io.wireBytes(lane) := wireByteCounts(lane)
    io.creditStallCycles(lane) := creditStallCounts(lane)
    io.rxFifoStallCycles(lane) := rxFifoStallCounts(lane)
  }

  io.packetOut.valid := arbiter.io.output.valid
  io.packetOut.payload.packet := arbiter.io.output.payload
  io.packetOut.payload.linkId := arbiter.io.chosen.resize(linkWidth)
  arbiter.io.output.ready := io.packetOut.ready
  io.linkCycles := cycle
}

class G05CdcTransport(
    linkCount: Int,
    widthBits: Int,
    fixedLatencyCycles: Int,
    fifoDepth: Int,
    creditDepth: Int,
    creditReturnCycles: Int,
    cdcDepth: Int,
    mainClock: ClockDomain,
    linkClock: ClockDomain,
    memoryClock: ClockDomain,
    laneFromOrdinal: Boolean = false
) extends Component {
  require(cdcDepth >= 2 && isPow2(cdcDepth))
  private val creditWidth = log2Up(creditDepth + 1)
  private val receiverOccupancyWidth = log2Up(fifoDepth + 1)

  val io = new Bundle {
    val mainRequest = slave Stream (LinkPacket())
    val memoryRequest = master Stream (LinkPacket())
    val memoryResponse = slave Stream (LinkPacket())
    val mainResponse = master Stream (LinkPacket())
    val requestCredits = out Vec (UInt(creditWidth bits), linkCount)
    val responseCredits = out Vec (UInt(creditWidth bits), linkCount)
    val requestBusyBeats = out Vec (UInt(64 bits), linkCount)
    val responseBusyBeats = out Vec (UInt(64 bits), linkCount)
    val requestWireBytes = out Vec (UInt(64 bits), linkCount)
    val responseWireBytes = out Vec (UInt(64 bits), linkCount)
    val requestCreditStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val responseCreditStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val requestRxFifoStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val responseRxFifoStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val requestTxBeatValid = out Vec (Bool(), linkCount)
    val requestTxBeatPacket = out Vec (LinkPacket(), linkCount)
    val requestTxBeatIndex = out Vec (UInt(32 bits), linkCount)
    val responseTxBeatValid = out Vec (Bool(), linkCount)
    val responseTxBeatPacket = out Vec (LinkPacket(), linkCount)
    val responseTxBeatIndex = out Vec (UInt(32 bits), linkCount)
    val requestRxPacketValid = out Vec (Bool(), linkCount)
    val requestRxPacket = out Vec (LinkPacket(), linkCount)
    val responseRxPacketValid = out Vec (Bool(), linkCount)
    val responseRxPacket = out Vec (LinkPacket(), linkCount)
    val requestRxDequeueValid = out Vec (Bool(), linkCount)
    val requestRxDequeuePacket = out Vec (LinkPacket(), linkCount)
    val responseRxDequeueValid = out Vec (Bool(), linkCount)
    val responseRxDequeuePacket = out Vec (LinkPacket(), linkCount)
    val requestRxFifoOccupancy =
      out Vec (UInt(receiverOccupancyWidth bits), linkCount)
    val responseRxFifoOccupancy =
      out Vec (UInt(receiverOccupancyWidth bits), linkCount)
    val requestCreditDebitValid = out Vec (Bool(), linkCount)
    val requestCreditDebitPacket = out Vec (LinkPacket(), linkCount)
    val responseCreditDebitValid = out Vec (Bool(), linkCount)
    val responseCreditDebitPacket = out Vec (LinkPacket(), linkCount)
    val requestCreditReturnValid = out Vec (Bool(), linkCount)
    val requestCreditReturnPacket = out Vec (LinkPacket(), linkCount)
    val responseCreditReturnValid = out Vec (Bool(), linkCount)
    val responseCreditReturnPacket = out Vec (LinkPacket(), linkCount)
    val linkCycles = out UInt (64 bits)
    val cdcFifosEmpty = out Bool ()
  }

  val mainToLink =
    StreamFifoCC(LinkPacket(), cdcDepth, mainClock, linkClock)
  val linkToMemory =
    StreamFifoCC(LinkPacket(), cdcDepth, linkClock, memoryClock)
  val memoryToLink =
    StreamFifoCC(LinkPacket(), cdcDepth, memoryClock, linkClock)
  val linkToMain =
    StreamFifoCC(LinkPacket(), cdcDepth, linkClock, mainClock)

  mainToLink.io.push << io.mainRequest
  io.memoryRequest << linkToMemory.io.pop
  memoryToLink.io.push << io.memoryResponse
  io.mainResponse << linkToMain.io.pop

  val linkArea = new ClockingArea(linkClock) {
    val request = new PacketCreditLink(
      linkCount,
      widthBits,
      fixedLatencyCycles,
      fifoDepth,
      creditDepth,
      creditReturnCycles,
      laneFromOrdinal
    )
    val response = new PacketCreditLink(
      linkCount,
      widthBits,
      fixedLatencyCycles,
      fifoDepth,
      creditDepth,
      creditReturnCycles,
      laneFromOrdinal
    )

    request.io.packetIn << mainToLink.io.pop
    linkToMemory.io.push.valid := request.io.packetOut.valid
    linkToMemory.io.push.payload := request.io.packetOut.payload.packet
    request.io.packetOut.ready := linkToMemory.io.push.ready

    response.io.packetIn << memoryToLink.io.pop
    linkToMain.io.push.valid := response.io.packetOut.valid
    linkToMain.io.push.payload := response.io.packetOut.payload.packet
    response.io.packetOut.ready := linkToMain.io.push.ready
  }

  for (lane <- 0 until linkCount) {
    io.requestCredits(lane) := linkArea.request.io.credits(lane)
    io.responseCredits(lane) := linkArea.response.io.credits(lane)
    io.requestBusyBeats(lane) :=
      linkArea.request.io.busyBeats(lane)
    io.responseBusyBeats(lane) :=
      linkArea.response.io.busyBeats(lane)
    io.requestWireBytes(lane) :=
      linkArea.request.io.wireBytes(lane)
    io.responseWireBytes(lane) :=
      linkArea.response.io.wireBytes(lane)
    io.requestCreditStallCycles(lane) :=
      linkArea.request.io.creditStallCycles(lane)
    io.responseCreditStallCycles(lane) :=
      linkArea.response.io.creditStallCycles(lane)
    io.requestRxFifoStallCycles(lane) :=
      linkArea.request.io.rxFifoStallCycles(lane)
    io.responseRxFifoStallCycles(lane) :=
      linkArea.response.io.rxFifoStallCycles(lane)
    io.requestTxBeatValid(lane) :=
      linkArea.request.io.txBeatValid(lane)
    io.requestTxBeatPacket(lane) :=
      linkArea.request.io.txBeatPacket(lane)
    io.requestTxBeatIndex(lane) :=
      linkArea.request.io.txBeatIndex(lane)
    io.responseTxBeatValid(lane) :=
      linkArea.response.io.txBeatValid(lane)
    io.responseTxBeatPacket(lane) :=
      linkArea.response.io.txBeatPacket(lane)
    io.responseTxBeatIndex(lane) :=
      linkArea.response.io.txBeatIndex(lane)
    io.requestRxPacketValid(lane) :=
      linkArea.request.io.rxPacketValid(lane)
    io.requestRxPacket(lane) :=
      linkArea.request.io.rxPacket(lane)
    io.responseRxPacketValid(lane) :=
      linkArea.response.io.rxPacketValid(lane)
    io.responseRxPacket(lane) :=
      linkArea.response.io.rxPacket(lane)
    io.requestRxDequeueValid(lane) :=
      linkArea.request.io.rxDequeueValid(lane)
    io.requestRxDequeuePacket(lane) :=
      linkArea.request.io.rxDequeuePacket(lane)
    io.responseRxDequeueValid(lane) :=
      linkArea.response.io.rxDequeueValid(lane)
    io.responseRxDequeuePacket(lane) :=
      linkArea.response.io.rxDequeuePacket(lane)
    io.requestRxFifoOccupancy(lane) :=
      linkArea.request.io.rxFifoOccupancy(lane)
    io.responseRxFifoOccupancy(lane) :=
      linkArea.response.io.rxFifoOccupancy(lane)
    io.requestCreditDebitValid(lane) :=
      linkArea.request.io.creditDebitValid(lane)
    io.requestCreditDebitPacket(lane) :=
      linkArea.request.io.creditDebitPacket(lane)
    io.responseCreditDebitValid(lane) :=
      linkArea.response.io.creditDebitValid(lane)
    io.responseCreditDebitPacket(lane) :=
      linkArea.response.io.creditDebitPacket(lane)
    io.requestCreditReturnValid(lane) :=
      linkArea.request.io.creditReturnValid(lane)
    io.requestCreditReturnPacket(lane) :=
      linkArea.request.io.creditReturnPacket(lane)
    io.responseCreditReturnValid(lane) :=
      linkArea.response.io.creditReturnValid(lane)
    io.responseCreditReturnPacket(lane) :=
      linkArea.response.io.creditReturnPacket(lane)
  }
  io.linkCycles := linkArea.request.io.linkCycles
  io.cdcFifosEmpty :=
    mainToLink.io.pushOccupancy === 0 &&
      mainToLink.io.popOccupancy === 0 &&
      linkToMemory.io.pushOccupancy === 0 &&
      linkToMemory.io.popOccupancy === 0 &&
      memoryToLink.io.pushOccupancy === 0 &&
      memoryToLink.io.popOccupancy === 0 &&
      linkToMain.io.pushOccupancy === 0 &&
      linkToMain.io.popOccupancy === 0
}

class TransportResequencer(depth: Int) extends Component {
  require(depth >= 2 && isPow2(depth))
  private val slotWidth = log2Up(depth)
  private val occupancyWidth = log2Up(depth + 1)

  val io = new Bundle {
    val currentEpoch = in UInt (32 bits)
    val packetIn = slave Stream (LinkPacket())
    val packetOut = master Stream (LinkPacket())
    val occupancy = out UInt (occupancyWidth bits)
    val reorderWaitCycles = out UInt (64 bits)
    val duplicates = out UInt (32 bits)
    val invalidPackets = out UInt (32 bits)
    val oldEpochPackets = out UInt (32 bits)
    val insertFire = out Bool ()
    val releaseFire = out Bool ()
  }

  val valid = Vec(Reg(Bool()) init (False), depth)
  val packets = Vec(Reg(LinkPacket()) init (LinkPacket().getZero), depth)
  val nextExpected = Reg(UInt(32 bits)) init (0)
  val count = Reg(UInt(occupancyWidth bits)) init (0)
  val waitCycles = Reg(UInt(64 bits)) init (0)
  val duplicateCount = Reg(UInt(32 bits)) init (0)
  val invalidCount = Reg(UInt(32 bits)) init (0)
  val oldEpochCount = Reg(UInt(32 bits)) init (0)
  val activeEpoch = Reg(UInt(32 bits)) init (0)
  val epochTransition = io.currentEpoch =/= activeEpoch

  val inputSlot =
    io.packetIn.payload.transportOrdinal(slotWidth - 1 downto 0)
  val inputOld =
    io.packetIn.payload.transportOrdinal < nextExpected
  val inputDelta =
    io.packetIn.payload.transportOrdinal - nextExpected
  val epochMatches = io.packetIn.payload.epoch === io.currentEpoch
  val inWindow = !inputOld && inputDelta < depth
  val duplicate =
    inWindow &&
      valid(inputSlot) &&
      packets(inputSlot).transportOrdinal ===
        io.packetIn.payload.transportOrdinal
  val collision = inWindow && valid(inputSlot) && !duplicate
  val insert = epochMatches && inWindow && !valid(inputSlot)

  io.packetIn.ready := !epochTransition

  val outputSlot =
    nextExpected(slotWidth - 1 downto 0)
  val headPresent =
    valid(outputSlot) &&
      packets(outputSlot).transportOrdinal === nextExpected
  io.packetOut.valid := headPresent && !epochTransition
  io.packetOut.payload := packets(outputSlot)

  when(epochTransition) {
    assert(count === 0)
    activeEpoch := io.currentEpoch
    nextExpected := 0
    count := 0
    for (slot <- 0 until depth) {
      valid(slot) := False
    }
  } otherwise {
    when(io.packetIn.fire) {
      when(!epochMatches) {
        oldEpochCount := oldEpochCount + 1
      } elsewhen (duplicate || inputOld) {
        duplicateCount := duplicateCount + 1
      } elsewhen (!inWindow || collision) {
        invalidCount := invalidCount + 1
      } otherwise {
        valid(inputSlot) := True
        packets(inputSlot) := io.packetIn.payload
      }
    }

    when(io.packetOut.fire) {
      valid(outputSlot) := False
      nextExpected := nextExpected + 1
    }

    count :=
      count + (io.packetIn.fire && insert).asUInt - io.packetOut.fire.asUInt
    when(count =/= 0 && !headPresent) {
      waitCycles := waitCycles + 1
    }
  }

  io.occupancy := count
  io.reorderWaitCycles := waitCycles
  io.duplicates := duplicateCount
  io.invalidPackets := invalidCount
  io.oldEpochPackets := oldEpochCount
  io.insertFire := io.packetIn.fire && insert
  io.releaseFire := io.packetOut.fire
}

class MainOutstandingReorder(depth: Int) extends Component {
  require(depth >= 2 && isPow2(depth))
  private val slotWidth = log2Up(depth)
  private val occupancyWidth = log2Up(depth + 1)

  val io = new Bundle {
    val currentEpoch = in UInt (32 bits)
    val reserve = slave Stream (LinkPacket())
    val response = slave Stream (LinkPacket())
    val release = master Stream (LinkPacket())
    val occupancy = out UInt (occupancyWidth bits)
    val reorderWaitMainCycles = out UInt (64 bits)
    val duplicateResponses = out UInt (32 bits)
    val invalidResponses = out UInt (32 bits)
    val oldEpochResponses = out UInt (32 bits)
    val insertFire = out Bool ()
    val releaseFire = out Bool ()
  }

  val valid = Vec(Reg(Bool()) init (False), depth)
  val responseValid = Vec(Reg(Bool()) init (False), depth)
  val requests = Vec(Reg(LinkPacket()) init (LinkPacket().getZero), depth)
  val responses = Vec(Reg(LinkPacket()) init (LinkPacket().getZero), depth)
  val releaseOrdinal = Reg(UInt(32 bits)) init (0)
  val count = Reg(UInt(occupancyWidth bits)) init (0)
  val waitCycles = Reg(UInt(64 bits)) init (0)
  val duplicateCount = Reg(UInt(32 bits)) init (0)
  val invalidCount = Reg(UInt(32 bits)) init (0)
  val oldEpochCount = Reg(UInt(32 bits)) init (0)
  val activeEpoch = Reg(UInt(32 bits)) init (0)
  val epochTransition = io.currentEpoch =/= activeEpoch

  val reserveSlot =
    io.reserve.payload.transportOrdinal(slotWidth - 1 downto 0)
  io.reserve.ready :=
    !epochTransition && count =/= depth && !valid(reserveSlot)

  val responseSlot =
    io.response.payload.transportOrdinal(slotWidth - 1 downto 0)
  val responseMatches =
    valid(responseSlot) &&
      requests(responseSlot).epoch === io.response.payload.epoch &&
      requests(responseSlot).transportOrdinal ===
        io.response.payload.transportOrdinal
  io.response.ready := !epochTransition

  val reconstructed = LinkPacket()
  reconstructed.record := 0
  reconstructed.record(31 downto 0) :=
    requests(responseSlot).record(31 downto 0)
  reconstructed.record(63 downto 32) :=
    requests(responseSlot).record(63 downto 32)
  reconstructed.record(127 downto 64) :=
    requests(responseSlot).record(127 downto 64)
  reconstructed.record(159 downto 128) :=
    requests(responseSlot).record(159 downto 128)
  reconstructed.record(235 downto 232) := B(3, 4 bits)
  reconstructed.record(247 downto 240) := B(2, 8 bits)
  reconstructed.epoch := requests(responseSlot).epoch
  reconstructed.transportOrdinal :=
    requests(responseSlot).transportOrdinal
  reconstructed.payloadBytes := 0
  reconstructed.crcBad := False
  reconstructed.wireBytes := io.response.payload.wireBytes

  val releaseSlot =
    releaseOrdinal(slotWidth - 1 downto 0)
  val releasePresent =
    valid(releaseSlot) &&
      responseValid(releaseSlot) &&
      requests(releaseSlot).transportOrdinal === releaseOrdinal
  io.release.valid := releasePresent && !epochTransition
  io.release.payload := responses(releaseSlot)

  when(epochTransition) {
    assert(count === 0)
    activeEpoch := io.currentEpoch
    releaseOrdinal := 0
    count := 0
    for (slot <- 0 until depth) {
      valid(slot) := False
      responseValid(slot) := False
    }
  } otherwise {
    when(io.reserve.fire) {
      valid(reserveSlot) := True
      responseValid(reserveSlot) := False
      requests(reserveSlot) := io.reserve.payload
    }

    when(io.response.fire) {
      when(io.response.payload.epoch =/= io.currentEpoch) {
        oldEpochCount := oldEpochCount + 1
      } elsewhen (!responseMatches) {
        invalidCount := invalidCount + 1
      } elsewhen (responseValid(responseSlot)) {
        duplicateCount := duplicateCount + 1
      } otherwise {
        responseValid(responseSlot) := True
        responses(responseSlot) := Mux(
          io.response.payload.crcBad,
          reconstructed,
          io.response.payload
        )
      }
    }

    when(io.release.fire) {
      valid(releaseSlot) := False
      responseValid(releaseSlot) := False
      releaseOrdinal := releaseOrdinal + 1
    }
    count := count + io.reserve.fire.asUInt - io.release.fire.asUInt
  }

  val laterResponsePresent =
    (0 until depth)
      .map(slot =>
        valid(slot) &&
          responseValid(slot) &&
          requests(slot).transportOrdinal > releaseOrdinal
      )
      .reduce(_ || _)
  when(
    !epochTransition &&
      count =/= 0 &&
      !releasePresent &&
      laterResponsePresent
  ) {
    waitCycles := waitCycles + 1
  }

  io.occupancy := count
  io.reorderWaitMainCycles := waitCycles
  io.duplicateResponses := duplicateCount
  io.invalidResponses := invalidCount
  io.oldEpochResponses := oldEpochCount
  io.insertFire :=
    io.response.fire &&
      io.response.payload.epoch === io.currentEpoch &&
      responseMatches &&
      !responseValid(responseSlot)
  io.releaseFire := io.release.fire
}

class WeightTokenConsumer(
    depth: Int,
    bytesPerCycleNumerator: Int,
    bytesPerCycleDenominator: Int
) extends Component {
  require(depth >= 1)
  require(bytesPerCycleNumerator >= 1)
  require(bytesPerCycleDenominator >= 1)
  private val slotWidth = scala.math.max(1, log2Up(depth))
  private val occupancyWidth = log2Up(depth + 1)

  val io = new Bundle {
    val response = slave Stream (LinkPacket())
    val completion = master Stream (LinkPacket())
    val consumerEnable = in Bool ()
    val tokenOccupancy = out UInt (occupancyWidth bits)
    val tokenPeakOccupancy = out UInt (occupancyWidth bits)
    val byteOccupancy = out UInt (64 bits)
    val phase = out UInt (32 bits)
    val bytesNeeded = out UInt (32 bits)
    val consumedThisCycle = out UInt (32 bits)
    val consumeValid = out Bool ()
    val consumePacket = out (LinkPacket())
    val deliveredPayloadBytes = out UInt (64 bits)
    val consumedPayloadBytes = out UInt (64 bits)
    val completedRequests = out UInt (32 bits)
    val starvationMainCycles = out UInt (64 bits)
    val consumerActiveMainCycles = out UInt (64 bits)
  }

  val valid = Vec(Reg(Bool()) init (False), depth)
  val packets = Vec(Reg(LinkPacket()) init (LinkPacket().getZero), depth)
  val remaining = Vec(Reg(UInt(32 bits)) init (0), depth)
  val head = Reg(UInt(slotWidth bits)) init (0)
  val tail = Reg(UInt(slotWidth bits)) init (0)
  val count = Reg(UInt(occupancyWidth bits)) init (0)
  val peak = Reg(UInt(occupancyWidth bits)) init (0)
  val bufferedBytes = Reg(UInt(64 bits)) init (0)
  val phase = Reg(UInt(32 bits)) init (0)
  val delivered = Reg(UInt(64 bits)) init (0)
  val consumed = Reg(UInt(64 bits)) init (0)
  val completed = Reg(UInt(32 bits)) init (0)
  val starvation = Reg(UInt(64 bits)) init (0)
  val activeCycles = Reg(UInt(64 bits)) init (0)

  val isWeight =
    io.response.payload.record(235 downto 232).asUInt === 0 &&
      io.response.payload.payloadBytes =/= 0
  val tokenSpace = count =/= depth
  io.completion.valid := io.response.valid && (!isWeight || tokenSpace)
  io.completion.payload := io.response.payload
  io.response.ready := io.completion.ready && (!isWeight || tokenSpace)
  val pushWeight = io.response.fire && isWeight

  val candidate =
    phase.resize(64) + U(bytesPerCycleNumerator, 64 bits)
  val need =
    (candidate / bytesPerCycleDenominator).resize(32)
  val nextPhase =
    (candidate % bytesPerCycleDenominator).resize(32)
  val consumeAmount = Mux(
    bufferedBytes < need.resize(64),
    bufferedBytes,
    need.resize(64)
  )
  val consumeNow =
    io.consumerEnable && need =/= 0 && bufferedBytes =/= 0
  val starveNow =
    io.consumerEnable && need =/= 0 && bufferedBytes === 0

  val needChain = Vec(UInt(64 bits), depth + 1)
  val removeFlags = Bits(depth bits)
  needChain(0) := consumeAmount
  for (offset <- 0 until depth) {
    val index =
      ((head.resize(slotWidth + 1) + offset) % depth).resize(slotWidth)
    val active =
      (if (depth == 1) valid(0) else valid(index)) &&
        needChain(offset) =/= 0
    val takeAll =
      active && needChain(offset) >=
        (if (depth == 1) remaining(0) else remaining(index)).resize(64)
    needChain(offset + 1) := Mux(
      !active,
      needChain(offset),
      Mux(
        takeAll,
        needChain(offset) -
          (if (depth == 1) remaining(0) else remaining(index)).resize(64),
        U(0, 64 bits)
      )
    )
    removeFlags(offset) := takeAll
    when(consumeNow && active) {
      when(takeAll) {
        if (depth == 1) valid(0) := False else valid(index) := False
      } otherwise {
        if (depth == 1) {
          remaining(0) :=
            (remaining(0).resize(64) - needChain(offset)).resize(32)
        } else {
          remaining(index) :=
            (remaining(index).resize(64) - needChain(offset)).resize(32)
        }
      }
    }
  }
  val removedCount = CountOne(removeFlags)

  when(pushWeight) {
    if (depth == 1) {
      valid(0) := True
      packets(0) := io.response.payload
      remaining(0) := io.response.payload.payloadBytes
    } else {
      valid(tail) := True
      packets(tail) := io.response.payload
      remaining(tail) := io.response.payload.payloadBytes
    }
    tail := Mux(
      tail === depth - 1,
      U(0, slotWidth bits),
      tail + 1
    )
  }
  when(consumeNow && removedCount =/= 0) {
    head :=
      (
        (head.resize(slotWidth + 1) +
          removedCount.resize(slotWidth + 1)) % depth
      ).resize(slotWidth)
  }

  count :=
    count + pushWeight.asUInt -
      Mux(consumeNow, removedCount, U(0, removedCount.getWidth bits))
        .resize(occupancyWidth)
  bufferedBytes :=
    bufferedBytes +
      Mux(
        pushWeight,
        io.response.payload.payloadBytes.resize(64),
        U(0, 64 bits)
      ) -
      Mux(consumeNow, consumeAmount, U(0, 64 bits))

  when(io.response.fire) {
    completed := completed + 1
  }
  when(pushWeight) {
    delivered := delivered + io.response.payload.payloadBytes
  }
  when(consumeNow) {
    consumed := consumed + consumeAmount
  }
  when(io.consumerEnable && (need === 0 || bufferedBytes =/= 0)) {
    phase := nextPhase
  }
  when(starveNow) {
    starvation := starvation + 1
  }
  when(io.consumerEnable) {
    activeCycles := activeCycles + 1
  }
  when(count > peak) {
    peak := count
  }
  assert(bufferedBytes >= Mux(consumeNow, consumeAmount, U(0, 64 bits)))

  io.tokenOccupancy := count
  io.tokenPeakOccupancy := peak
  io.byteOccupancy := bufferedBytes
  io.phase := phase
  io.bytesNeeded := need
  io.consumedThisCycle :=
    Mux(consumeNow, consumeAmount.resize(32), U(0, 32 bits))
  io.consumeValid := consumeNow
  io.consumePacket := (if (depth == 1) packets(0) else packets(head))
  io.deliveredPayloadBytes := delivered
  io.consumedPayloadBytes := consumed
  io.completedRequests := completed
  io.starvationMainCycles := starvation
  io.consumerActiveMainCycles := activeCycles
}

class MeasurementTracker extends Component {
  val io = new Bundle {
    val acceptedMeasured = in Bool ()
    val terminalMeasured = in Bool ()
    val deliveredMeasuredBytes = in UInt (32 bits)
    val consumedMeasuredBytes = in UInt (32 bits)
    val consumerEnable = in Bool ()
    val intervalActive = out Bool ()
    val intervalComplete = out Bool ()
    val acceptedCount = out UInt (32 bits)
    val terminalCount = out UInt (32 bits)
    val bufferedMeasuredBytes = out UInt (64 bits)
    val intervalMainCycles = out UInt (64 bits)
    val consumerActiveMainCycles = out UInt (64 bits)
  }

  val active = Reg(Bool()) init (False)
  val done = Reg(Bool()) init (False)
  val completePulse = Reg(Bool()) init (False)
  val accepted = Reg(UInt(32 bits)) init (0)
  val terminal = Reg(UInt(32 bits)) init (0)
  val buffered = Reg(UInt(64 bits)) init (0)
  val intervalCycles = Reg(UInt(64 bits)) init (0)
  val consumerCycles = Reg(UInt(64 bits)) init (0)

  val nextAccepted = accepted + io.acceptedMeasured.asUInt
  val nextTerminal = terminal + io.terminalMeasured.asUInt
  val nextBuffered =
    buffered + io.deliveredMeasuredBytes.resize(64) -
      io.consumedMeasuredBytes.resize(64)
  val activeThisEdge = active || io.acceptedMeasured
  val completeThisEdge =
    !done &&
      activeThisEdge &&
      nextAccepted =/= 0 &&
      nextTerminal === nextAccepted &&
      nextBuffered === 0

  assert(
    buffered + io.deliveredMeasuredBytes.resize(64) >=
      io.consumedMeasuredBytes.resize(64)
  )
  when(io.acceptedMeasured) {
    assert(!done)
  }

  accepted := nextAccepted
  terminal := nextTerminal
  buffered := nextBuffered
  completePulse := False
  when(activeThisEdge) {
    intervalCycles := intervalCycles + 1
    when(io.consumerEnable) {
      consumerCycles := consumerCycles + 1
    }
  }
  when(io.acceptedMeasured && !done) {
    active := True
  }
  when(completeThisEdge) {
    active := False
    done := True
    completePulse := True
  }

  io.intervalActive := active
  io.intervalComplete := completePulse
  io.acceptedCount := accepted
  io.terminalCount := terminal
  io.bufferedMeasuredBytes := buffered
  io.intervalMainCycles := intervalCycles
  io.consumerActiveMainCycles := consumerCycles
}

class G05LinkSystem(
    queueProvider: QueueProvider,
    mapperProvider: MapperProvider,
    prefetchProvider: PrefetchProvider,
    geometry: Geometry,
    linkCount: Int,
    widthBits: Int,
    fixedLatencyCycles: Int,
    fifoDepth: Int,
    creditDepth: Int,
    creditReturnCycles: Int,
    reorderDepth: Int,
    headerBytes: Int,
    crcBytes: Int,
    errorRatePpm: Int,
    errorSeed: BigInt,
    weightFifoDepth: Int,
    consumerNumerator: Int,
    consumerDenominator: Int,
    memoryQueueDepth: Int = 8,
    burstBytes: Int = 128,
    ordinalStart: BigInt = 0
) extends Component {
  private val channelWidth =
    scala.math.max(1, log2Up(geometry.channels))
  private val rankWidth = scala.math.max(1, log2Up(geometry.ranks))
  private val bankWidth = scala.math.max(1, log2Up(geometry.banks))
  private val rowWidth = scala.math.max(1, log2Up(geometry.rows))
  private val columnWidth =
    scala.math.max(1, log2Up(geometry.columns))
  private val creditWidth = log2Up(creditDepth + 1)
  private val occupancyWidth = log2Up(reorderDepth + 1)
  private val tokenOccupancyWidth = log2Up(weightFifoDepth + 1)

  val io = new Bundle {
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
    val outstandingOccupancy = out UInt (occupancyWidth bits)
    val tokenOccupancy = out UInt (tokenOccupancyWidth bits)
    val tokenPeakOccupancy = out UInt (tokenOccupancyWidth bits)
    val tokenByteOccupancy = out UInt (64 bits)
    val requestCredits = out Vec (UInt(creditWidth bits), linkCount)
    val responseCredits = out Vec (UInt(creditWidth bits), linkCount)
    val requestBusyBeats = out Vec (UInt(64 bits), linkCount)
    val responseBusyBeats = out Vec (UInt(64 bits), linkCount)
    val requestWireBytes = out Vec (UInt(64 bits), linkCount)
    val responseWireBytes = out Vec (UInt(64 bits), linkCount)
    val requestCreditStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val responseCreditStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val requestRxFifoStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val responseRxFifoStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val linkCycles = out UInt (64 bits)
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
  }

  val requester = new MainLinkRequester(
    widthBits,
    headerBytes,
    crcBytes,
    errorRatePpm,
    errorSeed,
    ordinalStart
  )
  val requestLink = new PacketCreditLink(
    linkCount,
    widthBits,
    fixedLatencyCycles,
    fifoDepth,
    creditDepth,
    creditReturnCycles
  )
  val memoryIngress = new TransportResequencer(reorderDepth)
  val mainReorder = new MainOutstandingReorder(reorderDepth)
  val memory = new MemoryFpgaPipeline(
    queueProvider,
    mapperProvider,
    prefetchProvider,
    geometry,
    queueDepth = memoryQueueDepth,
    reorderDepth = reorderDepth,
    burstBytes = burstBytes
  )
  val memoryOrdinals = StreamFifo(LinkPacket(), reorderDepth)
  val syntheticResponses = StreamFifo(LinkPacket(), reorderDepth)
  val responseLink = new PacketCreditLink(
    linkCount,
    widthBits,
    fixedLatencyCycles,
    fifoDepth,
    creditDepth,
    creditReturnCycles
  )
  val consumer = new WeightTokenConsumer(
    weightFifoDepth,
    consumerNumerator,
    consumerDenominator
  )
  val measurement = new MeasurementTracker

  requester.io.currentEpoch := io.currentEpoch
  requester.io.request << io.request
  requestLink.io.packetIn << requester.io.packet
  mainReorder.io.currentEpoch := io.currentEpoch
  mainReorder.io.reserve << requester.io.reservation

  memoryIngress.io.currentEpoch := io.currentEpoch
  memoryIngress.io.packetIn.valid := requestLink.io.packetOut.valid
  memoryIngress.io.packetIn.payload :=
    requestLink.io.packetOut.payload.packet
  requestLink.io.packetOut.ready := memoryIngress.io.packetIn.ready

  val ingressCrcBad = memoryIngress.io.packetOut.payload.crcBad
  memory.io.runEpoch := io.currentEpoch
  memory.io.prefetchDrain := False
  memory.io.request.valid :=
    memoryIngress.io.packetOut.valid &&
      !ingressCrcBad &&
      memoryOrdinals.io.push.ready
  memory.io.request.payload := memoryIngress.io.packetOut.payload.record
  memoryOrdinals.io.push.valid :=
    memoryIngress.io.packetOut.valid &&
      !ingressCrcBad &&
      memory.io.request.ready
  memoryOrdinals.io.push.payload := memoryIngress.io.packetOut.payload

  val requestCrcResponseBad =
    (if (crcBytes == 4) {
       ChipLinkMath.errorSelected(
         memoryIngress.io.packetOut.payload.epoch,
         memoryIngress.io.packetOut.payload.transportOrdinal,
         errorSeed,
         errorRatePpm,
         responseDirection = true
       )
     } else {
       False
     })
  val requestCrcResponseWire =
    ChipLinkMath.paddedWireBytes(
      U(0, 32 bits),
      headerBytes,
      crcBytes,
      widthBits
    )
  val requestCrcResponse =
    ChipLinkMath.canonicalCrcResponse(
      memoryIngress.io.packetOut.payload,
      requestCrcResponseBad,
      requestCrcResponseWire
    )
  syntheticResponses.io.push.valid :=
    memoryIngress.io.packetOut.valid && ingressCrcBad
  syntheticResponses.io.push.payload := requestCrcResponse
  memoryIngress.io.packetOut.ready := Mux(
    ingressCrcBad,
    syntheticResponses.io.push.ready,
    memory.io.request.ready && memoryOrdinals.io.push.ready
  )

  io.command << memory.io.command
  memory.io.completion << io.completion

  val normalResponse = Stream(LinkPacket())
  val responseStatus = memory.io.response.payload(235 downto 232).asUInt
  val originalOperation =
    memoryOrdinals.io.pop.payload.record(241 downto 240).asUInt
  val normalPayloadBytes = Mux(
    responseStatus === 0 && originalOperation === 0,
    memory.io.response.payload(159 downto 128).asUInt,
    U(0, 32 bits)
  )
  normalResponse.valid :=
    memory.io.response.valid && memoryOrdinals.io.pop.valid
  normalResponse.payload.record := memory.io.response.payload
  normalResponse.payload.epoch := memoryOrdinals.io.pop.payload.epoch
  normalResponse.payload.transportOrdinal :=
    memoryOrdinals.io.pop.payload.transportOrdinal
  normalResponse.payload.payloadBytes := normalPayloadBytes
  normalResponse.payload.crcBad :=
    (if (crcBytes == 4) {
       ChipLinkMath.errorSelected(
         normalResponse.payload.epoch,
         normalResponse.payload.transportOrdinal,
         errorSeed,
         errorRatePpm,
         responseDirection = true
       )
     } else {
       False
     })
  normalResponse.payload.wireBytes :=
    ChipLinkMath.paddedWireBytes(
      normalPayloadBytes,
      headerBytes,
      crcBytes,
      widthBits
    )
  memory.io.response.ready :=
    normalResponse.ready && memoryOrdinals.io.pop.valid
  memoryOrdinals.io.pop.ready :=
    normalResponse.ready && memory.io.response.valid

  val responseArbiter =
    StreamArbiterFactory.roundRobin.transactionLock
      .build(LinkPacket(), 2)
  responseArbiter.io.inputs(0) << syntheticResponses.io.pop
  responseArbiter.io.inputs(1) << normalResponse
  responseLink.io.packetIn << responseArbiter.io.output

  mainReorder.io.response.valid := responseLink.io.packetOut.valid
  mainReorder.io.response.payload :=
    responseLink.io.packetOut.payload.packet
  responseLink.io.packetOut.ready := mainReorder.io.response.ready

  consumer.io.response << mainReorder.io.release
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

  val parentIssued = Reg(UInt(32 bits)) init (0)
  when(memory.io.request.fire) {
    parentIssued := parentIssued + 1
  }

  io.measurementComplete := measurement.io.intervalComplete
  io.ordinalExhausted := requester.io.ordinalExhausted
  io.acceptedRequests := requester.io.acceptedRequests
  io.parentRequestsIssued := parentIssued
  io.internalBurstsIssued := memory.io.issuedBursts
  io.completedRequests := consumer.io.completedRequests
  io.deliveredPayloadBytes := consumer.io.deliveredPayloadBytes
  io.consumedPayloadBytes := consumer.io.consumedPayloadBytes
  io.starvationMainCycles := consumer.io.starvationMainCycles
  io.linkWaitMainCycles := requester.io.linkWaitMainCycles
  io.mainReorderWaitMainCycles :=
    mainReorder.io.reorderWaitMainCycles
  io.memoryIngressReorderWaitCycles :=
    memoryIngress.io.reorderWaitCycles
  io.outstandingOccupancy := mainReorder.io.occupancy
  io.tokenOccupancy := consumer.io.tokenOccupancy
  io.tokenPeakOccupancy := consumer.io.tokenPeakOccupancy
  io.tokenByteOccupancy := consumer.io.byteOccupancy
  io.linkCycles := requestLink.io.linkCycles
  io.memoryIngressDuplicates := memoryIngress.io.duplicates
  io.memoryIngressInvalidPackets := memoryIngress.io.invalidPackets
  io.memoryIngressOldEpochPackets := memoryIngress.io.oldEpochPackets
  io.mainDuplicateResponses := mainReorder.io.duplicateResponses
  io.mainInvalidResponses := mainReorder.io.invalidResponses
  io.mainOldEpochResponses := mainReorder.io.oldEpochResponses
  io.measurementAccepted := measurement.io.acceptedCount
  io.measurementTerminal := measurement.io.terminalCount
  io.measurementBufferedBytes := measurement.io.bufferedMeasuredBytes
  io.measurementIntervalMainCycles := measurement.io.intervalMainCycles
  io.measurementConsumerActiveMainCycles :=
    measurement.io.consumerActiveMainCycles
  for (lane <- 0 until linkCount) {
    io.requestCredits(lane) := requestLink.io.credits(lane)
    io.responseCredits(lane) := responseLink.io.credits(lane)
    io.requestBusyBeats(lane) := requestLink.io.busyBeats(lane)
    io.responseBusyBeats(lane) := responseLink.io.busyBeats(lane)
    io.requestWireBytes(lane) := requestLink.io.wireBytes(lane)
    io.responseWireBytes(lane) := responseLink.io.wireBytes(lane)
    io.requestCreditStallCycles(lane) :=
      requestLink.io.creditStallCycles(lane)
    io.responseCreditStallCycles(lane) :=
      responseLink.io.creditStallCycles(lane)
    io.requestRxFifoStallCycles(lane) :=
      requestLink.io.rxFifoStallCycles(lane)
    io.responseRxFifoStallCycles(lane) :=
      responseLink.io.rxFifoStallCycles(lane)
  }
}

/** Production G05/G06 handoff with explicit endpoint clock domains.
  *
  * The requester, outstanding reorder, token consumer, and measurement
  * tracker live in the main domain. The G04 pipeline and ingress resequencer
  * live in the memory-FPGA domain. G05CdcTransport owns both endpoint CDC
  * FIFOs and the packet-credit links in the independent link domain.
  */
class G05AsyncLinkSystem(
    queueProvider: QueueProvider,
    mapperProvider: MapperProvider,
    prefetchProvider: PrefetchProvider,
    geometry: Geometry,
    linkCount: Int,
    widthBits: Int,
    fixedLatencyCycles: Int,
    fifoDepth: Int,
    creditDepth: Int,
    creditReturnCycles: Int,
    cdcDepth: Int,
    reorderDepth: Int,
    headerBytes: Int,
    crcBytes: Int,
    errorRatePpm: Int,
    errorSeed: BigInt,
    weightFifoDepth: Int,
    consumerNumerator: Int,
    consumerDenominator: Int,
    mainClock: ClockDomain,
    linkClock: ClockDomain,
    memoryClock: ClockDomain,
    memoryQueueDepth: Int = 8,
    burstBytes: Int = 128,
    tileStrideBytes: BigInt = 128,
    addressLimit: BigInt = BigInt(1) << 64,
    prefetchIdStart: BigInt = 0,
    prefetchBufferLines: Int = 0,
    ordinalStart: BigInt = 0,
    g10EpochContract: Boolean = false
) extends Component {
  require(
    prefetchBufferLines == 0 ||
      prefetchBufferLines == 32 ||
      prefetchBufferLines == 36
  )
  private val channelWidth =
    scala.math.max(1, log2Up(geometry.channels))
  private val rankWidth = scala.math.max(1, log2Up(geometry.ranks))
  private val bankWidth = scala.math.max(1, log2Up(geometry.banks))
  private val rowWidth = scala.math.max(1, log2Up(geometry.rows))
  private val columnWidth =
    scala.math.max(1, log2Up(geometry.columns))
  private val creditWidth = log2Up(creditDepth + 1)
  private val receiverOccupancyWidth = log2Up(fifoDepth + 1)
  private val occupancyWidth = log2Up(reorderDepth + 1)
  private val tokenOccupancyWidth = log2Up(weightFifoDepth + 1)

  val io = new Bundle {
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
    val outstandingOccupancy = out UInt (occupancyWidth bits)
    val memoryIngressOccupancy = out UInt (occupancyWidth bits)
    val memoryReorderOccupancy = out UInt (occupancyWidth bits)
    val tokenOccupancy = out UInt (tokenOccupancyWidth bits)
    val tokenPeakOccupancy = out UInt (tokenOccupancyWidth bits)
    val tokenByteOccupancy = out UInt (64 bits)
    val requestTxBeatValid = out Vec (Bool(), linkCount)
    val requestTxBeatPacket = out Vec (LinkPacket(), linkCount)
    val requestTxBeatIndex = out Vec (UInt(32 bits), linkCount)
    val responseTxBeatValid = out Vec (Bool(), linkCount)
    val responseTxBeatPacket = out Vec (LinkPacket(), linkCount)
    val responseTxBeatIndex = out Vec (UInt(32 bits), linkCount)
    val requestRxPacketValid = out Vec (Bool(), linkCount)
    val requestRxPacket = out Vec (LinkPacket(), linkCount)
    val responseRxPacketValid = out Vec (Bool(), linkCount)
    val responseRxPacket = out Vec (LinkPacket(), linkCount)
    val requestRxDequeueValid = out Vec (Bool(), linkCount)
    val requestRxDequeuePacket = out Vec (LinkPacket(), linkCount)
    val responseRxDequeueValid = out Vec (Bool(), linkCount)
    val responseRxDequeuePacket = out Vec (LinkPacket(), linkCount)
    val requestRxFifoOccupancy =
      out Vec (UInt(receiverOccupancyWidth bits), linkCount)
    val responseRxFifoOccupancy =
      out Vec (UInt(receiverOccupancyWidth bits), linkCount)
    val requestCreditDebitValid = out Vec (Bool(), linkCount)
    val requestCreditDebitPacket = out Vec (LinkPacket(), linkCount)
    val responseCreditDebitValid = out Vec (Bool(), linkCount)
    val responseCreditDebitPacket = out Vec (LinkPacket(), linkCount)
    val requestCreditReturnValid = out Vec (Bool(), linkCount)
    val requestCreditReturnPacket = out Vec (LinkPacket(), linkCount)
    val responseCreditReturnValid = out Vec (Bool(), linkCount)
    val responseCreditReturnPacket = out Vec (LinkPacket(), linkCount)
    val requestCredits = out Vec (UInt(creditWidth bits), linkCount)
    val responseCredits = out Vec (UInt(creditWidth bits), linkCount)
    val requestBusyBeats = out Vec (UInt(64 bits), linkCount)
    val responseBusyBeats = out Vec (UInt(64 bits), linkCount)
    val requestWireBytes = out Vec (UInt(64 bits), linkCount)
    val responseWireBytes = out Vec (UInt(64 bits), linkCount)
    val requestCreditStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val responseCreditStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val requestRxFifoStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val responseRxFifoStallCycles =
      out Vec (UInt(64 bits), linkCount)
    val linkCycles = out UInt (64 bits)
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
    val memoryReorderInsert = out Bool ()
    val memoryReorderRelease = out Bool ()
    val mainReorderInsert = out Bool ()
    val mainReorderRelease = out Bool ()
    val memoryReorderInsertPacket = out (LinkPacket())
    val memoryReorderReleasePacket = out (LinkPacket())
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

  val transport = new G05CdcTransport(
    linkCount,
    widthBits,
    fixedLatencyCycles,
    fifoDepth,
    creditDepth,
    creditReturnCycles,
    cdcDepth,
    mainClock,
    linkClock,
    memoryClock,
    laneFromOrdinal = g10EpochContract
  )

  val mainArea = new ClockingArea(mainClock) {
    val requester = new MainLinkRequester(
      widthBits,
      headerBytes,
      crcBytes,
      errorRatePpm,
      errorSeed,
      ordinalStart,
      resetOrdinalOnEpoch = g10EpochContract
    )
    val reorder = new MainOutstandingReorder(reorderDepth)
    val consumer = new WeightTokenConsumer(
      weightFifoDepth,
      consumerNumerator,
      consumerDenominator
    )
    val measurement = new MeasurementTracker

    requester.io.currentEpoch := io.currentEpoch
    requester.io.request << io.request
    transport.io.mainRequest << requester.io.packet
    reorder.io.currentEpoch := io.currentEpoch
    reorder.io.reserve << requester.io.reservation
    reorder.io.response << transport.io.mainResponse
    consumer.io.response << reorder.io.release
    consumer.io.consumerEnable := io.consumerEnable
    io.terminal << consumer.io.completion

    val terminalStatus =
      consumer.io.completion.payload.record(235 downto 232).asUInt
    val terminalDelivered = Mux(
      consumer.io.completion.fire && terminalStatus === 0,
      consumer.io.completion.payload.payloadBytes,
      U(0, 32 bits)
    )
    if (g10EpochContract) {
      assert(io.measurementEnable === (io.currentEpoch === 1))
      when(requester.io.epochTransition) {
        assert(reorder.io.occupancy === 0)
        assert(consumer.io.tokenOccupancy === 0)
      }
    }
    val acceptedMeasured =
      if (g10EpochContract) io.request.fire && io.currentEpoch === 1
      else io.measurementEnable && io.request.fire
    val terminalMeasured =
      if (g10EpochContract) {
        consumer.io.completion.fire &&
          consumer.io.completion.payload.epoch === 1
      } else io.measurementEnable && consumer.io.completion.fire
    val consumedMeasured =
      if (g10EpochContract) {
        consumer.io.consumeValid &&
          consumer.io.consumePacket.epoch === 1
      } else io.measurementEnable
    measurement.io.acceptedMeasured := acceptedMeasured
    measurement.io.terminalMeasured := terminalMeasured
    measurement.io.deliveredMeasuredBytes :=
      Mux(terminalMeasured, terminalDelivered, U(0, 32 bits))
    measurement.io.consumedMeasuredBytes :=
      Mux(
        consumedMeasured,
        consumer.io.consumedThisCycle,
        U(0, 32 bits)
      )
    measurement.io.consumerEnable :=
      (
        if (g10EpochContract) io.currentEpoch === 1
        else io.measurementEnable
      ) && io.consumerEnable
  }

  val memoryArea = new ClockingArea(memoryClock) {
    val ingress = new TransportResequencer(reorderDepth)
    val memory: MemoryFpgaPipelineBase =
      if (prefetchBufferLines == 0) {
        new MemoryFpgaPipeline(
          queueProvider,
          mapperProvider,
          prefetchProvider,
          geometry,
          queueDepth = memoryQueueDepth,
          reorderDepth = reorderDepth,
          burstBytes = burstBytes,
          tileStrideBytes = tileStrideBytes,
          addressLimit = addressLimit,
          prefetchIdStart = prefetchIdStart
        )
      } else {
        new G10BufferedMemoryFpgaPipeline(
          queueProvider,
          mapperProvider,
          prefetchProvider,
          geometry,
          lineCount = prefetchBufferLines,
          queueDepth = memoryQueueDepth,
          reorderDepth = reorderDepth,
          burstBytes = burstBytes,
          tileStrideBytes = tileStrideBytes,
          addressLimit = addressLimit
        )
      }
    val ordinals = StreamFifo(LinkPacket(), reorderDepth)
    val syntheticResponses = StreamFifo(LinkPacket(), reorderDepth)

    ingress.io.currentEpoch := io.currentEpoch
    ingress.io.packetIn << transport.io.memoryRequest
    val ingressCrcBad = ingress.io.packetOut.payload.crcBad
    memory.io.runEpoch := io.currentEpoch
    memory.io.prefetchDrain := io.prefetchDrain
    memory.io.request.valid :=
      ingress.io.packetOut.valid &&
        !ingressCrcBad &&
        ordinals.io.push.ready
    memory.io.request.payload := ingress.io.packetOut.payload.record
    ordinals.io.push.valid :=
      ingress.io.packetOut.valid &&
        !ingressCrcBad &&
        memory.io.request.ready
    ordinals.io.push.payload := ingress.io.packetOut.payload

    val crcResponseBad =
      (if (crcBytes == 4) {
         ChipLinkMath.errorSelected(
           ingress.io.packetOut.payload.epoch,
           ingress.io.packetOut.payload.transportOrdinal,
           errorSeed,
           errorRatePpm,
           responseDirection = true
         )
       } else {
         False
       })
    val crcResponseWire =
      ChipLinkMath.paddedWireBytes(
        U(0, 32 bits),
        headerBytes,
        crcBytes,
        widthBits
      )
    val crcResponse =
      ChipLinkMath.canonicalCrcResponse(
        ingress.io.packetOut.payload,
        crcResponseBad,
        crcResponseWire
      )
    syntheticResponses.io.push.valid :=
      ingress.io.packetOut.valid && ingressCrcBad
    syntheticResponses.io.push.payload := crcResponse
    ingress.io.packetOut.ready := Mux(
      ingressCrcBad,
      syntheticResponses.io.push.ready,
      memory.io.request.ready && ordinals.io.push.ready
    )

    io.command << memory.io.command
    memory.io.completion << io.completion

    val normalResponse = Stream(LinkPacket())
    val responseStatus = memory.io.response.payload(235 downto 232).asUInt
    val originalOperation =
      ordinals.io.pop.payload.record(241 downto 240).asUInt
    val normalPayloadBytes = Mux(
      responseStatus === 0 && originalOperation === 0,
      memory.io.response.payload(159 downto 128).asUInt,
      U(0, 32 bits)
    )
    normalResponse.valid :=
      memory.io.response.valid && ordinals.io.pop.valid
    normalResponse.payload.record := memory.io.response.payload
    normalResponse.payload.epoch := ordinals.io.pop.payload.epoch
    normalResponse.payload.transportOrdinal :=
      ordinals.io.pop.payload.transportOrdinal
    normalResponse.payload.payloadBytes := normalPayloadBytes
    normalResponse.payload.crcBad :=
      (if (crcBytes == 4) {
         ChipLinkMath.errorSelected(
           normalResponse.payload.epoch,
           normalResponse.payload.transportOrdinal,
           errorSeed,
           errorRatePpm,
           responseDirection = true
         )
       } else {
         False
       })
    normalResponse.payload.wireBytes :=
      ChipLinkMath.paddedWireBytes(
        normalPayloadBytes,
        headerBytes,
        crcBytes,
        widthBits
      )
    memory.io.response.ready :=
      normalResponse.ready && ordinals.io.pop.valid
    ordinals.io.pop.ready :=
      normalResponse.ready && memory.io.response.valid

    val responseArbiter =
      StreamArbiterFactory.roundRobin.transactionLock
        .build(LinkPacket(), 2)
    responseArbiter.io.inputs(0) << syntheticResponses.io.pop
    responseArbiter.io.inputs(1) << normalResponse
    transport.io.memoryResponse << responseArbiter.io.output

    val parentIssued = Reg(UInt(32 bits)) init (0)
    when(memory.io.request.fire) {
      parentIssued := parentIssued + 1
    }
  }

  io.measurementComplete :=
    mainArea.measurement.io.intervalComplete
  io.ordinalExhausted := mainArea.requester.io.ordinalExhausted
  io.acceptedRequests := mainArea.requester.io.acceptedRequests
  io.parentRequestsIssued := memoryArea.parentIssued
  io.internalBurstsIssued := memoryArea.memory.io.issuedBursts
  io.completedRequests := mainArea.consumer.io.completedRequests
  io.deliveredPayloadBytes :=
    mainArea.consumer.io.deliveredPayloadBytes
  io.consumedPayloadBytes :=
    mainArea.consumer.io.consumedPayloadBytes
  io.starvationMainCycles :=
    mainArea.consumer.io.starvationMainCycles
  io.linkWaitMainCycles := mainArea.requester.io.linkWaitMainCycles
  io.mainReorderWaitMainCycles :=
    mainArea.reorder.io.reorderWaitMainCycles
  io.memoryIngressReorderWaitCycles :=
    memoryArea.ingress.io.reorderWaitCycles
  io.outstandingOccupancy := mainArea.reorder.io.occupancy
  io.memoryIngressOccupancy := memoryArea.ingress.io.occupancy
  io.memoryReorderOccupancy :=
    memoryArea.memory.io.reorderOccupancy
  io.tokenOccupancy := mainArea.consumer.io.tokenOccupancy
  io.tokenPeakOccupancy := mainArea.consumer.io.tokenPeakOccupancy
  io.tokenByteOccupancy := mainArea.consumer.io.byteOccupancy
  io.linkCycles := transport.io.linkCycles
  io.memoryIngressDuplicates := memoryArea.ingress.io.duplicates
  io.memoryIngressInvalidPackets :=
    memoryArea.ingress.io.invalidPackets
  io.memoryIngressOldEpochPackets :=
    memoryArea.ingress.io.oldEpochPackets
  io.mainDuplicateResponses :=
    mainArea.reorder.io.duplicateResponses
  io.mainInvalidResponses := mainArea.reorder.io.invalidResponses
  io.mainOldEpochResponses :=
    mainArea.reorder.io.oldEpochResponses
  io.measurementAccepted := mainArea.measurement.io.acceptedCount
  io.measurementTerminal := mainArea.measurement.io.terminalCount
  io.measurementBufferedBytes :=
    mainArea.measurement.io.bufferedMeasuredBytes
  io.measurementIntervalMainCycles :=
    mainArea.measurement.io.intervalMainCycles
  io.measurementConsumerActiveMainCycles :=
    mainArea.measurement.io.consumerActiveMainCycles
  io.memoryReorderInsert := memoryArea.ingress.io.insertFire
  io.memoryReorderRelease := memoryArea.ingress.io.releaseFire
  io.mainReorderInsert := mainArea.reorder.io.insertFire
  io.mainReorderRelease := mainArea.reorder.io.releaseFire
  io.memoryReorderInsertPacket :=
    memoryArea.ingress.io.packetIn.payload
  io.memoryReorderReleasePacket :=
    memoryArea.ingress.io.packetOut.payload
  io.mainReorderInsertPacket := mainArea.reorder.io.response.payload
  io.mainReorderReleasePacket := mainArea.reorder.io.release.payload
  io.consumeValid := mainArea.consumer.io.consumeValid
  io.consumePacket := mainArea.consumer.io.consumePacket
  io.consumedThisCycle := mainArea.consumer.io.consumedThisCycle
  io.prefetchUseful := memoryArea.memory.io.prefetchUseful
  io.prefetchWasted := memoryArea.memory.io.prefetchWasted
  io.prefetchDeduplicated :=
    memoryArea.memory.io.prefetchDeduplicated
  io.prefetchNoSlot := memoryArea.memory.io.prefetchNoSlot
  io.prefetchIdExhausted :=
    memoryArea.memory.io.prefetchIdExhausted
  io.prefetchPeakTiles := memoryArea.memory.io.prefetchPeakTiles
  io.prefetchErrors := memoryArea.memory.io.prefetchErrors
  io.prefetchActiveTiles := memoryArea.memory.io.prefetchActiveTiles
  io.prefetchInFlightLines :=
    memoryArea.memory.io.prefetchInFlightLines
  io.prefetchValidLines := memoryArea.memory.io.prefetchValidLines
  io.prefetchWaiterLines := memoryArea.memory.io.prefetchWaiterLines
  io.prefetchDrainDone := memoryArea.memory.io.prefetchDrainDone
  io.creditsBalanced :=
    io.requestCredits.map(_ === creditDepth).reduce(_ && _) &&
      io.responseCredits.map(_ === creditDepth).reduce(_ && _)
  io.transportEmpty :=
    io.creditsBalanced && transport.io.cdcFifosEmpty
  for (lane <- 0 until linkCount) {
    io.requestCredits(lane) := transport.io.requestCredits(lane)
    io.responseCredits(lane) := transport.io.responseCredits(lane)
    io.requestBusyBeats(lane) := transport.io.requestBusyBeats(lane)
    io.responseBusyBeats(lane) := transport.io.responseBusyBeats(lane)
    io.requestWireBytes(lane) := transport.io.requestWireBytes(lane)
    io.responseWireBytes(lane) := transport.io.responseWireBytes(lane)
    io.requestCreditStallCycles(lane) :=
      transport.io.requestCreditStallCycles(lane)
    io.responseCreditStallCycles(lane) :=
      transport.io.responseCreditStallCycles(lane)
    io.requestRxFifoStallCycles(lane) :=
      transport.io.requestRxFifoStallCycles(lane)
    io.responseRxFifoStallCycles(lane) :=
      transport.io.responseRxFifoStallCycles(lane)
    io.requestTxBeatValid(lane) :=
      transport.io.requestTxBeatValid(lane)
    io.requestTxBeatPacket(lane) :=
      transport.io.requestTxBeatPacket(lane)
    io.requestTxBeatIndex(lane) :=
      transport.io.requestTxBeatIndex(lane)
    io.responseTxBeatValid(lane) :=
      transport.io.responseTxBeatValid(lane)
    io.responseTxBeatPacket(lane) :=
      transport.io.responseTxBeatPacket(lane)
    io.responseTxBeatIndex(lane) :=
      transport.io.responseTxBeatIndex(lane)
    io.requestRxPacketValid(lane) :=
      transport.io.requestRxPacketValid(lane)
    io.requestRxPacket(lane) :=
      transport.io.requestRxPacket(lane)
    io.responseRxPacketValid(lane) :=
      transport.io.responseRxPacketValid(lane)
    io.responseRxPacket(lane) :=
      transport.io.responseRxPacket(lane)
    io.requestRxDequeueValid(lane) :=
      transport.io.requestRxDequeueValid(lane)
    io.requestRxDequeuePacket(lane) :=
      transport.io.requestRxDequeuePacket(lane)
    io.responseRxDequeueValid(lane) :=
      transport.io.responseRxDequeueValid(lane)
    io.responseRxDequeuePacket(lane) :=
      transport.io.responseRxDequeuePacket(lane)
    io.requestRxFifoOccupancy(lane) :=
      transport.io.requestRxFifoOccupancy(lane)
    io.responseRxFifoOccupancy(lane) :=
      transport.io.responseRxFifoOccupancy(lane)
    io.requestCreditDebitValid(lane) :=
      transport.io.requestCreditDebitValid(lane)
    io.requestCreditDebitPacket(lane) :=
      transport.io.requestCreditDebitPacket(lane)
    io.responseCreditDebitValid(lane) :=
      transport.io.responseCreditDebitValid(lane)
    io.responseCreditDebitPacket(lane) :=
      transport.io.responseCreditDebitPacket(lane)
    io.requestCreditReturnValid(lane) :=
      transport.io.requestCreditReturnValid(lane)
    io.requestCreditReturnPacket(lane) :=
      transport.io.requestCreditReturnPacket(lane)
    io.responseCreditReturnValid(lane) :=
      transport.io.responseCreditReturnValid(lane)
    io.responseCreditReturnPacket(lane) :=
      transport.io.responseCreditReturnPacket(lane)
  }
}
