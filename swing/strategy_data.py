"""Point-in-time cross sections. Only materialize the requested part of a rolling DataBlock."""

from collections import Counter, deque
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType

import numpy as np

import decision_market
import strategy_topics
import style_data
from data_layer import DataBlock
from execution_rules import board_rule, price_band
from strategy_api import Frame, Stock


WINDOW = decision_market.WARMUP
FIELDS = ('close', 'dividend', 'bonus', 'amount', 'measured', 'upper', 'lower', 'high', 'low', 'open', 'volume')
BOARDS = tuple(board_rule(code)[0] for code in ('60', '30', '68', '92'))


def trading_days(source, start, end):
    for stamp in (start, end):
        if not isinstance(stamp, str) or date.fromisoformat(stamp).isoformat() != stamp:
            raise ValueError('请输入 YYYY-MM-DD 格式的起止日期')
    if start > end:
        raise ValueError('开始日期不能晚于结束日期')
    first = source.execute('SELECT min(day) FROM bars').fetchone()[0]
    days = [row[0] for row in source.execute('SELECT day FROM calendar WHERE day BETWEEN ? AND ? ORDER BY day', (first, end))]
    wanted = [stamp for stamp in days if stamp >= start]
    if not wanted:
        raise ValueError('这段时间没有可用交易日')
    return days[max(0, len(days) - len(wanted) - WINDOW):], wanted


def _percentile(values):
    recent = values[-21:-1]
    return ((recent < values[-1]).sum(axis=0) + .5 * (recent == values[-1]).sum(axis=0)) / len(recent)


def _time_mean(values):
    """Accumulate chronologically: a contiguous single asset must not switch to pairwise summation."""
    return np.add.accumulate(values,axis=0)[-1] / len(values)


def features(block):
    """Compute on the last close's fen scale. No adjustments after that close enter the window."""
    raw, cash, bonus, amount, _, _, _, high, low, opening, volume = np.moveaxis(block.values, -1, 0)
    changes = (1 - cash[1:] / raw[:-1]) / (1 + bonus[1:])
    factors = np.ones_like(raw)
    factors[:-1] = changes[::-1].cumprod(axis=0)[::-1]
    close, high, low, opening = (series * factors for series in (raw, high, low, opening))
    last = close[-1]
    delta = np.diff(close, axis=0)
    ranges = high - low
    ranges[1:] = np.maximum(ranges[1:], np.maximum(np.abs(high[1:] - close[:-1]), np.abs(low[1:] - close[:-1])))
    atr = _time_mean(ranges[:14])
    for item in ranges[14:]:
        atr = (13 * atr + item) / 14
    atr = np.maximum(atr, 1.)
    fast_ema = slow_ema = close[0]
    dea = np.zeros_like(last)
    hist = []
    for price in close:
        fast_ema = (2 * price + 11 * fast_ema) / 13
        slow_ema = (2 * price + 25 * slow_ema) / 27
        dif = fast_ema - slow_ema
        dea = (dif + 4 * dea) / 5
        hist.append(2 * (dif - dea))
    gain = _time_mean(np.maximum(delta[:14], 0))
    movement = _time_mean(np.abs(delta[:14]))
    rsi = []
    for change in delta[14:]:
        gain = (13 * gain + np.maximum(change, 0)) / 14
        movement = (13 * movement + np.abs(change)) / 14
        rsi.append(np.divide(100 * gain, movement, out=np.full_like(gain, 50), where=movement > 0))
    typical = (high + low + close) / 3
    cci = []
    for stop in range(len(close)-20, len(close)+1):
        sample = typical[stop-14:stop]
        average = _time_mean(sample)
        deviation = _time_mean(np.abs(sample - average))
        cci.append(np.divide(sample[-1]-average, .015*deviation, out=np.zeros_like(last), where=deviation > 1e-9))
    fast = slow = np.full_like(last, 50.)
    kdj = []
    for stop in range(9, len(close)+1):
        bottom = low[stop-9:stop].min(axis=0)
        spread = high[stop-9:stop].max(axis=0) - bottom
        rsv = np.divide(100 * (close[stop-1]-bottom), spread, out=np.full_like(last, 50), where=spread > 0)
        fast = (2 * fast + rsv) / 3
        slow = (2 * slow + fast) / 3
        kdj.append(3 * fast - 2 * slow)
    ma10, ma20, ma40 = (_time_mean(close[-length:]) for length in (10, 20, 40))
    peak = high[-21:-1].max(axis=0)
    support = low[-11:-1].min(axis=0)
    touch = np.minimum(np.abs(low[-1]-ma10), np.minimum(np.abs(low[-1]-support), np.abs(low[-1]-ma20))) / atr
    level = np.zeros_like(last)
    breakout_volume = np.zeros_like(last)
    for stop in range(len(close)-3, len(close)):
        threshold = high[stop-20:stop].max(axis=0)
        relative_volume = volume[stop] / _time_mean(volume[stop-5:stop])
        better = ((close[stop] > threshold) & (close[stop:].min(axis=0) >= threshold)
                  & (relative_volume > breakout_volume))
        level[better] = threshold[better]
        breakout_volume[better] = relative_volume[better]
    shadow = (high[-1] - np.maximum(last, opening[-1])) / atr
    location = np.divide(last-low[-1], high[-1]-low[-1], out=np.full_like(last, .5), where=high[-1]>low[-1])
    prior_volume = _time_mean(volume[-6:-1])
    values = dict(ma10=ma10, ma20=ma20, ma40=ma40, ma20_slope=ma20-_time_mean(close[-25:-5]),
                  atr=atr, daily=last/close[-2]-1, ret5=last/close[-6]-1, ret20=last/close[-21]-1,
                  peak=peak, support=support, touch=touch, depth=(peak-last)/atr, change_atr=delta[-1]/atr,
                  upper_shadow=shadow, location=location, turnover=_time_mean(amount[-20:]),
                  volume_ratio=volume[-1]/prior_volume, volume_rank=_percentile(volume),
                  pull_volume=_time_mean(volume[-3:])/_time_mean(volume[-13:-3]),
                  break_level=level, break_volume=breakout_volume,
                  accelerating=(low[-1] < low[-2]) & (low[-2] < low[-3]) & (low[-2]-low[-1] > low[-3]-low[-2]),
                  lows_rising=low[-1] >= low[-2], fading=(shadow > .65) & (location < .42) & (volume[-1] > prior_volume),
                  hist=hist[-1], hist_prev=hist[-2], dif=dif, dea=dea,
                  negative_deepening=(hist[-1] < hist[-2]) & (hist[-2] < hist[-3]) & (hist[-3] < 0),
                  cci=cci[-1], cci_rank=_percentile(np.asarray(cci)), rsi=rsi[-1], rsi_prev=rsi[-2],
                  rsi_rank=_percentile(np.asarray(rsi)), fast=fast, slow=slow, kdj=kdj[-1], kdj_prev=kdj[-2])
    matrix = np.stack(list(values.values()), axis=1)
    if not np.isfinite(matrix).all():
        raise ValueError('技术指标出现无效数值，暂停决策')
    return DataBlock.from_array('technical', matrix, ('asset', 'channel'),
                                dict(asset=block.labels['asset'], channel=tuple(values)), meta=block.meta)


