package varp.plugins

import varp.generated.VarpContract
import varp.plugins.generated.{PluginDescriptor, PluginInventory}
import spinal.core._

sealed trait PluginProvider
trait QueueProvider extends PluginProvider {
  def queue: QueuePolicy
  def rtlMode: Int
}
trait MapperProvider extends PluginProvider {
  def mapper: AddressMapper
  def rtlMode: Int
  def rtlChannel(burst: UInt, geometry: Geometry): UInt
  def rtlChannelForRequest(
      burst: UInt,
      geometry: Geometry,
      request: Bits
  ): UInt = rtlChannel(burst, geometry)
  def rtlCoordinateIndex(burst: UInt, geometry: Geometry): UInt
}
trait PrefetchProvider extends PluginProvider {
  def prefetch: PrefetchPolicy
  def rtlMode: Int
  def rtlEnabled: Boolean
  def rtlDistance: Int = 1
  def rtlAdaptiveThreshold: Boolean = false
  def configuredProvider(distance: Int): PrefetchProvider = {
    require(distance == rtlDistance, "unsupported prefetch distance")
    this
  }
  def configured(
      tileStrideBytes: Long,
      addressLimit: BigInt,
      distance: Int = 1
  ): PrefetchPolicy
}
trait WorkloadProvider extends PluginProvider {
  def workload: ProjectionWorkload
  def configured(
      k: Int,
      n: Int,
      batch: Int,
      dtype: String,
      elementBytes: Int,
      tileK: Int,
      tileN: Int,
      requestBytes: Int,
      seed: Long
  ): ProjectionWorkload = {
    val result = ProjectionWorkload(
      k,
      n,
      requestBytes,
      tileN,
      elementBytes,
      tileK,
      batch,
      dtype
    )
    result.configure(seed)
    result
  }
}

final case class QueueEntry(
    request: VarpContract.Request,
    acceptedAt: Long,
    priority: Int = 0
)

trait QueuePolicy {
  def select(entries: Vector[QueueEntry], now: Long): Int
}

object FifoQueue extends QueuePolicy {
  override def select(entries: Vector[QueueEntry], now: Long): Int = {
    require(entries.nonEmpty, "cannot select from an empty queue")
    0
  }
}

final class FifoQueueProvider extends QueueProvider {
  override val queue: QueuePolicy = FifoQueue
  override val rtlMode: Int = 0
}

object AgeAwareFifoQueue extends QueuePolicy {
  override def select(entries: Vector[QueueEntry], now: Long): Int = {
    require(entries.nonEmpty, "cannot select from an empty queue")
    require(entries.forall(_.acceptedAt <= now), "future queue entry")
    entries.indices.minBy(index =>
      (entries(index).acceptedAt, entries(index).request.request_id)
    )
  }
}

final class AgeAwareFifoQueueProvider extends QueueProvider {
  override val queue: QueuePolicy = AgeAwareFifoQueue
  override val rtlMode: Int = 1
}

object PriorityQueue extends QueuePolicy {
  override def select(entries: Vector[QueueEntry], now: Long): Int = {
    require(entries.nonEmpty, "cannot select from an empty queue")
    require(entries.forall(_.acceptedAt <= now), "future queue entry")
    entries.indices.minBy(index =>
      (
        -entries(index).priority,
        entries(index).acceptedAt,
        entries(index).request.request_id
      )
    )
  }
}

final class PriorityQueueProvider extends QueueProvider {
  override val queue: QueuePolicy = PriorityQueue
  override val rtlMode: Int = 2
}

final case class Geometry(
    channels: Int,
    ranks: Int,
    banks: Int,
    rows: Int,
    columns: Int,
    burstBytes: Int
) {
  require(
    Vector(channels, ranks, banks, rows, columns, burstBytes).forall(_ > 0),
    "geometry dimensions must be positive"
  )
}

final case class AddressLocation(
    channel: Int,
    rank: Int,
    bank: Int,
    row: Int,
    column: Int
)

trait AddressMapper {
  def map(
      request: VarpContract.Request,
      geometry: Geometry
  ): AddressLocation
}

