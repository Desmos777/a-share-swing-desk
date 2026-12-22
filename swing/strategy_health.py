"""Offline checks and independent local backups for the strategy desk."""

import json
import math
import re
import shutil
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import maintenance
import market
import strategy_calendar
from execution_rules import board_rule, fee
from strategy_api import TRIAL_KEY, encode, signature


REQUIRED = ('market.sqlite3', 'strategy_desk.sqlite3')
OPTIONAL = ('tool_lab.sqlite3',)
INPUT = re.compile(r'index_kline\.csv|(?:indices/index|styles/topics)-\d{4}-\d{2}-\d{2}-[a-f0-9]{16}\.sqlite3|sessions/szse-\d{4}-\d{2}-[a-f0-9]{16}\.json')


def check_study(item, index, day):
    data = dict(item)
    fingerprint = data.pop('fingerprint')
    if signature(data) != fingerprint or data['end'] != day:
        raise ValueError(f'D02 回测 #{index} 的指纹或日期异常')
    paired = data.pop('comparison', None)
    if paired:
        if ('batch' in data or paired['original_digest'] != signature(data)
                or 'comparison' in paired['result'] or 'batch' in paired['result']):
            raise ValueError(f'D02 回测 #{index} 的对照组异常')
        check_study(paired['result'], index, day)
        if paired['key'] == TRIAL_KEY:
            check_trial(data, paired, index)
        elif 'changes' in paired:
            raise ValueError(f'D03 回测 #{index} 不能将试验组合标为单项开关')


def check_trial(base, paired, index):
    first = base['selection']
    other = paired['result']['selection']
    before, after = first['params'], other['params']
    changes = paired.get('changes')
    error = f'D03 回测 #{index} 试验组合与策略、参数差异或对照条件不符'
    if (not isinstance(changes, list) or not changes or 'original' in paired or 'changed' in paired
            or paired.get('label') != f'日常与试验组合（{len(changes)} 项差异）'
            or any(first[key] != other[key] for key in ('key', 'name', 'version')) or before.keys() != after.keys()
            or any(type(before[key]) is not type(after[key]) for key in before)
            or base['requested'] != paired['result']['requested']
            or base.get('restart', {}).get('requested') != paired['result'].get('restart', {}).get('requested')):
        raise ValueError(error)
    expected = {key:[value, after[key]] for key,value in before.items() if value != after[key]}
    recorded = {row.get('key'):[row.get('original'), row.get('changed')] for row in changes
                if isinstance(row, dict) and isinstance(row.get('key'), str) and row.get('label')}
    if len(recorded) != len(changes) or signature(recorded) != signature(expected):
        raise ValueError(error)


def check_batch(db, item, index):
    batch = item['batch']
    members, skipped = batch['members'], batch['skipped']
    keys = [row['key'] for row in members+skipped]
    switches = {key for key,value in item['selection']['params'].items() if type(value) is bool}
    if (not members or len(keys) != len(switches) or set(keys) != switches
            or any(not row['reason'] or not row['label'] for row in skipped)):
        raise ValueError(f'D03 回测 #{index} 的批次开关重复、缺失或未说明跳过原因')
    original = signature({key:value for key,value in item.items() if key not in ('fingerprint','batch')})
    for member in members:
        row = db.execute('''SELECT digest,json_extract(payload,'$.comparison.key'),json_extract(payload,'$.comparison.label'),
                    json_extract(payload,'$.comparison.original_digest') FROM snapshots
                    WHERE kind='study' AND id=? AND day=? AND id<?''',(member['id'],item['end'],index)).fetchone()
        if not row or tuple(row) != (member['digest'],member['key'],member['label'],original):
            raise ValueError(f'D03 回测 #{index} 的批次引用与原组或单项试验不符')


def study_sample(report):
    return (report['boards'], report['focus'], report['start'], report['end'], report['scenarios'][0]['initial'],
            [point['day'] for point in report['curve']], report['benchmark'], report['verified'], report.get('dual_days'),
            report['topic_days'], report['measured'], report['estimated'],
            [(scenario['key'],scenario['name']) for scenario in report['scenarios']])


def reconcile_totals(summary, initial, days, label, symbols=0):
    entries = summary['counts'].get('entry',0)
    cycles = summary['cycles']
    if (summary['initial'] != initial or summary['days'] != days or summary['held'] + summary['flat'] != days
            or summary['nav'] != initial + summary['pnl'] or summary['pnl'] != summary['realized'] + summary['floating']
            or summary['net'] != summary['nav']/initial-1 or summary['rate'] != (summary['wins']/cycles if cycles else None)
            or not 0 <= summary['wins'] + summary['losses'] <= cycles or not 0 <= entries - cycles <= (symbols or 1)
            or symbols and summary['open_count'] != entries-cycles
            or summary['fills'] != sum(summary['counts'].values()) or summary['attempts'] != summary['fills'] + sum(summary['skipped'].values())
            or summary['without_best'] != summary['realized'] - max(0,summary['best'])):
        raise ValueError(f'D03 回测 {label} 交易、收益或持有天数不符')
    review = summary.get('entry_review')
    if review:
        orders = review['orders']
        if (review['days'] != days-1 or review['held']+review['flat'] != days-1
                or review['held'] != summary['held']-(entries-cycles) or review['open_cycle'] != bool(entries-cycles)
                or review['waiting']+review['blocked']+orders != review['flat']
                or review['waiting']+review['blocked'] != sum(summary['idle'].values())
                or review['fills'] != entries or orders != entries+sum(review['missed'].values())
                or review['match_rate'] != (entries/orders if orders else None)):
            raise ValueError(f'D03 回测 {label} 首买、开盘成交或未平轮数不符')


