package varp

import java.nio.file.Files

import org.scalatest.funsuite.AnyFunSuite
import spinal.core.SpinalConfig

class BootstrapProbeSpec extends AnyFunSuite {
  test("SpinalHDL elaborates the bootstrap probe") {
    val output = Files.createTempDirectory("varp-bootstrap-probe")
    val report = SpinalConfig(
      targetDirectory = output.toString,
      oneFilePerComponent = true
    ).generateVerilog(new BootstrapProbe)

    assert(report.toplevelName == "BootstrapProbe")
    assert(Files.isRegularFile(output.resolve("BootstrapProbe.v")))
  }
}
