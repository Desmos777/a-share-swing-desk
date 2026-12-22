"""Recheck saved plan and simulated trade prices without amending any historical data."""

import json
import math
import time
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

from openpyxl import Workbook

import decision_market
import feed
import market
import market_sources
import strategy_health
import strategy_indices
import strategy_report
from quant_data import sources
from strategy_api import encode, signature


PROVIDERS = ('腾讯', '新浪')
FIELDS = ('开盘', '最高', '最低', '收盘', '量（手）')


class AuditStopped(ValueError):
    pass


def index_units(value):
    scaled = Decimal(str(value)) * 1000
    if not scaled.is_finite() or scaled <= 0 or scaled != scaled.to_integral_value():
        raise ValueError('指数点数或精度异常')
    return int(scaled)


def collect_targets(source, records):
    targets = defaultdict(lambda: defaultdict(set))
    index_days = set()
    readings = defaultdict(list)

    def mark(code, day, origin, *, opening=None, close=None):
        market.data_symbol(code)
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError('快照中的交易日无效')
        item = targets[code, day]
        item['origin'].add(origin)
        if opening is not None:
            item['open'].add(opening)
        if close is not None:
            item['close'].add(close)

    for record in records:
        item = record['payload']
        label = f"#{record['id']}"
        if signature(item) != record['digest']:
            raise ValueError(f'D02 {label} 快照内容已变')
        if record['kind'] in ('daily', 'replay'):
            stamp = record['day']
            snapshot = item['snapshot']
            if stamp != snapshot['day']:
                raise ValueError(f'D02 {label} 收盘日期异常')
            index_days.add(stamp)
            if strategy_health.guarded_ladder(dict(selection=snapshot.get('config',{}))):
                readings[stamp].append(snapshot['market'])
            for stock in snapshot['candidates']:
                mark(stock['code'],stamp,label+' 候选',close=stock['price'])
            for code, stock in item.get('basket',{}).get('stocks',{}).items():
                if stock['mark'] and not stock['stale']:
                    mark(code,stamp,label+' 组合',close=stock['mark'])
            target = item.get('pinned') or {}
            if target.get('item'):
                mark(target['code'],stamp,label+' 目标',close=target['item']['price'])
            continue
        if record['kind'] != 'study':
            raise ValueError('只可复核收盘决策、历史回放或策略回测的编号')
        strategy_health.check_study(item, record['id'], record['day'])
        groups = [(label if not item.get('comparison') else label+' 原组', item)]
        if item.get('comparison'):
            groups.append((label+' 对照',item['comparison']['result']))
        cases = item.get('comparison',{}).get('resilience',{}).get('cases',())
        for side, (name, group) in zip(('original','alternative'), groups):
            days = [point['day'] for point in group['curve']]
            index_days.update(days)
            for point in group['curve']:
                plan = point.get('plan')
                for code, stock in point.get('stocks',{}).items():
                    if stock['mark'] and not stock['stale']:
                        mark(code,point['day'],name,close=stock['mark'])
                if strategy_health.guarded_ladder(group):
                    readings[point['day']].append(point['index'])
                if plan and (point['code'] or plan['quantity'] or group['focus']) and not point['stale']:
                    mark(plan['code'],point['day'],name,close=plan['reference'])
            paths = [(name,group,days[-1])]
            if group.get('restart'):
                paths.append((name+' 重启',group['restart'],days[-1]))
            if cases:
                from strategy_resilience import title
                paths.extend((name+' '+title(case),case[side],case['end']) for case in cases)
            for origin, path, last_day in paths:
                for event in path['events']:
                    mark(event['code'],event['day'],origin,opening=event.get('opening'))
                    if event.get('signal'):
                        mark(event['code'],event['signal'],origin)
                cycles = list(path['cycles'])
                cycles.extend(item['opened'] for item in path.get('portfolio',()) if item['opened'])
                if path.get('opened'):
                    cycles.append(path['opened'])
                for cycle in cycles:
                    for day in days:
                        if cycle['start'] <= day <= cycle.get('end',last_day):
                            mark(cycle['code'],day,origin)
    if not index_days or max(index_days) > market.now().date().isoformat():
        raise ValueError('复核范围无效，不能核对未来行情')
    first, last = min(index_days),max(index_days)
    warmup = 60 if readings else 20
    tape = [row[0] for row in source.execute('''SELECT day FROM calendar WHERE day BETWEEN ? AND ?
        UNION SELECT day FROM (SELECT day FROM calendar WHERE day<? ORDER BY day DESC LIMIT ?) ORDER BY day''',
                                              (first,last,first,warmup))]
    if not index_days.issubset(tape):
        raise ValueError('历史报告的交易日与行情日历不符')
    closes, _ = decision_market.benchmarks(source, tape)
    result = defaultdict(dict)
    for position, day in enumerate(tape):
        close = closes.get(day)
        conflicts = set()
        for snapshot in readings.get(day,()):
            if snapshot.get('index_close') != close:
                conflicts.add('快照与本地沪深 300 收盘不符')
            for length in (20,60):
                saved = snapshot.get(f'index_ma{length}')
                window = [closes.get(stamp) for stamp in tape[max(0,position-length+1):position+1]]
                if saved is not None and (len(window)<length or not all(window)
                                          or not math.isclose(saved,sum(window)/length,rel_tol=1e-12)):
                    conflicts.add(f'快照与本地 MA{length} 不符')
        result['INDEX'][day] = dict(origin='沪深 300 · 仅收盘' if day in index_days else '指数预热',
                                    local=(None,None,None,index_units(close),None) if close else None,
                                    requested=day in index_days, medium=day in readings, conflict='；'.join(sorted(conflicts)))
    for (code,day), item in sorted(targets.items()):
        row = source.execute('SELECT op,hi,lo,cl,vol FROM bars WHERE code=? AND day=?', (code,day)).fetchone()
        conflicts = []
        if row:
            for key, pos in (('open',0),('close',3)):
                if item[key] and item[key] != {row[pos]}:
                    conflicts.append('快照与本地'+FIELDS[pos]+'不符')
        result[code][day] = dict(origin='、'.join(sorted(item['origin'])),local=tuple(row) if row else None,
                                 conflict='；'.join(conflicts))
    if len(result) > 101:
        raise ValueError('一次最多复核 100 只股票，请分报告核对')
    return result


