import csv
import json
import math
import os
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from pool import symbol, universes, asof


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))
from quant_data import sources

DATA = ROOT / 'data'
CHINA = timezone(timedelta(hours=8))
FIRST_BAR = '2025-10-01'
INDEX = 'sh' + '000300'
EAST = 'https://datacenter-web.eastmoney.com/api/data/v1/get?'
REFERENCE_INDICES = (
    ('sh000001', '上证指数'), ('sz399001', '深证成指'), ('sz399006', '创业板指'),
    ('sh000300', '沪深300'), ('sh000688', '科创50'), ('sh000016', '上证50'),
    ('sh000852', '中证1000'),
)
DUAL_CHECK = '''SELECT code FROM price_checks proof JOIN listings USING(day,code)
    JOIN quotes quote USING(day,code) LEFT JOIN bars bar USING(day,code)
    WHERE day=? AND detail=''
    AND instr('、'||sources||'、','、腾讯、') AND instr('、'||sources||'、','、新浪、')
    AND received=day||'T'||time(substr(received,12,8))||'+08:00'
    AND substr(received,12,5)>='15:30' AND received<=?
    AND proof.stamp=day||' '||time(substr(proof.stamp,12,8))
    AND proof.stamp BETWEEN day||' 15:00:00' AND replace(substr(received,1,19),'T',' ')
    AND quote.stamp=day||' '||time(substr(quote.stamp,12,8))
    AND quote.stamp BETWEEN day||' 15:00:00' AND replace(substr(received,1,19),'T',' ')
    AND ((quote.state='S' AND quote.volume=0 AND bar.code IS NULL) OR
         (quote.state NOT IN ('S','D') AND quote.volume>0 AND bar.vol>0 AND abs(bar.vol-quote.volume)<=1
          AND bar.cl=quote.price AND bar.lo>0 AND bar.op BETWEEN bar.lo AND bar.hi AND bar.cl BETWEEN bar.lo AND bar.hi))
    AND NOT EXISTS(SELECT 1 FROM feed_issues WHERE code=proof.code AND day=proof.day)
    AND NOT EXISTS(SELECT 1 FROM raw_bars WHERE code=proof.code AND day<=proof.day)'''
SINA_CLOSE = '''SELECT code,snapshot.amount,snapshot.price,snapshot.pe,snapshot.pb
    FROM sina_snapshots snapshot JOIN quotes quote USING(day,code)
    WHERE day=? AND received=day||'T'||time(substr(received,12,8))||'+08:00'
    AND substr(received,12,5)>='15:30' AND received<=?
    AND tick=time(tick) AND tick BETWEEN '15:00:00' AND '16:30:00' AND tick<=substr(received,12,8)
    AND snapshot.price=quote.price AND quote.volume>0 AND snapshot.shares>0
    AND abs(snapshot.shares-quote.volume*100)<=150'''
SCHEMA = '''
CREATE TABLE IF NOT EXISTS calendar(day TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS pools(day TEXT PRIMARY KEY,codes TEXT NOT NULL,source TEXT);
CREATE TABLE IF NOT EXISTS stocks(code TEXT,seen TEXT,name TEXT,industry TEXT,PRIMARY KEY(code,seen));
CREATE TABLE IF NOT EXISTS reports(code TEXT,notice TEXT,period TEXT,usable TEXT,industry TEXT,payload TEXT,
 PRIMARY KEY(code,notice,period,usable));
CREATE TABLE IF NOT EXISTS bars(code TEXT,day TEXT,op INTEGER,hi INTEGER,lo INTEGER,cl INTEGER,vol INTEGER,
 dividend TEXT,bonus TEXT,amount REAL,amount_src TEXT,PRIMARY KEY(code,day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS quotes(day TEXT,code TEXT,stamp TEXT,name TEXT,price INTEGER,prev INTEGER,
 upper INTEGER,lower INTEGER,volume INTEGER,state TEXT,PRIMARY KEY(day,code));
CREATE TABLE IF NOT EXISTS sync(day TEXT PRIMARY KEY,completed TEXT,finance TEXT,coverage INTEGER);
CREATE TABLE IF NOT EXISTS downloads(code TEXT PRIMARY KEY,through TEXT);
CREATE TABLE IF NOT EXISTS listings(day TEXT,code TEXT,name TEXT,PRIMARY KEY(day,code)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS pulses(day TEXT,code TEXT,stamp TEXT,received TEXT,name TEXT,price INTEGER,prev INTEGER,
 upper INTEGER,lower INTEGER,volume INTEGER,state TEXT,provider TEXT,PRIMARY KEY(day,code)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sina_snapshots(day TEXT,code TEXT,received TEXT,tick TEXT,price INTEGER,shares INTEGER,
 amount INTEGER,turnover REAL,market_cap REAL,float_cap REAL,pe REAL,pb REAL,PRIMARY KEY(day,code)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS minute_bars(code TEXT,stamp TEXT,op INTEGER,hi INTEGER,lo INTEGER,cl INTEGER,
 shares INTEGER,received TEXT,PRIMARY KEY(code,stamp)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hour_marks(code TEXT,day TEXT,received TEXT,marks TEXT,
 PRIMARY KEY(code,day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS feed_jobs(kind TEXT PRIMARY KEY,day TEXT,updated TEXT,status TEXT,detail TEXT);
CREATE TABLE IF NOT EXISTS feed_issues(day TEXT,code TEXT,detail TEXT,PRIMARY KEY(day,code)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS source_status(kind TEXT,provider TEXT,day TEXT,received TEXT,stamp TEXT,
 status TEXT,rows INTEGER,detail TEXT,PRIMARY KEY(kind,provider)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS price_checks(day TEXT,code TEXT,stamp TEXT,received TEXT,sources TEXT,
 detail TEXT,PRIMARY KEY(day,code)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS raw_bars(code TEXT,day TEXT,op INTEGER,hi INTEGER,lo INTEGER,cl INTEGER,vol INTEGER,
 PRIMARY KEY(code,day)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS reports_visible ON reports(code,usable);
CREATE INDEX IF NOT EXISTS quotes_by_code ON quotes(code,day);
CREATE INDEX IF NOT EXISTS bars_by_day ON bars(day,code);
'''