object MappingMath {
  def location(
      coordinateIndex: BigInt,
      channel: Int,
      geometry: Geometry
  ): AddressLocation = {
    val column = (coordinateIndex % geometry.columns).toInt
    val afterColumn = coordinateIndex / geometry.columns
    val bank = (afterColumn % geometry.banks).toInt
    val afterBank = afterColumn / geometry.banks
    val rank = (afterBank % geometry.ranks).toInt
    val row = ((afterBank / geometry.ranks) % geometry.rows).toInt
    AddressLocation(channel, rank, bank, row, column)
  }
}

object LinearMapper extends AddressMapper {
  override def map(
      request: VarpContract.Request,
      geometry: Geometry
  ): AddressLocation = {
    val burst = request.address_bytes / geometry.burstBytes
    val channelSpan = geometry.columns * geometry.banks
    val channel = ((burst / channelSpan) % geometry.channels).toInt
    val lower = burst % channelSpan
    val upper = burst / (channelSpan * geometry.channels)
    MappingMath.location(upper * channelSpan + lower, channel, geometry)
  }
}

final class LinearMapperProvider extends MapperProvider {
  override val mapper: AddressMapper = LinearMapper
  override val rtlMode: Int = 0
  override def rtlChannel(burst: UInt, geometry: Geometry): UInt =
    ((burst / (geometry.columns * geometry.banks)) % geometry.channels)
      .resize(math.max(1, log2Up(geometry.channels)))
  override def rtlCoordinateIndex(
      burst: UInt,
      geometry: Geometry
  ): UInt = {
    val channelSpan = geometry.columns * geometry.banks
    val lower = burst % channelSpan
    val upper = burst / (channelSpan * geometry.channels)
    (upper * channelSpan + lower).resize(burst.getWidth)
  }
}

object BurstInterleavedMapper extends AddressMapper {
  override def map(
      request: VarpContract.Request,
      geometry: Geometry
  ): AddressLocation = {
    val burst = request.address_bytes / geometry.burstBytes
    val channel = (burst % geometry.channels).toInt
    MappingMath.location(burst / geometry.channels, channel, geometry)
  }
}

final class BurstInterleavedMapperProvider extends MapperProvider {
  override val mapper: AddressMapper = BurstInterleavedMapper
  override val rtlMode: Int = 1
  override def rtlChannel(burst: UInt, geometry: Geometry): UInt =
    (burst % geometry.channels)
      .resize(math.max(1, log2Up(geometry.channels)))
  override def rtlCoordinateIndex(
      burst: UInt,
      geometry: Geometry
  ): UInt = (burst / geometry.channels).resize(burst.getWidth)
}

final case class PrefetchCandidate(
    addressBytes: BigInt,
    lengthBytes: Long,
    tileId: Long,
    streamId: Int
)

trait PrefetchPolicy {
  def observe(
      request: VarpContract.Request,
      isPrefetch: Boolean = false,
      memoryQueueOccupancy: Int = 0,
      memoryQueueDepth: Int = 8
  ): Boolean
  def candidates: Vector[PrefetchCandidate]
  def accept(candidate: PrefetchCandidate): Unit
  def reset(): Unit
}

final class NoPrefetch extends PrefetchPolicy {
  override def observe(
      request: VarpContract.Request,
      isPrefetch: Boolean,
      memoryQueueOccupancy: Int,
      memoryQueueDepth: Int
  ): Boolean = true
  override def candidates: Vector[PrefetchCandidate] = Vector.empty
  override def accept(candidate: PrefetchCandidate): Unit =
    throw new IllegalArgumentException("no prefetch candidate to accept")
  override def reset(): Unit = ()
}

final class NoPrefetchProvider extends PrefetchProvider {
  override val prefetch: PrefetchPolicy = new NoPrefetch
  override val rtlMode: Int = 0
  override val rtlEnabled: Boolean = false
  override def configured(
      tileStrideBytes: Long,
      addressLimit: BigInt,
      distance: Int
  ): PrefetchPolicy = new NoPrefetch
}

