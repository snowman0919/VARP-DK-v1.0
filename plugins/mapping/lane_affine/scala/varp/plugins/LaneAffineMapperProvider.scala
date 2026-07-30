package varp.plugins

import varp.generated.VarpContract
import spinal.core._

final class LaneAffineMapperProvider extends MapperProvider {
  override val rtlMode: Int = 3
  override val mapper: AddressMapper = new AddressMapper {
    override def map(
        request: VarpContract.Request,
        geometry: Geometry
    ): AddressLocation = {
      require(geometry.burstBytes == 128, "G10 mapping requires 128-byte bursts")
      val coordinate = request.address_bytes / 128
      val channel = (
        request.stream_id + request.tile_id + request.burst_index
      ) % geometry.channels
      MappingMath.location(coordinate, channel.toInt, geometry)
    }
  }

  override def rtlChannel(burst: UInt, geometry: Geometry): UInt =
    throw new IllegalStateException("lane_affine requires RequestV1")

  override def rtlChannelForRequest(
      burst: UInt,
      geometry: Geometry,
      request: Bits
  ): UInt = {
    require(geometry.burstBytes == 128, "G10 mapping requires 128-byte bursts")
    val stream = request(207 downto 192).asUInt.resize(34)
    val tile = request(191 downto 160).asUInt.resize(34)
    val burstIndex = request(223 downto 208).asUInt.resize(34)
    ((stream + tile + burstIndex) % geometry.channels)
      .resize(math.max(1, log2Up(geometry.channels)))
  }

  override def rtlCoordinateIndex(
      burst: UInt,
      geometry: Geometry
  ): UInt = {
    require(geometry.burstBytes == 128, "G10 mapping requires 128-byte bursts")
    burst.resize(burst.getWidth)
  }
}
