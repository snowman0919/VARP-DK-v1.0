package varp.memory

import spinal.core._
import spinal.lib._

object PrefetchTileBufferOp {
  val Candidate = 0
  val Demand = 1
  val Fill = 2
  val Drain = 3
}

object PrefetchTileBufferLineState {
  val Empty = 0
  val InFlight = 1
  val Valid = 2
}

object PrefetchTileBufferSlotState {
  val Unallocated = 0
  val AllocatedEmpty = 1
  val Filling = 2
  val Valid = 3
  val FillingValid = 4
}

case class PrefetchTileBufferCommand() extends Bundle {
  val operation = UInt(2 bits)
  val streamId = UInt(16 bits)
  val tileId = UInt(32 bits)
  val addressBytes = UInt(64 bits)
  val lengthBytes = UInt(32 bits)
  val lineIndex = UInt(6 bits)
  val slotId = UInt(1 bits)
  val generation = UInt(32 bits)
  // Several serialized commands may represent the same logical memory edge.
  // Keeping the edge explicit preserves the contract's equal-edge LRU tie.
  val memoryEdge = UInt(32 bits)
  val demandRequest = Bits(256 bits)
  val epoch = UInt(32 bits)
  val dataTag = Bits(64 bits)
  val idExhausted = Bool()

  // Integration supplies this for candidates matching a queued/selected
  // demand or an independently issued demand line.
  val externalDeduplicate = Bool()
}

case class PrefetchTileBufferResult() extends Bundle {
  val operation = UInt(2 bits)
  val accepted = Bool()
  val deduplicated = Bool()
  val noSlot = Bool()
  val invalid = Bool()
  val hit = Bool()
  val joined = Bool()
  val miss = Bool()
  val useful = Bool()
  val idExhausted = Bool()
  val drainViolation = Bool()
  val wastedLines = UInt(7 bits)
  val slotId = UInt(1 bits)
  val generation = UInt(32 bits)
  val demandRequest = Bits(256 bits)
  val epoch = UInt(32 bits)
  val dataTag = Bits(64 bits)
}

case class PrefetchTileBufferFillToken() extends Bundle {
  val streamId = UInt(16 bits)
  val tileId = UInt(32 bits)
  val addressBytes = UInt(64 bits)
  val lengthBytes = UInt(32 bits)
  val lineIndex = UInt(6 bits)
  val slotId = UInt(1 bits)
  val generation = UInt(32 bits)
}

/**
  * Exact two-slot G10-E prefetch tile/line state machine.
  *
  * Commands are accepted one per adapter cycle. An integration adapter
  * serializes callbacks, waiter service, demand lookup, and candidates in the
  * ordering required by the G10 scientific execution contract; commands from
  * one logical edge carry the same memoryEdge. Fill tokens contain a slot
  * generation, so a callback can never insert into a recycled tile.
  */
class PrefetchTileBuffer(val activeLines: Int) extends Component {
  require(
    activeLines == 32 || activeLines == 36,
    "G10 workloads have exactly 32 or 36 canonical lines"
  )

  private val SlotCount = 2
  private val LineCount = activeLines
  private val Empty = PrefetchTileBufferLineState.Empty
  private val InFlight = PrefetchTileBufferLineState.InFlight
  private val Valid = PrefetchTileBufferLineState.Valid

  val io = new Bundle {
    val command = slave Stream (PrefetchTileBufferCommand())
    val result = master Flow (PrefetchTileBufferResult())
    val fillToken = master Flow (PrefetchTileBufferFillToken())

    val activeTiles = out UInt (2 bits)
    val peakTiles = out UInt (2 bits)
    val inFlightLines = out UInt (7 bits)
    val validLines = out UInt (7 bits)
    val waiterLines = out UInt (7 bits)
    val slotState = out Vec (UInt(3 bits), SlotCount)

    val prefetchIssued = out UInt (32 bits)
    val prefetchUseful = out UInt (32 bits)
    val prefetchWasted = out UInt (32 bits)
    val prefetchDeduplicated = out UInt (32 bits)
    val prefetchNoSlot = out UInt (32 bits)
    val prefetchIdExhausted = out UInt (32 bits)
    val invalidCandidates = out UInt (32 bits)
    val correctnessErrors = out UInt (32 bits)
  }