final class SequentialNextTilePrefetch(
    tileStrideBytes: Long = 128,
    addressLimit: BigInt = BigInt(1) << 64
) extends PrefetchPolicy {
  require(tileStrideBytes > 0, "tile stride must be positive")
  require(addressLimit > 0, "address limit must be positive")
  private var pending = Option.empty[PrefetchCandidate]
  private var lastAccepted = Option.empty[(BigInt, Long)]

  override def observe(
      request: VarpContract.Request,
      isPrefetch: Boolean,
      memoryQueueOccupancy: Int,
      memoryQueueDepth: Int
  ): Boolean = {
    if (pending.nonEmpty) {
      return false
    }
    val nextAddress = request.address_bytes + tileStrideBytes
    if (
      !isPrefetch &&
      nextAddress + request.length_bytes <= addressLimit &&
      pending.isEmpty &&
      !lastAccepted.contains(nextAddress -> request.length_bytes)
    ) {
      val candidate = PrefetchCandidate(
        nextAddress,
        request.length_bytes,
        request.tile_id + 1,
        request.stream_id
      )
      pending = Some(candidate)
    }
    true
  }

  override def candidates: Vector[PrefetchCandidate] = pending.toVector

  override def accept(candidate: PrefetchCandidate): Unit = {
    require(pending.contains(candidate), "candidate was not pending")
    lastAccepted = Some(candidate.addressBytes -> candidate.lengthBytes)
    pending = None
  }

  override def reset(): Unit = {
    pending = None
    lastAccepted = None
  }
}

final class SequentialNextTilePrefetchProvider extends PrefetchProvider {
  override val prefetch: PrefetchPolicy =
    new SequentialNextTilePrefetch
  override val rtlMode: Int = 1
  override val rtlEnabled: Boolean = true
  override def configured(
      tileStrideBytes: Long,
      addressLimit: BigInt,
      distance: Int
  ): PrefetchPolicy = {
    require(distance == 1, "sequential prefetch distance must be one")
    new SequentialNextTilePrefetch(tileStrideBytes, addressLimit)
  }
}

final class FixedDistancePrefetch(
    val distance: Int = 2,
    tileStrideBytes: Long = 128,
    addressLimit: BigInt = BigInt(1) << 64
) extends PrefetchPolicy {
  require(Set(2, 4, 8).contains(distance), "distance must be 2, 4, or 8")
  require(tileStrideBytes > 0, "tile stride must be positive")
  require(addressLimit > 0, "address limit must be positive")
  private var pending = Option.empty[PrefetchCandidate]
  private var lastAccepted = Option.empty[(BigInt, Long)]

  override def observe(
      request: VarpContract.Request,
      isPrefetch: Boolean,
      memoryQueueOccupancy: Int,
      memoryQueueDepth: Int
  ): Boolean = {
    if (pending.nonEmpty) {
      return false
    }
    val nextAddress =
      request.address_bytes + BigInt(distance) * tileStrideBytes
    if (
      !isPrefetch &&
      nextAddress + request.length_bytes <= addressLimit &&
      !lastAccepted.contains(nextAddress -> request.length_bytes)
    ) {
      pending = Some(
        PrefetchCandidate(
          nextAddress,
          request.length_bytes,
          request.tile_id + distance,
          request.stream_id
        )
      )
    }
    true
  }

  override def candidates: Vector[PrefetchCandidate] = pending.toVector

  override def accept(candidate: PrefetchCandidate): Unit = {
    require(pending.contains(candidate), "candidate was not pending")
    lastAccepted = Some(candidate.addressBytes -> candidate.lengthBytes)
    pending = None
  }

  override def reset(): Unit = {
    pending = None
    lastAccepted = None
  }
}

