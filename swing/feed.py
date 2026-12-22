import json
import math
import os
from datetime import datetime, timedelta
from urllib.request import Request, urlopen

import market


INTERVAL = 180
SYNC_COOLDOWN = 60
RUNNING_TIMEOUT = 600
WATCH_INTERVAL = 15
MAX_AGE = 180
GATEWAY = 'http://127.0.0.1:3425/v1/'
ROUTE = 'group/gz-fusion'


def in_session(moment):
    clock = moment.strftime('%H:%M:%S')
    return moment.weekday() < 5 and ('09:30:00' <= clock <= '11:30:00' or '13:00:00' <= clock < '15:00:00')


def phase(moment):
    clock = moment.strftime('%H:%M:%S')
    if moment.weekday() >= 5 or clock < '09:30:00':
        return 'closed'
    if in_session(moment):
        return 'morning' if clock < '12:00:00' else 'afternoon'
    if clock < '13:00:00':
        return 'lunch'
    return 'settling' if clock < '15:30:00' else 'full'


def valid_time(quote, moment, closing=False, snapshot=False):
    day = moment.date().isoformat()
    if closing:
        return market.closing_quote(quote, day, moment)
    stamp = market.quote_time(quote, day, moment)
    if not stamp:
        return False
    age = (moment.replace(tzinfo=None) - stamp).total_seconds()
    if age < 0:
        return False
    if snapshot and phase(moment) in ('lunch', 'settling'):
        cutoff = '11:30:00' if phase(moment) == 'lunch' else '15:00:00'
        return quote['stamp'][11:] >= cutoff
    return in_session(moment) and age <= MAX_AGE and in_session(stamp)


def job(db, kind, day, status, detail):
    with db:
        db.execute('INSERT OR REPLACE INTO feed_jobs VALUES (?,?,?,?,?)',
                   (kind, day, market.now().isoformat(timespec='seconds'), status, detail))


def listing(db, day):
    return dict(db.execute('SELECT code,name FROM listings WHERE day=(SELECT max(day) FROM listings WHERE day<=?)', (day,)))


def needs_listing(db, moment):
    latest = db.execute('SELECT max(received) FROM sina_snapshots WHERE day=?', (moment.date().isoformat(),)).fetchone()[0]
    if not latest:
        return True
    previous = datetime.fromisoformat(latest)
    return phase(previous) != phase(moment) or not 0 <= (moment - previous).total_seconds() < 900


def store_pulse(db, quotes, moment, closing=False, snapshot=False):
    valid = {code: quote for code, quote in quotes.items()
             if valid_time(quote, moment, closing, snapshot) and quote['price'] >= 0 and quote['volume'] >= 0}
    received = moment.isoformat(timespec='seconds')
    with db:
        db.executemany('''INSERT INTO pulses VALUES
            (:day,:code,:stamp,:received,:name,:price,:prev,:upper,:lower,:volume,:state,:provider)
            ON CONFLICT(day,code) DO UPDATE SET stamp=excluded.stamp,received=excluded.received,
            name=excluded.name,price=excluded.price,prev=excluded.prev,upper=excluded.upper,
            lower=excluded.lower,volume=excluded.volume,state=excluded.state,provider=excluded.provider
            WHERE excluded.stamp>pulses.stamp OR (excluded.stamp=pulses.stamp AND excluded.price=pulses.price
            AND excluded.volume=pulses.volume AND excluded.upper>=pulses.upper AND excluded.received>=pulses.received)''',
            (dict(quote, received=quote.get('received', received), provider=quote.get('provider')) for quote in valid.values()))
    return valid


def batch_quotes(db, codes, start):
    codes = sorted(codes)
    quotes = {}
    for offset in range(0, len(codes), 60):
        group = codes[offset:offset + 60]
        batch = market.quotes(group, include_index=False)
        moment = market.now()
        if start.date() != moment.date() or phase(moment) != phase(start):
            raise ValueError('已离开本次交易时段，停止本批同步')
        quotes.update(batch)
        if not batch and not quotes:
            raise ValueError('腾讯与新浪均未返回同日有效快照，停止批量请求')
        processed = offset + len(group)
        if processed % 600 == 0 or (processed == len(codes) and processed > 60):
            job(db, 'pulse', start.date().isoformat(), 'running', f'已请求 {processed}/{len(codes)} 只快照，等待时点核验')
    return quotes


