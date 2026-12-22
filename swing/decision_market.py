"""Causal market breadth and rolling industry portfolios, independent of the trading pool."""

import csv
import math
import statistics
from collections import defaultdict, deque
from datetime import date, timedelta

import numpy as np

import market
import strategy_indices
import strategy_native
from strategy_indices import INDICES


WARMUP = 60
DUAL_CHECK = market.DUAL_CHECK


def mean(values):
    return sum(values) / len(values)


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def reference_indices(days):
    values = defaultdict(dict)
    wanted = set(days)
    path = market.ROOT / 'quant_data' / 'index_kline.csv'
    if path.is_file():
        with path.open(newline='', encoding='utf-8-sig') as stream:
            for row in csv.reader(stream):
                if len(row) < 7 or row[0] not in (*INDICES, market.INDEX) or row[2] not in wanted:
                    continue
                try:
                    price = float(row[6])
                except ValueError:
                    continue
                if math.isfinite(price) and price > 0:
                    values[row[0]][row[2]] = price
    return values


def benchmarks(source, days):
    values = reference_indices(days)
    closes = values.pop(market.INDEX, {})
    tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('sync','index_history')")}
    if 'index_history' in tables:
        closes = {day: price / 100 for day, price in source.execute(
            'SELECT day,cl FROM index_history WHERE day BETWEEN ? AND ? AND cl>0', (days[0], days[-1]))}
    if 'sync' not in tables:
        return closes, values
    moment = market.now()
    receipts = {day:market.close_time(day,stamp,moment) for day,stamp in source.execute(
        'SELECT day,completed FROM sync WHERE day BETWEEN ? AND ?', (days[0],days[-1]))}
    closes.update(dict.fromkeys(receipts))
    for row in source.execute("SELECT * FROM quotes WHERE code='INDEX' AND day BETWEEN ? AND ?", (days[0], days[-1])):
        if 'index_history' in tables and row['day'] not in receipts:
            continue
        cutoff = receipts.get(row['day'], moment)
        valid = cutoff and market.closing_quote(row, row['day'], cutoff)
        closes[row['day']] = row['price'] / 100 if valid else None
    return closes, values


def index_snapshot(prices, days, observed=None):
    rows = []
    for code, name in INDICES.items():
        window = observed[code] if observed else [prices.get(code, {}).get(day) for day in days[-21:]]
        ready = len(window) == 21 and all(window)
        rows.append(dict(name=name, code=code, close=window[-1], dual=bool(observed),
                         daily=window[-1] / window[-2] - 1 if len(window) >= 2 and all(window[-2:]) else None,
                         ret20=window[-1] / window[0] - 1 if ready else None,
                         above=window[-1] > mean(window[1:]) if ready else None))
    return rows


def market_features(row, recent, closes):
    window = closes[-60:]
    valid = [type(price) in (int,float) and math.isfinite(price) and price > 0 for price in window]
    row['index_ma60'] = mean(window) if len(window) == 60 and all(valid) else None
    if len(closes) < 21 or not all(valid[-21:]):
        row['issues'].append('沪深300指数近21日不连续')
    if len(recent) < 5 or any(not item['usable'] for item in recent[-5:]):
        row['issues'].append('全 A 宽度或成交额近5日覆盖不足')
    if row['issues']:
        row.update(index_day=None, index20=None, index5=None, index_ma20=None, volatility=None)
        return
    series = closes[-21:]
    changes = [after / before - 1 for before, after in zip(series, series[1:])]
    ret20 = series[-1] / series[0] - 1
    index_ma20 = mean(series[1:])
    peers = [item['above'] for item in row['indices'][:4] if item['above'] is not None]
    breadth = mean([item['width'] for item in recent[-3:]])
    rising = mean([item['rise'] for item in recent[-3:]])
    expansion = mean([item['high_rate'] - item['low_rate'] for item in recent[-3:]])
    volume = row['amount'] / mean([item['amount'] for item in recent[-5:]]) - 1
    risk = mean([item['down3'] for item in recent[-3:]])
    volatility = statistics.pstdev(changes)
    row.update(index_day=changes[-1], index20=ret20, index5=series[-1]/series[-6]-1,
               index_ma20=index_ma20, index_gap=series[-1] / index_ma20 - 1, index_width=mean(peers) if len(peers) == 4 else None,
               width3=breadth, rise3=rising, expansion3=expansion, risk3=risk, volatility=volatility, amount5=volume)


