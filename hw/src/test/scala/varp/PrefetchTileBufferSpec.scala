package varp

import org.scalatest.funsuite.AnyFunSuite
import spinal.core.sim._
import varp.memory._

object PrefetchTileBufferSpec {
  final case class Command(
      operation: Int,
      stream: Int = 0,
      tile: Long = 0,
      address: BigInt = 0,
      length: Int = 128,
      line: Int = 0,
      slot: Int = 0,
      generation: Long = 0,
      memoryEdge: Long = -1,
      demandRequest: BigInt = 0,
      epoch: Long = 0,
      dataTag: BigInt = 0,
      idExhausted: Boolean = false,
      externalDeduplicate: Boolean = false
  )

  final case class Result(
      accepted: Boolean,
      deduplicated: Boolean,
      noSlot: Boolean,
      invalid: Boolean,
      hit: Boolean,
      joined: Boolean,
      miss: Boolean,
      useful: Boolean,
      drainViolation: Boolean,
      wastedLines: Int,
      slot: Int,
      generation: Long
  )

  final case class FillToken(
      stream: Int,
      tile: Long,
      address: BigInt,
      length: Int,
      line: Int,
      slot: Int,
      generation: Long
  )
}

class PrefetchTileBufferSpec extends AnyFunSuite {
  import PrefetchTileBufferSpec._

  private def initialize(dut: PrefetchTileBuffer): Unit = {
    dut.io.command.valid #= false
    dut.io.command.payload.operation #= 0
    dut.io.command.payload.streamId #= 0
    dut.io.command.payload.tileId #= 0
    dut.io.command.payload.addressBytes #= 0
    dut.io.command.payload.lengthBytes #= 0
    dut.io.command.payload.lineIndex #= 0
    dut.io.command.payload.slotId #= 0
    dut.io.command.payload.generation #= 0
    dut.io.command.payload.memoryEdge #= 0
    dut.io.command.payload.demandRequest #= 0
    dut.io.command.payload.epoch #= 0
    dut.io.command.payload.dataTag #= 0
    dut.io.command.payload.idExhausted #= false
    dut.io.command.payload.externalDeduplicate #= false
    dut.clockDomain.forkStimulus(period = 10)
    dut.clockDomain.waitSampling()
  }

  private def submit(
      dut: PrefetchTileBuffer,
      command: Command
  ): (Result, Option[FillToken]) = {
    dut.io.command.payload.operation #= command.operation
    dut.io.command.payload.streamId #= command.stream
    dut.io.command.payload.tileId #= command.tile
    dut.io.command.payload.addressBytes #= command.address
    dut.io.command.payload.lengthBytes #= command.length
    dut.io.command.payload.lineIndex #= command.line
    dut.io.command.payload.slotId #= command.slot
    dut.io.command.payload.generation #= command.generation
    dut.io.command.payload.memoryEdge #=
      (if (command.memoryEdge >= 0) command.memoryEdge
       else simTime() / 10)
    dut.io.command.payload.demandRequest #= command.demandRequest
    dut.io.command.payload.epoch #= command.epoch
    dut.io.command.payload.dataTag #= command.dataTag
    dut.io.command.payload.idExhausted #= command.idExhausted
    dut.io.command.payload.externalDeduplicate #=
      command.externalDeduplicate
    dut.io.command.valid #= true
    sleep(1)
    assert(dut.io.command.ready.toBoolean)
    dut.clockDomain.waitSampling()
    dut.io.command.valid #= false
    sleep(1)
    assert(dut.io.result.valid.toBoolean)

    val result = Result(
      accepted = dut.io.result.payload.accepted.toBoolean,
      deduplicated = dut.io.result.payload.deduplicated.toBoolean,
      noSlot = dut.io.result.payload.noSlot.toBoolean,
      invalid = dut.io.result.payload.invalid.toBoolean,
      hit = dut.io.result.payload.hit.toBoolean,
      joined = dut.io.result.payload.joined.toBoolean,
      miss = dut.io.result.payload.miss.toBoolean,
      useful = dut.io.result.payload.useful.toBoolean,
      drainViolation = dut.io.result.payload.drainViolation.toBoolean,
      wastedLines = dut.io.result.payload.wastedLines.toBigInt.toInt,
      slot = dut.io.result.payload.slotId.toBigInt.toInt,
      generation = dut.io.result.payload.generation.toBigInt.toLong
    )
    val fill =
      if (dut.io.fillToken.valid.toBoolean) {
        Some(
          FillToken(
            stream = dut.io.fillToken.payload.streamId.toBigInt.toInt,
            tile = dut.io.fillToken.payload.tileId.toBigInt.toLong,
            address = dut.io.fillToken.payload.addressBytes.toBigInt,
            length =
              dut.io.fillToken.payload.lengthBytes.toBigInt.toInt,
            line = dut.io.fillToken.payload.lineIndex.toBigInt.toInt,
            slot = dut.io.fillToken.payload.slotId.toBigInt.toInt,
            generation =
              dut.io.fillToken.payload.generation.toBigInt.toLong
          )
        )
      } else {
        None
      }
    result -> fill
  }