final class FixedDistancePrefetchProvider(
    override val rtlDistance: Int
) extends PrefetchProvider {
  def this() = this(2)
  require(Set(2, 4, 8).contains(rtlDistance), "distance must be 2, 4, or 8")
  override val prefetch: PrefetchPolicy =
    new FixedDistancePrefetch(rtlDistance)
  override val rtlMode: Int = 2
  override val rtlEnabled: Boolean = true
  override def configuredProvider(distance: Int): PrefetchProvider =
    new FixedDistancePrefetchProvider(distance)
  override def configured(
      tileStrideBytes: Long,
      addressLimit: BigInt,
      distance: Int
  ): PrefetchPolicy =
    new FixedDistancePrefetch(distance, tileStrideBytes, addressLimit)
}

final class AdaptiveThresholdPrefetch(
    tileStrideBytes: Long = 128,
    addressLimit: BigInt = BigInt(1) << 64
) extends PrefetchPolicy {
  private val sequential =
    new SequentialNextTilePrefetch(tileStrideBytes, addressLimit)

  override def observe(
      request: VarpContract.Request,
      isPrefetch: Boolean,
      memoryQueueOccupancy: Int,
      memoryQueueDepth: Int
  ): Boolean = {
    require(memoryQueueDepth > 0, "memory queue depth must be positive")
    require(
      memoryQueueOccupancy >= 0 &&
        memoryQueueOccupancy <= memoryQueueDepth,
      "memory queue occupancy is out of range"
    )
    if (sequential.candidates.nonEmpty) {
      false
    } else if (
      isPrefetch || 2 * memoryQueueOccupancy > memoryQueueDepth
    ) {
      true
    } else {
      sequential.observe(request)
    }
  }

  override def candidates: Vector[PrefetchCandidate] =
    sequential.candidates
  override def accept(candidate: PrefetchCandidate): Unit =
    sequential.accept(candidate)
  override def reset(): Unit = sequential.reset()
}

final class AdaptiveThresholdPrefetchProvider extends PrefetchProvider {
  override val prefetch: PrefetchPolicy =
    new AdaptiveThresholdPrefetch
  override val rtlMode: Int = 3
  override val rtlEnabled: Boolean = true
  override val rtlAdaptiveThreshold: Boolean = true
  override def configured(
      tileStrideBytes: Long,
      addressLimit: BigInt,
      distance: Int
  ): PrefetchPolicy = {
    require(distance == 1, "adaptive prefetch distance must be one")
    new AdaptiveThresholdPrefetch(tileStrideBytes, addressLimit)
  }
}