def pulse(db):
    from concurrent.futures import ThreadPoolExecutor
    import market_sources as providers

    moment = market.now()
    day = moment.date().isoformat()
    if phase(moment) in ('closed', 'full'):
        raise ValueError('当前不在快照同步时段')
    index = market.quotes([]).get('INDEX')
    if not valid_time(index, market.now(), snapshot=True) or index['volume'] <= 0:
        raise ValueError('沪深300未确认开市，可能休市或指数延迟，未抓取全市场')
    codes = set(listing(db, day))
    job(db, 'pulse', day, 'running', f'核对沪深京名单与 {len(codes)} 只股票快照')
    refresh = needs_listing(db, moment)
    if refresh:
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(providers.timed_fetch, market.fetch_listing, day)
            quotes = batch_quotes(db, codes, moment) if providers.WORKERS > 1 else {}
            snapshot, failure, received = pending.result()
        if failure:
            hint = providers.error_hint(failure)
            providers.status(db, 'pulse', '新浪', day, 'error', 0, hint, received=received)
            raise ValueError('新浪名单未确认：' + hint)
        stocks, rows, received = snapshot
        if phase(moment) != phase(market.now()):
            raise ValueError('交易阶段已变化，等待新一轮快照')
        market.store_listing(db, day, snapshot)
        providers.status(db, 'pulse', '新浪', day, 'ok', len(stocks), '交易名单、成交额与换手率', received=received)
        added = set(stocks) - codes if providers.WORKERS > 1 else set(stocks)
        quotes.update(batch_quotes(db, added, moment))
        codes = set(stocks)
    else:
        quotes = batch_quotes(db, codes, moment)
    finished = market.now()
    if phase(finished) != phase(moment) or finished.date() != moment.date():
        raise ValueError('交易阶段已变化，等待新一轮快照')
    valid = store_pulse(db, {code: quotes[code] for code in codes & quotes.keys()}, finished, snapshot=True)
    errors = len(codes) - len(valid)
    primary = [item for item in valid.values() if item['provider'] == '腾讯']
    fallback = [item for item in valid.values() if item['provider'] == '新浪']
    providers.status(db, 'pulse', '腾讯', day, 'partial' if len(primary) < len(codes) else 'ok', len(primary),
                     f'新浪备用 {len(fallback)} 只（无涨跌停价，仅观察），缺失或过期 {errors} 只',
                     max((item['stamp'] for item in primary), default=None),
                     max((item['received'] for item in primary), default=None))
    label = {'lunch':'午间快照', 'settling':'收盘待确认'}.get(phase(moment), '盘中快照')
    detail = f'{label} {len(valid)}/{len(codes)}，备用 {len(fallback)}，缺失或过期 {errors}'
    job(db, 'pulse', day, 'partial' if errors or fallback else 'ok', detail)
    return detail


def run(db, kind, custom=None, held=()):
    import market_sources

    if kind not in ('full', 'pulse'):
        raise ValueError('未知行情同步类型')
    with market_sources.sync_lock():
        day = market.now().date().isoformat()
        job(db, kind, day, 'running', '正在并发获取行情，核对交易日期与行情时点')
        try:
            if kind == 'full':
                return market.update_close(db, custom, held, full=True)
            return pulse(db)
        except Exception as error:
            detail = str(error) if isinstance(error, ValueError) else market_sources.error_hint(error)
            job(db, kind, day, 'error', detail)
            raise


def recent_jobs(db):
    return {row['kind']: dict(row) for row in db.execute('SELECT * FROM feed_jobs')}