def reconcile_series(group, days, label):
    from strategy_study import entry_review, exposure_benchmark, quarters
    scenarios = group['scenarios']
    initial = scenarios[0]['initial']
    keys = [row['key'] for row in scenarios]
    symbols = len(group.get('portfolio', ()))
    if (initial <= 0 or keys[0] != 'normal' or len(set(keys)) != len(keys) or set(keys) != set(group['paths'])
            or len(group['benchmark']) != len(days) or not symbols and group['fixed_double'] != scenarios[0]['nav']-scenarios[0]['fees']):
        raise ValueError(f'D03 回测 {label} 本金、成本情景或基准不完整')
    for summary in scenarios:
        reconcile_totals(summary,initial,len(days),label+' '+summary['name'],symbols)
        values = group['paths'][summary['key']]
        if (len(values) != len(days) or values[0] != initial or values[-1] != summary['nav']
                or summary['delta'] != values[-1]-scenarios[0]['nav']):
            raise ValueError(f"D03 回测 {label} {summary['name']} 收益或净值路径不符")
        peak = initial
        worst = 0
        for point, value in zip(group['curve'],values,strict=True):
            if type(value) is not int or value <= 0:
                raise ValueError(f'D03 回测 {label} 存在无效净值')
            peak = max(peak,value)
            drawdown = 1-value/peak
            worst = max(worst,drawdown)
            if summary['key'] == 'normal' and (point['nav'] != value or point['drawdown'] != drawdown
                                               or point['exposure'] != point['value']/value):
                raise ValueError(f"D03 回测 {label} {point['day']} 常规净值、回撤或仓位不符")
        if worst != summary['drawdown']:
            raise ValueError(f"D03 回测 {label} {summary['name']} 最大回撤不符")
    if scenarios[0]['usage'] != mean(point['exposure'] for point in group['curve']):
        raise ValueError(f'D03 回测 {label} 资金使用率不符')
    if 'exposure_benchmark' in group and group['exposure_benchmark'] != exposure_benchmark(group['curve'],group['benchmark']):
        raise ValueError(f'D03 回测 {label} 同仓位指数对照不符')
    replay = SimpleNamespace(initial=initial,curve=group['curve'],cycles=group['cycles'],events=group['events'],
                             current=group.get('opened'),idle=scenarios[0].get('idle'))
    if 'quarters' in group and quarters(replay) != group['quarters']:
        raise ValueError(f'D03 回测 {label} 分季结果与逐日净值不符')
    if 'entry_review' in scenarios[0]:
        try:
            expected = entry_review(replay)
        except ArithmeticError as error:
            raise ValueError(f'D03 回测 {label} {error}') from error
        if expected != scenarios[0]['entry_review']:
            raise ValueError(f'D03 回测 {label} 首买统计与每日计划不符')


def guarded_ladder(group):
    selection = group.get('selection',{})
    return selection.get('key') == 'trend_ladder' and selection.get('version') == '3.0'


def reconcile_windows(group, days, label):
    from strategy_study import window_statistics
    report = group.get('rolling') or {}
    size = report.get('size') if isinstance(report,dict) else None
    rows = report.get('rows') if isinstance(report,dict) else None
    initial = group['scenarios'][0]['initial']
    symbols = len(group.get('portfolio', ())) or 1
    if (type(size) is not int or size != 60 or not isinstance(rows,list) or len(rows) != max(0,len(days)-size+1)
            or not {'normal','both'} <= group.get('paths',{}).keys()):
        raise ValueError(f'D03 回测 {label} 滚动窗口范围或数量不符')
    for index, row in enumerate(rows):
        if not isinstance(row,dict) or row.get('start') != days[index] or row.get('end') != days[index+size-1]:
            raise ValueError(f'D03 回测 {label} {days[index]} 滚动起点或截止日不符')
        for key, path in (('normal',row),('both',row.get('stress'))):
            values = path.get('path') if isinstance(path,dict) else None
            if (not isinstance(values,list) or len(values) != size or values[0] != initial
                    or not all(type(value) is int and value > 0 for value in values)
                    or any(type(path.get(field)) is not int for field in ('pnl','floating','wins','cycles','fills','held'))
                    or path['pnl'] != values[-1]-initial or path.get('net') != values[-1]/initial-1
                    or not 0 <= path['wins'] <= path['cycles'] <= path['fills']//2 or not 0 <= path['fills'] <= (size-1)*symbols
                    or not 0 <= path['held'] < size or path['cycles'] > path['held']*symbols or bool(path['fills']) != bool(path['held'])
                    or not path['cycles'] and path['pnl'] != path['floating']
                    or not path['fills'] and (path['floating'] or any(value != initial for value in values))
                    or index == 0 and values != group['paths'][key][:size]):
                raise ValueError(f'D03 回测 {label} {days[index]} 滚动资金路径不符：{key}')
            peak = initial
            drawdown = 0
            for value in values:
                peak = max(peak,value)
                drawdown = max(drawdown,1-value/peak)
            if path.get('drawdown') != drawdown:
                raise ValueError(f'D03 回测 {label} {days[index]} 滚动回撤不符：{key}')
    if not window_statistics(rows).items() <= report.items():
        raise ValueError(f'D03 回测 {label} 滚动统计不符')


def reconcile_risk(point, label, shares, cycle):
    plan = point['plan']
    if not plan or not plan['quantity'] or plan['side'] != '买':
        return
    day = point['day']
    readings = point.get('index') or {}
    close, short, medium = (readings.get(key) for key in ('index_close','index_ma20','index_ma60'))
    if (not all(type(value) in (float,int) and math.isfinite(value) and value>0 for value in (close,short,medium))
            or close <= short or math.isclose(close,short,rel_tol=1e-12)):
        raise ValueError(f'D03 回测 {label} {day} 指数准入不符')
    defensive = close <= medium or math.isclose(close,medium,rel_tol=1e-12) or point.get('phase') == '区间'
    divisor = 2 if defensive else 1
    amount = plan['high'] * plan['quantity']
    cost = fee(amount,'买')
    combined = shares + plan['quantity']
    protection = combined * plan['stop']
    risk = combined*plan['high'] + cost + fee(protection,'卖') - protection
    if (defensive is not plan.get('defensive',False) or cost != plan['cost'] or plan['risk'] != risk
            or risk <= 0 or risk*100*divisor > point['nav'] or combined*plan['high']*5*divisor > point['nav']-cost
            or plan['total'] != amount+cost or amount+cost > point['cash'] or plan['blocked']
            or not 0 < plan['stop'] < plan['low'] <= plan['high'] or point['drawdown'] > .15+1e-12
            or plan['kind'] not in ('entry','add') or (plan['kind']=='add') != bool(shares)):
        raise ValueError(f'D03 回测 {label} {day} 仓位或风险分档不符')
    if plan['kind']=='add':
        reserve = plan.get('gap_buffer',0)
        atr = point.get('evidence',{}).get('indicators',{}).get('atr')
        if (defensive or type(reserve) is not int or not 0 < reserve < plan['stop']
                or type(atr) not in (int,float) or not math.isfinite(atr) or atr <= 0 or reserve != math.ceil(atr)
                or plan['stop'] != point['stop'] or plan['quantity']*2 > shares or cycle.get('adds') or cycle.get('takes')):
            raise ValueError(f'D03 回测 {label} {day} 加仓跳空保护不符')
        sale = combined * (plan['stop'] - reserve)
        if sale-fee(sale,'卖') < cycle['invested']+amount+cost:
            raise ValueError(f'D03 回测 {label} {day} 加仓跳空保护不符')


