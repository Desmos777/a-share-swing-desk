import csv
import hashlib
import io
import json
import math
import re
import sqlite3
import unicodedata
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

import market
import pool


TOPICS = ('机器人概念', '人形机器人', '减速器', '数据中心', '液冷服务器', '算力租赁', '云计算')
HEADER = ['日期', '概念', '代码', '名称', '收盘价', '市盈率TTM', '股息率百分数']
FIRST = '2024-12-15'
SCHEMA_VERSION = 2
SCHEMA = '''
CREATE TABLE IF NOT EXISTS metadata(day TEXT PRIMARY KEY, codes TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS equity(code TEXT, effective TEXT, notice TEXT, usable TEXT, shares INTEGER,
 PRIMARY KEY(code,effective,notice,usable), CHECK(shares>0 AND notice<usable AND effective<=usable));
CREATE TABLE IF NOT EXISTS prior(code TEXT, period TEXT, notice TEXT, usable TEXT, profit REAL,
 PRIMARY KEY(code,period,notice), CHECK(period<=notice AND notice<usable));
CREATE TABLE IF NOT EXISTS distributions(code TEXT, ex TEXT, period TEXT, notice TEXT, cash REAL, bonus REAL,
 PRIMARY KEY(code,ex,period), CHECK(notice<ex AND cash>=0 AND bonus>=0));
CREATE TABLE IF NOT EXISTS financials(code TEXT, period TEXT, notice TEXT, usable TEXT, profit REAL,
 PRIMARY KEY(code,period,notice,usable), CHECK(period<=notice AND notice<usable));
'''


def folder():
    return market.ROOT / 'quant_data' / 'styles'


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def query(codes, table, columns, condition, order):
    members = ','.join('"' + code + '"' for code in codes)
    params = dict(reportName=table, columns=columns, filter=f'(SECURITY_CODE in ({members})){condition}',
                  pageSize=500, sortColumns=order, sortTypes=','.join('1' for key in order.split(',')),
                  source='WEB', client='WEB')
    count = None
    received = 0
    for number in range(1, 151):
        result = market.east(urlencode(dict(params, pageNumber=number)), empty_ok=True)
        if not result['data'] and number == 1:
            return
        if count is None:
            count = result['count']
        if result.get('count') != count or not result['data']:
            raise ValueError(f'{table} 分页数量发生变化，未封存')
        for row in result['data']:
            if row['SECURITY_CODE'] not in codes:
                raise ValueError(f'{table} 返回了查询范围以外的代码')
            yield row
            received += 1
        if number == result['pages'] and received == count:
            return
    raise ValueError(f'{table} 分页不完整，未封存')


def next_day(day):
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()


def fetch_batch(db, codes, day, previous):
    ranges = [f"(END_DATE<='{day}')(NOTICE_DATE<='{day}')"]
    if previous:
        ranges = [ranges[0] + f"(NOTICE_DATE>'{previous}')",
                  f"(END_DATE>'{previous}')(END_DATE<='{day}')(NOTICE_DATE<='{previous}')"]
    for condition in ranges:
        rows = query(codes, 'RPT_F10_EH_EQUITY', 'SECURITY_CODE,NOTICE_DATE,END_DATE,TOTAL_SHARES',
                     condition, 'SECURITY_CODE,END_DATE,NOTICE_DATE')
        for row in rows:
            if not row['NOTICE_DATE'] or not row['END_DATE'] or not row['TOTAL_SHARES']:
                continue
            code = row['SECURITY_CODE']
            notice, effective = row['NOTICE_DATE'][:10], row['END_DATE'][:10]
            usable = max(next_day(notice), effective)
            db.execute('INSERT OR IGNORE INTO equity VALUES(?,?,?,?,?)', (code, effective, notice, usable, row['TOTAL_SHARES']))
    if not previous:
        rows = query(codes, 'RPT_LICO_FN_CPD', 'SECURITY_CODE,NOTICE_DATE,UPDATE_DATE,REPORTDATE,PARENT_NETPROFIT',
                     "(REPORTDATE='2024-09-30')", 'SECURITY_CODE,NOTICE_DATE')
        for row in rows:
            if not row['NOTICE_DATE'] or row['PARENT_NETPROFIT'] is None:
                continue
            notice = row['NOTICE_DATE'][:10]
            usable = next_day(max(notice, (row['UPDATE_DATE'] or '')[:10]))
            db.execute('INSERT INTO prior VALUES(?,?,?,?,?)', (row['SECURITY_CODE'], row['REPORTDATE'][:10],
                                                               notice, usable, row['PARENT_NETPROFIT']))
    begin = next_day(previous) if previous else FIRST
    rows = query(codes, 'RPT_SHAREBONUS_DET',
                 'SECURITY_CODE,NOTICE_DATE,EX_DIVIDEND_DATE,REPORT_DATE,PRETAX_BONUS_RMB,BONUS_IT_RATIO,ASSIGN_PROGRESS',
                 f"(EX_DIVIDEND_DATE>='{begin}')(EX_DIVIDEND_DATE<='{day}')", 'SECURITY_CODE,EX_DIVIDEND_DATE,REPORT_DATE')
    for row in rows:
        stamp = row['EX_DIVIDEND_DATE'][:10]
        if row['ASSIGN_PROGRESS'] != '实施分配' or not row['NOTICE_DATE'] or row['NOTICE_DATE'][:10] >= stamp:
            raise ValueError(f"{row['SECURITY_CODE']} {stamp} 权益实施公告待核实，不能封存")
        db.execute('INSERT INTO distributions VALUES(?,?,?,?,?,?)', (row['SECURITY_CODE'], stamp, row['REPORT_DATE'][:10],
                                                                    row['NOTICE_DATE'][:10], (row['PRETAX_BONUS_RMB'] or 0) / 10,
                                                                    (row['BONUS_IT_RATIO'] or 0) / 10))