def sync_gate(moment, jobs, busy=False):
    stage = phase(moment)
    if stage == 'closed':
        reason = '周末休市' if moment.weekday() >= 5 else '尚未开盘'
        return dict(state='closed', message=f'{reason}。交易日北京时间 09:30 起可更新快照，15:30 起核验收盘。')
    kind = 'full' if stage == 'full' else 'pulse'
    label = '收盘核验' if kind == 'full' else '全 A 快照'
    previous = jobs.get(kind)
    if previous and previous['day'] == moment.date().isoformat():
        updated = datetime.fromisoformat(previous['updated'])
        elapsed = (moment - updated).total_seconds()
        if elapsed < 0:
            return dict(state='clock', message='上次同步时间晚于当前时间，请检查本机日期和北京时间。')
        if previous['status'] == 'running':
            if busy:
                return dict(state='running', message=f'{label}进行中，最近进度 {updated:%H:%M:%S}，无需重复更新。')
            if elapsed < RUNNING_TIMEOUT:
                retry = updated + timedelta(seconds=RUNNING_TIMEOUT)
                return dict(state='waiting', retry_after=math.ceil(RUNNING_TIMEOUT - elapsed),
                            message=f'上次{label}未报告结束。若任务已中断，{retry:%H:%M:%S} 后可重试同类任务。')
        if not busy and elapsed < SYNC_COOLDOWN:
            retry = updated + timedelta(seconds=SYNC_COOLDOWN)
            if kind == 'pulse':
                retry = min(retry, moment.replace(hour=15, minute=30, second=0, microsecond=0))
            return dict(state='cooldown', retry_after=math.ceil((retry - moment).total_seconds()),
                        message=f'上次{label}已结束，当前在冷却中。{retry:%H:%M:%S} 起可再次更新。')
    if busy:
        return dict(state='busy', message='其他后台任务正在使用行情数据，请稍后刷新状态。')
    return dict(state='ready', kind=kind, message=f'可手动启动{label}。')


def manual_status(db, busy=False):
    jobs = recent_jobs(db)
    return sync_gate(market.now(), jobs, busy)


def due(db, moment, manual=False):
    jobs = recent_jobs(db)
    kind = sync_gate(moment, jobs).get('kind')
    previous = jobs.get(kind)
    if not kind or manual or not previous or previous['day'] != moment.date().isoformat():
        return kind
    stage = phase(moment)
    updated = datetime.fromisoformat(previous['updated'])
    elapsed = (moment - updated).total_seconds()
    if kind == 'full':
        checked = db.execute("SELECT 1 FROM source_status WHERE day=? AND kind='full'", (previous['day'],)).fetchone()
        if not checked and previous['status'] in ('ok', 'partial'):
            return kind
        if previous['status'] == 'ok':
            return None
        if previous['status'] == 'partial' and '财务更新失败' not in previous['detail'] and not db.execute(
                "SELECT 1 FROM feed_issues WHERE day=? AND detail NOT LIKE '权益事件待复核%' LIMIT 1",
                (previous['day'],)).fetchone():
            return None
        if not any(updated.strftime('%H:%M') < retry <= moment.strftime('%H:%M')
                   for retry in ('15:50', '16:30', '17:30', '19:00', '21:00')):
            return None
    elif stage != phase(updated):
        return kind
    elif stage in ('lunch', 'settling') and previous['status'] == 'ok':
        return None
    if elapsed < (900 if previous['status'] == 'error' else INTERVAL):
        return None
    return kind


