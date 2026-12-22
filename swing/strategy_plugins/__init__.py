"""Explicit local allowlist. Requests only select registered identifiers."""

from strategy_api import Registry
from . import sector_wave, trend_ladder


def registry():
    result = Registry()
    result.register(trend_ladder.SPEC, trend_ladder.TrendLadder)
    result.freeze(trend_ladder.FROZEN, trend_ladder.FrozenLadder)
    result.register(sector_wave.SPEC, sector_wave.SectorWave, archived=True)
    return result
