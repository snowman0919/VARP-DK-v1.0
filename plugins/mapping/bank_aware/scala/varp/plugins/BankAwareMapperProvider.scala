package varp.plugins

import varp.generated.VarpContract
import spinal.core._

final class BankAwareMapperProvider extends MapperProvider {
  override val rtlMode: Int = 4
  override val mapper: AddressMapper = new AddressMapper {
    override def map(
        request: VarpContract.Request,
        geometry: Geometry
    ): AddressLocation = {
      require(geometry.burstBytes == 128, "G10 mapping requires 128-byte bursts")
      val coordinate = request.address_bytes / 128
      val naturalBank =
        (coordinate / geometry.columns) % geometry.banks
      val channel =
        (naturalBank + request.tile_id) % geometry.channels
      MappingMath.location(coordinate, channel.toInt, geometry)
    }
  }

  override def rtlChannel(burst: UInt, geometry: Geometry): UInt =
    throw new IllegalStateException("bank_aware requires RequestV1")

  override def rtlChannelForRequest(
      burst: UInt,
      geometry: Geometry,
      request: Bits
  ): UInt = {
    require(geometry.burstBytes == 128, "G10 mapping requires 128-byte bursts")
    val naturalBank = (burst / geometry.columns) % geometry.banks
    val tile = request(191 downto 160).asUInt.resize(burst.getWidth)
    ((naturalBank + tile) % geometry.channels)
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