def fetch(provider, code, days):
    first, last = min(days), max(days)
    symbol = market.INDEX if code=='INDEX' else market.data_symbol(code)
    if provider == '腾讯':
        if code.startswith('92'):
            return {}, '北交所历史不可靠，未请求'
        if len(days) > 800:
            return {}, '超出腾讯单次覆盖'
        records = market.kline(symbol,first,last)
    else:
        length = min(1023,max(30,(market.now().date()-date.fromisoformat(first)).days+10))
        records = [(row['day'],row['open'],row['close'],row['high'],row['low'],
                    round(Decimal(str(row['volume'])) / (1 if code=='INDEX' else 100)))
                   for row in sources.sina_kline(symbol,length,240) if row['day'] in days]
    result = {}
    for day,opening,close,high,low,volume,*_ in records:
        if day not in days:
            continue
        if day in result:
            raise ValueError('数据源包含重复日期')
        convert = index_units if code=='INDEX' else market.fen
        values = tuple(convert(value) for value in (opening,high,low,close))
        if not 0 < values[2] <= min(values[0],values[3]) <= max(values[0],values[3]) <= values[1] or volume<=0:
            continue
        result[day] = (*values,volume)
    return result, ''


def compare(code, target, peers):
    issues = []
    if target.get('conflict'):
        issues.append(target['conflict'])
    local = target['local']
    if not local:
        issues.append('本地无日线，请检查停牌或缺口')
    for provider, (remote,problem) in peers.items():
        if not remote:
            issues.append(provider+'：'+(problem or '缺少有效日线'))
        elif local and code!='INDEX':
            changed = [FIELDS[index] for index in range(5)
                       if abs(local[index]-remote[index]) > (1 if index==4 else 0)]
            if changed:
                issues.append(provider+'：'+'、'.join(changed)+'不同')
    if code=='INDEX' and local:
        prices = [local[3],*(remote[3] for remote,_ in peers.values() if remote)]
        if max(prices)-min(prices) > 1000*strategy_indices.PRICE_TOLERANCE:
            issues.append('指数收盘最大差异超过 0.005 点')
    return '；'.join(issues)