def schema_version(path):
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)
    try:
        return 2 if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='financials'").fetchone() else 1
    finally:
        db.close()


def _version_key(path):
    try:
        db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)
        try:
            version = 2 if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='financials'").fetchone() else 1
            created = db.execute('SELECT created FROM metadata').fetchone()[0]
        finally:
            db.close()
        return path.name[6:16], version, str(created), path.name
    except (sqlite3.Error, TypeError):
        return path.name[6:16], -1, '', path.name


def available(day):
    return sorted((path for path in folder().glob('facts-*.sqlite3')
                   if re.fullmatch(r'facts-\d{4}-\d{2}-\d{2}-[a-f0-9]{16}\.sqlite3', path.name)
                   and path.name[6:16] <= day), key=_version_key)


def read(path):
    if path.resolve().parent != folder().resolve() or checksum(path)[:16] != path.stem[-16:]:
        raise ValueError('S01 股本分红库指纹不符，请保留原文件并重新核实')
    db = sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)
    db.execute('PRAGMA trusted_schema=OFF')
    if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or db.execute('SELECT day FROM metadata').fetchone()[0] != path.name.split('-', 1)[1][:10]:
        db.close()
        raise ValueError('S01 股本分红库校验失败')
    return db


def validate_receipt(day, stamp, kind):
    try:
        created = datetime.fromisoformat(stamp)
        earliest = datetime.fromisoformat(day+'T15:30:00+08:00')
        valid = (created.utcoffset() == earliest.utcoffset() and created.date() == earliest.date()
                 and earliest <= created <= market.now())
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError(f'{kind} {day} 快照不是该日盘后封存，暂停使用，不能补造历史')


def check_facts_version(versions, day):
    same_day = [path for path in versions if path.name[6:16] == day]
    if len(same_day) > 1 and sum(schema_version(path) >= SCHEMA_VERSION for path in same_day) != 1:
        raise ValueError(f'S01 {day} 存在多版股本财务快照，请核实来源，不选取其中一版')


def status(day=None):
    if day is None:
        try:
            with closing(sqlite3.connect((market.DATA / 'market.sqlite3').as_uri() + '?mode=ro', uri=True)) as source:
                latest = source.execute('SELECT max(day) FROM sync').fetchone()[0]
        except (OSError, sqlite3.Error):
            latest = None
        day = latest or market.now().date().isoformat()
    result = {'day': day, 'facts': None, 'facts_ready': False, 'facts_schema': 0,
              'topics': None, 'topics_ready': False, 'topic_inputs': bool(topic_inputs(day))}
    versions = available(day)
    if versions:
        path = versions[-1]
        version = _version_key(path)[1]
        ready = path.name[6:16] == day and version >= SCHEMA_VERSION
        if ready:
            check_facts_version(versions, day)
            with closing(read(path)) as store:
                validate_receipt(day, store.execute('SELECT created FROM metadata').fetchone()[0], 'S01')
        result.update(facts=path.stem, facts_ready=ready, facts_schema=version)
    topics = sorted(path for path in folder().glob('topics-*.sqlite3')
                    if re.fullmatch(r'topics-\d{4}-\d{2}-\d{2}-[a-f0-9]{16}\.sqlite3', path.name)
                    and path.name[7:17] <= day)
    if topics:
        path = topics[-1]
        current = path.name[7:17] == day
        if current:
            snapshots({day})
        result.update(topics=path.stem, topics_ready=current)
    return result