def status(db, busy=False):
    jobs = recent_jobs(db)
    moment = market.now()
    today = moment.date().isoformat()
    snapshot = db.execute('SELECT day,completed FROM sync WHERE day<=? ORDER BY day DESC LIMIT 1', (today,)).fetchone()
    close, completed = snapshot or (None, None)
    listed = db.execute('SELECT max(day) FROM listings WHERE day<=?', (today,)).fetchone()[0]
    close_listed = db.execute('SELECT max(day) FROM listings WHERE day<=?', (close,)).fetchone()[0]
    pulse_day = db.execute('SELECT max(day) FROM pulses WHERE day<=?', (today,)).fetchone()[0]
    totals = db.execute('''SELECT count(*) total,
        count(CASE WHEN l.code LIKE '92%' THEN 1 END) beijing,
        count(CASE WHEN EXISTS(SELECT 1 FROM reports r WHERE r.code=l.code AND r.usable<=? AND r.notice<?) THEN 1 END) reported
        FROM listings l WHERE l.day=?''', (today, today, listed)).fetchone()
    coverage = db.execute('''SELECT count(*) close_total,
        count(CASE WHEN through>=? AND issue.code IS NULL THEN 1 END) synced,
        count(CASE WHEN EXISTS(SELECT 1 FROM bars b WHERE b.code=l.code AND b.day=?) THEN 1 END) bars
        FROM listings l LEFT JOIN downloads d USING(code) LEFT JOIN feed_issues issue ON issue.code=l.code AND issue.day=?
        WHERE l.day=?''', (close, close, close, close_listed)).fetchone()
    floor = (moment - timedelta(seconds=MAX_AGE)).strftime('%Y-%m-%d %H:%M:%S')
    ceiling = moment.strftime('%Y-%m-%d %H:%M:%S')
    if in_session(moment):
        start, end = ('09:30:00', '11:30:00') if moment.hour < 12 else ('13:00:00', '14:59:59')
        floor, ceiling = max(floor, today + ' ' + start), min(ceiling, today + ' ' + end)
    prices = db.execute('''SELECT count(*) snapshots, min(stamp) oldest, max(stamp) newest,
        count(CASE WHEN stamp BETWEEN ? AND ? AND volume>0 AND price>0 AND state NOT IN ('D','S') THEN 1 END) fresh,
        count(CASE WHEN volume=0 OR state IN ('D','S') THEN 1 END) suspended
        FROM pulses p JOIN listings l USING(code) WHERE p.day=? AND l.day=?''', (floor, ceiling, pulse_day, listed)).fetchone()
    result = dict(totals) | dict(prices) | dict(coverage)
    result['raw_only'] = db.execute('''SELECT count(*) FROM listings l WHERE l.day=? AND EXISTS
        (SELECT 1 FROM raw_bars r WHERE r.code=l.code AND r.day=?)''', (close_listed, close)).fetchone()[0]
    opened = in_session(moment)
    if not opened or pulse_day != today:
        result['fresh'] = 0
    check_day = db.execute('SELECT max(day) FROM price_checks WHERE day<=?', (today,)).fetchone()[0]
    issue_day = max(filter(None, (check_day, close)), default=None)
    issues = [dict(row) for row in db.execute('SELECT * FROM feed_issues WHERE day=? ORDER BY code LIMIT 20', (issue_day,))]
    receipt = db.execute('SELECT completed FROM sync WHERE day=?', (check_day,)).fetchone()
    cutoff = receipt[0] if receipt and market.close_time(check_day, receipt[0], moment) else None
    checks = db.execute(f'''WITH accepted AS ({market.DUAL_CHECK})
        SELECT count(*) examined, count(accepted.code) verified,
        count(CASE WHEN accepted.code IS NOT NULL AND instr('、'||sources||'、','、Tushare、') THEN 1 END) triple
        FROM price_checks LEFT JOIN accepted USING(code) WHERE day=?''', (check_day, cutoff, check_day)).fetchone()
    providers = [dict(row) for row in db.execute('SELECT * FROM source_status ORDER BY received DESC,provider')]
    latest_notice = db.execute('SELECT max(notice) FROM reports WHERE notice<? AND usable<=?', (today, today)).fetchone()[0]
    result.update(open=opened, phase=phase(moment), today=today, close=close, completed=completed, listed=listed, pulse_day=pulse_day,
                  manual=sync_gate(moment, jobs, busy), providers=providers, checks=dict(checks, day=check_day), issue_day=issue_day,
                  notice=latest_notice, jobs=jobs, issues=issues, interval=INTERVAL, watch_interval=WATCH_INTERVAL,
                  max_age=MAX_AGE, checked=moment.isoformat(timespec='seconds'))
    return result