def reconcile_path(path, days, label, counts, *, component=False):
    """Independently walk saved normal-cost fills in fen, without consulting today's market or strategy."""
    from strategy_study import reliability, statistics
    summary = path['scenarios'][0] if 'scenarios' in path else path['normal']
    guarded = guarded_ladder(path)
    cash = 0 if component else summary['initial']
    shares = costs = payment = 0
    symbol = ''
    entries = Counter()
    completed = []
    by_day = defaultdict(list)
    fills = adjustments = held = matched = 0
    cycle = None
    release = None
    added_shares = added_cash = 0
    bought = entry_price = unit_risk = 0
    rejected = Counter()
    for event in path['events']:
        by_day[event['day']].append(event)
    curve = {point['day']:point for point in path.get('curve', ())}
    previous = None
    plan = None
    def fail(problem):
        raise ValueError(f'D03 回测 {label} {day} {problem}')

    for day in days:
        attempts = 0
        for event in by_day.pop(day, ()):
            code, kind, quantity = event['code'], event['kind'], event['quantity']
            if type(quantity) is not int or type(event['cash']) is not int:
                fail(f'{code} 股数或现金非整数')
            if kind == 'adjust':
                if (code != symbol or not shares or event['fee'] or quantity < 0 or event['gross'] < 0
                        or event['status'] != '权益调整' or type(event['gross']) is not int or attempts):
                    fail(f'{code} 权益变动不符')
                adjustments += 1
                unit_risk = 0
                if cycle.get('adds') and added_shares:
                    added_shares = 0
                    cycle['add_pnl'] = None
                shares += quantity
                cash += event['gross']
                payment += event['gross']
                if release:
                    release['adjusted'] = True
            else:
                attempts += 1
                if event['signal'] != previous or not previous or attempts > 1:
                    fail(f'{code} 不是信号后的首次开盘或重复执行')
                if curve and (not plan or plan['code'] != code or plan['kind'] != kind or plan['side'] != event['side']
                              or quantity != plan['quantity'] and not (kind == 'exit' and quantity < plan['quantity'])):
                    fail(f'{code} 模拟执行和前日计划不符')
                if event['status'] == '模拟成交':
                    buying = kind in ('entry','restore','add')
                    if kind not in ('entry','trim','restore','add','take','exit') or (kind == 'entry') != (not shares) or (shares and symbol != code):
                        fail(f'{code} 波段或标的不符')
                    if (event['side'] != ('买' if buying else '卖') or quantity < board_rule(code)[2] or quantity % 100
                            or event['price'] <= 0 or any(type(event[key]) is not int for key in ('price','gross','fee','remaining'))):
                        fail(f'{code} 成交方向、股数或价格异常')
                    gross = quantity * event['price']
                    cost = fee(gross,event['side'])
                    if event['gross'] != gross or cost != event['fee'] or event['price'] != event['opening']:
                        fail(f'{code} 常规成交价、金额或费用不符')
                    if kind != 'exit' and not event['low'] <= event['price'] <= event['high']:
                        fail(f'{code} 成交价格超出计划区间')
                    if curve and kind != 'exit' and (plan['low'],plan['high']) != (event['low'],event['high']):
                        fail(f'{code} 成交记录与原计划价格区间不符')
                    if kind == 'entry':
                        symbol = code
                        bought, entry_price = quantity, event['price']
                        unit_risk = entry_price - event['stop']
                        cycle = dict(code=code, signal=previous, start=day, basis=cash, invested=gross+cost,
                                     trims=0, restores=0, matched_pnl=0, duration=0)
                    elif kind == 'add':
                        stop = event['stop']
                        protection = stop * (shares+quantity)
                        sale_fee = fee(protection,'卖')
                        risk = (shares+quantity)*(event['price']-stop) + cost + sale_fee
                        if (cycle.get('adds') or cycle.get('takes') or cycle['trims'] or shares != bought
                                or unit_risk <= 0 or event['price'] < entry_price+unit_risk or quantity*2 > shares
                                or stop >= event['price'] or risk*100 > event['base']
                                or (shares+quantity)*event['price']*5 > event['base']-cost
                                or protection-sale_fee < cycle['invested']+gross+cost
                                or curve and (plan['stop'] != stop or plan['reference'] < entry_price+unit_risk)):
                            fail(f'{code} 浮盈加仓与预算或全仓保护不符')
                        bought += quantity
                        added_shares = quantity
                        added_cash = -gross-cost
                        cycle.update(adds=1, takes=0, invested=cycle['invested']+gross+cost)
                    elif kind == 'take':
                        if (cycle['trims'] or cycle.get('takes',0) >= 2 or unit_risk <= 0
                                or shares-quantity < board_rule(code)[2]
                                or (gross-cost)*bought <= cycle['invested']*quantity):
                            fail(f'{code} 分批止盈次数、净回款或底仓不符')
                        cycle.setdefault('adds',0)
                        cycle['takes'] = cycle.get('takes',0) + 1
                    elif kind == 'trim':
                        if quantity >= shares or release or cycle.get('adds') or cycle.get('takes'):
                            fail(f'{code} 重复减仓或未留底仓')
                        release = dict(day=day, quantity=quantity, price=event['price'], fee=cost, adjusted=False)
                        cycle['trims'] += 1
                    elif kind == 'restore':
                        if not release or event['trim_day'] != release['day'] or event['matched_pnl'] <= 0:
                            fail(f'{code} 接回缺少前次减仓或扣费差额不为正')
                        if not release['adjusted']:
                            remaining = release['quantity']-quantity
                            residual = release['fee']*remaining//release['quantity']
                            difference = (release['price']-event['price'])*quantity-cost-release['fee']+residual
                            if remaining < 0 or event['trim_price'] != release['price'] or event['matched_pnl'] != difference:
                                fail(f'{code} 接回数量或配对净差不符')
                            release = dict(release,quantity=remaining,fee=residual) if remaining else None
                        else:
                            release = None
                        cycle['restores'] += 1
                        cycle['matched_pnl'] += event['matched_pnl']
                        matched += event['matched_pnl']
                    fills += 1
                    entries[kind] += 1
                    costs += cost
                    cash += (-gross if buying else gross) - cost
                    shares += quantity if buying else -quantity
                    if not buying and cycle.get('adds') and added_shares:
                        sold = min(added_shares,quantity)
                        added_cash += sold*event['price'] - (cost*sold+quantity-1)//quantity
                        added_shares -= sold
                    if shares < 0 or event['remaining'] != shares:
                        fail(f'{code} 成交后股数不符')
                    if not shares:
                        if cycle.get('adds') and 'add_pnl' not in cycle:
                            cycle['add_pnl'] = added_cash
                        profit = cash-cycle['basis']
                        completed.append(dict(cycle,end=day,pnl=profit,net=profit/cycle['invested']))
                        symbol = ''
                        cycle = release = None
                elif event['status'] == '未成交':
                    rejected[event['reason']] += 1
                else:
                    fail(f'{code} 存在未知执行状态')
            if (event['flow'] != cash if component else cash < 0 or event['cash'] != cash):
                fail(f'{code} 逐笔余款不符')
        if shares:
            held += 1
            cycle['duration'] += 1
        if curve:
            if bool(plan and plan['quantity'] and not plan['blocked']) != bool(attempts):
                fail('前日计划和开盘尝试不一致')
            point = curve[day]
            plan = point['plan']
            if point['code'] != symbol or not component and (point['cash'] != cash or point['nav'] != cash + point['value']):
                fail('日终标的、现金或净值不符')
            if component and (point['quantity'] != shares or shares and point['mark']*shares != point['value']):
                fail('分仓股数与估值不符')
            if (not shares and point['value']) or (shares and (point['value'] <= 0 or point['value'] % shares)):
                fail('日终股数与市值不符')
            if plan and plan['day'] != day:
                fail('计划信号日期不符')
            if guarded:
                reconcile_risk(point, label, shares, cycle)
        previous = day
    opened = path['opened']
    if opened and cycle:
        cycle.pop('add_pnl',None)
    if by_day or bool(opened) != bool(shares) or opened and (opened['quantity'] != shares or opened['code'] != symbol):
        raise ValueError(f'D03 回测 {label} 存在区间外事件或期末股数不符')
    if len(completed) != len(path['cycles']) or any(not expected.items() <= saved.items()
            for expected,saved in zip(completed,path['cycles'],strict=True)):
        raise ValueError(f'D03 回测 {label} 完整波段与逐笔现金不符')
    nav = cash + (opened['mark'] * shares if opened else 0)
    if opened and (not cycle.items() <= opened.items() or opened['pnl'] != nav-cycle['basis']):
        raise ValueError(f'D03 回测 {label} 未平波段与首买、现金或持有日不符')
    profits = [row['pnl'] for row in completed]
    realized = sum(profits)
    wins = sum(profit > 0 for profit in profits)
    best = max(profits,default=0)
    missed = len(path['events']) - fills - adjustments
    if component:
        if (summary['pnl'] != nav or summary['fees'] != costs or summary['distributions'] != payment
                or summary['realized'] != realized or summary['floating'] != nav-realized or summary['held'] != held
                or summary['counts'] != dict(entries) or summary['fills'] != fills or summary['skipped'] != dict(rejected)
                or summary['attempts'] != fills+missed or not statistics(path['cycles']).items() <= summary.items()):
            raise ValueError(f'D03 回测 {label} 逐票损益或分仓笔数不符')
        counts.update(fills=fills,missed=missed,adjustments=adjustments,cycles=len(completed))
        return
    if (summary['nav'] != nav or cash != summary['cash'] or summary['fees'] != costs or summary['distributions'] != payment
            or summary['realized'] != realized or summary['initial'] + realized + summary['floating'] != nav
            or summary['cycles'] != len(completed) or summary['counts'] != dict(entries) or summary['fills'] != fills
            or summary['attempts'] != fills + missed or summary['skipped'] != dict(rejected) or summary['matched_pnl'] != matched
            or summary['days'] != len(days) or summary['held'] != held or summary['flat'] != len(days)-held
            or summary['pnl'] != nav-summary['initial'] or summary['net'] != nav/summary['initial']-1):
        raise ValueError(f'D03 回测 {label} 期末股数、费用、现金或损益不符')
    if (summary['wins'] != wins or summary['losses'] != sum(profit < 0 for profit in profits)
            or summary['rate'] != (wins/len(profits) if profits else None) or summary['best'] != best
            or summary['without_best'] != realized-max(best,0)):
        raise ValueError(f'D03 回测 {label} 胜率、盈利轮数或扣最佳损益不符')
    if (not statistics(path['cycles']).items() <= summary.items()
            or 'reliability' in summary and summary['reliability'] != reliability(path['cycles'])):
        raise ValueError(f'D03 回测 {label} 波段统计或胜率区间不符')
    counts.update(paths=1,fills=fills,missed=missed,adjustments=adjustments,cycles=len(completed))