def freeze_financials(db, source, codes, day):
    db.execute('DELETE FROM financials')
    rows = source.execute('''SELECT code,period,notice,usable,json_extract(payload,'$.PARENT_NETPROFIT')
        FROM reports WHERE usable<=? AND notice<usable AND period<=notice
        AND code IN (SELECT value FROM json_each(?)) ORDER BY code,period,notice,usable''',
                          (day, json.dumps(codes)))
    db.executemany('INSERT OR IGNORE INTO financials VALUES(?,?,?,?,?)', rows)


def optional_number(text):
    if text in ('', '--'):
        return None
    value = float(text)
    if not math.isfinite(value):
        raise ValueError('S02 iFinD 数值格式异常')
    return value


def topic_inputs(day):
    suffix = day.replace('-', '') + '.csv'
    inputs = [market.ROOT / 'quant_data' / (prefix + suffix) for prefix in ('ifind_', 'ifind_hardware_')]
    return [path for path in inputs if path.is_file()]


def import_topics():
    day = market.now().date().isoformat()
    inputs = topic_inputs(day)
    if not inputs:
        raise ValueError(f"S02 请先由 WorkBuddy 导出今天的 quant_data/ifind_{day.replace('-','')}.csv，不允许回填旧日概念")
    uri = (market.DATA / 'market.sqlite3').as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute('BEGIN')
        market.require_verified_close(source, day)
        members = set(pool.asof(pool.universes(source), day))
        quotes = {row['code']: row for row in source.execute('SELECT * FROM quotes WHERE day=?', (day,))}
    raw = {}
    unique = {}
    records = []
    keys = set()
    for path in inputs:
        if path.stat().st_size > 1024 * 1024 or path.resolve().parent != (market.ROOT / 'quant_data').resolve():
            raise ValueError('S02 请检查 CSV 位置或大小')
        content = path.read_bytes()
        raw[path.name] = hashlib.sha256(content).hexdigest()
        reader = csv.reader(io.StringIO(content.decode('utf-8-sig')))
        if next(reader, None) != HEADER:
            raise ValueError(f'S02 {path.name} 表头不符合约定')
        for values in reader:
            if not values:
                continue
            if len(values) != 7:
                raise ValueError(f'S02 {path.name} 第 {reader.line_num} 行列数错误')
            stamp, topic, code, name, price, pe, rate = (text.strip() for text in values)
            pool.symbol(code)
            if (stamp != day or topic not in TOPICS or (topic, code) in keys or not name or len(name) > 30
                    or not re.fullmatch(r'\d+(?:\.\d{1,2})?', price)):
                raise ValueError(f'S02 第 {reader.line_num} 行日期、概念、收盘价异常或重复')
            keys.add((topic, code))
            values = (unicodedata.normalize('NFKC', name).replace(' ', ''), market.fen(price), optional_number(pe), optional_number(rate))
            if code in unique and unique[code] != values:
                raise ValueError(f'S02 {code} 跨概念指标冲突，请复核原始结果')
            unique[code] = values
            quote = quotes.get(code)
            reason = ''
            if code not in members:
                reason = '不在当日沪深300'
            elif not quote or quote['price'] != values[1] or not quote['volume']:
                reason = '收盘不符或无量'
            elif unicodedata.normalize('NFKC', quote['name']).replace(' ', '') != values[0]:
                reason = '名称不符'
            records.append((topic, code, *values, reason))
    selected = {row[1] for row in records if not row[-1]}
    if not selected:
        raise ValueError('S02 没有通过校验的池内主题股票')
    directory = folder()
    directory.mkdir(parents=True, exist_ok=True)
    versions = list(directory.glob(f'topics-{day}-*.sqlite3'))
    evidence = json.dumps(raw, sort_keys=True)
    if versions:
        if len(versions) != 1:
            raise ValueError('S02 同日存在多版概念快照，先核实来源')
        with closing(read(versions[0])) as db:
            if db.execute('SELECT sources FROM metadata').fetchone()[0] != evidence:
                raise ValueError('S02 当日概念已封存，新文件内容不同，禁止覆盖')
        target = versions[0]
    else:
        with TemporaryDirectory(dir=directory) as work:
            path = Path(work) / 'topics.sqlite3'
            with closing(sqlite3.connect(path)) as db:
                db.executescript('''CREATE TABLE metadata(day TEXT PRIMARY KEY, sources TEXT, created TEXT);
                    CREATE TABLE topics(topic TEXT, code TEXT, name TEXT, price INTEGER, pe REAL, rate REAL,
                    rejected TEXT, PRIMARY KEY(topic,code));''')
                created = market.now()
                if created.date().isoformat()!=day or created.strftime('%H:%M')<'15:30':
                    raise ValueError('S02 不是当日盘后，暂停封存概念')
                db.execute('INSERT INTO metadata VALUES(?,?,?)', (day, evidence, created.isoformat(timespec='seconds')))
                db.executemany('INSERT INTO topics VALUES(?,?,?,?,?,?,?)', records)
                db.commit()
            target = directory / f'topics-{day}-{checksum(path)[:16]}.sqlite3'
            path.rename(target)
    return dict(version=target.stem, message=f'{day} 概念 {len(records)} 行，池内去重 {len(selected)} 只，隔离 {sum(bool(row[-1]) for row in records)} 行')


