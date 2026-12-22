"""Causal open-to-open diagnostics for research panels, independent of trading signals."""

from __future__ import annotations

import numpy as np
from scipy.stats import rankdata


def open_labels(panel, horizon=5):
    if horizon not in (5, 10, 20):
        raise ValueError('标签只支持 5、10、20 个交易日')
    result = np.full(panel.valid.shape, np.nan)
    count = len(result) - horizon - 1
    if count <= 0:
        return result
    entry = slice(1, count+1)
    exit_at = slice(horizon+1, None)
    buy, sell = panel.adj_open[entry], panel.adj_open[exit_at]
    mask = (panel.valid[:count] & panel.tradable[entry] & panel.tradable[exit_at]
            & np.isfinite(buy) & np.isfinite(sell) & (buy > 0) & (sell > 0))
    np.divide(sell, buy, out=result[:count], where=mask)
    result[:count] -= 1
    return result


def daily_ranks(values, valid):
    return rankdata(np.where(valid, values, np.nan), axis=1, method='average', nan_policy='omit')


def evaluate(scores, labels, *, minimum=30):
    if scores.shape != labels.shape or scores.ndim != 2:
        raise ValueError('评分与收益必须是等形状的二维矩阵')
    mask = np.isfinite(scores) & np.isfinite(labels)
    counts = mask.sum(axis=1)
    factor = daily_ranks(scores, mask)
    realized = daily_ranks(labels, mask)
    centers = (counts[:, None] + 1) / 2
    left = np.where(mask, factor - centers, 0)
    right = np.where(mask, realized - centers, 0)
    denominator = np.sqrt((left**2).sum(axis=1) * (right**2).sum(axis=1))
    use = (counts >= minimum) & (denominator > 0)
    correlations = (left * right).sum(axis=1)[use] / denominator[use]
    if not len(correlations):
        return dict(days=0, rank_ic=None, icir=None, positive_ratio=None, groups=[], sign_agreement=None)
    mean = float(correlations.mean())
    std = float(correlations.std(ddof=1)) if len(correlations) >= 2 else 0
    bucket = np.floor((factor - 1) * 5 / np.maximum(counts[:, None], 1))
    groups = []
    for group in range(5):
        selected = (bucket == group) & use[:, None]
        n_group = selected.sum(axis=1)
        sums = np.where(selected, labels, 0).sum(axis=1)
        groups.append(float(np.mean(sums[n_group > 0] / n_group[n_group > 0])) if n_group.any() else None)
    agreement = None
    if len(correlations) >= 4:
        agreement = float(np.mean([part.mean() * mean > 0 for part in np.array_split(correlations, 4)]))
    return dict(days=len(correlations), rank_ic=mean, icir=mean/std if std > 1e-12 else None,
                positive_ratio=float(np.mean(correlations > 0)), groups=groups, sign_agreement=agreement)