  val allocated = Vec.fill(SlotCount)(Reg(Bool()) init (False))
  val slotStream = Vec.fill(SlotCount)(Reg(UInt(16 bits)) init (0))
  val slotTile = Vec.fill(SlotCount)(Reg(UInt(32 bits)) init (0))
  val slotGeneration =
    Vec.fill(SlotCount)(Reg(UInt(32 bits)) init (0))
  val slotLastUse = Vec.fill(SlotCount)(Reg(UInt(32 bits)) init (0))

  val lineState = Vec.fill(SlotCount)(
    Vec.fill(LineCount)(Reg(UInt(2 bits)) init (Empty))
  )
  val lineAddress = Vec.fill(SlotCount)(
    Vec.fill(LineCount)(Reg(UInt(64 bits)) init (0))
  )
  val lineLength = Vec.fill(SlotCount)(
    Vec.fill(LineCount)(Reg(UInt(32 bits)) init (0))
  )
  val lineWaiter = Vec.fill(SlotCount)(
    Vec.fill(LineCount)(Reg(Bool()) init (False))
  )
  val lineWaiterRequest = Vec.fill(SlotCount)(
    Vec.fill(LineCount)(Reg(Bits(256 bits)) init (0))
  )
  val lineWaiterEpoch = Vec.fill(SlotCount)(
    Vec.fill(LineCount)(Reg(UInt(32 bits)) init (0))
  )
  val lineDataTag = Vec.fill(SlotCount)(
    Vec.fill(LineCount)(Reg(Bits(64 bits)) init (0))
  )

  val issued = Reg(UInt(32 bits)) init (0)
  val useful = Reg(UInt(32 bits)) init (0)
  val wasted = Reg(UInt(32 bits)) init (0)
  val deduplicated = Reg(UInt(32 bits)) init (0)
  val noSlot = Reg(UInt(32 bits)) init (0)
  val idExhausted = Reg(UInt(32 bits)) init (0)
  val invalidCandidates = Reg(UInt(32 bits)) init (0)
  val correctnessErrors = Reg(UInt(32 bits)) init (0)
  val peakTiles = Reg(UInt(2 bits)) init (0)

  val resultValid = Reg(Bool()) init (False)
  val resultPayload = Reg(PrefetchTileBufferResult())
  val fillValid = Reg(Bool()) init (False)
  val fillPayload = Reg(PrefetchTileBufferFillToken())
  resultValid := False
  fillValid := False
  io.result.valid := resultValid
  io.result.payload := resultPayload
  io.fillToken.valid := fillValid
  io.fillToken.payload := fillPayload
  io.command.ready := True

  val slotInFlight = Vec(Bool(), SlotCount)
  val slotValid = Vec(Bool(), SlotCount)
  val slotWaiter = Vec(Bool(), SlotCount)
  val slotValidCount = Vec(UInt(7 bits), SlotCount)
  for (slot <- 0 until SlotCount) {
    val inFlightBits = Bits(LineCount bits)
    val validBits = Bits(LineCount bits)
    val waiterBits = Bits(LineCount bits)
    for (line <- 0 until LineCount) {
      inFlightBits(line) := lineState(slot)(line) === InFlight
      validBits(line) := lineState(slot)(line) === Valid
      waiterBits(line) := lineWaiter(slot)(line)
    }
    slotInFlight(slot) := inFlightBits.orR
    slotValid(slot) := validBits.orR
    slotWaiter(slot) := waiterBits.orR
    slotValidCount(slot) := CountOne(validBits).resize(7)

    io.slotState(slot) :=
      U(PrefetchTileBufferSlotState.Unallocated, 3 bits)
    when(allocated(slot)) {
      io.slotState(slot) :=
        U(PrefetchTileBufferSlotState.AllocatedEmpty, 3 bits)
      when(slotInFlight(slot) && !slotValid(slot)) {
        io.slotState(slot) :=
          U(PrefetchTileBufferSlotState.Filling, 3 bits)
      }
      when(!slotInFlight(slot) && slotValid(slot)) {
        io.slotState(slot) :=
          U(PrefetchTileBufferSlotState.Valid, 3 bits)
      }
      when(slotInFlight(slot) && slotValid(slot)) {
        io.slotState(slot) :=
          U(PrefetchTileBufferSlotState.FillingValid, 3 bits)
      }
    }
  }

