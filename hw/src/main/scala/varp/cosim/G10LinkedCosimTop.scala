package varp.cosim

import spinal.core._
import varp.plugins.PolicyRegistry

/** Compile-time parameters for one linked G10 elaboration.
  *
  * Runtime-only values (seed, repetition, workload bytes, clock periods, and
  * DRAM profile path) deliberately do not appear here.
  */
final case class G10LinkedConfig(
    channels: Int,
    queueKey: String,
    mapperKey: String,
    prefetchKey: String,
    prefetchDistanceTiles: Int,
    linkCount: Int,
    linkWidthBits: Int,
    fixedLatencyCycles: Int,
    linkFifoDepth: Int,
    creditDepth: Int,
    creditReturnCycles: Int,
    headerBytes: Int,
    crcBytes: Int,
    errorRatePpm: Int,
    errorSeed: BigInt,
    memoryQueueDepth: Int,
    tileStrideBytes: BigInt,
    addressLimit: BigInt,
    consumerNumerator: Int,
    consumerDenominator: Int,
    workloadLineCount: Int,
    enableEPrefetchBuffer: Boolean
) {
  require(Set(1, 2, 4).contains(channels), "channels must be 1, 2, or 4")
  require(Set(1, 2, 4).contains(linkCount), "link count must be 1, 2, or 4")
  require(
    Set(32, 64, 128, 256).contains(linkWidthBits),
    "link width must be 32, 64, 128, or 256 bits"
  )
  require(
    Set(1, 2, 4, 8).contains(fixedLatencyCycles),
    "fixed link latency must be 1, 2, 4, or 8 cycles"
  )
  require(
    Set(2, 4, 8, 16).contains(linkFifoDepth),
    "link FIFO depth must be 2, 4, 8, or 16"
  )
  require(
    Set(2, 4, 8, 16).contains(creditDepth) &&
      creditDepth <= linkFifoDepth,
    "link credit depth must be 2, 4, 8, or 16 and not exceed FIFO depth"
  )
  require(
    creditReturnCycles == 2,
    "G10 fixes credit return at two cycles"
  )
  require(headerBytes == 8, "G10 fixes the link header at eight bytes")
  require(crcBytes == 0, "G10 disables link CRC")
  require(errorRatePpm == 0, "G10 disables link error injection")
  require(errorSeed == 1, "G10 fixes the inactive error seed at one")
  require(
    Set(4, 8, 16, 32).contains(memoryQueueDepth),
    "memory queue depth must be 4, 8, 16, or 32"
  )
  require(tileStrideBytes > 0 && tileStrideBytes % 128 == 0)
  require(addressLimit > tileStrideBytes && addressLimit <= (BigInt(1) << 64))
  require(consumerNumerator > 0 && consumerDenominator > 0)
  require(
    workloadLineCount == 32 || workloadLineCount == 36,
    "G10 workload line count must be 32 or 36"
  )
  require(
    !enableEPrefetchBuffer || prefetchKey != "none",
    "E prefetch buffering requires an enabled prefetch policy"
  )
}

/** Parameterized linked C/D/E top.
  *
  * This class intentionally reuses the reviewed G06 observation surface while
  * replacing every previously fixed policy, link, queue, and consumer
  * parameter with a content-addressed G10 elaboration input.
  */
class G10LinkedCosimTop(config: G10LinkedConfig)
    extends G06CosimTop(
      channels = config.channels,
      queueProvider = PolicyRegistry.queueProvider(config.queueKey),
      mapperProvider = PolicyRegistry.mapperProvider(config.mapperKey),
      prefetchProvider = PolicyRegistry.prefetchProviderConfigured(
        config.prefetchKey,
        config.prefetchDistanceTiles
      ),
      linkCount = config.linkCount,
      linkWidthBits = config.linkWidthBits,
      fixedLatencyCycles = config.fixedLatencyCycles,
      linkFifoDepth = config.linkFifoDepth,
      creditDepth = config.creditDepth,
      creditReturnCycles = config.creditReturnCycles,
      headerBytes = config.headerBytes,
      crcBytes = config.crcBytes,
      errorRatePpm = config.errorRatePpm,
      errorSeed = config.errorSeed,
      memoryQueueDepth = config.memoryQueueDepth,
      tileStrideBytes = config.tileStrideBytes,
      addressLimit = config.addressLimit,
      prefetchIdStart = 0,
      prefetchBufferLines =
        if (config.enableEPrefetchBuffer) config.workloadLineCount else 0,
      g10EpochContract = true,
      consumerNumerator = config.consumerNumerator,
      consumerDenominator = config.consumerDenominator
    )

object GenerateG10LinkedCosimTop {
  def generate(config: G10LinkedConfig, targetDirectory: String) =
    SpinalConfig(
      targetDirectory = targetDirectory,
      headerWithRepoHash = false
    ).generateVerilog(new G10LinkedCosimTop(config))
}
