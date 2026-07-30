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

/** Closed command-line boundary used by the content-addressed G10 compiler. */
object GenerateG10Variant {
  private val common = Set(
    "--topology",
    "--target",
    "--channels",
    "--queue",
    "--mapping",
    "--memory-queue-depth",
    "--tile-stride-bytes",
    "--address-limit",
    "--consumer-numerator",
    "--consumer-denominator",
    "--reorder-depth",
    "--consumer-fifo-depth"
  )
  private val linked = Set(
    "--prefetch",
    "--prefetch-distance-tiles",
    "--link-count",
    "--link-width-bits",
    "--fixed-latency-cycles",
    "--link-fifo-depth",
    "--credit-depth",
    "--credit-return-cycles",
    "--header-bytes",
    "--crc-bytes",
    "--error-rate-ppm",
    "--error-seed",
    "--workload-line-count",
    "--double-buffer-depth"
  )

  private def parse(args: Array[String]): Map[String, String] = {
    require(args.length % 2 == 0, "G10 variant arguments require values")
    val pairs = args.grouped(2).map {
      case Array(name, value) =>
        require(name.startsWith("--"), s"invalid G10 variant argument $name")
        name -> value
    }.toVector
    require(
      pairs.map(_._1).distinct.size == pairs.size,
      "duplicate G10 variant argument"
    )
    pairs.toMap
  }

  def main(args: Array[String]): Unit = {
    val values = parse(args)
    val topology = values.getOrElse("--topology", "")
    val expected = common ++ (if (topology == "linked") linked else Set.empty)
    require(
      values.keySet == expected,
      s"G10 variant argument set differs: ${
          (values.keySet diff expected) ++ (expected diff values.keySet)
        }"
    )
    val target = values("--target")
    val channels = values("--channels").toInt
    val queue = values("--queue")
    val mapping = values("--mapping")
    val memoryQueueDepth = values("--memory-queue-depth").toInt
    val tileStrideBytes = BigInt(values("--tile-stride-bytes"))
    val addressLimit = BigInt(values("--address-limit"))
    val consumerNumerator = values("--consumer-numerator").toInt
    val consumerDenominator = values("--consumer-denominator").toInt
    val reorderDepth = values("--reorder-depth").toInt
    val consumerFifoDepth = values("--consumer-fifo-depth").toInt
    topology match {
      case "direct" =>
        GenerateG10CosimTop.direct(
          G10DirectConfig(
            channels = channels,
            queueKey = queue,
            mapperKey = mapping,
            memoryQueueDepth = memoryQueueDepth,
            tileStrideBytes = tileStrideBytes,
            addressLimit = addressLimit,
            consumerNumerator = consumerNumerator,
            consumerDenominator = consumerDenominator,
            reorderDepth = reorderDepth,
            consumerFifoDepth = consumerFifoDepth
          ),
          target
        )
      case "linked" =>
        require(reorderDepth == 16, "G10 linked reorder depth must be 16")
        require(
          consumerFifoDepth == 16,
          "G10 linked consumer FIFO depth must be 16"
        )
        val doubleBufferDepth = values("--double-buffer-depth").toInt
        GenerateG10CosimTop.linked(
          G10LinkedConfig(
            channels = channels,
            queueKey = queue,
            mapperKey = mapping,
            prefetchKey = values("--prefetch"),
            prefetchDistanceTiles =
              values("--prefetch-distance-tiles").toInt,
            linkCount = values("--link-count").toInt,
            linkWidthBits = values("--link-width-bits").toInt,
            fixedLatencyCycles =
              values("--fixed-latency-cycles").toInt,
            linkFifoDepth = values("--link-fifo-depth").toInt,
            creditDepth = values("--credit-depth").toInt,
            creditReturnCycles =
              values("--credit-return-cycles").toInt,
            headerBytes = values("--header-bytes").toInt,
            crcBytes = values("--crc-bytes").toInt,
            errorRatePpm = values("--error-rate-ppm").toInt,
            errorSeed = BigInt(values("--error-seed")),
            memoryQueueDepth = memoryQueueDepth,
            tileStrideBytes = tileStrideBytes,
            addressLimit = addressLimit,
            consumerNumerator = consumerNumerator,
            consumerDenominator = consumerDenominator,
            workloadLineCount = values("--workload-line-count").toInt,
            enableEPrefetchBuffer = doubleBufferDepth == 2
          ),
          target
        )
      case _ => throw new IllegalArgumentException("unknown G10 topology")
    }
    println(s"G10_VARIANT_GENERATED topology=$topology target=$target")
  }
}