def reconcile_resilience(report, index, counts):
    from strategy_resilience import attribution, design, title
    checks = report['comparison']['resilience']
    days = [point['day'] for point in report['curve']]
    initial = report['scenarios'][0]['initial']
    expected = list(design(report))
    if (report['focus'] or checks['attribution'] != attribution(report) or len(checks['cases']) != len(expected)):
        raise ValueError(f'D03 回测 #{index} 稳健性复核范围、数量或归因不符')
    for case, condition in zip(checks['cases'], expected, strict=True):
        if not condition.items() <= case.items():
            raise ValueError(f'D03 回测 #{index} 剔除代码、信号月或空仓窗口不符')
        period = [day for day in days if case['start'] <= day <= case['end']]
        for side in ('original','alternative'):
            path = case[side]
            label = f'#{index} {title(case)} {side}'
            for cost in ('normal','both'):
                row = path[cost]
                reconcile_totals(row, initial, len(period), label)
                values = path['paths'][cost]
                if (len(values) != len(period) or values[0] != initial or values[-1] != row['nav']
                        or any(type(value) is not int or value <= 0 for value in values)):
                    raise ValueError(f'D03 回测 {label} 复核净值路径不符')
                peak, worst = initial, 0
                for value in values:
                    peak = max(peak, value)
                    worst = max(worst, 1-value/peak)
                if worst != row['drawdown']:
                    raise ValueError(f'D03 回测 {label} 复核最大回撤不符')
            for event in path['events']:
                if event['kind'] == 'entry' and (case['kind'] == 'stock' and event['code'] == case['value']
                        or case['kind'] == 'month' and event['signal'][:7] == case['value']):
                    raise ValueError(f'D03 回测 {label} 存在被排除的首买计划')
            reconcile_path(path, period, label, counts)