  private def candidate(
      stream: Int,
      tile: Long,
      address: BigInt,
      line: Int,
      externalDeduplicate: Boolean = false
  ): Command =
    Command(
      operation = PrefetchTileBufferOp.Candidate,
      stream = stream,
      tile = tile,
      address = address,
      line = line,
      externalDeduplicate = externalDeduplicate
    )

  private def demand(token: FillToken): Command =
    Command(
      operation = PrefetchTileBufferOp.Demand,
      stream = token.stream,
      tile = token.tile,
      address = token.address,
      length = token.length,
      line = token.line
    )

  private def fill(token: FillToken, generationDelta: Long = 0): Command =
    Command(
      operation = PrefetchTileBufferOp.Fill,
      stream = token.stream,
      tile = token.tile,
      address = token.address,
      length = token.length,
      line = token.line,
      slot = token.slot,
      generation = token.generation + generationDelta
    )

  test(
    "36-line buffer conserves useful and wasted lines across join eviction and drain"
  ) {
    SimConfig.withVerilator
      .compile(new PrefetchTileBuffer(activeLines = 36))
      .doSim(seed = 0x510) { dut =>
        initialize(dut)
        assert(dut.io.activeTiles.toBigInt == 0)
        assert(dut.io.peakTiles.toBigInt == 0)

        val (tile10Accept, tile10FillOpt) =
          submit(dut, candidate(3, 10, 0x1000, 0))
        val tile10Fill = tile10FillOpt.get
        assert(tile10Accept.accepted)
        assert(tile10Accept.slot == 0)
        assert(tile10Accept.generation == 1)
        assert(dut.io.slotState(0).toBigInt ==
          PrefetchTileBufferSlotState.Filling)

        val (duplicateInFlight, duplicateToken) =
          submit(dut, candidate(3, 10, 0x1000, 7))
        assert(duplicateInFlight.deduplicated)
        assert(duplicateToken.isEmpty)
        assert(dut.io.prefetchIssued.toBigInt == 1)

        val (externalDuplicate, _) =
          submit(
            dut,
            candidate(
              3,
              99,
              0x9900,
              0,
              externalDeduplicate = true
            )
          )
        assert(externalDuplicate.deduplicated)
        assert(dut.io.activeTiles.toBigInt == 1)

        val (_, tile20FillOpt) =
          submit(dut, candidate(3, 20, 0x2000, 0))
        val tile20Fill = tile20FillOpt.get
        assert(tile20Fill.slot == 1)
        assert(dut.io.activeTiles.toBigInt == 2)
        assert(dut.io.peakTiles.toBigInt == 2)

        val (noSlot, noSlotToken) =
          submit(dut, candidate(3, 30, 0x3000, 0))
        assert(noSlot.noSlot)
        assert(noSlotToken.isEmpty)
        assert(dut.io.prefetchNoSlot.toBigInt == 1)

        val (joined, _) =
          submit(dut, demand(tile10Fill).copy(line = 9))
        assert(joined.joined)
        assert(dut.io.waiterLines.toBigInt == 1)
        val (duplicateWaiter, _) =
          submit(dut, demand(tile10Fill).copy(line = 11))
        assert(duplicateWaiter.invalid)

        val (wrongGeneration, _) =
          submit(dut, fill(tile10Fill, generationDelta = 1))
        assert(wrongGeneration.invalid)
        assert(dut.io.inFlightLines.toBigInt == 2)

        val (joinedFill, _) = submit(dut, fill(tile10Fill))
        assert(joinedFill.accepted && joinedFill.useful)
        assert(dut.io.prefetchUseful.toBigInt == 1)
        assert(dut.io.waiterLines.toBigInt == 0)
        assert(dut.io.slotState(0).toBigInt ==
          PrefetchTileBufferSlotState.AllocatedEmpty)

        val (tile30Accept, tile30FillOpt) =
          submit(dut, candidate(3, 30, 0x3000, 0))
        val tile30Fill = tile30FillOpt.get
        assert(tile30Accept.accepted && tile30Accept.slot == 0)
        assert(tile30Accept.generation == 2)

        val (lateOldFill, _) = submit(dut, fill(tile10Fill))
        assert(lateOldFill.invalid)

        submit(dut, fill(tile30Fill))
        val (duplicateValid, _) =
          submit(dut, candidate(3, 30, 0x3000, 5))
        assert(duplicateValid.deduplicated)

        submit(dut, fill(tile20Fill))
        val (validHit, _) =
          submit(dut, demand(tile20Fill).copy(line = 8))
        assert(validHit.hit && validHit.useful && !validHit.miss)
        assert(dut.io.prefetchUseful.toBigInt == 2)

        val (tile40Accept, tile40FillOpt) =
          submit(dut, candidate(3, 40, 0x4000, 0))
        val tile40Fill = tile40FillOpt.get
        assert(tile40Accept.accepted)
        assert(tile40Accept.slot == 0)
        assert(tile40Accept.wastedLines == 1)
        assert(dut.io.prefetchWasted.toBigInt == 1)
        submit(dut, fill(tile40Fill))

        val (_, tile20Line1FillOpt) =
          submit(dut, candidate(3, 20, 0x2080, 1))
        submit(dut, fill(tile20Line1FillOpt.get))

        val (drain, _) =
          submit(dut, Command(PrefetchTileBufferOp.Drain))
        assert(drain.accepted && !drain.drainViolation)
        assert(drain.wastedLines == 2)
        assert(dut.io.activeTiles.toBigInt == 0)
        assert(dut.io.inFlightLines.toBigInt == 0)
        assert(dut.io.validLines.toBigInt == 0)
        assert(dut.io.waiterLines.toBigInt == 0)
        assert(dut.io.peakTiles.toBigInt == 2)
        assert(dut.io.prefetchIssued.toBigInt == 5)
        assert(dut.io.prefetchUseful.toBigInt == 2)
        assert(dut.io.prefetchWasted.toBigInt == 3)
        assert(
          dut.io.prefetchIssued.toBigInt ==
            dut.io.prefetchUseful.toBigInt +
              dut.io.prefetchWasted.toBigInt
        )
        assert(dut.io.prefetchDeduplicated.toBigInt == 3)
        assert(dut.io.correctnessErrors.toBigInt == 3)
      }
  }

