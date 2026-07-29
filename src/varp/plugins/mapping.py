"""Pure reference address mapping policies."""

from __future__ import annotations

from varp.generated_contract import Request
from varp.plugins.api import AddressLocation, Geometry


def _location(
    coordinate_index: int, channel: int, geometry: Geometry
) -> AddressLocation:
    column = coordinate_index % geometry.columns
    after_column = coordinate_index // geometry.columns
    bank = after_column % geometry.banks
    after_bank = after_column // geometry.banks
    rank = after_bank % geometry.ranks
    row = (after_bank // geometry.ranks) % geometry.rows
    return AddressLocation(channel, rank, bank, row, column)


class LinearMapper:
    def map(self, request: Request, geometry: Geometry) -> AddressLocation:
        geometry.validate()
        burst = request.address_bytes // geometry.burst_bytes
        channel_span = geometry.columns * geometry.banks
        channel = (burst // channel_span) % geometry.channels
        lower = burst % channel_span
        upper = burst // (channel_span * geometry.channels)
        coordinate_index = upper * channel_span + lower
        return _location(coordinate_index, channel, geometry)


class BurstInterleavedMapper:
    def map(self, request: Request, geometry: Geometry) -> AddressLocation:
        geometry.validate()
        burst = request.address_bytes // geometry.burst_bytes
        channel = burst % geometry.channels
        return _location(burst // geometry.channels, channel, geometry)