def lookup(db, text):
    moment = market.now()
    today = moment.date().isoformat()
    text = str(text or '').strip()[:25]
    rows = db.execute('''SELECT l.code,l.name,p.stamp,p.price,p.prev,p.volume,p.state,p.upper,p.lower,p.day,p.provider,p.received,
        evidence.day AS check_day,evidence.sources,evidence.detail,evidence.received AS checked,
        s.day AS sina_day,s.tick,s.shares,s.amount,s.turnover,s.market_cap,s.float_cap,s.pe,s.pb,
        (SELECT max(day) FROM bars WHERE code=l.code AND day<=?) AS last_bar,
        (SELECT count(*) FROM bars WHERE code=l.code AND day<=?) AS bar_count
        FROM listings l LEFT JOIN pulses p ON p.code=l.code AND p.day=(SELECT max(day) FROM pulses WHERE day<=?)
        LEFT JOIN sina_snapshots s ON s.code=l.code AND s.day=l.day
        LEFT JOIN price_checks evidence ON evidence.code=l.code AND evidence.day=(SELECT max(day) FROM price_checks WHERE day<=?)
        WHERE l.day=(SELECT max(day) FROM listings WHERE day<=?) AND (instr(l.code,?) OR instr(l.name,?))
        ORDER BY l.code LIMIT 30''', (today, today, today, today, today, text, text))
    result = []
    for row in rows:
        entry = dict(row)
        report = db.execute('''SELECT notice,period,usable,industry,json_extract(payload,'$.YSTZ') AS revenue_yoy,
            json_extract(payload,'$.SJLTZ') AS profit_yoy,json_extract(payload,'$.WEIGHTAVG_ROE') AS roe
            FROM reports WHERE code=? AND usable<=? AND notice<? ORDER BY period DESC,notice DESC,usable DESC LIMIT 1''',
            (row['code'], today, today)).fetchone()
        if report:
            entry.update(dict(report))
        raw = db.execute('SELECT count(*),max(day) FROM raw_bars WHERE code=? AND day<=?', (row['code'], today)).fetchone()
        if raw[0]:
            entry.update(raw_only=True, last_bar=raw[1], bar_count=raw[0])
        if row['detail'] and row['check_day'] == row['day']:
            label = '收盘未通过'
        elif not row['stamp']:
            label = '快照缺失'
        elif row['state'] == 'S' and not row['volume']:
            label = '快照标记停牌'
        elif row['volume'] <= 0 or row['state'] == 'D' or row['price'] <= 0:
            label = '暂无有效成交'
        elif valid_time(row, moment):
            label = '备用价仅观察' if row['provider'] == '新浪' else '盘中快照'
        elif in_session(moment):
            label = '过期'
        elif valid_time(row, moment, snapshot=True):
            label = '午间快照' if phase(moment) == 'lunch' else '收盘待确认'
        else:
            label = '非交易时段'
        entry.update(label=label, exchange=market.data_symbol(row['code'])[:2].upper())
        result.append(entry)
    return result


def recent_minutes(db, code):
    symbol = market.data_symbol(code)
    if not db.execute('SELECT 1 FROM listings WHERE day=(SELECT max(day) FROM listings) AND code=?', (code,)).fetchone():
        raise ValueError('请从当前沪深京名单中选股')
    records = market.sources.sina_kline(symbol, 60, 5)
    moment = market.now()
    cutoff = moment.replace(tzinfo=None) - timedelta(seconds=10)
    received = moment.isoformat(timespec='seconds')
    rows = []
    for row in records:
        stamp = datetime.strptime(row['day'], '%Y-%m-%d %H:%M:%S')
        clock = stamp.strftime('%H:%M')
        if stamp > cutoff:
            continue
        if (stamp.weekday() >= 5 or stamp.second or stamp.minute % 5 or
                not ('09:35' <= clock <= '11:30' or '13:05' <= clock <= '15:00')):
            raise ValueError(f'{code} 新浪 5 分钟线时点异常')
        opening, high, low, close = [market.fen(row[field]) for field in ('open', 'high', 'low', 'close')]
        shares = int(row['volume'])
        if not 0 < low <= min(opening, close) <= max(opening, close) <= high or shares < 0:
            raise ValueError(f'{code} 新浪 5 分钟线价量异常')
        if rows and rows[-1][0] >= row['day']:
            raise ValueError(f'{code} 新浪 5 分钟线乱序或重复')
        rows.append([row['day'], opening, high, low, close, shares])
    if not rows:
        raise ValueError('未取得已结束的 5 分钟线，不能据此判断停牌')
    with db:
        db.executemany('INSERT OR IGNORE INTO minute_bars VALUES (?,?,?,?,?,?,?,?)',
                       ((code, *row, received) for row in rows))
    return dict(code=code, bars=rows, received=received)