  test("32-line bounds and pinned final-drain invariant are exact") {
    SimConfig.withVerilator
      .compile(new PrefetchTileBuffer(activeLines = 32))
      .doSim(seed = 0x511) { dut =>
        initialize(dut)

        val (line31, line31FillOpt) =
          submit(dut, candidate(7, 1, 0x1f80, 31))
        assert(line31.accepted)
        val line31Fill = line31FillOpt.get

        val (line32, line32Token) =
          submit(dut, candidate(7, 1, 0x1f80, 32))
        assert(line32.invalid && !line32.deduplicated)
        assert(line32Token.isEmpty)
        assert(dut.io.invalidCandidates.toBigInt == 1)

        val (badDrain, _) =
          submit(dut, Command(PrefetchTileBufferOp.Drain))
        assert(badDrain.drainViolation && !badDrain.accepted)
        assert(dut.io.activeTiles.toBigInt == 1)
        assert(dut.io.inFlightLines.toBigInt == 1)

        submit(dut, fill(line31Fill))
        val (goodDrain, _) =
          submit(dut, Command(PrefetchTileBufferOp.Drain))
        assert(goodDrain.accepted)
        assert(goodDrain.wastedLines == 1)
        assert(dut.io.activeTiles.toBigInt == 0)
        assert(dut.io.peakTiles.toBigInt == 1)
        assert(dut.io.prefetchIssued.toBigInt == 1)
        assert(dut.io.prefetchUseful.toBigInt == 0)
        assert(dut.io.prefetchWasted.toBigInt == 1)
        assert(dut.io.correctnessErrors.toBigInt == 1)
      }
  }

  test("equal-edge LRU replacement uses the lexical tile key") {
    SimConfig.withVerilator
      .compile(new PrefetchTileBuffer(activeLines = 36))
      .doSim(seed = 0x512) { dut =>
        initialize(dut)

        val (_, tile30FillOpt) =
          submit(dut, candidate(1, 30, 0x3000, 0))
        val tile30Fill = tile30FillOpt.get
        submit(dut, fill(tile30Fill))

        val (_, tile20FillOpt) =
          submit(dut, candidate(1, 20, 0x2000, 0))
        val tile20Fill = tile20FillOpt.get
        submit(dut, fill(tile20Fill))

        val (hit30, _) =
          submit(dut, demand(tile30Fill).copy(memoryEdge = 100))
        val (hit20, _) =
          submit(dut, demand(tile20Fill).copy(memoryEdge = 100))
        assert(hit30.hit && hit20.hit)

        val (replacement, replacementFill) =
          submit(
            dut,
            candidate(1, 40, 0x4000, 0).copy(memoryEdge = 101)
          )
        assert(replacement.accepted)
        assert(
          replacement.slot == 1,
          "lexically smaller (stream,tile) must lose an equal-edge LRU tie"
        )
        assert(replacement.generation == 2)
        assert(replacementFill.get.slot == 1)
        assert(dut.io.activeTiles.toBigInt == 2)
        assert(dut.io.peakTiles.toBigInt == 2)
      }
  }
}
