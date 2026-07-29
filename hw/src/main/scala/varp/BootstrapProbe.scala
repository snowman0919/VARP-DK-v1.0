package varp

import spinal.core._

class BootstrapProbe extends Component {
  val io = new Bundle {
    val input = in UInt (8 bits)
    val output = out UInt (8 bits)
  }

  io.output := io.input
}

object GenerateBootstrapProbe extends App {
  SpinalConfig(
    targetDirectory = "generated/bootstrap",
    oneFilePerComponent = true
  ).generateVerilog(new BootstrapProbe)
}