def index_review(targets, rows, length=20):
    points = {row[0]:row for row in rows if row[1]=='INDEX'}
    stamps = sorted(targets['INDEX'])
    review = []
    for index,day in enumerate(stamps):
        if not targets['INDEX'][day]['requested'] or length==60 and not targets['INDEX'][day].get('medium'):
            continue
        window = [points.get(stamp) for stamp in stamps[max(0,index-length+1):index+1]]
        gaps = []
        for column in (8,13,18):
            if len(window)<length or any(row is None or row[column] is None for row in window):
                gaps.append(None)
            else:
                closes = [index_units(row[column]) for row in window]
                gaps.append((length*closes[-1] - sum(closes))/(length*1000))
        if None in gaps:
            status = '数据不足'
        elif len({gap>0 for gap in gaps}) != 1:
            status = '位置不同'
        elif any(row[4] for row in window):
            status = '窗口内点数冲突'
        else:
            status = '一致'
        review.append([day,*(points[day][column] if day in points else None for column in (8,13,18)),*gaps,status])
    return review


def cached_fetch(provider, code, days, cache, usage, paused='', before_fetch=None):
    name = signature([provider,code,sorted(days)])[:24]
    filename = cache / (name+'.json')
    if filename.is_file():
        if filename.is_symlink() or filename.stat().st_size > 1024*1024:
            raise AuditStopped('复核缓存路径或大小异常，请检查原件')
        try:
            record = json.loads(filename.read_bytes())
            digest = record.pop('digest')
            if set(record) != {'provider','code','received','prices'} or not isinstance(record['prices'],dict):
                raise ValueError('字段不完整')
            stamp = datetime.fromisoformat(record['received'])
        except (ValueError,TypeError,AttributeError,KeyError,OSError) as error:
            raise AuditStopped(f'复核缓存校验异常：{filename.name}，保留文件核对') from error
        if (signature(record)!=digest or record['provider']!=provider or record['code']!=code
                or set(record['prices'])!=set(days) or stamp.tzinfo is None or stamp>market.now()
                or stamp.utcoffset()!=market.CHINA.utcoffset(None) or stamp.date().isoformat()!=cache.name
                or any(not isinstance(values,list) or len(values)!=5 or any(type(value) is not int or value<=0 for value in values)
                       for values in record['prices'].values())):
            raise AuditStopped(f'复核缓存校验异常：{filename.name}，不能代替原始查询')
        usage.append([code,provider,record['received'],'当日缓存',len(record['prices']),digest])
        return record['prices'],''
    if paused:
        usage.append([code,provider,None,'来源已暂停，未发请求',0,None])
        return {}, paused
    if before_fetch:
        before_fetch(provider)
    series, problem = fetch(provider,code,days)
    now = market.now()
    stamp = now.isoformat(timespec='seconds')
    record = dict(received=stamp,provider=provider,code=code,prices=series)
    digest = signature(record)
    if not problem and set(series)==set(days) and now.date().isoformat()==cache.name:
        strategy_report.save_file(filename,encode(dict(record,digest=digest)).encode('utf8'))
    usage.append([code,provider,stamp,problem or '本次查询',len(series),digest])
    return series,problem


def verify(targets, progress=None, *, cache=None, usage=None):
    rows = []
    paused = {}
    last_request = {}
    def throttle(provider):
        if provider in last_request:
            time.sleep(max(0, 1.25 - (time.monotonic()-last_request[provider])))
        if feed.in_session(market.now()):
            raise AuditStopped('已进入交易时段，暂停历史复核')
        last_request[provider] = time.monotonic()
    for step, (code, days) in enumerate(targets.items(),1):
        if feed.in_session(market.now()):
            raise ValueError('已进入交易时段，停止历史复核，请收盘后再试')
        data = {}
        for provider in PROVIDERS:
            if provider not in paused or cache is not None:
                try:
                    data[provider] = (cached_fetch(provider,code,days,cache,usage,paused.get(provider),throttle) if cache is not None
                                      else fetch(provider,code,days))
                except AuditStopped:
                    raise
                except market_sources.SOURCE_ERRORS as error:
                    hint = market_sources.error_hint(error)
                    if isinstance(error,OSError) or getattr(error,'code',None) in (403,429,501):
                        paused[provider] = hint
                    if usage is not None:
                        usage.append([code,provider,market.now().isoformat(timespec='seconds'),hint,0,None])
                    data[provider] = {}, hint
            else:
                data[provider] = {}, paused[provider]
        for day, target in days.items():
            peers = {provider:(series.get(day),problem) for provider,(series,problem) in data.items()}
            detail = compare(code,target,peers)
            row = [day,code,target['origin'],'待核对' if detail else '一致',detail]
            for values in (target['local'],*(pair[0] for pair in peers.values())):
                if not values:
                    row.extend([None]*5)
                elif code=='INDEX':
                    row.extend([None,None,None,values[3]/1000,None])
                else:
                    row.extend([*(value/100 for value in values[:4]),values[4]])
            rows.append(row)
        if progress:
            progress(step,len(targets))
    return sorted(rows, key=lambda row:(row[3]=='一致',row[1],row[0]))