def snapshots(days):
    result = {}
    for path in sorted(folder().glob('topics-*.sqlite3')):
        day = path.name[7:17]
        if day not in days:
            continue
        if day in result or not re.fullmatch(r'topics-\d{4}-\d{2}-\d{2}-[a-f0-9]{16}\.sqlite3', path.name):
            raise ValueError(f'S02 {day} 概念文件重复或命名异常')
        with closing(read(path)) as db:
            created, sources = db.execute('SELECT created,sources FROM metadata').fetchone()
            validate_receipt(day, created, 'S02')
            rows = list(db.execute('SELECT * FROM topics ORDER BY topic,code'))
            result[day] = dict(day=day, version=path.stem, created=created, sources=json.loads(sources), rows=rows)
    return result


def close_time(day):
    moment = market.now()
    if moment.date().isoformat()!=day or moment.strftime('%H:%M')<'15:30':
        raise ValueError('S01 仅能在当日 15:30 后新建风格快照，不补造历史')
    return moment.isoformat(timespec='seconds')


def sync(source):
    row = source.execute('SELECT day,finance FROM sync ORDER BY day DESC LIMIT 1').fetchone()
    if not row or row[1] != '正常':
        raise ValueError('S01 请先完成收盘和财报同步')
    day = row[0]
    market.require_verified_close(source, day)
    members = pool.universes(source)
    codes = sorted({code for stamp, basket in members.items() if stamp <= day for code in basket})
    for code in codes:
        pool.symbol(code)
    directory = folder()
    directory.mkdir(parents=True, exist_ok=True)
    versions = available(day)
    check_facts_version(versions, day)
    previous, existing = '', set()
    with TemporaryDirectory(dir=directory) as work:
        path = Path(work) / 'style.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            if versions:
                with closing(read(versions[-1])) as old:
                    previous, listed, created = old.execute('SELECT day,codes,created FROM metadata').fetchone()
                    existing = set(json.loads(listed))
                    if day == previous and schema_version(versions[-1]) >= SCHEMA_VERSION:
                        validate_receipt(day, created, 'S01')
                        if not set(codes) <= existing:
                            raise ValueError('S01 同日历史成分已变化，原版本不能覆盖')
                        return versions[-1].name
                    old.backup(db)
            close_time(day)
            db.executescript(SCHEMA)
            for batch, stamp in [(sorted(set(codes) - existing), ''), (sorted(existing & set(codes)), previous)]:
                for start in range(0, len(batch), 80):
                    fetch_batch(db, batch[start:start+80], day, stamp)
                    print(f'股本、可见利润与分红 {min(start+80,len(batch))}/{len(batch)}', flush=True)
            freeze_financials(db, source, sorted(existing | set(codes)), day)
            if db.execute('SELECT count(DISTINCT code) FROM equity').fetchone()[0] < len(codes) * .95:
                raise ValueError('S01 股本覆盖不足 95%，未封存')
            if not db.execute('SELECT 1 FROM distributions LIMIT 1').fetchone():
                raise ValueError('S01 未取得历史分红，未封存')
            if not db.execute('SELECT 1 FROM financials LIMIT 1').fetchone():
                raise ValueError('S01 未取得已可用财务快照，未封存')
            db.execute('DELETE FROM metadata')
            db.execute('INSERT INTO metadata VALUES(?,?,?)', (day, json.dumps(codes), close_time(day)))
            db.commit()
        target = directory / f'facts-{day}-{checksum(path)[:16]}.sqlite3'
        if not target.exists():
            path.rename(target)
        return target.name