def sector_features(windows, stamp, prices):
    if len(prices) < 21 or not all(prices[-21:]):
        return []
    benchmark = {length: prices[-1] / prices[-1-length] - 1 for length in (5, 10, 20)}
    rows = []
    for industry, window in windows.items():
        if len(window) < 20 or window[-1]['day'] != stamp:
            continue
        points = list(window)
        path = [1.]
        for item in points:
            path.append(path[-1] * (1 + item['daily']))
        values = {length: path[-1] / path[-1-length] - 1 for length in benchmark}
        excess = {length: values[length] - benchmark[length] for length in benchmark}
        strength = [path[-1-step] / path[-6-step] > prices[-1-step] / prices[-6-step] for step in range(10)]
        recent = points[-5:]
        share = mean([item['share'] for item in recent])
        low = min(path[-10:])
        repair = (path[-1] - low) / max(.001, max(path[-10:]) - low)
        row = dict(industry=industry, count=points[-1]['count'], daily=points[-1]['daily'],
                   ret5=values[5], ret10=values[10], ret20=values[20],
                   excess5=excess[5], excess10=excess[10], excess20=excess[20],
                   share=share, flow=share - mean([item['share'] for item in points[-10:-5]]),
                   breadth=mean([item['breadth'] for item in recent]), above=points[-1]['above'],
                   persistence=mean(strength), link=mean([item['link'] for item in recent]), repair=repair)
        rows.append(row)
    return rows


def _report_events(source, end):
    events = []
    for code, period, notice, usable, industry, name in source.execute('''SELECT code,period,notice,usable,
            industry,json_extract(payload,'$.SECURITY_NAME_ABBR') FROM reports
            WHERE usable<=? AND notice<? AND period<=notice AND notice<usable AND json_valid(payload)''', (end, end)):
        visible = max(usable, (date.fromisoformat(notice) + timedelta(days=1)).isoformat())
        events.append((visible, code, (period, notice, usable), industry or '', name or ''))
    return deque(sorted(events))


def flagged(name):
    return 'ST' in name.upper() or '退' in name


def verified_quote(source, day, code, *, suspended=False):
    row = source.execute('''SELECT quotes.*,sync.completed FROM quotes JOIN sync USING(day)
        WHERE day=? AND code=?''', (day, code)).fetchone()
    if not row or (row['state'] == 'S') != suspended:
        return None
    if not market.close_time(day, row['completed'], market.now()):
        return None
    if not source.execute(DUAL_CHECK + ' AND code=?', (day, row['completed'], code)).fetchone():
        return None
    return row


def verified_close(source, day, code, reference=None, *, suspended=False):
    row = verified_quote(source, day, code, suspended=suspended)
    return row is not None and (reference is None or row['price'] == reference)


def _daily_sample(source, day, receipt, checked):
    blocked = {row[0] for row in source.execute('''SELECT code FROM feed_issues WHERE day=?
        UNION SELECT code FROM price_checks WHERE day=? AND coalesce(detail,'')!=''
        UNION SELECT code FROM raw_bars WHERE day<=?''', (day, day, day))}
    quotes = {}
    actual = {}
    declared = None
    if receipt:
        declared = source.execute('SELECT count(*) FROM listings WHERE day=?', (day,)).fetchone()[0]
        moment = market.close_time(day, receipt['completed'], market.now())
        if not moment:
            return
        verified = set()
        if checked:
            verified = {row[0] for row in source.execute(DUAL_CHECK, (day, receipt['completed']))}
        for quote in source.execute('''SELECT q.* FROM quotes q JOIN listings l USING(day,code) WHERE q.day=?''', (day,)):
            if checked and quote['code'] not in verified:
                continue
            if quote['state'] not in ('S', 'D') and market.closing_quote(quote, day, moment):
                quotes[quote['code']] = quote
        for code, amount, *_ in source.execute(market.SINA_CLOSE + ' AND snapshot.amount>0', (day,receipt['completed'])):
            if code in quotes:
                actual[code] = amount / 100
    cursor = source.cursor()
    cursor.row_factory = None
    for code, close, high, low, opening, volume, cash, bonus, amount, kind in cursor.execute('''
            SELECT code,cl,hi,lo,op,vol,dividend,bonus,amount,amount_src FROM bars WHERE day=? AND vol>0
            AND lo>0 AND lo<=cl AND cl<=hi AND op BETWEEN lo AND hi ORDER BY code''', (day,)):
        if code in blocked:
            continue
        quote = quotes.get(code)
        if receipt and (not quote or quote['price'] != close or abs(quote['volume'] - volume) > 1):
            continue
        upper = lower = 0
        if quote and 0 < quote['lower'] < quote['upper'] and quote['lower'] <= close <= quote['upper']:
            upper, lower = quote['upper'], quote['lower']
        if receipt and kind == 'snapshot':
            kind = ''
        if code in actual and (low - 1) * volume <= actual[code] <= (high + 1) * volume:
            amount, kind = actual[code], 'snapshot'
        measured = kind == 'snapshot' and code in actual and amount and (low-1)*volume <= amount <= (high+1)*volume
        turnover = amount if measured else (high + low + close) * volume / 3
        try:
            cash, bonus = float(cash), float(bonus)
        except (ValueError, TypeError):
            continue
        if not (math.isfinite(cash) and math.isfinite(bonus) and cash >= 0 and bonus >= 0):
            continue
        yield (code, close, cash, bonus, turnover, int(bool(measured)), upper, lower, high,
               low, opening, volume, quote['name'] if quote else '', declared)