def verified_hour_marks(daily, bars):
    if not daily or not daily['vol'] or daily['vol'] < 0 or float(daily['dividend']) or float(daily['bonus']):
        return [], '缺日线、无量或除权'
    expected = [daily['day'] + ' ' + stamp for stamp in ('10:30:00','11:30:00','14:00:00','15:00:00')]
    if (not isinstance(bars, list) or any(not isinstance(row, dict) for row in bars)
            or [row.get('day') for row in bars] != expected):
        return [], '小时记录不完整或时点不符'
    try:
        values = [[market.fen(row[key]) for key in ('open','high','low','close')] for row in bars]
        volumes = [int(str(row['volume'])) for row in bars]
    except (KeyError, TypeError, ArithmeticError, ValueError):
        return [], '小时价量字段缺失或无效'
    if any(not 0 < low <= min(opening, close) <= max(opening, close) <= high for opening,high,low,close in values):
        return [], '小时价格异常'
    prices = (values[0][0], max(row[1] for row in values), min(row[2] for row in values), values[-1][3])
    if prices != tuple(daily[key] for key in ('op','hi','lo','cl')):
        return [], '小时价与日线不符'
    if min(volumes) <= 0:
        return [], '小时成交量无效'
    difference = sum(volumes) - 100*daily['vol']
    if abs(difference) > 100:
        return [], f'小时合计与日线差 {difference:+d} 股'
    return [row[3] for row in values], ''


def valid_hour_capture(day, received):
    try:
        stamp = datetime.fromisoformat(received)
        cutoff = datetime.fromisoformat(day + 'T15:30:00+08:00')
        return stamp.tzinfo is not None and cutoff <= stamp <= market.now()
    except (ValueError, TypeError):
        return False


def hour_marks(db, code, days):
    marks = {}
    daily = {day: db.execute('SELECT * FROM bars WHERE code=? AND day=?', (code, day)).fetchone()
             for day in days}
    for row in db.execute('SELECT day,received,marks FROM hour_marks WHERE code=?', (code,)):
        day = row['day']
        if day not in daily or not valid_hour_capture(day, row['received']):
            continue
        try:
            data = json.loads(row['marks'])
        except (TypeError, ValueError):
            continue
        prices, issue = verified_hour_marks(daily[day], data)
        if not issue:
            marks[day] = prices
    missing = days - marks.keys()
    if not missing:
        return marks
    records = market.sources.sina_kline(market.data_symbol(code), 1023, 60)
    received = market.now().isoformat(timespec='seconds')
    groups = {}
    for row in records:
        day = row['day'][:10]
        if day in missing and valid_hour_capture(day, received):
            groups.setdefault(day, []).append(row)
    for day, bars in groups.items():
        prices, issue = verified_hour_marks(daily[day], bars)
        if not issue:
            marks[day] = prices
    with db:
        db.executemany('''INSERT INTO hour_marks VALUES (?,?,?,?) ON CONFLICT(code,day)
                          DO UPDATE SET received=excluded.received,marks=excluded.marks''',
                       ((code, day, received, json.dumps(groups[day])) for day in missing if day in marks))
    return marks


def route_status():
    try:
        with urlopen(GATEWAY + 'models', timeout=3) as response:
            models = json.load(response)['data']
        online = any(isinstance(item, dict) and item.get('id') == ROUTE for item in models)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        online = False
    return dict(route=ROUTE, online=online, supermind_configured=bool(os.getenv('MGLLM_API_KEY')),
                note='模型只可触发本机固定的行情同步或回测建库工具。原始价量取自公开源，不向路由发送账户、持仓或成交。')


def route_sync():
    route_call('sync_public_a_shares', '由本地程序核实交易时段并从公开源同步沪深京股票行情，不访问交易接口。')


def route_build():
    route_call('build_public_backtest_database', '仅由本机程序将已核验的公开行情、指数与公告建成独立 SQLite 回测库，不访问交易账户。')


def route_call(name, description):
    payload = dict(model=ROUTE, stream=False, max_tokens=350, tool_choice='auto',
                   messages=[dict(role='user', content=f'请立即调用一次提供的无参数工具 {name}。{description}不要推测或生成报价。')],
                   tools=[dict(type='function', function=dict(name=name,
                               description=description,
                               parameters=dict(type='object', properties={}, additionalProperties=False)))])
    request = Request(GATEWAY + 'chat/completions', data=json.dumps(payload).encode(),
                      headers={'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=35) as response:
            message = json.load(response)['choices'][0]['message']
        calls = message.get('tool_calls') or []
        if len(calls) == 1 and calls[0]['type'] == 'function':
            function = calls[0]['function']
            if function['name'] == name and json.loads(function['arguments']) == {}:
                return
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        raise ValueError('WorkBuddy 路由调用失败，可改用本地建库或直接同步') from error
    raise ValueError('路由未返回约定的无参数工具调用，已忽略模型文本。可改用本地建库或直接同步')