def refresh(source):
    import market_sources
    with market_sources.sync_lock():
        facts = sync(source)
        day = facts[6:16]
        if day==market.now().date().isoformat() and topic_inputs(day):
            try:
                topics = import_topics()
            except (ValueError,OSError,sqlite3.Error) as error:
                topics = {'message':f'概念未同步：{error}。股本财务已单独保存。'}
        elif status(day)['topics_ready']:
            topics = {'message':'沿用同日已封存的概念快照'}
        else:
            topics = {'message':'无同日 iFinD 文件，不启用硬件主题优先'}
        return dict(facts=facts,topics=topics,status=status(day),
                    message=f'公开风格数据已同步：{facts}；{topics["message"]}')


def sync_local():
    import market_sources
    uri = (market.DATA / 'market.sqlite3').as_uri() + '?mode=ro'
    with market_sources.sync_lock(), closing(sqlite3.connect(uri, uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute('BEGIN')
        return sync(source)


class Facts:
    def __init__(self, source, day, *, strict=False):
        versions = available(day)
        if not versions or versions[-1].name[6:16] != day:
            latest = source.execute('SELECT max(day) FROM sync').fetchone()[0]
            hint = ('请先在今日监控点「同步公开风格数据」' if not latest or day >= latest else
                    '历史日期只能使用当时已封存版本，不能用今天的数据倒填')
            raise ValueError(f'S01 缺少 {day} 当时可见的股本分红与财务快照；{hint}')
        path = versions[-1]
        if strict:
            check_facts_version(versions, day)
        self.version = path.stem
        self.equity = defaultdict(list)
        self.profits = defaultdict(list)
        self.events = defaultdict(list)
        with closing(read(path)) as db:
            if strict:
                validate_receipt(day, db.execute('SELECT created FROM metadata').fetchone()[0], 'S01')
            for code, effective, notice, usable, shares in db.execute('SELECT * FROM equity ORDER BY effective,notice'):
                self.equity[code].append((usable, effective, notice, shares))
            for code, period, notice, usable, profit in db.execute('SELECT * FROM prior ORDER BY notice'):
                self.profits[code].append((period, notice, usable, profit))
            for code, stamp, dividend, bonus in db.execute('''SELECT code,ex,sum(cash),sum(bonus) FROM distributions
                       GROUP BY code,ex ORDER BY ex DESC'''):
                self.events[code].append((stamp, dividend, bonus))
            frozen = bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='financials'").fetchone())
            if strict and not frozen:
                raise ValueError(f'S01 {day} 缺少封存的财务数据，不能借用最新行情库')
            if frozen:
                for code, period, notice, usable, profit in db.execute('''SELECT code,period,notice,usable,profit
                        FROM financials ORDER BY code,period,notice,usable'''):
                    if code in self.equity:
                        self.profits[code].append((period, notice, usable, profit))
        if not frozen:
            for code, period, notice, usable, profit in source.execute('''SELECT code,period,notice,usable,
                    json_extract(payload,'$.PARENT_NETPROFIT') FROM reports WHERE usable<=? AND notice<usable
                    AND period<=notice ORDER BY period,notice,usable''', (day,)):
                if code in self.equity:
                    self.profits[code].append((period, notice, usable, profit))
        self._day_context = None

    def _prepare_timelines(self):
        self._period_ordinal = {}
        self._equity_timeline = {}
        self._report_timeline = {}
        self._period_timeline = {}
        self._event_series = {}
        self._day_context = {}
        for code, entries in self.profits.items():
            grouped = {}
            for period, notice, usable, profit in entries:
                grouped.setdefault(period, []).append((usable, profit))
            period_dates = {}
            period_rows = {}
            for period, values in grouped.items():
                dates, rows = self._timeline(
                    [(usable, index, (profit, usable)) for index, (usable, profit) in enumerate(values)])
                period_dates[period] = dates
                period_rows[period] = rows
            self._period_timeline[code] = (period_dates, period_rows)
            dates, rows = self._timeline(
                [(entry[2], index, entry) for index, entry in enumerate(entries)],
                priority=lambda index, row: (row[0], index))
            self._report_timeline[code] = (dates, rows)
        for code, entries in self.equity.items():
            self._equity_timeline[code] = self._timeline(
                [(entry[0], index, entry) for index, entry in enumerate(entries)])
        for code, entries in self.events.items():
            ordered = sorted(entries)
            self._event_series[code] = (
                tuple(entry[0] for entry in ordered),
                tuple((entry[1], entry[2]) for entry in ordered),
            )

    @staticmethod
    def _timeline(entries, priority=None):
        indexed = sorted(entries, key=lambda item: (item[0], item[1]))
        dates = []
        rows = []
        best_key = None
        best_row = None
        for visible, order, row in indexed:
            rank = order if priority is None else priority(order, row)
            if best_key is None or rank > best_key:
                best_key = rank
                best_row = row
            if dates and dates[-1] == visible:
                rows[-1] = best_row
            else:
                dates.append(visible)
                rows.append(best_row)
        return tuple(dates), tuple(rows)

    def values(self, day, prices):
        if self._day_context is None:
            self._prepare_timelines()
        context = self._day_context.get(day)
        if context is None:
            stamp = date.fromisoformat(day)
            cutoff = stamp.replace(
                year=stamp.year - 1,
                day=28 if stamp.month == 2 and stamp.day == 29 else stamp.day
            ).isoformat()
            context = stamp, cutoff, stamp.toordinal()
            self._day_context[day] = context
        _, cutoff, day_ordinal = context
        events_map = self._event_series
        equity_map = self._equity_timeline
        report_map = self._report_timeline
        period_map = self._period_timeline
        period_ordinal_cache = self._period_ordinal
        result = {}
        for code, price in prices.items():
            cash, factor = 0.0, 1.0
            event_dates, event_values = events_map.get(code, ((), ()))
            start = bisect_right(event_dates, cutoff)
            stop = bisect_right(event_dates, day)
            for index in range(stop - 1, start - 1, -1):
                dividend, bonus = event_values[index]
                factor *= 1 + bonus
                cash += dividend / factor
            equity = None
            timeline = equity_map.get(code)
            if timeline is not None:
                position = bisect_right(timeline[0], day) - 1
                if position >= 0:
                    equity = timeline[1][position]
            period = ''
            current_report = None
            timeline = report_map.get(code)
            if timeline is not None:
                position = bisect_right(timeline[0], day) - 1
                if position >= 0:
                    row = timeline[1][position]
                    period, current_report = row[0], (row[3], row[2])
            metrics = dict(pe=None, yield_rate=cash / price if cutoff >= FIRST and price > 0 else None,
                           period=period, usable=None, equity=equity[1] if equity else None)
            if not period or not equity or price <= 0:
                result[code] = metrics
                continue
            period_ordinal = period_ordinal_cache.get(period)
            if period_ordinal is None:
                period_ordinal = date.fromisoformat(period).toordinal()
                period_ordinal_cache[period] = period_ordinal
            if day_ordinal - period_ordinal > 190:
                result[code] = metrics
                continue
            visible_reports = [current_report]
            if not period.endswith('12-31'):
                previous = str(int(period[:4]) - 1)
                period_dates, period_rows = period_map.get(code, ({}, {}))
                for key in (previous + '-12-31', previous + period[4:]):
                    found = None
                    dates = period_dates.get(key)
                    if dates:
                        position = bisect_right(dates, day) - 1
                        if position >= 0:
                            found = period_rows[key][position]
                    if found is None:
                        visible_reports = None
                        break
                    visible_reports.append(found)
            if visible_reports is None or any(report[0] is None for report in visible_reports):
                result[code] = metrics
                continue
            profit = sum(report[0] * (-1 if index == 2 else 1)
                         for index, report in enumerate(visible_reports))
            metrics.update(usable=max([equity[0]] + [report[1] for report in visible_reports]),
                           pe=price * equity[3] / profit if profit > 0 and math.isfinite(profit) else None)
            result[code] = metrics
        return result

    def value(self, code, day, price):
        return self.values(day, {code: price})[code]