final case class ProjectionWorkload(
    k: Int,
    n: Int,
    requestBytes: Int = 128,
    tileN: Int = 4,
    elementBytes: Int = 1,
    tileK: Int = 16,
    batch: Int = 1,
    dtype: String = "int8"
) {
  require(k > 0 && n > 0, "projection dimensions must be positive")
  require(
    requestBytes >= 32 && requestBytes % 32 == 0,
    "requestBytes must be a positive multiple of 32"
  )
  require(
    tileN > 0 && elementBytes == 1 && tileK > 0 && batch > 0,
    "G03 workload requires positive INT8 tile dimensions"
  )
  require(dtype == "int8", "G03 workload requires int8")

  val tileCount: Int = ((BigInt(n) + tileN - 1) / tileN).toInt
  private def tileBytesBig(tile: Int): BigInt =
    BigInt(k) * math.min(tileN, n - tile * tileN) * elementBytes
  private val fullTileBytesBig = tileBytesBig(0)
  private val lastTileBytesBig = tileBytesBig(tileCount - 1)
  require(
    fullTileBytesBig <= BigInt(65535) * requestBytes &&
      lastTileBytesBig <= BigInt(65535) * requestBytes,
    "tile exceeds burst_count capacity"
  )
  val tileStrideBytes: Int = {
    val aligned = ((fullTileBytesBig + 31) / 32) * 32
    require(aligned <= Int.MaxValue, "tile stride exceeds Int capacity")
    aligned.toInt
  }
  val addressLimit: BigInt = BigInt(batch) * tileCount * tileStrideBytes
  private def tileBytes(tile: Int): Int =
    tileBytesBig(tile).toInt
  private def tileChunks(tile: Int): Int =
    (tileBytes(tile) + requestBytes - 1) / requestBytes
  private val fullTileChunks = tileChunks(0)
  private val lastTileChunks = tileChunks(tileCount - 1)
  private val requestCountBig: BigInt =
    BigInt(batch) *
      (BigInt(fullTileChunks) * (tileCount - 1) + lastTileChunks)
  require(batch <= (1 << 16), "batch exceeds stream_id capacity")
  require(
    BigInt(batch) * tileCount <= Int.MaxValue,
    "tiles exceed G03 cross-language capacity"
  )
  require(
    math.max(fullTileChunks, lastTileChunks) <= 65535,
    "tile exceeds burst_count capacity"
  )
  require(
    requestCountBig <= Int.MaxValue,
    "trace exceeds G03 cross-language capacity"
  )
  require(addressLimit <= (BigInt(1) << 64), "trace exceeds address capacity")
  val requestCount: Int = requestCountBig.toInt

  private var currentBatch = 0
  private var tile = 0
  private var chunk = 0
  private var requestId = 0

  private var configuredSeed = 0L

  def configure(seed: Long = 0): Unit = {
    require(seed >= 0, "seed must be nonnegative")
    configuredSeed = seed
    reset()
  }

  def reset(): Unit = {
    currentBatch = 0
    tile = 0
    chunk = 0
    requestId = 0
  }

  def hasNext: Boolean = currentBatch < batch

  def nextRequest(): VarpContract.Request = {
    require(hasNext, "workload is exhausted")
    val chunks = tileChunks(tile)
    val base =
      BigInt(currentBatch * tileCount + tile) * tileStrideBytes
    val remaining = tileBytes(tile) - chunk * requestBytes
    val length = math.min(requestBytes, ((remaining + 31) / 32) * 32)
    val globalTile = currentBatch * tileCount + tile
    val result = VarpContract.Request(
      request_id = requestId,
      sequence_id = requestId,
      address_bytes = base + chunk * requestBytes,
      length_bytes = length,
      tile_id = globalTile,
      stream_id = currentBatch,
      burst_index = chunk,
      burst_count = chunks,
      operation = 0,
      traffic_class = 0,
      flags = if (chunk + 1 == chunks) 1 else 0,
      reserved = 0
    )
    requestId += 1
    chunk += 1
    if (chunk == chunks) {
      tile += 1
      chunk = 0
      if (tile == tileCount) {
        currentBatch += 1
        tile = 0
      }
    }
    result
  }

  def generate(limit: Int): Vector[VarpContract.Request] = {
    require(limit >= 0, "limit must be nonnegative")
    reset()
    val result =
      Vector.tabulate(math.min(requestCount, limit))(_ => nextRequest())
    reset()
    result
  }

  private def littleEndian(value: BigInt, bytes: Int): Vector[Int] =
    Vector.tabulate(bytes)(index => ((value >> (index * 8)) & 255).toInt)

  def expectedPayload(request: VarpContract.Request): Vector[Int] =
    Vector.tabulate(request.length_bytes.toInt)(offset =>
      ((BigInt(configuredSeed) + request.address_bytes +
        BigInt(offset) * BigInt("9e3779b1", 16)) & 255).toInt
    )

  def expectedDataTag(request: VarpContract.Request): BigInt = {
    expectedPayload(request).foldLeft(BigInt("cbf29ce484222325", 16)) {
      case (hash, byte) =>
        ((hash ^ byte) * BigInt("100000001b3", 16)) & ((BigInt(1) << 64) - 1)
    }
  }
}

final class AttentionWorkloadProvider extends WorkloadProvider {
  override val workload: ProjectionWorkload = ProjectionWorkload(1024, 1152)
}

final class LmHeadWorkloadProvider extends WorkloadProvider {
  override val workload: ProjectionWorkload = ProjectionWorkload(1152, 4096)
}

final class MlpWorkloadProvider extends WorkloadProvider {
  override val workload: ProjectionWorkload = ProjectionWorkload(1152, 6912)
}

