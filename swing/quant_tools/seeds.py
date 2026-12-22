from __future__ import annotations

from collections.abc import Iterator

import numpy as np

from .contracts import PanelInput
from .registry import default_registry


SEEDS = {
    'rev_5': ('momentum_5', -1), 'rev_10': ('rev_10', 1), 'rev_20': ('momentum_20', -1),
    'ret_60': ('ret_60', 1), 'trend_strength': ('trend_strength', 1),
    'macd_hist_pct': ('macd_hist_pct', 1), 'cci_14': ('cci_14', 1),
    'amount_ratio_5_20': ('amount_ratio_5_20', 1), 'vol_20': ('volatility_20', 242 ** 0.5),
    'vol_ratio_1_20': ('vol_ratio_1_20', 1), 'vol_floor_5': ('vol_floor_5', 1),
    'obv_slope_20': ('obv_slope_20', 1), 'pv_corr_20': ('pv_corr_20', 1),
    'mfi_14': ('mfi_14', 1), 'boll_lower_dist': ('boll_lower_dist', 1),
    'amount_ratio_1_20': ('amount_ratio_1_20', 1),
}
UNAVAILABLE = {
    'turnover_20': '缺少连续可见的历史流通股本，不能用成交量比冒充换手率',
    'ep_ttm': '近几个收盘日可以核算滚动估值，但早期缺当时的总市值',
    'roe_ttm': '缺少历史期初、期末归母权益，不能用累计报告 ROE 替代',
}


def seed_history(panel: PanelInput, *, skip: tuple[str, ...] = ()) -> Iterator[tuple[str, np.ndarray]]:
    registry = default_registry()
    for key, (name, scale) in SEEDS.items():
        if key in skip:
            continue
        values = registry.get('factor.' + name).history(panel).values
        yield key, values * scale
