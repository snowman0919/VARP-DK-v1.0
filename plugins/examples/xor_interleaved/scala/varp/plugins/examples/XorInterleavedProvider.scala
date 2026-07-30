package varp.plugins.examples

import varp.generated.VarpContract
import varp.plugins._
import spinal.core._

final class XorInterleavedProvider extends MapperProvider {
  override val rtlMode: Int = 5
  override val mapper: AddressMapper = new AddressMapper {
    override def map(
        request: VarpContract.Request,
        geometry: Geometry
    ): AddressLocation = {
      val burst = request.address_bytes / geometry.burstBytes
      val channel = ((burst ^ (burst >> 2)) % geometry.channels).toInt
      MappingMath.location(burst / geometry.channels, channel, geometry)
    }
  }

  override def rtlChannel(burst: UInt, geometry: Geometry): UInt =
    ((burst ^ (burst >> 2).resize(burst.getWidth)) % geometry.channels)
      .resize(math.max(1, log2Up(geometry.channels)))

  override def rtlCoordinateIndex(
      burst: UInt,
      geometry: Geometry
  ): UInt = (burst / geometry.channels).resize(burst.getWidth)
}
