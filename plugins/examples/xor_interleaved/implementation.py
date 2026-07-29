"""Plugin-local Python reference; loaded directly from its manifest path."""

from varp.generated_contract import Request
from varp.plugins.api import AddressLocation, Geometry


class XorInterleavedMapper:
    def map(self, request: Request, geometry: Geometry) -> AddressLocation:
        geometry.validate()
        burst = request.address_bytes // geometry.burst_bytes
        channel = int((burst ^ (burst >> 2)) % geometry.channels)
        coordinate_index = burst // geometry.channels
        column = int(coordinate_index % geometry.columns)
        after_column = coordinate_index // geometry.columns
        bank = int(after_column % geometry.banks)
        after_bank = after_column // geometry.banks
        rank = int(after_bank % geometry.ranks)
        row = int((after_bank // geometry.ranks) % geometry.rows)
        return AddressLocation(channel, rank, bank, row, column)
