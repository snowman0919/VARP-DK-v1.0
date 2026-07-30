package varp

import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.Path

import org.scalatest.funsuite.AnyFunSuite
import spinal.core.sim._
import varp.cosim._

class G06CosimTopSpec extends AnyFunSuite {
  test("G06 geometry and supported channel contract are fixed") {
    assert(G06CosimTop.SupportedChannels == Vector(1, 2, 4))
    assert(G06CosimTop.LinkCount == 2)
    assert(G06CosimTop.LinkWidthBits == 64)
    assert(G06CosimTop.MemoryQueueDepth == 8)
    assert(G06CosimTop.BurstBytes == 128)
    for (channels <- G06CosimTop.SupportedChannels) {
      val geometry = G06CosimTop.geometry(channels)
      assert(geometry.channels == channels)
      assert(geometry.ranks == 2)
      assert(geometry.banks == 8)
      assert(geometry.rows == 65536)
      assert(geometry.columns == 64)
      assert(geometry.burstBytes == 128)
    }
    assertThrows[IllegalArgumentException] {
      G06CosimTop.geometry(3)
    }
  }

  test("generator emits the same G06 top for one, two, and four channels") {
    val output = Path.of("build", "g06-top-spec")
    val reports = GenerateG06CosimTop.generateAll(output)
    assert(reports.map(_.toplevelName) == Vector.fill(3)("G06CosimTop"))

    for (channels <- G06CosimTop.SupportedChannels) {
      val verilogPath = output.resolve(s"ch$channels/G06CosimTop.v")
      assert(Files.isRegularFile(verilogPath))
      val verilog =
        Files.readString(verilogPath, StandardCharsets.UTF_8)
      for (port <- Vector(
          "io_mainClock",
          "io_linkClock",
          "io_memoryClock",
          "io_request_valid",
          "io_command_valid",
          "io_completion_valid",
          "io_terminal_valid",
          "io_memoryFpgaCycles",
          "io_memoryCommandWaitCycles",
          "io_memoryQueueOccupancyArea",
          "io_parentRequestFire",
          "io_parentResponseFire",
          "io_memoryReorderInsert",
          "io_memoryReorderRelease",
          "io_mainReorderInsert",
          "io_mainReorderRelease",
          "io_consumeValid",
          "io_consumedThisCycle",
          "io_totalWireBytes",
          "io_totalCreditStallCycles"
        )) {
        assert(verilog.contains(port), s"$port missing for $channels channels")
      }
    }
  }

  test("memory metrics are measured-window counters and reset to zero") {
    SimConfig.withVerilator
      .workspacePath("build/g06-metrics-sim")
      .compile(new G06CosimTop(1))
      .doSim(seed = 0x606) { dut =>
        dut.io.currentEpoch #= 1
        dut.io.prefetchDrain #= false
        dut.io.request.valid #= false
        dut.io.request.payload #= 0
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
        dut.io.consumerEnable #= true
        dut.io.measurementEnable #= false

        dut.mainClockDomain.forkStimulus(period = 10)
        dut.linkClockDomain.forkStimulus(period = 14)
        dut.memoryClockDomain.forkStimulus(period = 22)
        dut.memoryClockDomain.waitSampling(4)

        assert(dut.io.memoryFpgaCycles.toBigInt == 0)
        assert(dut.io.memoryCommandWaitCycles.toBigInt == 0)
        assert(dut.io.memoryQueueOccupancyArea.toBigInt == 0)

        dut.io.measurementEnable #= true
        sleep(1)
        dut.memoryClockDomain.waitSampling(4)
        sleep(1)
        assert(dut.io.memoryFpgaCycles.toBigInt == 4)
        assert(dut.io.memoryCommandWaitCycles.toBigInt == 0)
        assert(dut.io.memoryQueueOccupancyArea.toBigInt == 0)

        dut.io.memoryReset #= true
        sleep(1)
        assert(dut.io.memoryFpgaCycles.toBigInt == 0)
        assert(dut.io.memoryCommandWaitCycles.toBigInt == 0)
        assert(dut.io.memoryQueueOccupancyArea.toBigInt == 0)
      }
  }
}