def reconcile_portfolio(report, days, label, counts):
    from execution_rules import check_ticket
    from strategy_study import SCENARIOS, entry_review, reliability, statistics
    from strategy_portfolio import MAX_CODES, ORDER
    stocks = report['portfolio']
    codes = [stock['code'] for stock in stocks]
    summary = report['scenarios'][0]
    initial = summary['initial']
    if (not 1 <= len(codes) <= MAX_CODES or codes != sorted(set(codes)) or ','.join(codes) != report['focus']
            or [row['key'] for row in report['scenarios']] != [item[0] for item in SCENARIOS]
            or any(set(point['stocks']) != set(codes) for point in report['curve'])
            or any(event['code'] not in codes or event['day'] not in days for event in report['events'])
            or any(cycle['code'] not in codes for cycle in report['cycles'])):
        raise ValueError(f'D03 回测 {label} 自选标的或模拟范围异常')
    for item in stocks:
        code = item['code']
        curve, idle, reasons = [], Counter(), Counter()
        for row in report['curve']:
            stock = row['stocks'][code]
            point = dict(row, **stock)
            point['code'] = code if stock['quantity'] else ''
            plan = point['plan']
            if plan and (plan['code'] != code or plan['quantity'] and plan['blocked']):
                raise ValueError(f'D03 回测 {label} {code} 跨票计划或拦截状态错误')
            if (report['model']['version'] == '1.1' and plan and plan['quantity'] and plan['side'] == '买'
                    and (stock['phase'] != '趋势' or plan.get('defensive') and plan['reason'] != '放量突破')):
                raise ValueError(f'D03 回测 {label} {code} 趋势或防守期准入不符')
            if not point['code'] and point['day'] != days[-1] and not (plan and plan['quantity']):
                idle[point['decision']] += 1
                reasons[point['decision'].split('；')[0]] += 1
            curve.append(point)
        path = dict(selection=report['selection'],normal=item,opened=item['opened'],curve=curve,
                    cycles=[row for row in report['cycles'] if row['code']==code],
                    events=[row for row in report['events'] if row['code']==code])
        reconcile_path(path,days,label+' '+code,counts,component=True)
        try:
            review = entry_review(SimpleNamespace(**path, current=item['opened'], idle=idle))
        except ArithmeticError as error:
            raise ValueError(f'D03 回测 {label} {error}') from error
        if item['review'] != review or item['reasons'] != dict(reasons) or item['contribution'] != item['pnl']/initial:
            raise ValueError(f'D03 回测 {label} {code} 入场统计或损益贡献不符')
    cash = initial
    events = defaultdict(list)
    for event in report['events']:
        events[event['day']].append(event)
    peak = prior_nav = initial
    previous = {}
    for point in report['curve']:
        day = point['day']
        available, used = cash, 0
        auction = point['auction']
        if set(auction) != {code for code,item in previous.items() if item['quantity']} or any(
                type(value) is not int or value <= 0 for value in auction.values()):
            raise ValueError(f'D03 回测 {label} {day} 开盘估值范围不符')
        base = min(prior_nav, cash+sum(auction.values()))
        sectors = Counter()
        for code,value in auction.items():
            sectors[previous[code]['industry']] += value
        expected = sorted((code for code,item in previous.items() if item['plan'] and item['plan']['quantity']),
                          key=lambda code:(ORDER[previous[code]['plan']['kind']],-(previous[code]['score'] or 0),code))
        if expected != [row['code'] for row in events[day] if row['kind']!='adjust']:
            raise ValueError(f'D03 回测 {label} {day} 开盘清单或执行顺序不符')
        for event in events[day]:
            if event['kind']=='adjust':
                cash += event['gross']
            elif event['status']=='模拟成交':
                quantity, price = event['quantity'], event['price']
                buying = event['side']=='买'
                before = event['remaining'] + (-quantity if buying else quantity)
                code = event['code']
                plan = previous[code]['plan']
                industry = previous[code]['industry']
                peers = sectors[industry]-auction.get(code,0)
                problem = check_ticket(event['side'],quantity,price,before,available,used,base,before*price,
                                       peers+before*price,base*100<peak*85,'',minimum=board_rule(code)[2])
                if (problem or event['base']!=base or event['peers']!=peers or event['industry']!=industry
                        or event['used'] != used or event['available'] != available or event['stop'] != plan['stop']
                        or before*price != auction.get(code,0)):
                    raise ValueError(f'D03 回测 {label} {day} 组合开盘限额不符：{problem}')
                used += event['gross']
                if buying:
                    combined = before+quantity
                    risk = combined*(price-plan['stop'])+event['fee']+fee(combined*plan['stop'],'卖')
                    divisor = 2 if plan.get('defensive') else 1
                    if (price <= plan['stop'] or risk*100*divisor > base
                            or combined*price*5*divisor > base-event['fee']):
                        raise ValueError(f'D03 回测 {label} {day} 组合开盘风险超限')
                    available -= event['gross']+event['fee']
                    sectors[industry] += event['gross']
                cash += (-event['gross'] if buying else event['gross'])-event['fee']
            if cash < 0 or cash != event['cash']:
                raise ValueError(f'D03 回测 {label} {day} 组合逐笔现金不符')
        value = sum(stock['value'] for stock in point['stocks'].values())
        previous = point['stocks']
        prior_nav = cash+value
        sectors.clear()
        for stock in previous.values():
            sectors[stock['industry']] += stock['value']
        for code in sorted((code for code,item in previous.items() if item['plan'] and item['plan']['quantity'] and item['plan']['side']=='买'),
                           key=lambda code:(ORDER[previous[code]['plan']['kind']],-(previous[code]['score'] or 0),code)):
            stock = previous[code]
            plan = stock['plan']
            industry = stock['industry']
            gross = plan['quantity']*plan['high']
            existing = sectors[industry]-stock['value']+stock['quantity']*plan['high']
            if (plan['industry'] != industry or existing+gross > (prior_nav-plan['cost'])*2//5
                    or plan['quantity'] < board_rule(code)[2] or plan['quantity']%100):
                raise ValueError(f'D03 回测 {label} {day} 组合行业或手数超限')
            sectors[industry] += gross
        held = ','.join(code for code in codes if point['stocks'][code]['quantity'])
        plans = [stock['plan'] for stock in point['stocks'].values() if stock['plan'] and stock['plan']['quantity']]
        reserved = sum(plan['total'] for plan in plans if plan['side']=='买')
        turnover = sum(plan['quantity']*(plan['high'] or plan['reference']) for plan in plans)
        peak = max(peak,cash+value)
        if (point['value'] != value or point['cash'] != cash or point['nav'] != cash+value or held != point['code']
                or reserved != point['reserved'] or reserved > cash or turnover != point['turnover'] or turnover*2>point['nav']):
            raise ValueError(f'D03 回测 {label} {day} 组合现金、总市值或计划额度不符')
    profitable = [row['pnl'] for row in report['cycles']]
    if (summary['cash'] != cash or summary['best'] != max(profitable,default=0)
            or summary['max_held'] != max(sum(bool(stock['quantity']) for stock in row['stocks'].values()) for row in report['curve'])
            or summary['held'] != sum(bool(row['code']) for row in report['curve'])
            or summary['counts'] != dict(sum((Counter(row['counts']) for row in stocks),Counter()))
            or summary['skipped'] != dict(sum((Counter(row['skipped']) for row in stocks),Counter()))
            or any(summary[key] != sum(row[key] for row in stocks) for key in ('fees','pnl','realized','floating','distributions'))
            or not statistics(report['cycles']).items() <= summary.items() or summary['reliability'] != reliability(report['cycles'])):
        raise ValueError(f'D03 回测 {label} 组合期末损益或统计不符')
    counts.update(paths=1)