object PolicyRegistry {
  private val records
      : Map[(String, String, String, String), PluginDescriptor] =
    PluginInventory.entries
      .map(item =>
        (
          item.kind,
          item.name,
          item.apiVersion,
          item.implementationVersion
        ) -> item
      )
      .toMap

  require(
    records.size == PluginInventory.entries.size,
    "duplicate exact plugin identity in generated inventory"
  )

  val identities: Vector[(String, String, String, String)] =
    records.keys.toVector.sorted
  val keys: Vector[(String, String)] =
    identities.map(item => item._1 -> item._2).distinct

  private def provider(
      kind: String,
      name: String,
      apiVersion: String,
      implementationVersion: String
  ): PluginProvider = {
    val descriptor = records.getOrElse(
      (kind, name, apiVersion, implementationVersion),
      throw new IllegalArgumentException(
        s"unknown plugin $kind/$name/$apiVersion/$implementationVersion"
      )
    )
    Class
      .forName(descriptor.scalaKey)
      .getDeclaredConstructor()
      .newInstance()
      .asInstanceOf[PluginProvider]
  }

  def queue(
      name: String,
      apiVersion: String = "1.0.0",
      implementationVersion: String = "1.0.0"
  ): QueuePolicy =
    queueProvider(name, apiVersion, implementationVersion).queue

  def mapper(
      name: String,
      apiVersion: String = "1.0.0",
      implementationVersion: String = "1.0.0"
  ): AddressMapper =
    mapperProvider(name, apiVersion, implementationVersion).mapper

  def mapperProvider(
      name: String,
      apiVersion: String = "1.0.0",
      implementationVersion: String = "1.0.0"
  ): MapperProvider =
    provider("mapping", name, apiVersion, implementationVersion)
      .asInstanceOf[MapperProvider]

  def queueProvider(
      name: String,
      apiVersion: String = "1.0.0",
      implementationVersion: String = "1.0.0"
  ): QueueProvider =
    provider("queue", name, apiVersion, implementationVersion)
      .asInstanceOf[QueueProvider]

  def prefetch(
      name: String,
      apiVersion: String = "1.0.0",
      implementationVersion: String = "1.0.0"
  ): PrefetchPolicy =
    prefetchProvider(name, apiVersion, implementationVersion).prefetch

  def prefetchProvider(
      name: String,
      apiVersion: String = "1.0.0",
      implementationVersion: String = "1.0.0"
  ): PrefetchProvider =
    provider("prefetch", name, apiVersion, implementationVersion)
      .asInstanceOf[PrefetchProvider]

  def prefetchConfigured(
      name: String,
      tileStrideBytes: Long,
      addressLimit: BigInt,
      distance: Int = 1,
      apiVersion: String = "1.0.0",
      implementationVersion: String = "1.0.0"
  ): PrefetchPolicy =
    prefetchProvider(name, apiVersion, implementationVersion)
      .configured(tileStrideBytes, addressLimit, distance)

  def prefetchProviderConfigured(
      name: String,
      distance: Int,
      apiVersion: String = "1.0.0",
      implementationVersion: String = "1.0.0"
  ): PrefetchProvider =
    prefetchProvider(name, apiVersion, implementationVersion)
      .configuredProvider(distance)

  def workload(
      name: String,
      apiVersion: String = "1.0.0",
      implementationVersion: String = "1.0.0"
  ): ProjectionWorkload =
    provider("workload", name, apiVersion, implementationVersion)
      .asInstanceOf[WorkloadProvider]
      .workload

  def workloadConfigured(
      name: String,
      k: Int,
      n: Int,
      batch: Int,
      dtype: String,
      elementBytes: Int,
      tileK: Int,
      tileN: Int,
      requestBytes: Int,
      seed: Long,
      apiVersion: String = "1.0.0",
      implementationVersion: String = "1.0.0"
  ): ProjectionWorkload =
    provider("workload", name, apiVersion, implementationVersion)
      .asInstanceOf[WorkloadProvider]
      .configured(
        k,
        n,
        batch,
        dtype,
        elementBytes,
        tileK,
        tileN,
        requestBytes,
        seed
      )
}