def now():
    return datetime.now(CHINA)


def close_time(day, stamp, moment):
    try:
        received = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    if (received.utcoffset() != CHINA.utcoffset(None) or received > moment or received.date().isoformat() != day
            or received.strftime('%H:%M') < '15:30' or received.isoformat(timespec='seconds') != stamp):
        return None
    return received


def guard_existing(path):
    if path.parent != DATA:
        return
    if path.is_file() and path.stat().st_size:
        return
    previous = (path.exists() or any(Path(str(path) + suffix).exists() for suffix in ('-wal', '-journal'))
                or any((DATA / 'backups').glob('point-*/' + path.name)))
    if path.name == 'account.sqlite3':
        previous = previous or (DATA / 'broker_pending.sqlite3').exists() or any((DATA / 'backups').glob('*-init.sqlite3'))
    if previous:
        raise ValueError(f'{path.name} 缺失或为空，拒绝创建替代库。请运行一键自检并核验备份。')


def connect(path):
    guard_existing(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    db.execute('PRAGMA foreign_keys=ON')
    return db


def fen(value):
    return int((Decimal(str(value)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def request(url, referer='https://gu.qq.com/', encoding='utf8'):
    return sources.get(url, encoding, headers={'Referer': referer})


def east(params, empty_ok=False):
    data = json.loads(request(EAST + params, 'https://quote.eastmoney.com/'))
    if not data.get('success'):
        if empty_ok and data.get('code') == 9201:
            return {'data': [], 'pages': 0}
        raise ValueError(f'东财：{data.get("message", "数据异常")}')
    return data['result']


def store_reports(db, rows, received, historical=False):
    records = []
    for row in rows:
        code = row['SECURITY_CODE']
        if not (row.get('TRADE_MARKET') or '').startswith(('上交所', '深交所', '北京证券交易所')) or not row.get('NOTICE_DATE'):
            continue
        if not re.fullmatch(r'(?:60|68|00|30|92)\d{4}', code):
            continue
        notice = date.fromisoformat(row['NOTICE_DATE'][:10])
        period = row['REPORTDATE'][:10]
        if notice.isoformat() > received or period > notice.isoformat():
            continue
        usable = (notice + timedelta(days=1)).isoformat()
        payload = json.dumps(row, ensure_ascii=False, sort_keys=True)
        last = db.execute('SELECT payload FROM reports WHERE code=? AND notice=? AND period=? ORDER BY usable DESC LIMIT 1',
                          (code, notice.isoformat(), period)).fetchone()
        if last:
            if payload == last[0]:
                continue
        if not historical:
            usable = max(usable, (date.fromisoformat(received) + timedelta(days=1)).isoformat())
        records.append((code, notice.isoformat(), period, usable, row.get('PUBLISHNAME'), payload))
    db.executemany('INSERT OR IGNORE INTO reports VALUES (?,?,?,?,?,?)', records)


def seed(db):
    db.executescript(SCHEMA)
    if 'provider' not in {row[1] for row in db.execute('PRAGMA table_info(pulses)')}:
        db.execute('ALTER TABLE pulses ADD COLUMN provider TEXT')


def ensure_calendar(db, size=800):
    """Ensure the trading-date calendar is usable for a fresh local install.

    A new checkout contains no market data.  On first use, seed the calendar
    from the public index daily series so the regular close-verification flow
    can fetch and validate the first closing snapshot itself.  No prices from
    this bootstrap call are written to the strategy tables.
    """
    today = now().date()
    last = db.execute('SELECT max(day) FROM calendar').fetchone()[0]
    if last and -1 <= (today - date.fromisoformat(last)).days <= 7:
        return last
    rows = sources.sina_kline(INDEX, size, 240)
    stamps = set()
    for row in rows:
        day = str(row.get('day', ''))[:10]
        try:
            if date.fromisoformat(day).isoformat() != day or day > today.isoformat():
                continue
        except ValueError:
            continue
        stamps.add(day)
    if last:
        stamps = {day for day in stamps if day > last}
    if not stamps:
        if last:
            return last
        raise ValueError('未取得有效的指数日线，暂时无法初始化交易日历，请稍后重试')
    with db:
        db.executemany('INSERT OR IGNORE INTO calendar VALUES (?)', ((day,) for day in sorted(stamps)))
    return db.execute('SELECT max(day) FROM calendar').fetchone()[0]


def ensure_public_history(db, since='2024-01-03'):
    """Seed public reference series on first use; no bundled data or account access.

    The bootstrap builds a local cache of public index closes (used as historical
    benchmark references) and historical filings disclosed by the public data
    endpoint.  Bulk historical filings are reconstructed from a current endpoint
    and are therefore an approximation, not an immutable point-in-time archive.
    """
    ensure_calendar(db)
    folder = ROOT / 'quant_data'
    folder.mkdir(exist_ok=True)
    reference = folder / 'index_kline.csv'
    if not reference.is_file():
        today = now().date()
        begin = (today - timedelta(days=790)).isoformat()
        end = today.isoformat()
        rows = []
        for code, name in REFERENCE_INDICES:
            try:
                bars = sources.tencent_kline(code, begin, end, 800, fq='')
            except (OSError, ValueError) as error:
                raise ValueError(f'参考指数 {code} 下载失败，请稍后重试：{error}') from error
            for bar in bars:
                if len(bar) >= 6 and begin <= str(bar[0]) <= end:
                    rows.append([code, name, bar[0], bar[1], bar[3], bar[4], bar[2], bar[5]])
        if not rows or not any(row[0] == INDEX for row in rows):
            raise ValueError('未取得沪深300参考指数日线，暂时无法初始化行情基准，请稍后重试')
        rows.sort(key=lambda row: (row[0], row[2]))
        temporary = reference.with_name(reference.name + '.tmp')
        with temporary.open('w', newline='', encoding='utf-8-sig') as stream:
            writer = csv.writer(stream)
            writer.writerow(['指数代码', '指数名称', '日期', '开盘', '最高', '最低', '收盘', '成交量_手'])
            writer.writerows(rows)
        os.replace(temporary, reference)

    latest = db.execute('SELECT max(notice) FROM reports').fetchone()[0]
    today = now().date()
    if latest and (today - date.fromisoformat(latest)).days <= 14:
        return dict(reference=str(reference), reports=db.execute('SELECT count(*) FROM reports').fetchone()[0])
    first = max(date.fromisoformat(since), date.fromisoformat(latest) - timedelta(days=7)) if latest else date.fromisoformat(since)
    cursor = first
    while cursor <= today:
        stop = min(today, cursor + timedelta(days=180))
        rows = fetch_reports(cursor.isoformat(), stop.isoformat())
        with db:
            store_reports(db, rows, stop.isoformat(), historical=True)
        cursor = stop + timedelta(days=1)
    return dict(reference=str(reference), reports=db.execute('SELECT count(*) FROM reports').fetchone()[0])


def fetch_reports(last, day):
    start = (date.fromisoformat(last) - timedelta(days=2)).isoformat()
    columns = sources.FIN_COLS + ',BOARD_NAME'
    rows = []
    for page in range(1, 151):
        result = east(f'reportName=RPT_LICO_FN_CPD&columns={columns}&filter=(NOTICE_DATE%3E%3D%27{start}%27)'
                      f'(NOTICE_DATE%3C%3D%27{day}%27)'
                      f'&pageSize=500&pageNumber={page}&sortColumns=NOTICE_DATE,SECURITY_CODE,REPORTDATE&sortTypes=1,1,1', empty_ok=True)
        rows.extend(result['data'])
        if page >= result['pages']:
            if len(rows) != result.get('count', len(rows)):
                raise ValueError('财报分页不完整')
            return rows
    raise ValueError('公告分页过多，请分段补录')


def fetch_pool(day):
    result = east('reportName=RPT_INDEX_TS_COMPONENT&columns=ALL&filter=(TYPE%3D%221%22)&pageSize=500&pageNumber=1&source=WEB&client=WEB')
    rows = result['data']
    codes = sorted(set(row['SECURITY_CODE'] for row in rows))
    if len(codes) != 300 or len(rows) != 300 or any(row['MAXTRADEDATE'][:10] != day for row in rows):
        raise ValueError('沪深300成分日期或数量不一致，暂停出单')
    for code in codes:
        symbol(code)
    return rows


def store_pool(db, day, rows):
    codes = sorted(row['SECURITY_CODE'] for row in rows)
    stored = db.execute('SELECT codes FROM pools WHERE day=?', (day,)).fetchone()
    if stored and json.loads(stored[0]) != codes:
        raise ValueError('沪深300成分与已存快照冲突，需人工核实')
    db.execute('INSERT OR IGNORE INTO pools VALUES (?,?,?)', (day, json.dumps(codes), '东财 RPT_INDEX_TS_COMPONENT TYPE=1'))
    db.executemany('INSERT INTO stocks VALUES (?,?,?,?) ON CONFLICT(code,seen) DO UPDATE SET industry=excluded.industry WHERE stocks.industry IS NULL',
                   ((row['SECURITY_CODE'], day, row['SECURITY_NAME_ABBR'], row['INDUSTRY']) for row in rows))


def trading_days(begin, end):
    distance = (date.fromisoformat(end) - date.fromisoformat(begin)).days
    if distance < 0 or distance > 740:
        raise ValueError('交易日历区间异常或断档过长')
    try:
        rows = sources.sina_kline(INDEX, max(30, distance + 10), 240)
        days = [row['day'] for row in rows if begin <= row['day'] <= end and float(row['volume']) > 0]
    except (OSError, ValueError, KeyError, TypeError) as error:
        if getattr(error, 'code', None) in (403, 429):
            raise
        days = [row[0] for row in kline(INDEX, begin, end) if begin <= row[0] <= end and float(row[5]) > 0]
    if not days or days[0] != begin or sorted(set(days)) != days:
        raise ValueError('交易日历无法衔接，拒绝更新')
    return days


def data_symbol(code):
    return 'bj' + code if re.fullmatch(r'92\d{4}', code) else symbol(code)


def snapshot_number(row, key):
    value = row.get(key)
    if value in (None, '', '--', '-'):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def sina_snapshot(row, day, received):
    tick = row.get('ticktime')
    if not tick or not re.fullmatch(r'\d{2}:\d{2}:\d{2}', tick):
        tick = None
    shares = snapshot_number(row, 'volume')
    amount = snapshot_number(row, 'amount')
    return (day, row['code'], received, tick, fen(snapshot_number(row, 'trade') or 0),
            int(shares) if shares is not None and shares >= 0 else None,
            fen(amount) if amount is not None and amount >= 0 else None,
            *(snapshot_number(row, key) for key in ('turnoverratio', 'mktcap', 'nmc', 'per', 'pb')))


def fetch_listing(day):
    url = 'https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeStockCount?node=hs_a'
    total = int(json.loads(request(url, 'https://finance.sina.com.cn/', 'gb18030')))
    if not 4000 <= total <= 10000:
        raise ValueError(f'新浪全 A 总数异常：{total}')
    rows = sources.sina_list('hs_a', max_pages=(total + 99) // 100)
    stocks = {}
    for row in rows:
        code = row['code']
        if data_symbol(code) != row['symbol'] or not row['name'] or code in stocks:
            raise ValueError(f'新浪全 A 名单重复或格式异常：{code}')
        stocks[code] = row['name']
    received = now().isoformat(timespec='seconds')
    if len(stocks) != total or received[:10] != day:
        raise ValueError(f'新浪全 A 分页不完整或日期变化：{len(stocks)}/{total}，保留上次快照')
    return stocks, rows, received


def store_listing(db, day, snapshot, excluded=()):
    stocks, rows, received = snapshot
    old = dict(db.execute('SELECT code,name FROM listings WHERE day=?', (day,)))
    if old and old.keys() != stocks.keys():
        raise ValueError('当日全 A 名单与已存快照冲突，保留旧版并暂停补库')
    with db:
        db.executemany('INSERT OR IGNORE INTO listings VALUES (?,?,?)',
                       ((day, code, name) for code, name in stocks.items()))
        db.executemany('INSERT OR IGNORE INTO stocks VALUES (?,?,?,NULL)',
                       ((code, day, name) for code, name in stocks.items()))
        db.executemany('''INSERT INTO sina_snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(day,code) DO UPDATE SET received=excluded.received,tick=excluded.tick,
            price=excluded.price,shares=excluded.shares,amount=excluded.amount,turnover=excluded.turnover,
            market_cap=excluded.market_cap,float_cap=excluded.float_cap,pe=excluded.pe,pb=excluded.pb
            WHERE excluded.received>=sina_snapshots.received AND
            (sina_snapshots.tick IS NULL OR excluded.tick>=sina_snapshots.tick)''',
                       (sina_snapshot(row, day, received) for row in rows if row['code'] not in excluded))
        # 新浪收盘快照成交额是精确值（到分）；只回填已收齐的当日日线，其余日子仍为 est_hlc3 估算。
        db.execute('''
            UPDATE bars SET
              amount = (SELECT ROUND(s.amount / 100.0, 2) FROM sina_snapshots s
                        WHERE s.day = bars.day AND s.code = bars.code),
              amount_src = 'snapshot'
            WHERE day = ? AND EXISTS (SELECT 1 FROM sina_snapshots s
                        WHERE s.day = bars.day AND s.code = bars.code
                          AND s.tick >= '15:00:00' AND s.amount > 0)''', (day,))
    return stocks


def refresh_listing(db, day):
    return store_listing(db, day, fetch_listing(day))


def tencent_lots(code, value):
    volume = Decimal(str(value or 0))
    return round(volume / 100 if code.startswith('68') else volume)


def quote_time(quote, day, moment):
    try:
        stamp = datetime.fromisoformat(quote['stamp'])
        if 'received' in quote.keys() and quote['received']:
            received = datetime.fromisoformat(quote['received'])
            if not received.tzinfo or received > moment or stamp > received.astimezone(CHINA).replace(tzinfo=None):
                return None
        if (quote['day'] == day and stamp.date().isoformat() == day and not stamp.tzinfo
                and stamp.isoformat(' ', timespec='seconds') == quote['stamp']):
            return stamp
    except (ValueError, KeyError, TypeError, IndexError):
        pass
    return None


def closing_quote(quote, day, moment):
    if not quote or not quote_time(quote, day, moment):
        return False
    if not day + ' 15:00:00' <= quote['stamp'] <= moment.strftime('%Y-%m-%d %H:%M:%S'):
        return False
    if quote['volume'] == 0:
        return quote['state'] == 'S' and quote['code'] != 'INDEX'
    return quote['volume'] > 0 and quote['price'] > 0 and quote['state'] not in ('D', 'S')


def mismatched_closes(db, day, codes, *, require_all=True):
    rows = db.execute('''SELECT p.value AS symbol,q.*,b.cl,b.vol FROM json_each(?) p
        LEFT JOIN quotes q ON q.code=p.value AND q.day=? LEFT JOIN bars b ON b.code=p.value AND b.day=?''',
        (json.dumps(sorted(codes)), day, day))
    moment = now()
    return [row['symbol'] for row in rows if (require_all or row['code']) and (
            not row['code'] or not closing_quote(row, day, moment)
            or (row['volume'] == 0 and row['cl'] is not None)
            or (row['volume'] > 0 and (row['cl'] != row['price'] or row['vol'] is None
                                        or row['vol'] <= 0 or abs(row['volume'] - row['vol']) > 1)))]


def close_issues(db, day, codes):
    if not codes:
        return []
    rows = db.execute('''SELECT code FROM feed_issues WHERE day=? UNION SELECT code FROM raw_bars WHERE day<=?
                         UNION SELECT code FROM price_checks WHERE day=? AND coalesce(detail,'')!='' ''',
                      (day, day, day))
    return sorted(set(codes).intersection(row[0] for row in rows))


def signal_issues(db, day, codes):
    codes = set(codes)
    issues = set(close_issues(db, day, codes))
    if codes:
        latest = db.execute('SELECT max(day) FROM sync').fetchone()[0]
        if day == latest or db.execute('SELECT 1 FROM quotes WHERE day=? LIMIT 1', (day,)).fetchone():
            issues.update(mismatched_closes(db, day, codes, require_all=day == latest))
    return issues


def backtest_issues(db, days, codes):
    if not days or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync'").fetchone():
        return {}
    affected = {row[0] for row in db.execute('''SELECT day FROM sync UNION SELECT day FROM feed_issues
                UNION SELECT day FROM price_checks WHERE coalesce(detail,'')!='' UNION SELECT DISTINCT day FROM quotes''')}
    raw = db.execute('SELECT min(day) FROM raw_bars WHERE code IN (SELECT value FROM json_each(?))',
                     (json.dumps(sorted(codes)),)).fetchone()[0]
    return {day: signal_issues(db, day, codes) for day in days if day in affected or (raw and day >= raw)}


def require_verified_close(db, day, extra=()):
    latest = db.execute('SELECT * FROM sync ORDER BY day DESC LIMIT 1').fetchone()
    if not latest or latest['day'] != day:
        raise ValueError('M01 计划日不是最近核验收盘日，停止执行')
    if not close_time(day, latest['completed'], now()):
        raise ValueError('M01 收盘核验时间异常，停止执行')
    pool = db.execute('SELECT codes FROM pools JOIN calendar USING(day) WHERE day=?', (day,)).fetchone()
    codes = json.loads(pool[0]) if pool else []
    if len(codes) != 300 or len(set(codes)) != 300:
        raise ValueError('M02 沪深300成分或交易日历不完整，停止执行')
    active = set(codes).union(extra)
    missing = mismatched_closes(db, day, active)
    if missing:
        raise ValueError('M02 收盘快照和日线价量缺失或冲突：' + '、'.join(missing[:5]))
    conflicts = close_issues(db, day, active)
    if conflicts:
        raise ValueError('M03 股票池或持仓行情有待核实异常：' + '、'.join(conflicts[:5]))
    if db.execute('SELECT 1 FROM reports WHERE period>notice OR notice>=usable LIMIT 1').fetchone():
        raise ValueError('M04 财务公告时点错误，停止执行')


def tencent_quotes(codes, include_index=True):
    symbols = {data_symbol(code): code for code in codes}
    if include_index:
        symbols[INDEX] = 'INDEX'
    results = {}
    for offset in range(0, len(symbols), 60):
        chunk = list(symbols)[offset:offset + 60]
        text = request('https://qt.gtimg.cn/q=' + ','.join(chunk), encoding='gb18030')
        received = now().isoformat(timespec='seconds')
        for key, raw in re.findall(r'v_([a-z]{2}\d{6})="([^"]+)"', text):
            fields = raw.split('~')
            if key not in chunk or len(fields) < 49 or fields[2] != key[2:] or not re.fullmatch(r'\d{14}', fields[30]):
                continue
            code = symbols[key]
            if code in results:
                raise ValueError(f'{code} 腾讯报价重复')
            stamp = datetime.strptime(fields[30], '%Y%m%d%H%M%S').isoformat(' ')
            results[code] = dict(day=stamp[:10], code=code, stamp=stamp, name=fields[1], price=fen(fields[3] or 0),
                                 op=fen(fields[5] or 0), hi=fen(fields[33] or 0), lo=fen(fields[34] or 0),
                                 prev=fen(fields[4] or 0), upper=fen(fields[47] or 0), lower=fen(fields[48] or 0),
                                 volume=tencent_lots(code, fields[6]), state=fields[40], provider='腾讯', received=received)
    return results


def quotes(codes, include_index=True):
    from market_sources import realtime
    return realtime(codes, include_index)


def kline(name, begin, end):
    if begin == end:
        begin = (date.fromisoformat(begin) - timedelta(days=7)).isoformat()
    rows = sources.tencent_kline(name, begin, end, 800, fq='')
    return [[*row[:5], tencent_lots(name[2:], row[5]), *row[6:]] for row in rows]


def sina_records(code, begin, end):
    distance = (now().date() - date.fromisoformat(begin)).days
    size = min(1023, max(30, distance + 10))
    records = sources.sina_kline(data_symbol(code), size, 240)
    if not records or (len(records) == size and records[0]['day'] > begin):
        raise ValueError('新浪日线覆盖不足，稍后重试')
    rows = [[row['day'],row['open'],row['close'],row['high'],row['low'],int(row['volume']) / 100]
            for row in records if begin <= row['day'] <= end]
    if not rows:
        return []
    payload = east('reportName=RPT_SHAREBONUS_DET&columns=SECURITY_CODE,NOTICE_DATE,EX_DIVIDEND_DATE,'
                   f'PRETAX_BONUS_RMB,BONUS_IT_RATIO,ASSIGN_PROGRESS&filter=(SECURITY_CODE%3D%22{code}%22)'
                   f'(EX_DIVIDEND_DATE%3E%3D%27{begin}%27)&pageSize=50&pageNumber=1', empty_ok=True)
    actions = {}
    for action in payload['data']:
        stamp = action['EX_DIVIDEND_DATE'][:10]
        if stamp > end:
            continue
        if not action['NOTICE_DATE'] or action['NOTICE_DATE'][:10] >= stamp or action['ASSIGN_PROGRESS'] != '实施分配':
            raise ValueError(f'{stamp} 除权数据缺少可信公告')
        actions.setdefault(stamp, []).append({'fh_sh': action['PRETAX_BONUS_RMB'] or 0, 'cqr':stamp,
                                              'FHcontent':f"10转{action['BONUS_IT_RATIO'] or 0}股"})
    for row in rows:
        if row[0] in actions:
            row.extend(actions[row[0]])
    return rows


def hlc3_amount(high, low, close, volume):
    """(最高+最低+收盘)/3 × 成交量（元）；价格单位分、成交量单位手，分×手即元。"""
    return round((high + low + close) * volume / 3.0, 2)


def bar(code, row):
    day = date.fromisoformat(row[0]).isoformat()
    opening, close, high, low = [fen(value) for value in row[1:5]]
    volume = round(float(row[5]))
    if not 0 < low <= min(opening, close) <= max(opening, close) <= high or volume < 0:
        raise ValueError(f'{code} {day} OHLC 异常')
    dividend = Decimal(0)
    bonus = Decimal(0)
    for event in row[6:]:
        if not isinstance(event, dict):
            raise ValueError(f'{code} {day} 权益事件格式异常')
        text = event.get('FHcontent', '')
        if '配' in text or event.get('cqr', day) != day:
            raise ValueError(f'{code} {day} 需人工确认权益事件 {text}')
        dividend += Decimal(str(event.get('fh_sh') or '0')) * 10
        for amount in re.findall(r'[送转](?:增)?([0-9.]+)股', text):
            bonus += Decimal(amount) / 10
    return (code, day, opening, high, low, close, volume, str(dividend), str(bonus),
            hlc3_amount(high, low, close, volume), 'est_hlc3')


def get_bars(task):
    code, begin, end = task
    result = []
    try:
        first = date.fromisoformat(begin)
        while first.isoformat() <= end:
            stop = min(end, (first + timedelta(days=740)).isoformat())
            rows = None
            if not code.startswith('92'):
                try:
                    rows = kline(symbol(code), first.isoformat(), stop)
                except (OSError, ValueError):
                    pass
            if not rows:
                rows = sina_records(code, first.isoformat(), stop)
            result.extend(bar(code, row) for row in rows if first.isoformat() <= row[0] <= stop)
            first = date.fromisoformat(stop) + timedelta(days=1)
        if [row[1] for row in result] != sorted({row[1] for row in result}):
            raise ValueError('日线乱序或重复')
        return code, result, None
    except (ValueError, ArithmeticError, KeyError, IndexError, TypeError, OSError) as error:
        if getattr(error, 'code', None) in (403, 429):
            raise
        return code, [], str(error)


def close_problem(db, day, code, quote, moment):
    if not closing_quote(quote, day, moment):
        return '收盘快照缺失、过期或无量且未确认停牌'
    check = db.execute('SELECT tick,price,shares FROM sina_snapshots WHERE day=? AND code=?', (day, code)).fetchone()
    if check:
        if not check['tick'] or check['tick'] < '15:00:00' or check['shares'] is None:
            return '新浪收盘快照尚未发布'
        if ((quote['volume'] and check['price'] != quote['price']) or bool(quote['volume']) != bool(check['shares'])
                or abs(quote['volume'] * 100 - check['shares']) > 100):
            return '腾讯与新浪收盘价或成交量不一致，待复核'
    return ''


def sync_bars(db, day, codes, live, *, partial=False):
    through = dict(db.execute('SELECT code,through FROM downloads WHERE code IN (SELECT value FROM json_each(?))',
                              (json.dumps(sorted(codes)),)))
    prior = db.execute('SELECT max(day) FROM calendar WHERE day<?', (day,)).fetchone()[0]
    moment = now()
    tasks = []
    fresh = []
    errors = {}
    for code in sorted(codes):
        quarantined = db.execute('SELECT 1 FROM raw_bars WHERE code=? AND day<=? LIMIT 1', (code,day)).fetchone()
        if quarantined and not partial:
            raise ValueError(f'{code} 有待核实的除权日线，仅供查阅，暂停策略更新')
        quote = live.get(code)
        problem = close_problem(db, day, code, quote, moment)
        if problem:
            errors[code] = problem
            continue
        if quarantined and db.execute('SELECT 1 FROM raw_bars WHERE code=? AND day=?', (code,day)).fetchone():
            errors[code] = '权益事件待复核；保留未复权原始日线，仅供查阅'
            continue
        if through.get(code, '') >= day:
            if quote['volume'] and not db.execute('SELECT 1 FROM bars WHERE code=? AND day=?', (code,day)).fetchone():
                errors[code] = '进度与实际日线不符，须核查历史数据'
            continue
        if not quarantined and prior and through.get(code) == prior and db.execute(
                'SELECT 1 FROM sina_snapshots WHERE day=? AND code=?', (day, code)).fetchone():
            previous = db.execute('SELECT cl FROM bars WHERE code=? AND day=?', (code, prior)).fetchone()
            if (previous and previous[0] == quote['prev'] and quote['volume'] > 0
                    and not quote['name'].startswith(('XD', 'XR', 'DR'))
                    and 0 < quote['lo'] <= min(quote['op'], quote['price']) <= max(quote['op'], quote['price']) <= quote['hi']):
                fresh.append((code, day, quote['op'], quote['hi'], quote['lo'], quote['price'], quote['volume'],
                              '0', '0', hlc3_amount(quote['hi'], quote['lo'], quote['price'], quote['volume']),
                              'est_hlc3'))
                continue
        start = FIRST_BAR if code not in through else (date.fromisoformat(through[code]) + timedelta(days=1)).isoformat()
        if start <= day:
            tasks.append((code, start, day))
    if fresh:
        with db:
            db.executemany('''INSERT OR IGNORE INTO bars
                (code,day,op,hi,lo,cl,vol,dividend,bonus,amount,amount_src) VALUES (?,?,?,?,?,?,?,?,?,?,?)''', fresh)
            db.executemany('INSERT OR REPLACE INTO downloads VALUES (?,?)', ((row[0], day) for row in fresh))
        if not partial:
            print(f'收盘快照增量：{len(fresh)} 只；另需补查 {len(tasks)} 只')
    for index, task in enumerate(tasks, 1):
        code, rows, error = get_bars(task)
        quote = live[code]
        today_bar = rows[-1] if rows and rows[-1][1] == day else None
        if not error and quote['volume'] and not today_bar:
            error = '日线尚未发布，不能按停牌处理'
        if not error and today_bar and (not quote['volume'] or today_bar[2:6] != tuple(quote[key] for key in ('op','hi','lo','price'))
                                        or abs(today_bar[6] - quote['volume']) > 1):
            error = '日线价量与收盘行情不符，稍后重试'
        with db:
            if not error and today_bar:
                previous = db.execute('SELECT cl FROM bars WHERE code=? AND day<? ORDER BY day DESC LIMIT 1', (code, day)).fetchone()
                last_close = rows[-2][5] if len(rows) > 1 else previous[0] if previous else 0
                if last_close and quote['prev'] and abs((Decimal(last_close) - Decimal(rows[-1][7])) / (1 + Decimal(rows[-1][8])) - quote['prev']) > Decimal('1.1'):
                    error = '前收与分红送转不符，需核对交易事件'
                if partial and (error or db.execute('SELECT 1 FROM raw_bars WHERE code=? LIMIT 1', (code,)).fetchone()):
                    db.executemany('INSERT OR IGNORE INTO raw_bars VALUES (?,?,?,?,?,?,?)', (row[:7] for row in rows))
                    error = '权益事件待复核；保留未复权原始日线，仅供查阅'
            if not error and code not in through and not rows:
                error = '无历史日线'
            if not error and partial and db.execute('SELECT 1 FROM raw_bars WHERE code=? LIMIT 1', (code,)).fetchone():
                error = '权益事件待复核；保留未复权原始日线，仅供查阅'
            if error:
                errors[code] = error
            else:
                db.executemany('''INSERT OR IGNORE INTO bars
                    (code,day,op,hi,lo,cl,vol,dividend,bonus,amount,amount_src) VALUES (?,?,?,?,?,?,?,?,?,?,?)''', rows)
                db.execute('INSERT OR REPLACE INTO downloads VALUES (?,?)', (code, day))
        if not partial and (index % 25 == 0 or index == len(tasks)):
            print(f'日线 {index}/{len(tasks)}，异常 {len(errors)}', flush=True)
    if partial:
        return errors
    if errors:
        raise ValueError('未完成同步，重试将断点续传：\n' + '\n'.join(f'{code}: {error}' for code, error in list(errors.items())[:12]))


def update(db, custom=None, held=(), *, full=False):
    from market_sources import sync_lock
    with sync_lock():
        return update_close(db, custom, held, full=full)


def update_close(db, custom, held, *, full):
    import feed
    import market_sources as providers

    moment = now()
    day = moment.date().isoformat()
    if feed.phase(moment) != 'full':
        raise ValueError('只在交易日北京时间 15:30 后更新，其他时间请使用回放')
    last = db.execute('SELECT max(day) FROM calendar').fetchone()[0]
    if not last or not 0 <= (moment.date() - date.fromisoformat(last)).days <= 740:
        raise ValueError('交易日历异常或断档过长，暂停更新')
    pools = universes(db, custom)
    requested = set(held)
    requested.update(*(set(members) for stamp, members in pools.items() if stamp <= day))
    if not full:
        recent = db.execute("SELECT completed FROM sync WHERE day=? AND finance='正常'", (day,)).fetchone()
        if recent and 0 <= (moment - datetime.fromisoformat(recent[0])).total_seconds() < 300:
            active = set(asof(pools, day)).union(held)
            checked = {row[0] for row in db.execute("SELECT code FROM price_checks WHERE day=? AND detail=''", (day,))}
            if active.issubset(checked):
                require_verified_close(db, day, active)
                return day
    batch = providers.collect(db, day, requested, full)
    active = {row['SECURITY_CODE'] for row in batch['members']} | set(held)
    if custom:
        active.update(asof(pools, day))
    stocks = batch['snapshot'][0]
    expected = (set(stocks) if full else requested.intersection(stocks)) | active
    received = now()
    if received.date() != moment.date():
        raise ValueError('采集已跨日，请重新核对交易日期')
    live, errors, evidence = providers.verify_batch(db, batch, day, expected, received)
    with db:
        db.executemany('INSERT OR REPLACE INTO price_checks VALUES (?,?,?,?,?,?)', (row for row in evidence if row[-1]))
        db.executemany('INSERT OR REPLACE INTO feed_issues VALUES (?,?,?)',
                       ((day, code, reason) for code, reason in errors.items()))
    store_listing(db, day, batch['snapshot'], stocks.keys() - live.keys())
    with db:
        store_pool(db, day, batch['members'])
        db.executemany('INSERT OR IGNORE INTO calendar VALUES (?)', ((stamp,) for stamp in batch['calendar']))
        if not batch['problem']:
            store_reports(db, batch['filings'], day)
    finance = '财务更新失败：' + batch['problem'] if batch['problem'] else '正常'
    codes = sorted(live)
    print(f'{day} | 当日股票池与持仓 {len(active)} 只，核验范围 {len(expected)} 只', flush=True)
    for offset in range(0, len(codes), 200):
        group = codes[offset:offset+200]
        if full:
            feed.job(db, 'full', day, 'running', f'已核对 {offset}/{len(expected)} 只，异常 {len(errors)}')
        errors.update(sync_bars(db, day, group, live, partial=True))
    if now().date() != moment.date():
        raise ValueError('补库已跨日，暂停确认收盘')
    confirmed = set(live) - errors.keys()
    if full:
        feed.store_pulse(db, {code: live[code] for code in confirmed}, received, closing=True)
    with db:
        db.executemany('DELETE FROM feed_issues WHERE day=? AND code=?', ((day, code) for code in confirmed))
        db.executemany('INSERT OR REPLACE INTO feed_issues VALUES (?,?,?)',
                       ((day, code, reason) for code, reason in errors.items()))
        db.executemany('INSERT OR REPLACE INTO price_checks VALUES (?,?,?,?,?,?)',
                       ((*row[:-1], errors.get(row[1], '')) for row in evidence))
        db.executemany('INSERT OR IGNORE INTO quotes VALUES (:day,:code,:stamp,:name,:price,:prev,:upper,:lower,:volume,:state)',
                       (batch['live'][code] for code in sorted(confirmed | {'INDEX'})))
        db.executemany('INSERT OR IGNORE INTO stocks VALUES (:code,:day,:name,NULL)',
                       (live[code] for code in confirmed))
        unresolved = sorted(active.intersection(errors) | set(mismatched_closes(db, day, active)))
        if not unresolved:
            db.execute('INSERT OR REPLACE INTO sync VALUES (?,?,?,?)',
                       (day, now().isoformat(timespec='seconds'), finance, len(active)))
    if unresolved:
        raise ValueError('策略池或持仓未通过核验：' + '、'.join(unresolved[:10]))
    if full:
        detail = f'多源收盘核验 {len(confirmed)}/{len(expected)}，异常 {len(errors)}'
        if batch['problem']:
            detail += '，' + finance
        feed.job(db, 'full', day, 'partial' if errors or batch['problem'] else 'ok', detail)
        return detail
    return day


if __name__ == '__main__':
    database = connect(DATA / 'market.sqlite3')
    seed(database)
    print(update(database))
