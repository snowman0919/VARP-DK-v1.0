package varp.cosim

import spinal.core._

/**
  * One generated module identity for every G10 structural elaboration.
  *
  * Direct and linked structures remain compile-time distinct—the direct form
  * contains no chip-link hierarchy—but the native manager always compiles
  * against `VG10CosimTop`.
  */
object GenerateG10CosimTop {
  private def spinal(targetDirectory: String) =
    SpinalConfig(
      targetDirectory = targetDirectory,
      headerWithRepoHash = false
    )

  def direct(config: G10DirectConfig, targetDirectory: String) = {
    spinal(targetDirectory).generateVerilog {
      val top = new G10DirectCosimTop(config)
      top.setDefinitionName("G10CosimTop")
      top
    }
  }

  def linked(config: G10LinkedConfig, targetDirectory: String) = {
    spinal(targetDirectory).generateVerilog {
      val top = new G10LinkedCosimTop(config)
      top.setDefinitionName("G10CosimTop")
      top
    }
  }
}