  val activeTiles =
    allocated(0).asUInt.resize(2) + allocated(1).asUInt.resize(2)
  val allInFlight = Bits((SlotCount * LineCount) bits)
  val allValid = Bits((SlotCount * LineCount) bits)
  val allWaiters = Bits((SlotCount * LineCount) bits)
  for (slot <- 0 until SlotCount; line <- 0 until LineCount) {
    val flat = slot * LineCount + line
    allInFlight(flat) := lineState(slot)(line) === InFlight
    allValid(flat) := lineState(slot)(line) === Valid
    allWaiters(flat) := lineWaiter(slot)(line)
  }
  val totalInFlight = CountOne(allInFlight).resize(7)
  val totalValid = CountOne(allValid).resize(7)
  val totalWaiters = CountOne(allWaiters).resize(7)

  io.activeTiles := activeTiles
  io.peakTiles := peakTiles
  io.inFlightLines := totalInFlight
  io.validLines := totalValid
  io.waiterLines := totalWaiters
  io.prefetchIssued := issued
  io.prefetchUseful := useful
  io.prefetchWasted := wasted
  io.prefetchDeduplicated := deduplicated
  io.prefetchNoSlot := noSlot
  io.prefetchIdExhausted := idExhausted
  io.invalidCandidates := invalidCandidates
  io.correctnessErrors := correctnessErrors

  val command = io.command.payload
  val lineInRange = command.lineIndex < activeLines
  val tableIndex = command.lineIndex.resize(log2Up(LineCount))
  val keyMatches = Vec(Bool(), SlotCount)
  val exactLineMatches = Vec(Bool(), SlotCount)
  val matchedLineIndex =
    Vec(UInt(log2Up(LineCount) bits), SlotCount)
  for (slot <- 0 until SlotCount) {
    keyMatches(slot) :=
      allocated(slot) &&
        slotStream(slot) === command.streamId &&
        slotTile(slot) === command.tileId
    val lineKeyMatches = Bits(LineCount bits)
    matchedLineIndex(slot) := U(0, log2Up(LineCount) bits)
    for (line <- 0 until LineCount) {
      lineKeyMatches(line) :=
        keyMatches(slot) &&
          lineState(slot)(line) =/= Empty &&
          lineAddress(slot)(line) === command.addressBytes &&
          lineLength(slot)(line) === command.lengthBytes
    }
    // A line key is unique. Lowest-index priority is deterministic if corrupt
    // state ever contains a duplicate key.
    for (line <- (0 until LineCount).reverse) {
      when(lineKeyMatches(line)) {
        matchedLineIndex(slot) :=
          U(line, log2Up(LineCount) bits)
      }
    }
    exactLineMatches(slot) := lineKeyMatches.orR
  }

  val emptySlotAvailable = !allocated(0) || !allocated(1)
  val emptySlotId = Mux(!allocated(0), U(0, 1 bits), U(1, 1 bits))
  val slotPinned = Vec(Bool(), SlotCount)
  for (slot <- 0 until SlotCount) {
    slotPinned(slot) := slotInFlight(slot) || slotWaiter(slot)
  }
  val lexicalSlot0First =
    slotStream(0) < slotStream(1) ||
      (
        slotStream(0) === slotStream(1) &&
          slotTile(0) <= slotTile(1)
      )
  val slot0Lru =
    slotLastUse(0) < slotLastUse(1) ||
      (
        slotLastUse(0) === slotLastUse(1) &&
          lexicalSlot0First
      )
  val replacementAvailable = !slotPinned(0) || !slotPinned(1)
  val replacementSlot = UInt(1 bits)
  replacementSlot := U(0, 1 bits)
  when(slotPinned(0)) {
    replacementSlot := U(1, 1 bits)
  } elsewhen (slotPinned(1)) {
    replacementSlot := U(0, 1 bits)
  } otherwise {
    replacementSlot := Mux(slot0Lru, U(0, 1 bits), U(1, 1 bits))
  }

  val matchingSlot = Mux(keyMatches(0), U(0, 1 bits), U(1, 1 bits))
  val tilePresent = keyMatches(0) || keyMatches(1)
  val selectedSlot =
    Mux(
      tilePresent,
      matchingSlot,
      Mux(emptySlotAvailable, emptySlotId, replacementSlot)
    )
  val selectedGeneration =
    Mux(
      tilePresent,
      slotGeneration(selectedSlot),
      slotGeneration(selectedSlot) + 1
    )

