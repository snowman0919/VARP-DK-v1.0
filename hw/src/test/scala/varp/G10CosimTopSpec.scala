package varp

import java.nio.file.{Files, Paths}

import org.scalatest.funsuite.AnyFunSuite
import varp.cosim._

class G10CosimTopSpec extends AnyFunSuite {
  test("direct G10 top elaborates a structural chip-link bypass") {
    val target = "build/g10-direct-top-spec"
    val report = GenerateG10DirectCosimTop.generate(
      G10DirectConfig(
        channels = 4,
        queueKey = "fifo",
        mapperKey = "linear",
        memoryQueueDepth = 8,
        tileStrideBytes = 4096,
        addressLimit = BigInt(1) << 64,
        consumerNumerator = 16,
        consumerDenominator = 1
      ),
      target
    )
    assert(report.toplevelName == "G10DirectCosimTop")
    val verilog =
      Files.readString(Paths.get(target, "G10DirectCosimTop.v"))
    assert(!verilog.contains("G05CdcTransport"))
    assert(!verilog.contains("ChipLinkEndpoint"))
    assert(verilog.contains("structuralLinkBypass"))
  }

  test("linked G10 top consumes non-default matrix parameters") {
    val target = "build/g10-linked-top-spec"
    val report = GenerateG10LinkedCosimTop.generate(
      G10LinkedConfig(
        channels = 4,
        queueKey = "priority",
        mapperKey = "bank_aware",
        prefetchKey = "fixed_distance",
        prefetchDistanceTiles = 8,
        linkCount = 4,
        linkWidthBits = 32,
        fixedLatencyCycles = 8,
        linkFifoDepth = 16,
        creditDepth = 2,
        memoryQueueDepth = 32,
        tileStrideBytes = 4608,
        addressLimit = BigInt(1) << 64,
        consumerNumerator = 3,
        consumerDenominator = 2
      ),
      target
    )
    assert(report.toplevelName == "G10LinkedCosimTop")
    val verilog =
      Files.readString(Paths.get(target, "G10LinkedCosimTop.v"))
    assert(verilog.contains("requestCredits_3"))
    assert(verilog.contains("memoryQueueOccupancy"))
  }
}