def reconcile_study(report, index, counts):
    groups = [('原组',report)]
    if report.get('comparison'):
        alternative = report['comparison']['result']
        if (study_sample(report) != study_sample(alternative)
                or report.get('restart',{}).get('start') != alternative.get('restart',{}).get('start')
                or bool(report.get('ranks')) != bool(alternative.get('ranks'))):
            raise ValueError(f'D03 回测 #{index} 原组、对照组的样本或成本情景不一致')
        groups.append(('对照',alternative))
    for name, group in groups:
        label = f'#{index} {name}'
        days = [point['day'] for point in group['curve']]
        if not days or days != sorted(set(days)) or days[0] != group['start'] or days[-1] != group['end']:
            raise ValueError(f'D03 回测 {label} 交易日顺序或范围错误')
        if 'portfolio' in group:
            reconcile_portfolio(group,days,label,counts)
        else:
            reconcile_path(group,days,label,counts)
        if 'paths' in group:
            reconcile_series(group,days,label)
        if 'rolling' in group or guarded_ladder(group):
            reconcile_windows(group,days,label)
        if group.get('restart'):
            tail = group['restart']
            if (tail['start'] not in days[1:-1] or tail['previous'] != days[days.index(tail['start'])-1]
                    or not tail['previous'] < tail['requested'] <= tail['start']
                    or tail['continuous'] != group['scenarios'][0]['nav']/group['paths']['normal'][days.index(tail['previous'])]-1
                    or [row['key'] for row in tail['scenarios']] != [row['key'] for row in group['scenarios']]):
                raise ValueError(f'D03 回测 {label} 重启日、成本情景或同期连续收益不符')
            remaining = days[days.index(tail['start']):]
            for row in tail['scenarios']:
                reconcile_totals(row,group['scenarios'][0]['initial'],len(remaining),label+' 重启 '+row['name'])
            reconcile_path(tail,remaining,label+' 重启',counts)
        ranks = group.get('ranks', ())
        if ranks:
            by_key = {row['key']:row for row in group['scenarios']}
            if (group['focus'] or [trial['rank'] for trial in ranks] != [1,2,3,4,5]
                    or any(any(by_key[key].get(field) != value for field,value in ranks[0][key].items())
                           for key in ('normal','both'))):
                raise ValueError(f'D03 回测 {label} 候选顺位或首选路径不符')
        for trial in ranks[1:]:
            rank_label = label+f" 第{trial['rank']}名"
            for key in ('normal','both'):
                reconcile_totals(trial[key],group['scenarios'][0]['initial'],len(days),rank_label+' '+key)
            reconcile_path(trial,days,rank_label,counts)
    if report.get('comparison',{}).get('paired_cycles'):
        from strategy_study import compare_cycles
        if compare_cycles(report,report['comparison']['result']) != report['comparison']['paired_cycles']:
            raise ValueError(f'D03 回测 #{index} 同波段比较或净值差分解不符')
    if 'resilience' in report.get('comparison',{}):
        reconcile_resilience(report, index, counts)


def check_snapshots(db, audit=None):
    import strategy_forward
    import strategy_store
    state = strategy_store.read_state(db)
    count = 0
    previous = None
    for index, kind, day, digest, raw in db.execute('SELECT id,kind,day,digest,payload FROM snapshots ORDER BY id'):
        item = json.loads(raw)
        if signature(item) != digest:
            raise ValueError(f'D02 快照 #{index} 内容与摘要不一致')
        if kind == 'study':
            check_study(item, index, day)
            if 'batch' in item:
                check_batch(db,item,index)
            if audit is not None:
                reconcile_study(item,index,audit)
        elif kind == 'forward':
            strategy_forward.validate(item, previous, day)
            if item['event'] == 'start':
                protocol = item['protocol']
                original = db.execute("SELECT digest,payload FROM snapshots WHERE kind='study' AND id=? AND id<?",
                                      (protocol['reference'],index)).fetchone()
                if not original or original[0] != protocol['digest']:
                    raise ValueError('F01 前瞻引用的研究记录不完整')
                strategy_forward.validate_reference(protocol, json.loads(original[1]))
            previous = dict(payload=item, digest=digest)
        elif kind in ('daily', 'replay') and item['snapshot']['day'] != day:
            raise ValueError(f'D02 快照 #{index} 日期不符')
        count += 1
    return state, count