  when(io.command.fire) {
    resultValid := True
    resultPayload.operation := command.operation
    resultPayload.accepted := False
    resultPayload.deduplicated := False
    resultPayload.noSlot := False
    resultPayload.invalid := False
    resultPayload.hit := False
    resultPayload.joined := False
    resultPayload.miss := False
    resultPayload.useful := False
    resultPayload.idExhausted := False
    resultPayload.drainViolation := False
    resultPayload.wastedLines := U(0, 7 bits)
    resultPayload.slotId := U(0, 1 bits)
    resultPayload.generation := U(0, 32 bits)
    resultPayload.demandRequest := B(0, 256 bits)
    resultPayload.epoch := U(0, 32 bits)
    resultPayload.dataTag := B(0, 64 bits)

    switch(command.operation) {
      is(PrefetchTileBufferOp.Candidate) {
        val indexedLineOccupied =
          tilePresent &&
            lineInRange &&
            lineState(matchingSlot)(tableIndex) =/= Empty
        val exactDuplicate =
          exactLineMatches(0) || exactLineMatches(1)

        when(!lineInRange) {
          resultPayload.invalid := True
          invalidCandidates := invalidCandidates + 1
        } elsewhen (command.externalDeduplicate || exactDuplicate) {
          resultPayload.deduplicated := True
          deduplicated := deduplicated + 1
        } elsewhen (indexedLineOccupied) {
          // Canonical burst indices cannot alias two different line keys.
          resultPayload.invalid := True
          invalidCandidates := invalidCandidates + 1
          correctnessErrors := correctnessErrors + 1
        } elsewhen (!tilePresent && !emptySlotAvailable && !replacementAvailable) {
          resultPayload.noSlot := True
          noSlot := noSlot + 1
        } elsewhen (command.idExhausted) {
          resultPayload.idExhausted := True
          idExhausted := idExhausted + 1
        } otherwise {
          resultPayload.accepted := True
          resultPayload.slotId := selectedSlot
          resultPayload.generation := selectedGeneration
          issued := issued + 1
          slotLastUse(selectedSlot) := command.memoryEdge

          when(!tilePresent) {
            val evictedValid = slotValidCount(selectedSlot)
            when(allocated(selectedSlot)) {
              wasted := wasted + evictedValid.resize(32)
              resultPayload.wastedLines := evictedValid
            } otherwise {
              val afterAllocation = activeTiles + 1
              when(afterAllocation > peakTiles) {
                peakTiles := afterAllocation
              }
            }
            allocated(selectedSlot) := True
            slotStream(selectedSlot) := command.streamId
            slotTile(selectedSlot) := command.tileId
            slotGeneration(selectedSlot) := selectedGeneration
            for (line <- 0 until LineCount) {
              lineState(selectedSlot)(line) := U(Empty, 2 bits)
              lineAddress(selectedSlot)(line) := U(0, 64 bits)
              lineLength(selectedSlot)(line) := U(0, 32 bits)
              lineWaiter(selectedSlot)(line) := False
              lineWaiterRequest(selectedSlot)(line) := B(0, 256 bits)
              lineWaiterEpoch(selectedSlot)(line) := U(0, 32 bits)
              lineDataTag(selectedSlot)(line) := B(0, 64 bits)
            }
          }

          lineState(selectedSlot)(tableIndex) :=
            U(InFlight, 2 bits)
          lineAddress(selectedSlot)(tableIndex) :=
            command.addressBytes
          lineLength(selectedSlot)(tableIndex) :=
            command.lengthBytes
          lineWaiter(selectedSlot)(tableIndex) := False
          lineWaiterRequest(selectedSlot)(tableIndex) := B(0, 256 bits)
          lineWaiterEpoch(selectedSlot)(tableIndex) := U(0, 32 bits)
          lineDataTag(selectedSlot)(tableIndex) := B(0, 64 bits)

          fillValid := True
          fillPayload.streamId := command.streamId
          fillPayload.tileId := command.tileId
          fillPayload.addressBytes := command.addressBytes
          fillPayload.lengthBytes := command.lengthBytes
          fillPayload.lineIndex := command.lineIndex
          fillPayload.slotId := selectedSlot
          fillPayload.generation := selectedGeneration
        }
      }

      is(PrefetchTileBufferOp.Demand) {
        val exactMatch = exactLineMatches(0) || exactLineMatches(1)
        val demandSlot =
          Mux(exactLineMatches(0), U(0, 1 bits), U(1, 1 bits))
        val demandLineIndex = matchedLineIndex(demandSlot)
        resultPayload.demandRequest := command.demandRequest
        resultPayload.epoch := command.epoch
        resultPayload.miss := True
        when(exactMatch) {
          resultPayload.slotId := demandSlot
          resultPayload.generation := slotGeneration(demandSlot)
          when(lineState(demandSlot)(demandLineIndex) === Valid) {
            resultPayload.hit := True
            resultPayload.miss := False
            resultPayload.useful := True
            resultPayload.demandRequest := command.demandRequest
            resultPayload.epoch := command.epoch
            resultPayload.dataTag :=
              lineDataTag(demandSlot)(demandLineIndex)
            lineState(demandSlot)(demandLineIndex) :=
              U(Empty, 2 bits)
            lineWaiter(demandSlot)(demandLineIndex) := False
            useful := useful + 1
            slotLastUse(demandSlot) := command.memoryEdge
          } elsewhen (
            lineState(demandSlot)(demandLineIndex) === InFlight
          ) {
            resultPayload.miss := False
            when(lineWaiter(demandSlot)(demandLineIndex)) {
              resultPayload.invalid := True
              correctnessErrors := correctnessErrors + 1
            } otherwise {
              resultPayload.joined := True
              lineWaiter(demandSlot)(demandLineIndex) := True
              lineWaiterRequest(demandSlot)(demandLineIndex) :=
                command.demandRequest
              lineWaiterEpoch(demandSlot)(demandLineIndex) :=
                command.epoch
              slotLastUse(demandSlot) := command.memoryEdge
            }
          }
        }
      }

      is(PrefetchTileBufferOp.Fill) {
        val fillSlot = command.slotId
        val generationMatches =
          allocated(fillSlot) &&
            slotGeneration(fillSlot) === command.generation &&
            slotStream(fillSlot) === command.streamId &&
            slotTile(fillSlot) === command.tileId
        val fillMatches =
          generationMatches &&
            lineInRange &&
            lineState(fillSlot)(tableIndex) === InFlight &&
            lineAddress(fillSlot)(tableIndex) ===
              command.addressBytes &&
            lineLength(fillSlot)(tableIndex) ===
              command.lengthBytes
        resultPayload.slotId := fillSlot
        resultPayload.generation := command.generation
        when(!fillMatches) {
          resultPayload.invalid := True
          correctnessErrors := correctnessErrors + 1
        } otherwise {
          resultPayload.accepted := True
          when(lineWaiter(fillSlot)(tableIndex)) {
            lineState(fillSlot)(tableIndex) :=
              U(Empty, 2 bits)
            lineWaiter(fillSlot)(tableIndex) := False
            useful := useful + 1
            resultPayload.useful := True
            resultPayload.demandRequest :=
              lineWaiterRequest(fillSlot)(tableIndex)
            resultPayload.epoch :=
              lineWaiterEpoch(fillSlot)(tableIndex)
            resultPayload.dataTag := command.dataTag
            lineWaiterRequest(fillSlot)(tableIndex) := B(0, 256 bits)
            lineWaiterEpoch(fillSlot)(tableIndex) := U(0, 32 bits)
            lineDataTag(fillSlot)(tableIndex) := B(0, 64 bits)
            slotLastUse(fillSlot) := command.memoryEdge
          } otherwise {
            lineState(fillSlot)(tableIndex) :=
              U(Valid, 2 bits)
            lineDataTag(fillSlot)(tableIndex) := command.dataTag
          }
        }
      }

      is(PrefetchTileBufferOp.Drain) {
        val drainWasted =
          slotValidCount(0) + slotValidCount(1)
        val violation = slotPinned(0) || slotPinned(1)
        resultPayload.accepted := !violation
        resultPayload.drainViolation := violation
        resultPayload.wastedLines := drainWasted
        wasted := wasted + drainWasted.resize(32)
        when(violation) {
          correctnessErrors := correctnessErrors + 1
        }
        for (slot <- 0 until SlotCount) {
          for (line <- 0 until LineCount) {
            when(lineState(slot)(line) === Valid) {
              lineState(slot)(line) := U(Empty, 2 bits)
              lineWaiter(slot)(line) := False
              lineWaiterRequest(slot)(line) := B(0, 256 bits)
              lineWaiterEpoch(slot)(line) := U(0, 32 bits)
              lineDataTag(slot)(line) := B(0, 64 bits)
            }
          }
          when(!slotPinned(slot)) {
            allocated(slot) := False
          }
        }
      }
    }
  }

  assert(peakTiles <= 2)
  assert(activeTiles <= 2)
}
