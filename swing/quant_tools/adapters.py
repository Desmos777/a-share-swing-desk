"""数据层到工具层的适配函数。

工具层只接收强类型输入（SeriesInput / PanelInput / FeatureMatrix /
SequenceBatch），数据层只返回 DataBlock；本模块负责单方向转换，不让数据层
反向依赖策略或模型。
"""

from __future__ import annotations

from typing import Iterable, Sequence

import numpy as np

from .contracts import FeatureMatrix, PanelInput, SequenceBatch, SeriesInput

try:
    from data_layer import DataBlock, MarketData
except ImportError:  # pragma: no cover
    from ..data_layer import DataBlock, MarketData


def series_input(
    source: MarketData | DataBlock,
    code: str | None = None,
    *,
    end: str | None = None,
    seq_len: int | None = None,
    fields: Sequence[str] | None = None,
    adjust: str = "causal",
) -> SeriesInput:
    """从 MarketData 或 DataBlock 得到单标的 ``(T,C)`` 输入。"""
    if isinstance(source, MarketData):
        if not code:
            raise ValueError("从 MarketData 构建单标的输入必须提供 code")
        block = source.series(
            code,
            end=end,
            seq_len=seq_len,
            fields=fields,
            adjust=adjust,
        )
    elif isinstance(source, DataBlock):
        block = source
    else:
        raise TypeError("source 必须是 MarketData 或 DataBlock")
    return SeriesInput.from_block(block, asset=code)


def panel_input(
    source: MarketData | DataBlock,
    codes: Iterable[str] | str | None = None,
    *,
    end: str | None = None,
    seq_len: int | None = None,
    fields: Sequence[str] | None = None,
    adjust: str = "causal",
) -> PanelInput:
    """从 MarketData 或 DataBlock 得到多标的 ``(A,T,C)`` 输入。"""
    if isinstance(source, MarketData):
        block = source.panel(
            codes,
            end=end,
            seq_len=seq_len,
            fields=fields,
            adjust=adjust,
        )
    elif isinstance(source, DataBlock):
        block = source
    else:
        raise TypeError("source 必须是 MarketData 或 DataBlock")
    return PanelInput.from_block(block)


def feature_matrix(
    panel: PanelInput,
    *,
    window: int = 1,
    target: np.ndarray | None = None,
) -> FeatureMatrix:
    """将面板窗口摊平为树模型可用的平面特征矩阵。"""
    return FeatureMatrix.from_panel(panel, window=window, target=target)


def sequence_batch(
    panel: PanelInput,
    *,
    window: int | None = None,
    stride: int = 1,
) -> SequenceBatch:
    """将面板转为 ``(B,T,C)`` 序列批次。"""
    return SequenceBatch.from_panel(panel, window=window, stride=stride)


__all__ = [
    "feature_matrix",
    "panel_input",
    "sequence_batch",
    "series_input",
]