class RollingBars:
    def __init__(self):
        self.positions = {}
        self.days = deque(maxlen=WINDOW)
        self.values = np.zeros((WINDOW, 6000, len(FIELDS)))
        self.head = -1

    def append(self, day, codes, values):
        self.head = (self.head + 1) % WINDOW
        self.days.append(day)
        slots = [self.positions.setdefault(code, len(self.positions)) for code in codes]
        if len(self.positions) > self.values.shape[1]:
            self.values = np.pad(self.values, ((0, 0), (0, len(self.positions)-self.values.shape[1]+1024), (0, 0)))
        self.values[self.head].fill(0)
        self.values[self.head, slots] = values

    def block(self, codes):
        stamp = self.days[-1]
        slots = [self.positions[code] for code in codes]
        def load():
            if self.days[-1] != stamp:
                raise ValueError('行情窗口已滚动，不能读取旧的惰性请求')
            rows = (np.arange(len(self.days)) + self.head + 1 - len(self.days)) % WINDOW
            result = self.values[rows[:, None], slots]
            result.setflags(write=False)
            return result
        return DataBlock('verified_bars', ('time', 'asset', 'channel'),
                         dict(time=self.days, asset=codes, channel=FIELDS), load,
                         meta=dict(as_of=stamp, price='fen', volume='lots', amount='yuan'))

    def continuous(self, codes):
        if len(self.days) < WINDOW:
            return []
        slots = [self.positions[code] for code in codes]
        good = (self.values[:, slots, 0] > 0).all(axis=0)
        return [code for code, valid in zip(codes, good) if valid]


@dataclass(frozen=True, slots=True)
class Bar:
    opening: int
    close: int
    lower: int
    upper: int
    cash: float
    bonus: float
    name: str
    industry: str
    previous: int
    low: int

    @property
    def at_limit(self):
        return 0 < self.lower < self.upper and self.close in (self.lower, self.upper)

    def blocked(self, price):
        if not 0 < self.lower < self.upper:
            return '无可靠涨跌停价'
        if not self.lower < price < self.upper:
            return '涨跌停或价格超出限制'
        return ''