def audit(source, records, progress=None):
    started = market.now()
    if feed.in_session(started):
        raise ValueError('盘中优先监测与同步，请在非交易时段进行历史抽查')
    targets = collect_targets(source,records)
    folder = market.ROOT / 'output'
    cache = folder / '复核缓存' / started.date().isoformat()
    cache.mkdir(parents=True,exist_ok=True)
    if cache.resolve()!=cache or cache.is_symlink():
        raise ValueError('复核缓存必须位于本地导出目录')
    usage = []
    with market_sources.sync_lock():
        rows = verify(targets,progress,cache=cache,usage=usage)
    finished = market.now()
    book = Workbook()
    book.remove(book.active)
    book.properties.creator = '波段助手'
    book.properties.created = datetime.fromisoformat(finished.date().isoformat())
    summary = []
    for title, index in (('股票 · 代码日期去重',False),('沪深 300 · 仅收盘',True)):
        subset = [row for row in rows if (row[1]=='INDEX')==index]
        passed = sum(not row[4] for row in subset)
        summary.append([title,len(subset),passed,len(subset)-passed])
    reviews = {length:index_review(targets,rows,length) for length in (20,60)}
    for length, positions in reviews.items():
        if positions:
            passed = sum(row[-1]=='一致' for row in positions)
            summary.append([f'指数收盘相对 MA{length} 位置',len(positions),passed,len(positions)-passed])
    strategy_report.sheet(book,'复核概览',['范围','核对行数','两源均与本地一致','待核对'],summary,
        '事后复核，不是当日留痕。股票不复权开高低收精确到分、量容差 1 手。沪深 300 沿用指数核验精度，最大点差 ≤ 0.005。位置按各源原始精度单独比较。')
    for length, positions in reviews.items():
        if positions:
            strategy_report.sheet(book,'指数位置' if length==20 else '指数位置 MA60',
                ['交易日','本地','腾讯','新浪','本地差值','腾讯差值','新浪差值','位置比较'],positions,
                f'点数不先舍入到两位。差值＝当日收盘−含当日的 {length} 日均线；只比较差值是否严格大于 0。检查读数，不更换策略，不改历史信号。')
    strategy_report.sheet(book,'原始记录',['编号','日期','名称','内容摘要'],
        [[row['id'],row['day'],row['label'],row['digest']] for row in records],
        f'复核时间：{started.isoformat(timespec="seconds")} 至 {finished.isoformat(timespec="seconds")}。按保存的开盘尝试、信号与持有日核对；不覆盖压力或滚动窗口另选的交易、全市场筛选、历史成分、公告或权益。')
    strategy_report.sheet(book,'来源时点',['代码','来源','收到时间','方式或问题','有效记录','查询内容摘要'],usage,
        '仅复用北京当日、同一来源、同一代码和相同日期集合的完整复核结果。缓存不参与选股、实时监测、回测与次日计划。')
    header = ['日期','代码','对应记录','结果','原因'] + [label+field for label in ('本地',*PROVIDERS) for field in FIELDS]
    strategy_report.sheet(book,'逐日核对',header,rows,
        '待核对排在前面。INDEX 为沪深 300，仅核对收盘点数。股票价格为元，量为手。缺失不是停牌证明；未通过不自动改库。',
        [index for index in range(5,20) if index%5!=4])
    for index,row in enumerate(rows,4):
        if row[1]=='INDEX':
            for column in (9,14,19):
                book['逐日核对'].cell(index,column).number_format = '#,##0.000'
    path = folder / f"策略台_行情复核_{finished:%Y%m%d_%H%M%S}_{signature([rows,usage])[:12]}.xlsx"
    strategy_report.save_file(path, strategy_report.pack(book,finished.date().isoformat()))
    return summary, path