def diagnose():
    results = []

    def add(code, detail, status='通过', fix=''):
        results.append((code, status, detail, fix))

    def stop(code, error, hint):
        text = str(error) if isinstance(error, ValueError) else type(error).__name__
        add(code, text[:220], '停止', hint)

    try:
        import numpy
        import openpyxl
        import strategy_desk as desk
        import strategy_store
        from strategy_data import BOARDS
        add('E01', f'Python {sys.version.split()[0]} · numpy {numpy.__version__} · openpyxl {openpyxl.__version__}')
        if sys.version_info < (3,11):
            raise ValueError('请使用 Python 3.11 或以上版本')
        for spec in desk.REGISTRY.catalog():
            desk.REGISTRY.select(spec['key'])
        add('S01', '策略接口可加载：' + '、'.join(spec['name'] for spec in desk.REGISTRY.catalog()))
    except Exception as error:
        stop('E01', error, '请使用 Python 3.11+ 并安装 requirements.txt 中的依赖；不要重建数据库。')
        return results
    free = shutil.disk_usage(market.ROOT).free
    add('E02', f'可用空间 {free / 2**30:.1f} GiB', '注意' if free < 2**30 else '通过', '至少保留 1 GiB，不要删除 WAL 文件。')
    path = market.DATA / 'strategy_desk.sqlite3'
    config = None
    current = None
    try:
        if not path.exists():
            market.guard_existing(path)
            if any((path.parent / 'backups').glob('desk-*/strategy_desk.sqlite3')):
                raise ValueError('存在旧策略台备份，原库缺失')
            config = strategy_store.default_config(desk.REGISTRY)
            add('D01', '尚无策略库，首次使用前按默认参数只读检查', '注意', '确定首次运行后打开助手。')
        else:
            with closing(maintenance.readonly(path)) as database:
                database.execute('BEGIN')
                maintenance.integrity(database)
                audit = Counter()
                current, count = check_snapshots(database,audit)
                config = current['config']
                size = len((current.get('basket') or {}).get('members', []))
                add('D01', f'策略库完整，设置修订 {current["revision"]}，旧锁定数量 {int(bool(current["pinned"]))}，自选 {size} 只')
                add('D02', f'已核验 {count} 份历史摘要与回测指纹')
                add('D03', f"逐笔对平 {audit['paths']} 条常规费用路径，{audit['fills']} 笔模拟成交、{audit['missed']} 笔未成交、"
                    f"{audit['adjustments']} 笔权益变动、{audit['cycles']} 个已平波段（含历次研究的重复记录）")
                trial = desk.strategy_forward.status(strategy_store.Store(database,desk.REGISTRY))
                if trial['active']:
                    selected = strategy_store.selection(desk.REGISTRY, trial['protocol']['selections'][0])
                    changed = desk.strategy_forward.implementation(selected) != trial['protocol']['implementation']
                    message = '规则已变，不能继续原轮' if changed else '已漏日，不允许补造' if trial['missed'] else '今日待封存' if trial['due'] else '等待收盘'
                    add('F01',f"前瞻已封存 {trial['days']} 日，下一日 {trial['next_day']} · {message}",
                        '注意' if changed or trial['missed'] or trial['due'] else '通过', '旧版记录只作审计，不自动续跑，不补造交易。')
        chosen = strategy_store.selection(desk.REGISTRY, config)
        if current and current['pinned']:
            strategy_store.selection(desk.REGISTRY, current['pinned']['config'])
        if not set(config['boards']) <= set(BOARDS):
            raise ValueError('设置中包含未知交易板')
        active = desk.REGISTRY.available(chosen.spec.key,chosen.spec.version)
        add('S02', f'{chosen.spec.name} v{chosen.spec.version} · {len(config["boards"])} 个已选交易板',
            '通过' if active else '注意', '当前设置仍是旧版，请在资金与规则中确认新版本。')
    except Exception as error:
        config = None
        stop('D03' if str(error).startswith('D03') else 'D02', error, '保留原库及 WAL，先核实策略版本与备份，不要清空历史。')
    try:
        with closing(maintenance.readonly(market.DATA / 'market.sqlite3')) as source:
            source.execute('BEGIN')
            maintenance.integrity(source)
            receipt = desk.latest(source)
            if not receipt:
                raise ValueError('尚无完成核验的收盘日')
            day = receipt['day']
            period = strategy_calendar.window(day, market.now())
            expired = period['stage'] == 'expired'
            add('M01', f'收盘 {day} · 核验 {receipt["completed"]}', '停止' if expired else '通过', period['warning'])
            add('C01', f'深交所日历 · 下一交易日 {period["session"] or "未知"}', '通过' if period['session'] else '停止',
                period['warning'] + '；行情数据 → 核验日历。')
            latest_report = source.execute('SELECT max(notice) FROM reports WHERE period<=notice AND notice<usable AND usable<=?', (day,)).fetchone()[0]
            invalid = source.execute('SELECT count(*) FROM reports WHERE period>notice OR notice>=usable OR NOT json_valid(payload)').fetchone()[0]
            bad = invalid or not latest_report or receipt['finance'] != '正常'
            add('M02', f'可用公告截至 {latest_report or "暂无"} · 异常 {invalid} 条 · 更新 {receipt["finance"][:12]}',
                '停止' if bad else '通过', '核对公告日、可用日与财报源。')
            checks = strategy_calendar.status(source, desk.market_sources.sync_locked())
            peers = [row['provider']+' '+row['status'] for row in checks['providers'] if row['kind']=='full']
            partial = checks['synced'] < checks['close_total'] or any(row['status'] != 'ok' or row['day'] != day
                                                                    for row in checks['providers'] if row['kind']=='full')
            add('M03', f"{checks['synced']}/{checks['close_total']} 只已同步，隔离 {len(checks['issues'])} 项（最多列 20） · " + ' / '.join(peers),
                '注意' if partial or not peers else '通过', '在行情数据页查明隔离原因。权限不足不等于三源核验。')
            if config:
                locked = bool(current and current['pinned'])
                data = desk.snapshot(source, config, day, locked=locked)
                metrics = data['market']
                if metrics['issues'] or not metrics.get('dual'):
                    add('M04', '；'.join(metrics['issues']) or '缺少当日双源核对记录', '停止', '等待收盘后完成多源更新。')
                elif guarded_ladder(dict(selection=config)) and metrics.get('index_ma60') is None:
                    add('M04','沪深 300 缺少连续 60 日有效收盘，禁止新增','注意','核对指数日线，保留原有退出检查。')
                else:
                    message = '已锁定，不另选股' if locked else f"技术买点 {data['counts'].get('signals',0)}，可执行 {data['counts'].get('executable',0)}"
                    failed = [check['label'] for check in data.get('opening_checks',()) if not check['passed']]
                    if failed:
                        message += '；现行规则新开仓未通过：' + '、'.join(failed)
                    add('M04', f"有效日线 {metrics['total']}，成交额估算 {metrics['estimated']}，{message}")
                indices = sum(row['close'] is not None for row in metrics['indices'])
                add('M05', f'辅助指数 {indices}/6，同日有效概念 {len(data["themes"])} 个',
                    '注意' if indices < 6 or not data['themes'] else '通过', '缺少概念仅使用行业，不用相邻日期成分代替。')
                if current and current['pinned']:
                    with closing(maintenance.readonly(path)) as history:
                        view = desk.pinned_view(source, current, day, desk.REGISTRY, history)
                    add('S03', '锁定目标行情待复核' if view['stale'] else '锁定目标可推演',
                        '注意' if view['stale'] else '通过', '复核停牌、行情冲突或插件版本。')
                if current and current.get('basket'):
                    with closing(maintenance.readonly(path)) as history:
                        view = desk.basket_view(source, strategy_store.Store(history,desk.REGISTRY),current,day,period,period['warning'])
                    add('S03',view['paused'] or f"自选组合 {len(view['stocks'])} 只，未留存计划 {len(view['missed'])} 日",
                        '注意' if view['paused'] or view['missed'] else '通过','核对行情、日历与收盘留存，缺失交易不倒补。')
    except Exception as error:
        stop('M01', error, '检查本机北京时间、收盘更新、行情库和同日快照。')
    return results


