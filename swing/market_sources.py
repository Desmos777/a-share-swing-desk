"""行情适配器。对外统一为六位代码、整数分、整数手和北京时间。"""

import http.client
import json
import os
import re
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal

import maintenance
import market
import market_key
from quant_data import sources


class ProviderError(ValueError):
    def __init__(self, message, *, code=None):
        super().__init__(message)
        self.code = code


class PermissionDenied(ProviderError):
    pass


SOURCE_ERRORS = (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError,
                 ArithmeticError, http.client.HTTPException)
WORKERS = min(4, max(1, (os.cpu_count() or 2) // 2))


def sync_locked():
    try:
        with (market.DATA / 'market-update.lock').open('rb') as stream:
            stream.read(1)
    except FileNotFoundError:
        return False
    except PermissionError:
        return True
    return False


@contextmanager
def sync_lock():
    import msvcrt

    path = market.DATA / 'market-update.lock'
    with path.open('a+b') as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ProviderError('已有行情更新任务运行，请查看行情数据页') from None
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def status(db, kind, provider, day, state, rows, detail, stamp=None, received=None):
    received = received or market.now().isoformat(timespec='seconds')
    with db:
        db.execute('INSERT OR REPLACE INTO source_status VALUES (?,?,?,?,?,?,?,?)',
                   (kind, provider, day, received, stamp, state, rows, detail))


def http_hint(code):
    reason = {401:'认证未通过，请核对授权',403:'请求被拒绝，已暂停该来源',
              429:'请求过于频繁，等待限流冷却',501:'服务或网络网关不支持该请求，已暂停该来源',
              502:'上游网关异常',503:'服务暂不可用',504:'网关超时'}.get(code, '行情请求未成功')
    return f'HTTP {code} · {reason}'


def error_hint(error):
    if isinstance(error, ProviderError):
        return str(error)
    if isinstance(error, sources.RateLimited):
        match = re.search(r'约 ([0-9]+) 秒后可重试',str(error))
        return '本机限流冷却中，本次未请求该来源' + ('，'+match[0] if match else '')
    cause = error.__cause__ or error
    code = getattr(cause,'code',None)
    if type(code) is int and 400 <= code < 600:
        return http_hint(code)
    reason = getattr(cause,'reason',cause)
    if isinstance(reason,socket.gaierror):
        return '域名解析失败，请检查本机网络与 DNS'
    if isinstance(reason,ssl.SSLCertVerificationError):
        return 'HTTPS 证书验证失败，请检查系统时间和证书链'
    if isinstance(reason,TimeoutError):
        return '行情请求超时，请稍后再试'
    if isinstance(reason,ConnectionRefusedError):
        return '网络连接被拒绝，请检查服务状态与本机网络设置'
    if isinstance(error, (OSError, http.client.HTTPException)):
        return '网络连接失败或超时'
    return '响应缺失、字段异常或日期校验失败'


def tushare_request(day):
    try:
        token = market_key.load()
    except (OSError, KeyError, ValueError):
        raise ProviderError('本机凭据不可用，请运行 tushare-config') from None
    body = json.dumps(dict(api_name='daily', token=token, params={'trade_date': day.replace('-', '')},
                           fields='ts_code,trade_date,open,high,low,close,pre_close,vol,amount'))
    channel = sources.CHANNELS['tushare']
    for attempt in range(2):
        connection = http.client.HTTPSConnection('api.tushare.pro', timeout=12)
        try:
            with channel.request():
                connection.request('POST', '/', body, {'Content-Type': 'application/json'})
                response = connection.getresponse()
                if response.status in (403, 429, 501) or response.getheader('Retry-After'):
                    channel.pause(max(900 if response.status in (403, 501) else 120,
                                      sources.retry_after(response.getheader('Retry-After'))))
                    hint = http_hint(response.status) if response.status >= 400 else '服务要求延后重试（Retry-After）'
                    raise ProviderError('Tushare ' + hint, code=response.status if response.status >= 400 else None)
                if response.status != 200:
                    raise ProviderError('Tushare ' + http_hint(response.status), code=response.status)
                result = json.loads(response.read(8 * 1024 * 1024))
                if not isinstance(result, dict):
                    raise ProviderError('Tushare 响应格式异常')
                code = result.get('code')
                if code in (40203, 40101, 40102, 40103):
                    hint = '日线权限未开通' if code == 40203 else '凭据认证失败'
                    raise PermissionDenied(f'{hint}（{code}）')
                if code != 0:
                    channel.pause(120)
                    raise ProviderError('Tushare 返回业务错误，暂停重试')
                return result['data']
        except sources.RateLimited:
            raise
        except (OSError, http.client.HTTPException) as error:
            if attempt:
                with channel.lock:
                    channel.pause(180)
                raise ProviderError('Tushare ' + error_hint(error)) from error
            time.sleep(2)
        finally:
            connection.close()


def validate_quote(item):
    if item['volume'] < 0 or item['price'] < 0 or item['prev'] < 0:
        raise ProviderError('价格或成交量异常')
    if item['volume'] and not (0 < item['lo'] <= min(item['op'], item['price'])
                               <= max(item['op'], item['price']) <= item['hi']):
        raise ProviderError('开高低收价格关系异常')
    return item


def tushare_rows(data, day):
    fields = data['fields']
    if len(fields) != len(set(fields)) or not data['items'] or data.get('has_more'):
        raise ProviderError('Tushare 当日日线为空或分页不完整')
    quotes = {}
    for values in data['items']:
        row = dict(zip(fields, values, strict=True))
        code, exchange = row['ts_code'].split('.')
        if exchange != market.data_symbol(code)[:2].upper() or row['trade_date'] != day.replace('-', ''):
            raise ProviderError('Tushare 交易日或交易所异常')
        if code in quotes:
            raise ProviderError('Tushare 日线重复')
        volume = Decimal(str(row['vol']))
        if not volume.is_finite() or volume <= 0:
            raise ProviderError('Tushare 成交量无效')
        quotes[code] = validate_quote(dict(code=code, day=day, provider='Tushare', stamp=None,
                                           op=market.fen(row['open']), hi=market.fen(row['high']),
                                           lo=market.fen(row['low']), price=market.fen(row['close']),
                                           prev=market.fen(row['pre_close']), volume=round(volume)))
    return quotes


def sina_quotes(codes, include_index=True):
    symbols = {market.data_symbol(code): code for code in codes}
    if include_index:
        symbols[market.INDEX] = 'INDEX'
    result = {}
    for offset in range(0, len(symbols), 60):
        chunk = list(symbols)[offset:offset+60]
        text = market.request('https://hq.sinajs.cn/list=' + ','.join(chunk),
                              'https://finance.sina.com.cn/', 'gb18030')
        received = market.now().isoformat(timespec='seconds')
        for key, raw in re.findall(r'hq_str_([a-z]{2}[0-9]{6})="([^"]+)"', text):
            fields = raw.split(',')
            if key not in chunk or len(fields) < 33:
                continue
            code = symbols[key]
            if code in result:
                raise ProviderError('新浪股票快照重复')
            stamp = datetime.strptime(fields[30] + ' ' + fields[31], '%Y-%m-%d %H:%M:%S').isoformat(' ')
            volume = int(fields[8])
            result[code] = validate_quote(dict(code=code, name=fields[0], day=stamp[:10], stamp=stamp, received=received,
                op=market.fen(fields[1]), prev=market.fen(fields[2]), price=market.fen(fields[3]),
                hi=market.fen(fields[4]), lo=market.fen(fields[5]), provider='新浪',
                volume=volume if code == 'INDEX' else round(Decimal(volume) / 100),
                state='S' if fields[32] == '03' and volume == 0 else '', upper=0, lower=0))
    return result


def current_quotes(quotes, wanted, moment):
    import feed

    result = {}
    closing = feed.phase(moment) == 'full'
    for code in wanted.intersection(quotes):
        item = quotes[code]
        try:
            if item['code'] == code and feed.valid_time(item, moment, closing=closing, snapshot=True):
                result[code] = validate_quote(item)
        except SOURCE_ERRORS:
            continue
    return result


def realtime(codes, include_index=True):
    import feed

    if feed.phase(market.now()) == 'closed':
        return {}
    wanted = set(codes)
    try:
        live = market.tencent_quotes(sorted(wanted), include_index)
    except SOURCE_ERRORS:
        live = {}
    if include_index:
        wanted.add('INDEX')
    moment = market.now()
    live = current_quotes(live, wanted, moment)
    missing = wanted - live.keys()
    if missing and feed.phase(moment) != 'closed':
        try:
            backup = sina_quotes(sorted(missing-{'INDEX'}), 'INDEX' in missing)
        except SOURCE_ERRORS:
            backup = {}
        live.update({code: backup[code] for code in missing.intersection(backup)})
        live = current_quotes(live, wanted, market.now())
    return live


def sina_close(row, day, received):
    tick = row['ticktime']
    clock = datetime.strptime(tick, '%H:%M:%S').time()
    if clock.isoformat() != tick or tick < '15:00:00' or tick > received[11:19] or received[:10] != day:
        raise ProviderError('新浪收盘时点异常')
    shares = Decimal(str(row['volume']))
    if not shares.is_finite() or shares < 0:
        raise ProviderError('新浪成交量异常')
    return validate_quote(dict(code=row['code'], day=day, stamp=day+' '+tick, provider='新浪',
                               op=market.fen(row['open']), hi=market.fen(row['high']), lo=market.fen(row['low']),
                               price=market.fen(row['trade']), prev=market.fen(row['settlement']),
                               volume=round(shares / 100)))


def conflict(first, second):
    if first['code'] != second['code'] or first['day'] != second['day']:
        return '代码或日期'
    if bool(first['volume']) != bool(second['volume']) or abs(first['volume']-second['volume']) > 1:
        return '成交量'
    if first['volume']:
        for key, label in [('price','收盘价'), ('op','开盘价'), ('hi','最高价'), ('lo','最低价')]:
            if first[key] != second[key]:
                return label
    return ''


def fetch_sina(day, last):
    index = sina_quotes([]).get('INDEX')
    if not market.closing_quote(index, day, market.now()):
        raise ProviderError('新浪指数尚未确认当日收盘')
    calendar = market.trading_days(last, day)
    if calendar[-1] != day:
        raise ProviderError('交易日历尚未确认当天收盘')
    snapshot = market.fetch_listing(day)
    return index, calendar, snapshot


def fetch_east(day, last):
    pool = market.fetch_pool(day)
    try:
        return pool, market.fetch_reports(last, day), ''
    except SOURCE_ERRORS as error:
        return pool, [], error_hint(error)


def fetch_tencent(codes):
    live = market.tencent_quotes([])
    if not market.closing_quote(live.get('INDEX'), market.now().date().isoformat(), market.now()):
        raise ProviderError('腾讯指数尚未确认当日收盘')
    live.update(market.tencent_quotes(codes, include_index=False))
    return live


def timed_fetch(function, *args):
    try:
        result, failure = function(*args), None
    except SOURCE_ERRORS as error:
        result, failure = None, error
    return result, failure, market.now().isoformat(timespec='seconds')


def collect(db, day, codes, full):
    kind = 'full' if full else 'strategy'
    last = db.execute('SELECT max(day) FROM calendar').fetchone()[0]
    notice = db.execute('SELECT max(notice) FROM reports').fetchone()[0] or (
        market.now().date() - timedelta(days=10)).isoformat()
    if full:
        codes.update(row[0] for row in db.execute('SELECT code FROM listings WHERE day=(SELECT max(day) FROM listings WHERE day<=?)', (day,)))
    tasks = {'新浪': (fetch_sina, day, last), '东财': (fetch_east, day, notice),
             '腾讯': (fetch_tencent, sorted(codes))}
    previous = db.execute("SELECT * FROM source_status WHERE day=? AND provider='Tushare' AND status='denied' LIMIT 1",
                          (day,)).fetchone()
    if previous:
        status(db, kind, 'Tushare', day, 'denied', 0, previous['detail'], received=previous['received'])
    else:
        tasks['Tushare'] = (lambda: tushare_rows(tushare_request(day), day),)
    data = {}
    failures = []
    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        pending = {executor.submit(timed_fetch, *task): name for name, task in tasks.items()}
        for future in as_completed(pending):
            name = pending[future]
            result, error, received = future.result()
            if error:
                hint = error_hint(error)
                state = 'denied' if isinstance(error, PermissionDenied) else 'error'
                if state == 'error' and not isinstance(error,sources.RateLimited):
                    source = {'腾讯':'tencent','东财':'eastmoney','新浪':'sina','Tushare':'tushare'}[name]
                    maintenance.record(f'{kind}-{source}', error.__cause__ or error)
                status(db, kind, name, day, state, 0, hint, received=received)
                if name != 'Tushare':
                    failures.append(name + ' ' + hint)
                continue
            if name == '新浪':
                stamp, count, detail = result[0]['stamp'], len(result[2][0]), '指数、日历与全 A 行情'
            elif name == '东财':
                stamp, count = day, len(result[0])
                detail = '沪深300成分，公告 ' + (result[2] or f'{len(result[1])} 条')
            elif name == '腾讯':
                stamp, count, detail = result['INDEX']['stamp'], len(result)-1, '时间戳报价与涨跌停价'
            else:
                stamp, count, detail = day, len(result), '不复权日线，仅校验收盘'
            state = 'partial' if name == '东财' and result[2] else 'ok'
            status(db, kind, name, day, state, count, detail, stamp, received)
            data[name] = result
    if failures:
        raise ProviderError('，'.join(failures))
    index, calendar, snapshot = data['新浪']
    members, filings, problem = data['东财']
    live = data['腾讯']
    expected = set(snapshot[0]) if full else codes.intersection(snapshot[0]) | {item['SECURITY_CODE'] for item in members}
    missing = expected-live.keys()-codes
    if missing:
        live.update(market.tencent_quotes(sorted(missing), include_index=False))
    if not market.closing_quote(live['INDEX'], day, market.now()) or conflict(index, validate_quote(live['INDEX'])):
        raise ProviderError('腾讯和新浪的沪深300指数收盘时间或价量不一致')
    matched = len(expected.intersection(live))
    with db:
        db.execute("UPDATE source_status SET rows=?,status=?,detail=? WHERE kind=? AND provider='腾讯'",
                   (matched, 'ok' if matched == len(expected) else 'partial',
                    f'当期名单匹配 {matched}/{len(expected)}，时间戳报价与涨跌停价', kind))
    if 'Tushare' in data:
        missing_daily = sum(1 for code in expected if code in live and live[code]['volume'] and code not in data['Tushare'])
        if missing_daily:
            with db:
                db.execute("UPDATE source_status SET status='partial',detail=? WHERE provider='Tushare' AND kind=?",
                           (f'缺少 {missing_daily} 只成交股日线，缺失部分仅双源核验', kind))
    return dict(live=live, daily=data.get('Tushare', {}), calendar=calendar, snapshot=snapshot,
                members=members, filings=filings, problem=problem)


def verify_batch(db, batch, day, expected, moment):
    live = batch['live']
    stocks, rows, received = batch['snapshot']
    sina = {row['code']: row for row in rows}
    pending = {row[0] for row in db.execute("SELECT code FROM feed_issues WHERE day=? AND instr(detail,'Tushare')", (day,))}
    previous = {row['code']: row for row in db.execute('SELECT * FROM quotes WHERE day=?', (day,))}
    stored = {row['code']: row for row in db.execute('SELECT * FROM bars WHERE day=?', (day,))}
    prior_index = previous.get('INDEX')
    if prior_index and (prior_index['price'] != live['INDEX']['price'] or abs(prior_index['volume'] - live['INDEX']['volume']) > 1):
        raise ProviderError('指数与已存价量冲突，未覆盖历史')
    valid = {}
    errors = {}
    evidence = []
    for code in sorted(expected):
        quote = live.get(code)
        providers = (['腾讯'] if quote else []) + (['新浪'] if code in sina else [])
        problem = ''
        if code in pending and code not in batch['daily']:
            problem = 'Tushare 先前冲突尚未复核，保持隔离'
        elif code not in stocks or code not in sina or not market.closing_quote(quote, day, moment):
            problem = '收盘报价或同日名单缺失、停牌状态待核对'
        else:
            try:
                validate_quote(quote)
                peers = []
                if code in batch['daily']:
                    providers.append('Tushare')
                    peers.append(batch['daily'][code])
                peers.append(sina_close(sina[code], day, received))
                for other in peers:
                    field = conflict(quote, other)
                    if field:
                        problem = f"腾讯与{other['provider']}的{field}不符"
                        break
            except (ValueError, KeyError, TypeError, ArithmeticError) as error:
                problem = error_hint(error)
        if not problem and code in previous:
            prior = previous[code]
            if (any(prior[key] != quote[key] for key in ('price', 'prev', 'upper', 'lower'))
                    or abs(prior['volume'] - quote['volume']) > 1 or bool(prior['volume']) != bool(quote['volume'])):
                problem = '收盘行情与已存报价冲突，未覆盖历史'
        if not problem and code in stored:
            prior = stored[code]
            if (not quote['volume'] or prior['cl'] != quote['price'] or abs(prior['vol'] - quote['volume']) > 1
                    or any(prior[key] != quote[key] for key in ('op', 'hi', 'lo'))):
                problem = '收盘快照与已存日线不一致，未覆盖历史'
        if problem and code in pending and 'Tushare' not in problem:
            problem += '；Tushare 先前冲突仍待复核'
        if problem:
            errors[code] = problem
        else:
            valid[code] = quote
        evidence.append((day, code, quote['stamp'] if quote else None, moment.isoformat(timespec='seconds'),
                         '、'.join(providers), problem))
    return valid, errors, evidence