def _sector_points(day, codes, industries, gains, above, amounts, total, previous, momentum):
    groups = defaultdict(list)
    for pos, code in enumerate(codes):
        sector = industries.get(code)
        if sector and sector[1] and sector[2] and not flagged(sector[2]):
            groups[sector[1]].append(pos)
    points = {}
    leaders = {}
    for industry, members in groups.items():
        if len(members) < 5:
            continue
        changes = gains[members]
        yesterday = previous.get(industry, set())
        lead = [index for index in members if codes[index] in yesterday]
        peers = [index for index in members if codes[index] not in yesterday]
        agreement = .5
        if lead and peers:
            leader_gain, other_gain = gains[lead].mean(), gains[peers].mean()
            agreement = float(leader_gain > 0 and other_gain > 0)
        order = np.argsort(momentum[members], kind='stable')
        leaders[industry] = {codes[members[index]] for index in order[-math.ceil(len(members) * .20):]}
        points[industry] = dict(day=day, count=len(members), daily=float(changes.mean()),
                                breadth=float((changes > 0).mean()), above=float(above[members].mean()),
                                share=float(amounts[members].sum()) / total, link=agreement)
    return points, leaders


def stream(source, days):
    """Stream one close at a time. No today's listings or topic members in earlier observations."""
    if not days:
        return
    if source.execute('PRAGMA query_only').fetchone()[0]:
        source.execute('PRAGMA mmap_size=268435456')
    closes, extra = benchmarks(source, days)
    observed = strategy_indices.read(days)
    synced = {row['day']: row for row in source.execute('SELECT * FROM sync WHERE day BETWEEN ? AND ?', (days[0], days[-1]))}
    checked = {row[0] for row in source.execute('SELECT DISTINCT day FROM price_checks WHERE day BETWEEN ? AND ?',
                                               (days[0], days[-1]))}
    reports = _report_events(source, days[-1])
    industries, positions, previous = {}, {}, {}
    windows = defaultdict(lambda: deque(maxlen=20))
    recent, prices = [], []
    previous_counts = deque(maxlen=5)
    factors = np.zeros((21, 8192), dtype=float)
    prior_raw = np.zeros(8192, dtype=float)
    for index, day in enumerate(days):
        while reports and reports[0][0] <= day:
            _, code, key, industry, name = reports.popleft()
            if code not in industries or industries[code][0] <= key:
                industries[code] = key, industry, name
        visible = industries
        unpacked = strategy_native.historical(source, day) if day not in synced else None
        if unpacked is not None:
            symbols, matrix = unpacked
            declared = None
        else:
            raw = list(_daily_sample(source, day, synced.get(day), day in checked))
            if day in synced:
                visible = {item[0]: (*industries[item[0]][:2], item[12]) for item in raw if item[0] in industries}
            declared = raw[0][-1] if raw else None
            symbols = [record[0] for record in raw]
            matrix = np.asarray([record[1:12] for record in raw], dtype=float).reshape(-1, 11)
        count = len(symbols)
        baseline = declared or (statistics.median(previous_counts) if previous_counts else count)
        previous_counts.append(count)
        prices.append(closes.get(day))
        row = dict(day=day, total=count, declared=declared, issues=[], usable=False, up=None, down=None, comparable=0,
                   index_close=prices[-1], verified=day in synced, dual=day in synced and day in checked,
                   estimated=None, measured=None, high=None, low=None,
                   indices=index_snapshot(extra, days[max(0, index-20):index+1], observed.get(day)), upper_rate=None, lower_rate=None,
                   limit_count=0, upper=None, lower=None, burst=None, burst_rate=None, amount=None, amount_change=None,
                   coverage=0, rise=None, width=None, high_rate=None, low_rate=None, down3=None, high_vol_spread=None)
        if day in synced:
            receipt = synced[day]
            if not market.close_time(day, receipt['completed'], market.now()):
                row['issues'].append('收盘核验时间异常')
            if receipt['finance'] != '正常':
                row['issues'].append('当日公告数据未核验')
        factors[index % 21].fill(0)
        sectors = {}
        if count:
            slots = np.fromiter((positions.setdefault(code, len(positions)) for code in symbols), dtype=np.int32, count=count)
            if len(positions) > factors.shape[1]:
                gap = len(positions) - factors.shape[1] + 2048
                factors = np.pad(factors, ((0, 0), (0, gap)))
                prior_raw = np.pad(prior_raw, (0, gap))
            close, cash, bonus, amounts, measured, upper, lower, highs = matrix[:, :8].T
            last = prior_raw[slots]
            prior_valid = factors[(index - 1) % 21, slots] > 0
            valid = (last > cash) & prior_valid
            reference = np.where(valid, (last - cash) / (1 + bonus), 1)
            factors[index % 21, slots] = np.where(valid, close / reference, np.where(prior_valid, 0., 1.))
            prior_raw[slots] = close
            exact = (upper > lower) & (lower > 0)
            limit_count = int(exact.sum())
            if limit_count:
                sealed = int(((close == upper) & exact).sum())
                down = int(((close == lower) & exact).sum())
                burst = int(((highs >= upper) & (close < upper) & exact).sum())
                row.update(limit_count=limit_count, upper=sealed, lower=down, burst=burst,
                           upper_rate=sealed / limit_count, lower_rate=down / limit_count, burst_rate=ratio(burst, sealed + burst))
            total = float(amounts.sum())
            delta = total / recent[-1]['amount'] - 1 if recent and recent[-1]['amount'] else None
            row.update(amount=total, amount_change=delta, measured=int(measured.sum()), estimated=count - int(measured.sum()))
            samples = factors[(np.arange(index - 20, index + 1) % 21)[:, None], slots]
            mask = (samples > 0).all(axis=0)
            coverage = int(mask.sum())
            if coverage:
                relative = samples[1:, mask]
                changes = relative - 1
                gains = changes[-1]
                panel = relative.cumprod(axis=0)
                momentum = panel[-1] - 1
                above = panel[-1] > panel.mean(axis=0) + 1e-10
                high = int((panel[-1] > np.maximum(1., panel[:-1].max(axis=0)) + 1e-10).sum())
                low = int((panel[-1] < np.minimum(1., panel[:-1].min(axis=0)) - 1e-10).sum())
                risk = changes[:-1].std(axis=0)
                bottom, top = np.quantile(risk, [.25, .75])
                spread = float(gains[risk >= top].mean() - gains[risk <= bottom].mean())
                row.update(coverage=coverage, width=float(above.mean()), high=high, low=low,
                           high_rate=high / coverage, low_rate=low / coverage, down3=float((gains <= -.03).mean()),
                           high_vol_spread=spread)
                if count >= max(3000, baseline * .93) and coverage >= count * .90 and total > 0:
                    row['usable'] = True
                    sectors, previous = _sector_points(day, [symbols[pos] for pos in np.flatnonzero(mask)], visible,
                                                       gains, above, amounts[mask], total, previous, momentum)
            if valid.any():
                up = int(((close > reference + 1e-8) & valid).sum())
                down = int(((close < reference - 1e-8) & valid).sum())
                row.update(up=up, down=down, comparable=int(valid.sum()), rise=up / int(valid.sum()))
        if not row['usable']:
            row['issues'].append(f'全 A 样本不足：有效 {count}，连续21日 {row["coverage"]}')
            previous = {}
        for sector in set(windows).difference(sectors):
            del windows[sector]
        for sector, point in sectors.items():
            windows[sector].append(point)
        recent.append(row)
        market_features(row, recent, prices)
        yield row, sector_features(windows, day, prices), visible, symbols, matrix