def report():
    rows = diagnose()
    errors = sum(status == '停止' for _,status,_,_ in rows)
    warnings = sum(status == '注意' for _,status,_,_ in rows)
    lines = ['波段策略台 · 离线自检 · ' + market.now().isoformat(timespec='seconds'),
             f'{errors} 项停止，{warnings} 项注意。只读数据，不测试网络或实际成交。', '']
    for code,status,detail,fix in rows:
        lines.append(f'{code} [{status}] {detail}')
        if fix and status != '通过':
            lines.append('  处理：'+fix)
    path = market.ROOT / 'output' / '策略台自检.txt'
    path.parent.mkdir(exist_ok=True)
    path.write_text('\n'.join(lines)+'\n', encoding='utf-8-sig')
    print('\n'.join(lines))
    print('报告：', path)
    return 2 if errors else 0


def check_input(root, name, digest=None):
    path = root / name
    if (not INPUT.fullmatch(name) or not path.is_file() or path.is_symlink()
            or path.resolve() != root.resolve()/name or any(Path(str(path)+suffix).exists() for suffix in ('-wal','-journal'))):
        raise ValueError('B03 回放行情文件路径或状态异常，请核对指数及概念快照')
    actual = maintenance.checksum(path)
    if (digest is not None and actual != digest) or (path.suffix in ('.sqlite3', '.json') and actual[:16] != path.stem[-16:]):
        raise ValueError(f'B03 {name} 指纹与回放行情不符')
    return actual


def backup_inputs(stage):
    root = market.ROOT/'quant_data'
    inputs = {}
    for pattern in ('index_kline.csv', 'indices/index-*.sqlite3', 'styles/topics-*.sqlite3', 'sessions/szse-*.json'):
        for path in sorted(root.glob(pattern)):
            name = path.relative_to(root).as_posix()
            inputs[name] = check_input(root, name)
            destination = stage/'quant_data'/name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path,destination)
    return inputs


def verify_files(folder):
    path = folder/'manifest.json'
    if not path.is_file() or path.is_symlink():
        raise ValueError('B01 缺少策略台备份清单')
    manifest = json.loads(path.read_text(encoding='utf8'))
    files = manifest['files']
    if not set(REQUIRED) <= set(files) or set(files) - set(REQUIRED + OPTIONAL):
        raise ValueError('B01 备份文件清单异常')
    inputs = manifest.get('inputs',{})
    if not isinstance(inputs,dict) or (folder/'quant_data').is_symlink():
        raise ValueError('B03 回放行情清单异常')
    for name, digest in inputs.items():
        check_input(folder/'quant_data', name, digest)
    for name, digest in files.items():
        path = folder/name
        if (not path.is_file() or path.is_symlink() or path.resolve().parent != folder.resolve() or maintenance.checksum(path) != digest
                or any(Path(str(path)+suffix).exists() for suffix in ('-wal','-journal'))):
            raise ValueError(f'B02 {name} 文件缺失或内容变化，不可恢复')
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1',uri=True)) as copy:
            copy.row_factory = sqlite3.Row
            copy.execute('PRAGMA trusted_schema=OFF')
            maintenance.integrity(copy)
            if name == 'strategy_desk.sqlite3':
                check_snapshots(copy, Counter())
            elif name == 'market.sqlite3':
                copy.execute('SELECT completed FROM sync LIMIT 1')
            else:
                copy.execute('SELECT as_of FROM runs LIMIT 1')


def checkpoint():
    import market_sources
    folder = market.DATA / 'backups'
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / market.now().strftime('desk-%Y%m%d-%H%M%S%f')
    with market_sources.sync_lock(), TemporaryDirectory(dir=folder, prefix='pending-desk-') as temp:
        stage = Path(temp)
        files = {}
        for name in REQUIRED+OPTIONAL:
            path = market.DATA/name
            if name in OPTIONAL and not path.exists():
                continue
            with closing(maintenance.readonly(path)) as source, closing(sqlite3.connect(stage/name)) as target:
                source.backup(target)
                target.execute('PRAGMA journal_mode=DELETE')
            files[name] = maintenance.checksum(stage/name)
        inputs = backup_inputs(stage)
        (stage/'manifest.json').write_text(encode(dict(created=market.now().isoformat(), files=files, inputs=inputs)),encoding='utf8')
        verify_files(stage)
        stage.rename(final)
    return final


def verify_backup(name=None):
    root = market.DATA / 'backups'
    choices = sorted(path.name for path in root.glob('desk-*') if re.fullmatch(r'desk-\d{8}-\d{12}', path.name))
    name = name or (choices[-1] if choices else None)
    if name not in choices or (root/name).resolve().parent != root.resolve():
        raise ValueError('B01 找不到对应的策略台备份')
    verify_files(root/name)
    return root/name
