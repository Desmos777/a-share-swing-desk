"""Optional close-only breadth observations; a new capture never rewrites earlier days."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import market
from quant_data import sources
from strategy_api import encode


INDICES = {'sh000001': '上证', 'sz399001': '深证', 'sz399006': '创业板', 'sh000688': '科创50',
           'sh000016': '上证50', 'sh000852': '中证1000'}


PRICE_TOLERANCE = Decimal('0.005')


def files(start, end):
    folder = market.ROOT / 'quant_data' / 'indices'
    return sorted(path for path in folder.glob('index-*.sqlite3') if start <= path.name[6:16] <= end)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()[:16]


def panel(days, tencent, sina):
    if len(days) != 21 or sorted(set(days)) != list(days):
        raise ValueError('辅助指数需要连续 21 个交易日')
    values = {}
    for rows, keys, name in ((tencent, (0, 2, 5), '腾讯'), (sina, ('day', 'close', 'volume'), '新浪')):
        closes = {}
        for row in rows:
            stamp, close, volume = (row[key] for key in keys)
            if stamp not in days:
                continue
            price, quantity = Decimal(str(close)), Decimal(str(volume))
            if (stamp in closes or not price.is_finite() or price <= 0 or not quantity.is_finite() or quantity <= 0):
                raise ValueError(f'{name}指数日期重复、无量或价格异常')
            closes[stamp] = price
        if sorted(closes) != list(days):
            raise ValueError(f'{name}指数交易日不完整')
        values[name] = closes
    result = []
    for day in days:
        first, second = values['腾讯'][day], values['新浪'][day]
        if abs(first-second) > PRICE_TOLERANCE:
            raise ValueError(f'{day} 指数收盘不符')
        result.append(float(first))
    return result


def read(days):
    observations = {}
    for path in files(days[0], days[-1]):
        day = path.name[6:16]
        if day not in days:
            continue
        if (not re.fullmatch(r'index-\d{4}-\d{2}-\d{2}-[a-f0-9]{16}\.sqlite3', path.name) or day in observations
                or path.is_symlink() or digest(path) != path.stem[-16:]):
            raise ValueError(f'I01 {day} 辅助指数快照重复或校验失败')
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            day_values = {}
            for code, received, window, tencent, sina in db.execute('SELECT * FROM observations ORDER BY code'):
                dates = json.loads(window)
                if (code not in INDICES or not isinstance(dates,list) or not dates or dates[-1] != day
                        or not market.close_time(day,received,market.now())):
                    raise ValueError(f'I02 {day} 指数接收时间或范围无效')
                if any(item not in dates for item in days if dates[0] <= item <= day):
                    raise ValueError(f'I02 {day} 指数日期与行情交易日历不符')
                day_values[code] = panel(dates, json.loads(tencent), json.loads(sina))
            if set(day_values) != set(INDICES):
                raise ValueError(f'I02 {day} 指数覆盖不完整')
            observations[day] = day_values
    return observations


def collect(source, day):
    moment = market.now()
    if moment.date().isoformat() != day or moment.strftime('%H:%M') < '15:30':
        raise ValueError('只可在当日 15:30 后核验辅助指数')
    receipt = source.execute('SELECT completed FROM sync WHERE day=?', (day,)).fetchone()
    if not receipt or not market.close_time(day,receipt[0],moment):
        raise ValueError('辅助指数须先确认当日收盘')
    days = [row[0] for row in source.execute('SELECT day FROM calendar WHERE day<=? ORDER BY day DESC LIMIT 21', (day,))][::-1]
    if len(days) != 21 or days[-1] != day:
        raise ValueError('辅助指数交易日历不足')
    if read(days).get(day):
        return '辅助指数已核验，保留当日原件'
    records = []
    for code in INDICES:
        first = sources.tencent_kline(code, days[0], day, 30, fq='')
        second = sources.sina_kline(code, 30, 240)
        panel(days, first, second)
        received = market.now()
        if received.date() != moment.date() or received < moment:
            raise ValueError('指数核验时间异常或已跨日')
        records.append((code, received.isoformat(timespec='seconds'), encode(days),
                        encode([row[:6] for row in first if row[0] in days]),
                        encode([{key: row[key] for key in ('day','close','volume')} for row in second if row['day'] in days])))
    folder = market.ROOT / 'quant_data' / 'indices'
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as temporary:
        path = Path(temporary) / 'observations.sqlite3'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE observations(code TEXT PRIMARY KEY, received TEXT, days TEXT, tencent TEXT, sina TEXT)')
            db.executemany('INSERT INTO observations VALUES (?,?,?,?,?)', records)
        if files(day, day) or market.now().date() != moment.date():
            raise ValueError('指数核验已完成或已跨日，原文件不变')
        path.rename(folder / f'index-{day}-{digest(path)}.sqlite3')
    return '六个辅助指数已按当日双源收盘核验'