class Session:
    def __init__(self, frame, rolling, listings, codes, topics, boards):
        self.frame = frame
        self.rolling = rolling
        self.listings = listings
        self.codes = codes
        self.boards = boards
        self.day = frame.day
        self.topics = {}
        self.topic_rows = []
        self._stocks = {}
        self._bars = {}
        self._load_topics(topics)

    def bar(self, code):
        if code in self._bars:
            return self._bars[code]
        slot = self.rolling.positions.get(code)
        if slot is None:
            return None
        history = self.rolling.values[:, slot]
        current = history[self.rolling.head]
        close, cash, bonus = current[:3]
        if not close:
            return None
        previous = int(history[self.rolling.head - 1, 0])
        _, industry, name = self.listings.get(code, (None, '', ''))
        upper, lower = int(current[5]), int(current[6])
        if not self.frame.market['verified'] and previous > cash:
            reference = int((previous - cash) / (1 + bonus) + .5)
            lower, upper = price_band(reference, code)
        result = Bar(int(current[9]), int(close), lower, upper, float(cash), float(bonus), name, industry, previous, int(current[8]))
        self._bars[code] = result
        return result

    def _load_topics(self, snapshot):
        if not snapshot:
            return
        groups = {}
        for topic, code, name, price, _, _, rejected in snapshot['rows']:
            if rejected not in ('', '不在当日沪深300') or not (bar := self.bar(code)):
                continue
            if (bar.close != price or bar.previous <= bar.cash or decision_market.flagged(bar.name)
                    or strategy_topics.normalize(name) != strategy_topics.normalize(bar.name)):
                continue
            groups.setdefault(topic, {})[code] = bar.close * (1 + bar.bonus) / (bar.previous - bar.cash) - 1
        for topic, gains in groups.items():
            daily = sum(gains.values()) / len(gains)
            breadth = sum(value > 0 for value in gains.values()) / len(gains)
            self.topic_rows.append(dict(topic=topic, count=len(gains), daily=daily, breadth=breadth))
            for code in gains:
                self.topics.setdefault(code, []).append(topic)

    def stocks(self, codes):
        missing = [code for code in codes if code not in self._stocks and self.bar(code)]
        ready = self.rolling.continuous(missing)
        if ready:
            block = features(self.rolling.block(ready))
            for code, vector in zip(ready, block.values.tolist()):
                bar = self.bar(code)
                risks = []
                if not bar.industry or not bar.name:
                    risks.append('缺少可见公告行业或名称')
                if decision_market.flagged(bar.name):
                    risks.append('风险警示或退市标记')
                if board_rule(code)[0] not in self.boards:
                    risks.append('未启用该交易板')
                if problem := bar.blocked(bar.close):
                    risks.append(problem)
                values = MappingProxyType(dict(zip(block.labels['channel'], vector)))
                self._stocks[code] = Stock(self.day, code, bar.name, bar.industry, bar.close, values,
                                           tuple(self.topics.get(code, ())), tuple(risks))
        return [self._stocks[code] for code in codes if code in self._stocks]

    def pool(self, strategy):
        scope = strategy.scope(self.frame)
        requested = [code for code in self.codes if scope is None or
                     (code in self.listings and self.listings[code][1] in scope)]
        items = self.stocks(requested)
        counts = Counter(total=len(self.codes), scoped=len(requested), ready=len(items))
        return items, counts


def sessions(source, start, end, selection, boards=BOARDS):
    for group in session_sets(source, start, end, (selection,), boards):
        yield group[0]


def session_sets(source, start, end, selections, boards=BOARDS):
    """Share the tape and immutable stock features, not strategy state or trade decisions."""
    days, wanted = trading_days(source, start, end)
    topics = style_data.snapshots(set(wanted))
    rolling = RollingBars()
    regimes = [deque(maxlen=5) for _ in selections]
    ranks = [{} for _ in selections]
    for metrics, sectors, listings, codes, values in decision_market.stream(source, days):
        day = metrics['day']
        rolling.append(day, codes, values)
        metrics = MappingProxyType(metrics)
        groups = tuple(MappingProxyType(row) for row in sectors)
        sector_map = MappingProxyType({row['industry']: row for row in groups})
        result = []
        for index, selection in enumerate(selections):
            regime = selection.strategy.regime(metrics, tuple(regimes[index]))
            regimes[index].append(regime)
            directions = selection.strategy.rank(groups, MappingProxyType(ranks[index]))
            ranks[index] = {item.industry: item.rank for item in directions}
            if day < start:
                continue
            frame = Frame(day, regime, metrics, sector_map, MappingProxyType({item.industry: item for item in directions}))
            session = Session(frame, rolling, listings, codes, topics.get(day), boards)
            session.frame = Frame(day, regime, metrics, sector_map, frame.directions,
                                  MappingProxyType({row['topic']: MappingProxyType(row) for row in session.topic_rows}))
            if result:
                session._stocks = result[0]._stocks
                session._bars = result[0]._bars
            result.append(session)
        if result:
            yield tuple(result)
