"""Application services for the strategy desk. No account, order import or broker dependencies."""

import json
import math
import re
import threading
import time
from collections import Counter, OrderedDict, deque
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

import decision_market
import feed
import maintenance
import market
import market_sources
import strategy_calendar
import strategy_data
import strategy_forward
import strategy_health
import strategy_indices
import strategy_plugins
import strategy_portfolio
import strategy_store
import strategy_study
import strategy_topics
import style_data
from decision_market import flagged
from execution_rules import board_rule, fee
from strategy_api import TRIAL_KEY, Exposure, entry_checks, signature
from strategy_engine import Decisions, Ticket, defensive_limit, profitable_take, protected_add
from strategy_plugins import selected_wave


REGISTRY = strategy_plugins.registry()
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()
_LIVE_LOCK = threading.Lock()
_LIVE = {}


def checked_code(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:60|68|00|30|92)[0-9]{4}', value):
        raise ValueError('请输入六位沪深京 A 股代码')
    return value


def checked_codes(value, config):
    if isinstance(value, str):
        value = re.split(r'[\s,，、;；]+', value.strip()) if value.strip() else []
    if not isinstance(value, list) or not 1 <= len(value) <= strategy_portfolio.MAX_CODES:
        raise ValueError(f'请填写 1 至 {strategy_portfolio.MAX_CODES} 只股票代码，用逗号或空格分隔')
    codes = [checked_code(code) for code in value]
    if len(set(codes)) != len(codes):
        raise ValueError('股票代码重复，同一股票只保留一份仓位')
    for code in codes:
        if board_rule(code)[0] not in config['boards']:
            raise ValueError(f'{code} 未在已选交易板，请核对交易权限')
    return codes


def latest(source):
    item = source.execute('SELECT * FROM sync ORDER BY day DESC LIMIT 1').fetchone()
    if not item:
        return None
    if not market.close_time(item['day'],item['completed'],market.now()):
        raise ValueError('M01 收盘核验时间异常，请核对系统时钟和数据源')
    if not source.execute('SELECT 1 FROM calendar WHERE day=?', (item['day'],)).fetchone():
        raise ValueError('M02 收盘日不在本地交易日历中')
    return dict(item)


def refresh_calendar(source):
    receipt = latest(source)
    if not receipt:
        raise ValueError('尚无收盘核验，请先完成首次多源更新')
    with market_sources.sync_lock():
        following = strategy_calendar.next_session(receipt['day'], market.now(), refresh=True)
    return f"深交所交易日历：{receipt['day']} 后首个交易日 {following}，09:00 前锁定，09:30–09:35 核对开盘"


def file_mark(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_size, stat.st_mtime_ns


def cache_key(source, start, day, config):
    path = source.execute('PRAGMA database_list').fetchone()[2]
    if not path or source.total_changes:
        return None
    return (path, file_mark(Path(path)), file_mark(Path(path + '-wal')), start, day, signature(config),
            file_mark(market.ROOT / 'quant_data' / 'index_kline.csv'),
            tuple((item.name, file_mark(item)) for item in strategy_indices.files('', day)),
            tuple((item.name, file_mark(item)) for item in sorted(style_data.folder().glob('topics-*.sqlite3'))
                  if start <= item.name[7:17] <= day))


def _number(value):
    if value is not None and isinstance(value, (int, float)) and math.isfinite(value):
        return value
    return None


def fundamentals(source, day, stock):
    row = source.execute('''SELECT period,notice,usable,payload FROM reports WHERE code=? AND usable<=?
        AND notice<? AND period<=notice AND notice<usable AND json_valid(payload)
        ORDER BY period DESC,notice DESC,usable DESC LIMIT 1''',
                         (stock.code, day, day)).fetchone()
    values = json.loads(row['payload']) if row else {}
    result = dict(period=row['period'] if row else None, notice=row['notice'] if row else None,
                  usable=row['usable'] if row else None, eps=_number(values.get('BASIC_EPS')),
                  roe=_number(values.get('WEIGHTAVG_ROE')), growth=_number(values.get('SJLTZ')),
                  revenue=_number(values.get('YSTZ')), pe=None, pb=None)
    receipt = source.execute('SELECT completed FROM sync WHERE day=?', (day,)).fetchone()
    if receipt and market.close_time(day,receipt['completed'],market.now()):
        quote = source.execute(market.SINA_CLOSE + ' AND code=? AND snapshot.price=?',
                               (day,receipt['completed'],stock.code,stock.price)).fetchone()
        if quote:
            result.update(pe=_number(quote['pe']), pb=_number(quote['pb']))
    return result


def describe(source, decisions, choice, plan):
    stock, signal = choice.stock, choice.signal
    frame = decisions.frame
    direction = frame.directions.get(stock.industry)
    group = frame.sectors.get(stock.industry)
    values = dict(stock.values)
    series = decisions.session.rolling.block([stock.code])
    raw = series.values[:, 0]
    scale = 1.
    prices = []
    for index in range(len(raw)-1, -1, -1):
        prices.append(round(float(raw[index, 0]*scale), 2))
        if index:
            scale *= (1 - raw[index, 1] / raw[index-1, 0]) / (1 + raw[index, 2])
    result = dict(code=stock.code, name=stock.name, industry=stock.industry, board=board_rule(stock.code)[0],
                digest=signature([plan.public(), asdict(signal), stock.risks]),
                day=stock.day, price=stock.price, values=values, topics=stock.topics, risks=stock.risks,
                signal=asdict(signal), plan=plan.public(), price_cases=plan.price_cases(),
                direction=asdict(direction) if direction else None,
                relative_index=values['ret20']-frame.market['index20'] if frame.market['index20'] is not None else None,
                relative_sector=values['ret20']-group['ret20'] if group else None,
                fundamentals=fundamentals(source, stock.day, stock), prices=prices[::-1], dates=list(series.labels['time']))
    if plan.kind == 'add':
        return dict(result, opening_checks=choice.opening_evidence(plan.kind), entry_checks=[])
    if choice.opening and plan.kind in ('entry', 'wait'):
        result['opening_checks'] = [asdict(check) for check in choice.opening]
    return dict(result, entry_checks=entry_checks(decisions.strategy, result))


def _evaluate(source, start, day, config, pinned, registry):
    selected = strategy_store.selection(registry, config)
    budget = strategy_store.budget(config)
    simulation = None
    if pinned:
        simulation = strategy_study.Simulation(budget.nav, focus=pinned['code'], peak=budget.peak,
                                               cash=budget.cash, single_cycle=True)
        changes = deque(pinned.get('constraints', ()))
        published = pinned.get('published', {})
        previous = None
        limits = None
        if day == start:
            original = pinned['original']
            item = original if 'entry_checks' in original else dict(original, entry_checks=entry_checks(selected.strategy, original))
            return dict(code=pinned['code'], name=pinned['name'], day=day, since=start, config=config,
                        holding=pinned.get('holding',selected.holding),
                        item=item, original=original, closed=False, cycle=None, finished=[], events=[],
                        reason=original['plan']['reason'], plan=original['plan'], stale=False)
        expected = iter(pinned['sessions'])
    for session in strategy_data.sessions(source, start, day, selected, config['boards']):
        decisions = Decisions(session, selected)
        if simulation:
            stamp = next(expected, None)
            if session.day != stamp:
                raise strategy_study.OpeningConflict(
                    f'M06 交易所应为 {stamp or "无后续交易日"}，本地为 {session.day}，暂停推演，不顺延旧计划')
            cutoff = session.day + 'T09:30:00'
            while changes and changes[0]['at'] < cutoff:
                limits = changes.popleft()
            if limits and simulation.pending:
                held = simulation.active.quantity if simulation.active else 0
                problem = simulation.pending.buy_block(strategy_store.budget(limits), limits['boards'], held)
                if problem:
                    simulation.cancel(session.day, problem)
            if previous in published:
                validate_opening(simulation, published[previous], previous, session.day)
            simulation.open(source, session.day, require_verified=True)
            original = pinned['original']
            gap = ''
            if start < session.day < day and session.day not in published:
                gap = '开盘前没有可核验的收盘计划，补库只计估值和风险，不倒补交易'
            simulation.close(decisions, first_plan=original['plan'] if session.day == start else None,
                             first_score=original['signal']['score'] if session.day == start else None, unpublished=gap)
            previous = session.day
    if simulation and previous != day:
        raise strategy_study.OpeningConflict(f'M06 本地交易日未覆盖至 {day}，暂停推演')
    if session.day != day:
        raise ValueError('当日不是已覆盖的交易日')
    if pinned:
        item = decisions.inspect(pinned['code'])
        plan = simulation.next_plan
        description = describe(source, decisions, item, plan) if item and plan else None
        return dict(code=pinned['code'], name=pinned['name'], day=day, since=start, config=config,
                    holding=pinned.get('holding',selected.holding),
                    item=description, original=pinned['original'], closed=simulation.closed,
                    cycle=simulation.open_cycle(), finished=simulation.cycles, events=simulation.events,
                    reason=simulation.curve[-1]['decision'], plan=plan.public() if plan else None,
                    stale=simulation.curve[-1]['stale'])
    return decisions


def validate_opening(simulation, published, signal_day, day):
    if published['execution'] != day:
        raise strategy_study.OpeningConflict(f'M06 {signal_day} 计划交易日与历史交易日历冲突，暂停推演')
    plan = published['plan']
    if not plan or not plan['quantity'] or plan['blocked']:
        if simulation.pending:
            simulation.cancel(day, '留存方案无可执行股数，不倒补交易')
        return
    if not simulation.pending and simulation.events and simulation.events[-1].get('signal') == signal_day:
        return
    if not simulation.pending or Ticket.from_public(plan) != simulation.pending:
        raise strategy_study.OpeningConflict(f'M06 {signal_day} 重建计划与开盘前保存的方案不一致，暂停推演')


def evaluate(source, day, config, pinned=None, registry=None):
    start = pinned['day'] if pinned else day
    if start > day:
        raise ValueError('行情早于目标锁定日，保留原目标并暂停推演')
    key = cache_key(source, start, day, [config, pinned]) if registry is None or registry is REGISTRY else None
    with _CACHE_LOCK:
        if key and key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
        value = _evaluate(source, start, day, config, pinned, registry or REGISTRY)
        if key:
            _CACHE[key] = value
            while len(_CACHE) > 3:
                _CACHE.popitem(last=False)
        return value


def snapshot(source, config, day, registry=None, *, locked=False):
    selection = strategy_store.selection(registry or REGISTRY, config)
    config = dict(config, params=dict(selection.params))
    decisions = evaluate(source, day, config, registry=registry)
    frame = decisions.frame
    candidates, counts, excluded, sizing, reason = [], {}, {}, {}, ''
    if not locked:
        picks, reason, blocked = decisions.scan(strategy_store.budget(config))
        candidates = [describe(source, decisions, choice, plan) for choice, plan in picks]
        counts = dict(decisions.counts)
        excluded = dict(decisions.rejected.most_common())
        sizing = dict(blocked.most_common())
    groups = [dict(frame.sectors[item.industry], **asdict(item)) for item in frame.directions.values()]
    index = source.execute('''SELECT day FROM calendar WHERE day<=? ORDER BY day DESC LIMIT 40''', (day,)).fetchall()
    stamps = [item[0] for item in index][::-1]
    prices, _ = decision_market.benchmarks(source, stamps)
    receipt = source.execute('SELECT completed FROM sync WHERE day=?', (day,)).fetchone()
    return dict(day=day, config=config, market=dict(frame.market), regime=asdict(frame.environment),
                completed=receipt['completed'] if receipt else None,
                opening_checks=[asdict(check) for check in decisions.opening],
                holding=selection.holding,
                index=[[stamp, prices.get(stamp)] for stamp in stamps], groups=groups,
                themes=decisions.session.topic_rows, candidates=candidates, why=reason,
                counts=counts, excluded=excluded, sizing=sizing)


def pinned_view(source, state, day, registry, history=None):
    pinned = state['pinned']
    if not pinned:
        return None
    def paused(reason):
        return dict(code=pinned['code'], name=pinned['name'], day=day, since=pinned['day'], config=pinned['config'],
                    item=None, original=pinned['original'], closed=False, cycle=None, finished=[], events=[], plan=None,
                    stale=True, reason=reason)
    try:
        strategy_store.selection(registry, pinned['config'])
    except ValueError:
        return paused('原策略或版本不可用。未替换策略，保留原方案；可恢复插件或结束并复盘。')
    if day < pinned['day']:
        return paused('最近收盘早于锁定日期，暂停推演，请核对行情库和备份')
    if not verified_target(source, pinned['day'], pinned['code'], pinned['original']['plan']['reference']):
        return paused('锁定当日的双源核验或价格已不一致，保留原始方案，暂停推演')
    try:
        moment = market.now()
        sessions = strategy_calendar.tracked_sessions(pinned['day'], day, moment)
        first = sessions[1] if len(sessions) > 1 else strategy_calendar.next_session(pinned['day'], moment)
    except (OSError, ValueError) as error:
        return paused(f'M06 {error}，暂停推演，请核对交易所日历')
    if not first or pinned.get('execution_day', first) != first:
        return paused('M06 锁定首个交易日未核验或与交易所日历冲突，暂停推演')
    if history is not None:
        lock = history.execute("SELECT created FROM snapshots WHERE kind='pin' ORDER BY id DESC LIMIT 1").fetchone()
        if (not lock or not lock[0].endswith('+08:00')
                or not pinned['day']+'T15:30:00' <= lock[0] < first+'T09:00:00'):
            return paused('M06 无法确认首个交易日 09:00 前的锁定记录，暂停推演')
    pinned = dict(pinned, sessions=sessions)
    current_record = None
    if history is not None:
        published = strategy_store.published_plans(history, pinned, day)
        current_record = published.pop(day, None)
        if day == pinned['day'] and not current_record:
            current_record = dict(execution=first, plan=pinned['original']['plan'])
        for stamp, record in published.items():
            plan = record['plan']
            if plan and plan['quantity'] and not verified_target(source, stamp, pinned['code'], plan['reference']):
                return paused(f'M06 {stamp} 留存的跟踪计划与双源收盘不一致，暂停推演')
        pinned = dict(pinned, published=published)
    try:
        view = evaluate(source, day, pinned['config'], pinned, registry)
    except strategy_study.OpeningConflict as error:
        return paused(str(error))
    current = state['config']
    plan = view['plan']
    if not plan or not plan['quantity']:
        return view
    problem = ''
    existing = (view['cycle'] or {}).get('quantity', 0)
    ticket = Ticket.from_public(plan)
    if history is not None:
        moment = market.now()
        period = strategy_calendar.window(day, moment)
        if period['session'] and moment.isoformat() >= period['session'] + 'T09:30:00':
            if not current_record or current_record['execution'] != period['session']:
                problem = '开盘前未留存当日方案，不补发交易；已有持股请核对风险'
            elif not current_record['plan'] or current_record['plan'] != plan:
                problem = '当前重算与开盘前留存方案不符，暂停交易提示'
            elif plan['side'] == '买':
                cutoff = period['session'] + 'T09:30:00'
                limits = next((row for row in reversed(pinned.get('constraints', ())) if row['at'] < cutoff), None)
                if limits and ticket.buy_block(strategy_store.budget(limits), limits['boards'], existing):
                    problem = '开盘时资金或交易权限不足，盘中调整不补发买入计划'
    if not problem and plan['side'] == '买' and (pinned.get('constraints') or
            strategy_store.constraints(current) != strategy_store.constraints(pinned['config'])):
        problem = ticket.buy_block(strategy_store.budget(current), current['boards'], existing)
    if problem:
        checked = dict(plan, blocked=problem, quantity=0, split=0, total=0, cost=0, gross=0, risk=0, upside=None)
        return dict(view, plan=checked, reason=problem, item=dict(view['item'], plan=checked, price_cases=[]) if view['item'] else None)
    return view


def basket_view(source, store, state, day, period, warning):
    basket = state['basket']
    common = dict(day=day, token=basket['token'], since=basket['day'], model=basket['model'], members=basket['members'])
    try:
        if basket['model'] != selected_wave.MODEL:
            raise ValueError('组合原模型版本不一致，暂停推演，保留原记录')
        config = state['config']
        selected = selected_wave.selection(strategy_store.selection(store.registry, config))
        account = strategy_portfolio.Portfolio(config['nav'], [], peak=config['peak'], cash=config['cash'])
        saved = strategy_store.basket_plans(store.db, basket, day)
        current = saved.pop(day, None)
        expected = strategy_calendar.tracked_sessions(basket['day'], day, market.now())
        codes = [row['code'] for row in basket['members']]
        missed = []
        previous = None
        if len(expected) == 1:
            sessions = [evaluate(source, day, config, registry=store.registry).session]
        else:
            sessions = strategy_data.sessions(source, basket['day'], day, selected, config['boards'])
        for stamp, session in zip(expected, sessions, strict=True):
            if session.day != stamp or previous in saved and saved[previous]['execution'] != stamp:
                raise ValueError(f'M06 {stamp} 组合交易日与交易所日历冲突，不顺延计划')
            account.open(source, stamp, {}, verified=True)
            record = saved.get(stamp)
            archived = (record or {}).get('stocks', {})
            members = codes if stamp == day else list(archived)
            if not record and stamp != day:
                missed.append(stamp)
                members = [code for code, book in account.books.items() if book.active]
            if any(book.active and code not in members for code, book in account.books.items()):
                raise ValueError('组合记录缺少在持标的，不丢弃旧持仓')
            for code in members:
                account.include(code)
            decisions = selected_wave.SelectedDecisions(session, selected)
            session.stocks(members)
            plans = {code:item['plan'] for code,item in archived.items()}
            for code, plan in plans.items():
                if plan and plan['quantity'] and not verified_target(source, stamp, code, plan['reference']):
                    raise ValueError(f'M06 {stamp} {code} 原收盘计划缺少双源核验，暂停推演')
            sealed = None
            if stamp == day and period['stage'] != 'ready':
                sealed = {code for code,item in (current or {}).get('stocks',{}).items() if (item['plan'] or {}).get('quantity')}
            account.close(decisions, members=members, published=plans if stamp != day else None, sealed=sealed)
            saved_close = current if stamp == day else record
            if saved_close:
                if account.nav != saved_close['nav'] or account.cash != saved_close['cash']:
                    raise ValueError(f'M06 {stamp} 组合净值或现金与原收盘记录不符，暂停推演')
                for code, original in saved_close['stocks'].items():
                    rebuilt = account.curve[-1]['stocks'].get(code)
                    if not rebuilt and not original['quantity']:
                        continue
                    if (not rebuilt or any(original[field] != rebuilt[field] for field in ('quantity','value','stop'))
                            or original['opened'] != account.books[code].open_cycle()):
                        raise ValueError(f'M06 {stamp} {code} 持仓或保护价与原收盘记录不符，暂停推演')
            previous = stamp
        row = account.curve[-1]
        for code, stock in row['stocks'].items():
            book = account.books[code]
            stock['opened'] = book.open_cycle()
            stock['pnl'] = book.cash+stock['value']
            plan = stock['plan']
            if not plan or not plan['quantity']:
                continue
            problem = warning
            if not problem and not verified_target(source, day, code, plan['reference']):
                problem = '该股票未通过双源核验，仅观察'
            if not problem and period['stage'] != 'ready':
                earlier = (current or {}).get('stocks', {}).get(code, {}).get('plan')
                if earlier != plan or current['execution'] != period['session']:
                    problem = '09:00 前没有留存该计划，等下一收盘，不倒签'
            if problem:
                stock['plan'] = dict(plan, quantity=0, total=0, risk=0, cost=0, split=0, gross=0, upside=None, blocked=problem)
                stock['decision'] = problem
        reserved = sum(item['plan']['total'] for item in row['stocks'].values() if item['plan'] and item['plan']['side']=='买')
        return dict(common, paused='', nav=account.nav, cash=account.cash, reserve=account.reserve, reserved=reserved,
                    value=row['value'], drawdown=row['drawdown'], pnl=account.nav-account.initial, stocks=row['stocks'],
                    events=account.events, cycles=account.cycles, missed=missed)
    except (OSError, ValueError) as error:
        return dict(common, paused=str(error), stocks={}, events=[], cycles=[], missed=[])


def change_basket(source, store, args):
    state = store.read()
    config = state['config']
    selected_wave.selection(strategy_store.selection(store.registry, config))
    receipt = latest(source)
    if not receipt or args.get('day') != receipt['day'] or market_sources.sync_locked():
        raise ValueError('收盘日期已变或行情正在更新，请核验后刷新')
    day = receipt['day']
    action = args.get('action')
    basket = state.get('basket') or dict(day=day, members=[], token=state['revision']+1, model=selected_wave.MODEL)
    members = list(basket['members'])
    existing = {item['code'] for item in members}
    archive = None
    if action == 'add':
        codes = checked_codes(args.get('codes'), config)
        if existing.intersection(codes):
            raise ValueError('已在组合：' + '、'.join(sorted(existing.intersection(codes))))
        if len(existing)+len(codes) > strategy_portfolio.MAX_CODES:
            raise ValueError(f'同一组合最多 {strategy_portfolio.MAX_CODES} 只，请先移除空仓股票')
        for code in codes:
            listing = source.execute('SELECT name FROM listings WHERE day=? AND code=?', (day,code)).fetchone()
            if not listing or not listing['name'] or not source.execute('SELECT 1 FROM bars WHERE code=? AND day<=? LIMIT 1', (code,day)).fetchone():
                raise ValueError(f'{code} 不在最近上市名单或没有历史行情')
            members.append(dict(code=code, name=listing['name'], since=day))
    elif action in ('remove', 'archive') and existing and args.get('confirm') is True:
        period = strategy_calendar.window(day, market.now())
        archive = basket_view(source, store, state, day, period, period['warning'])
        if action == 'archive':
            members = []
        else:
            code = checked_code(args.get('code'))
            if code not in existing:
                raise ValueError('该股票不在自选组合')
            stock = archive['stocks'].get(code)
            if not stock or stock['quantity']:
                raise ValueError('有模拟持仓或推演暂停，不可单独移除；可整体归档并保存当时状态')
            sealed = strategy_store.basket_plans(store.db, basket, day).get(day, {}).get('stocks', {})
            if (sealed.get(code,{}).get('plan') or {}).get('quantity') and period['stage'] != 'ready':
                raise ValueError('开盘计划已封存，请在当日收盘核验后再移除')
            members = [item for item in members if item['code'] != code]
    else:
        raise ValueError('请确认要移除的股票或归档组合')
    updated = dict(basket, members=members) if members else {}
    store.update(args.get('revision'), basket=updated, archive=archive)
    return overview(source, store)


def overview(source, store, as_of=None):
    state = store.read()
    sync = latest(source)
    common = dict(state=state, strategies=store.registry.catalog(), boards=strategy_data.BOARDS, sync=sync,
                  categories=strategy_store.REVIEW_REASONS, checked=market.now().isoformat(timespec='seconds'),
                  model=selected_wave.MODEL, max_codes=strategy_portfolio.MAX_CODES)
    if not sync:
        return dict(common, snapshot=None, pinned=None, warning='尚无完整收盘，交易日 15:30 后请先多源更新')
    common['earliest'] = source.execute('SELECT min(day) FROM bars').fetchone()[0]
    day = as_of or sync['day']
    if not isinstance(day, str) or day > sync['day'] or not source.execute('SELECT 1 FROM calendar WHERE day=?', (day,)).fetchone():
        raise ValueError('请选择最近核验收盘或之前的交易日')
    result = snapshot(source, state['config'], day, store.registry, locked=bool(state['pinned'] and not as_of))
    period = None if as_of else strategy_calendar.window(day, market.now())
    warning = '历史回放，不用于盘中监测' if as_of else period['warning']
    if not warning and result['market']['issues']:
        warning = '行情数据未就绪，仅可回看：' + '；'.join(result['market']['issues'])
    if not warning and not result['market']['dual']:
        warning = '当日没有逐股双源核验留痕，只可回看；请先多源更新'
    target = None
    if not as_of:
        target = pinned_view(source, state, day, store.registry, store.db)
    payload = dict(snapshot=result, pinned=target)
    if not target and strategy_store.selection(store.registry, state['config']).spec == selected_wave.SPEC:
        payload['model'] = selected_wave.MODEL
    if not as_of and state.get('basket'):
        payload['basket'] = basket_view(source, store, state, day, period, warning)
    if period:
        payload['execution_day'] = period['session']
        payload['revision'] = state['revision']
    if warning:
        payload['read_only_reason'] = warning
    elif period and period['stage'] != 'ready' and (not target or
            period['stage'] == 'risk_only' and (target.get('plan') or {}).get('kind') != 'exit'):
        payload['read_only_reason'] = strategy_calendar.pin_warning(period)
    label = state['config']['name'] + ' · ' + (target['name'] if target else result['regime']['label'])
    if 'basket' in payload:
        label += f" · 自选 {len(payload['basket']['members'])} 只"
    index = store.save('replay' if as_of else 'daily', day, label, payload, revision=state['revision'] if 'basket' in payload else None)
    return dict({**common, **payload}, warning=warning, window=period, id=index, replay=bool(as_of))


def inspect_stock(source, store, args):
    code = checked_code(args.get('code'))
    state = store.read()
    if state['pinned']:
        raise ValueError('本轮仅跟踪锁定目标，请查看目标跟踪')
    receipt = latest(source)
    if not receipt:
        raise ValueError('尚无完整收盘，请先多源更新')
    day = receipt['day']
    config = state['config']
    decisions = evaluate(source, day, config, registry=store.registry)
    if args.get('selected') is True:
        selected = selected_wave.selection(strategy_store.selection(store.registry, config))
        decisions = selected_wave.SelectedDecisions(decisions.session, selected)
    choice, plan = decisions.follow(code, strategy_store.budget(config))
    if not choice:
        raise ValueError('当日停牌、行情被隔离，或没有连续 60 日有效日线，不能生成计划')
    if args.get('selected') is True and plan.quantity:
        book = strategy_study.Simulation(config['nav'], focus=code)
        plan = strategy_portfolio.restrict(plan, book, strategy_store.budget(config), config['cash'], 0, 0)
    return describe(source, decisions, choice, plan)


def inspect_sector(source, store, args):
    state = store.read()
    if state['pinned']:
        raise ValueError('本轮仅跟踪锁定目标，请查看目标跟踪')
    receipt = latest(source)
    industry = args.get('industry')
    if (not receipt or args.get('day') != receipt['day'] or state['revision'] != args.get('revision')
            or not isinstance(industry,str)):
        raise ValueError('行情或策略参数已变，请先刷新')
    config = state['config']
    decisions = evaluate(source,receipt['day'],config,registry=store.registry)
    if industry not in decisions.frame.directions:
        raise ValueError('找不到当前行业')
    picks,reason,_ = decisions.scan(strategy_store.budget(config), industry=industry)
    return dict(industry=industry,why=reason,day=receipt['day'],
                candidates=[describe(source,decisions,choice,plan) for choice,plan in picks])


def verified_target(source, day, code, reference):
    return decision_market.verified_close(source, day, code, reference)


def verify_tool_window(source, code, day, latest_day, bars):
    """Use the same bounded calendar window and adjustment predecessor as MarketData.series."""
    days = [row[0] for row in source.execute('SELECT day FROM calendar WHERE day<=? ORDER BY day DESC LIMIT ?',
                                             (day,bars))]
    if not days or days[0] != day:
        raise ValueError('选择的日期不是已覆盖的交易日')
    if len(days) == bars and source.execute('SELECT 1 FROM calendar WHERE day<? LIMIT 1',(days[-1],)).fetchone():
        prior = source.execute('SELECT max(day) FROM bars WHERE code=? AND day<?',(code,days[-1])).fetchone()[0]
        if prior:
            days.append(prior)
    query = '''SELECT dates.value AS stamp, b.code AS bar, s.day AS synced, s.completed,
               q.code AS quote, l.code AS listed, f.code AS issue,
               EXISTS(SELECT 1 FROM price_checks WHERE day=dates.value) AS checked,
               (b.vol>0 AND b.lo>0 AND b.op BETWEEN b.lo AND b.hi AND b.cl BETWEEN b.lo AND b.hi) AS valid
        FROM json_each(:days) dates LEFT JOIN bars b ON b.day=dates.value AND b.code=:code
        LEFT JOIN sync s ON s.day=dates.value LEFT JOIN quotes q ON q.day=dates.value AND q.code=:code
        LEFT JOIN listings l ON l.day=dates.value AND l.code=:code
        LEFT JOIN feed_issues f ON f.day=dates.value AND f.code=:code'''
    for row in source.execute(query,dict(days=json.dumps(days),code=code)):
        stamp = row['stamp']
        if stamp == latest_day or row['checked'] and (stamp == day or row['bar'] or row['quote'] or row['listed']):
            if not decision_market.verified_close(source, stamp, code, suspended=not row['bar'] and stamp != day):
                raise ValueError(f'{code} 在 {stamp} 缺少有效的双源收盘核验，暂停计算组合')
        elif row['synced'] and not market.close_time(stamp, row['completed'], market.now()):
            raise ValueError(f'M01 {stamp} 收盘核验时间异常，暂停计算组合')
        if row['issue'] or (stamp == day or row['quote']) and market.signal_issues(source, stamp, [code]):
            raise ValueError(f'{code} 在 {stamp} 行情未通过核验，暂停计算组合')
        if (stamp == day or row['bar']) and not row['valid']:
            raise ValueError(f'{code} 在 {stamp} 缺少有效日线，暂停计算组合')


def pin(source, store, args):
    state = store.read()
    sync = latest(source)
    if not sync or args.get('day') != sync['day']:
        raise ValueError('仅能锁定最近有效收盘日的目标，请刷新行情')
    def check_window():
        period = strategy_calendar.window(sync['day'], market.now())
        reason = strategy_calendar.pin_warning(period)
        if reason:
            raise ValueError(reason)
        if market_sources.sync_locked():
            raise ValueError('正在更新数据，请完成核验后再锁定')
        return period['session']
    execution_day = check_window()
    item = inspect_stock(source, store, args)
    if not verified_target(source, sync['day'], item['code'], item['price']):
        raise ValueError('未找到目标的双源核验，不能锁定')
    if item['risks'] or not item['signal']['qualified'] or item['plan']['blocked']:
        raise ValueError('当前目标未通过检查：' + ('；'.join(item['risks']) or item['plan']['blocked'] or item['signal']['reason']))
    if item['digest'] != args.get('digest'):
        raise ValueError('计划内容已变，请刷新后重新锁定')
    selected = strategy_store.selection(store.registry,state['config'])
    if not store.registry.available(selected.spec.key, selected.spec.version):
        raise ValueError('旧版策略已停用，请先在资金与规则页保存当前策略')
    target = dict(day=sync['day'], code=item['code'], name=item['name'], config=state['config'], original=item,
                  holding=selected.holding, execution_day=execution_day)
    if check_window() != execution_day:
        raise ValueError('交易所日历已变，请刷新后确认下一交易日')
    store.update(args.get('revision'), pinned=target)
    return overview(source, store)


def release(source, store, args):
    state = store.read()
    if not state['pinned'] or args.get('code') != state['pinned']['code'] or args.get('confirm') is not True:
        raise ValueError('请确认要结束的目标')
    note = args.get('note', '')
    if not isinstance(note, str) or len(note) > 500:
        raise ValueError('复盘笔记限 500 字')
    target = pinned_view(source, state, latest(source)['day'], store.registry, store.db)
    store.update(args.get('revision'), release=dict(target=target, note=note.strip(),
                 category=args.get('category',strategy_store.REVIEW_REASONS[0])))
    return overview(source, store)


def preview_quote(view, quote, moment):
    if not view or view['closed']:
        return dict(status='暂停', message='无待监测目标')
    day, code, plan = view['day'], view['code'], view['plan']
    if not feed.in_session(moment) or strategy_calendar.holiday(moment):
        return dict(status='休市', message='盘中时段自动复核，收盘计划不等于实时报价')
    period = strategy_calendar.window(day, moment)
    if period['stage'] == 'unknown':
        return dict(status='暂停', message=period['warning'])
    if period['session'] != moment.date().isoformat():
        return dict(status='过期', message='尚未核验上一交易日，暂停提示')
    if not quote or quote['code'] != code or not feed.valid_time(quote, moment):
        return dict(status='延迟', message='没有三分钟内有效报价，不提示交易')
    price = quote['price']
    stamp = datetime.fromisoformat(quote['stamp']).replace(tzinfo=market.CHINA)
    cutoff = stamp.replace(hour=11,minute=30,second=1) if stamp.hour<12 else stamp.replace(hour=15,minute=0,second=0)
    if plan and plan['kind'] in ('entry','trim','restore','add','take') and period['stage']=='locked_only':
        cutoff = min(cutoff,stamp.replace(hour=9,minute=35,second=0))
    expires = min(cutoff,stamp+timedelta(seconds=feed.MAX_AGE))
    if expires <= moment:
        return dict(status='延迟',message='报价已到有效期，等待新报价后复核')
    opening = quote.get('op') or 0
    detail = dict(stamp=quote['stamp'], price=price, source=quote.get('provider', ''),
                  prev=quote['prev'], opening=opening or None, valid_until=expires.isoformat(timespec='seconds'))
    if not plan or view['stale'] or plan['reference'] != quote['prev'] or quote['name'].startswith(('XD', 'XR', 'DR')):
        return dict(detail, status='拦截', message='前收不一致、行情缺失或可能除权，不沿用旧区间')
    hit = any(0 < point <= plan['stop'] for point in (price, opening, quote.get('lo') or 0))
    if (quote['state'] in ('S', 'D') or quote['volume'] <= 0 or not 0 < quote['lower'] < price < quote['upper']
            or flagged(quote['name'])):
        danger = '已触及保护价，' if hit and view['cycle'] else ''
        return dict(detail, status='拦截', message=danger + '停牌、风险标记、涨跌停或无有效限价；请手动核实')
    if hit and view['cycle']:
        return dict(detail, status='止损', message='盘中已触及保护价，今日不再新增；请核实可卖量和退出条件')
    if hit and plan['side'] == '买' and plan['quantity']:
        return dict(detail, status='止损', message='盘中已触及保护价，取消新增；若已买入，今日新股数受 T+1 限制')
    if plan['kind'] == 'wait' and not plan['blocked']:
        return dict(detail, status='观察', message='尚无收盘买点，计划 0 股；15:30 后核验新收盘，不按盘中价格追买')
    if plan['blocked'] or not plan['quantity']:
        return dict(detail, status='观察', message=plan['blocked'] or plan['reason'])
    quantity = plan['quantity']
    amount = quantity * price
    cost = fee(amount, plan['side'])
    total = amount + cost if plan['side']=='买' else amount - cost
    estimate = dict(detail, quantity=quantity, cost=cost, total=total)
    if plan['kind'] == 'exit':
        return dict(estimate, status='退出', message=f"{plan['reason']} · {quantity} 股现价净回款约 {total/100:,.2f} 元，先核对可卖量")
    if period['stage'] == 'risk_only':
        return dict(detail, status='观察', message=strategy_calendar.pin_warning(period))
    if not plan['low'] <= price <= plan['high']:
        return dict(detail, status='等待', message='现价不在计划区间，不追价、不补跌')
    if not plan['low'] <= opening <= plan['high'] or not quote['lower'] < opening < quote['upper']:
        return dict(detail, status='观察', message='开盘越界、触及涨跌停或不可核，不把盘中回到区间算作开盘成交')
    if plan['kind'] in ('add','take'):
        cycle = view.get('cycle') or {}
        try:
            held = Exposure(**{key:cycle[key] for key in Exposure.__dataclass_fields__ if key in cycle})
        except TypeError:
            return dict(detail, status='拦截', message='持仓依据不完整，暂停加仓和分批止盈')
        if not isinstance(held.since,str) or not held.since or held.since >= period['session'] or cycle.get('forced'):
            return dict(detail, status='拦截', message='可卖日期未到或已有退出信号，不再加仓或止盈')
        minimum = board_rule(code)[2]
        if quantity < minimum or quantity % 100:
            return dict(detail, status='拦截', message='股数不符合最低申报或整手限制，暂停加仓和分批止盈')
        if plan['kind'] == 'add':
            gap = plan.get('gap_buffer',0)
            if (plan.get('defensive') or view.get('config',{}).get('version') == '3.0' and not gap
                    or not all(protected_add(held,quantity,level,plan['stop'],1,gap) for level in (opening,price))):
                return dict(detail, status='拦截', message='浮盈、数量或跳空后全仓保护不足，暂停加仓')
        elif (held.quantity - quantity < minimum
                or not all(profitable_take(held,quantity,level,1) for level in (opening,price))):
            return dict(detail, status='拦截', message='未覆盖含费成本或底仓不足，不分批止盈')
    if plan['side'] == '买':
        combined = quantity + (view['cycle'] or {}).get('quantity', 0)
        highest = max(price,opening)
        maximum_cost = fee(highest*quantity,'买')
        exit_cost = fee(combined*plan['stop'], '卖')
        maximum_risk = combined*(highest-plan['stop']) + maximum_cost + exit_cost
        if plan.get('defensive') and not defensive_limit(view.get('config',{}).get('nav',0), highest, quantity, maximum_cost, maximum_risk):
            return dict(detail, status='拦截', message='超过防守期仓位或风险限额，暂停新增')
        if maximum_risk > plan['risk'] or highest*quantity+maximum_cost > plan['total']:
            return dict(detail, status='拦截', message='开盘或现价试算超出已锁定金额或止损预算，暂停新增')
        risk = combined*(price-plan['stop']) + cost + exit_cost
        return dict(estimate, status='买入区间', risk=risk,
                    message=f"{plan['reason']} · {quantity} 股现价含费约 {total/100:,.2f} 元，合计保护价风险约 {risk/100:,.2f} 元；核对资金，不重复买入")
    return dict(estimate, status='减仓区间',
                message=f"{plan['reason']} · {quantity} 股现价净回款约 {total/100:,.2f} 元；先核对可卖量，不重复减仓")


def live_quotes(codes):
    with _LIVE_LOCK:
        due = [code for code in codes if code not in _LIVE or time.monotonic()-_LIVE[code][0] >= feed.WATCH_INTERVAL]
        if due:
            quotes = market.quotes(due, include_index=False)
            stamp = time.monotonic()
            for code in due:
                _LIVE[code] = (stamp, quotes.get(code))
        return {code:_LIVE[code][1] for code in codes}


def watch_basket(source, store, state, moment):
    basket = state['basket']
    common = dict(revision=state['revision'], token=basket['token'], stocks={})
    if not feed.in_session(moment) or strategy_calendar.holiday(moment):
        return dict(common, status='休市', message='交易时段逐票复核；收盘方案不是实时报价')
    receipt = latest(source)
    if not receipt or basket['model'] != selected_wave.MODEL:
        return dict(common, status='暂停', message='未核验收盘或模型已变化，请刷新组合')
    day = receipt['day']
    period = strategy_calendar.window(day, moment)
    if period['warning'] or period['session'] != moment.date().isoformat():
        return dict(common, status='暂停', message=period['warning'] or '尚未核验上一交易日')
    record = strategy_store.basket_plans(store.db, basket, day, current_only=True).get(day)
    if not record or record['execution'] != period['session']:
        return dict(common, status='仅观察', message='09:00 前未留存组合计划，不补发交易提示')
    codes = [row['code'] for row in basket['members'] if row['code'] in record['stocks']]
    quotes = live_quotes(codes)
    now = market.now()
    for code in codes:
        stock = record['stocks'][code]
        plan = stock['plan']
        if not plan or not verified_target(source, day, code, plan['reference']):
            result = dict(status='暂停', message='前收或双源核验缺失，不沿用旧区间')
        else:
            view = dict(day=day, code=code, closed=False, plan=plan, cycle=stock['opened'], stale=stock['stale'],
                        config=dict(state['config'],nav=record['nav']))
            result = preview_quote(view, quotes.get(code), now)
            if result['status']=='买入区间' and receipt.get('finance') != '正常':
                result = dict(status='暂停', message='公告尚未核验，不新增风险')
            elif result.get('quantity'):
                result = dict(result, status='退出复核' if plan['kind']=='exit' else '区间内',
                              message=f"{plan['reason']} · 仅核对价格，开盘组合限额和成交以收盘推演为准")
        common['stocks'][code] = dict(result, code=code)
    latest_revision = store.read()['revision']
    if latest_revision != state['revision']:
        return dict(revision=latest_revision, stocks={}, status='暂停', message='组合已变，请刷新')
    return dict(common, status='盘中复核', message='仅复核事先留存的区间与保护价，不代表实际成交。',signal_day=day)


def watch(source, store):
    state = store.read()
    now = market.now()
    if state.get('basket'):
        return watch_basket(source, store, state, now)
    target = state['pinned']
    if not target:
        return dict(status='暂停', message='无待监测目标')
    if not feed.in_session(now) or strategy_calendar.holiday(now):
        return dict(status='休市', message='盘中时段自动复核，收盘计划不等于实时报价')
    receipt = latest(source)
    if not receipt:
        return dict(status='暂停', message='行情未核验，暂停交易提示')
    day = receipt['day']
    view = pinned_view(source, state, day, store.registry, store.db)
    if view['stale']:
        return dict(status='暂停', message=view['reason'] or '收盘不完整，请核实目标行情')
    if view['closed'] or strategy_calendar.window(day, now)['session'] != now.date().isoformat():
        return preview_quote(view, None, now)
    code = target['code']
    if not view['plan'] or not verified_target(source, day, code, view['plan']['reference']):
        return dict(status='暂停', message='目标上一交易日未通过双源核验，暂停交易提示')
    quote = live_quotes([code])[code]
    result = preview_quote(view, quote, market.now())
    revision = store.read()['revision']
    if revision != state['revision']:
        return dict(status='暂停', message='锁定目标或风控参数已变，请刷新后重新复核', revision=revision)
    if result['status'] == '买入区间' and receipt.get('finance') != '正常':
        return dict(status='拦截', message='公告数据尚未通过核验，暂停新增风险')
    if result.get('quantity') and view['plan']['side'] == '卖':
        if result['price'] * result['quantity'] * 2 > state['config']['nav']:
            return dict(status='拦截', message='现价卖出金额超过当前净值 50%，先核实可卖量及换手限制')
    return dict(result, code=code, revision=state['revision'],signal_day=day)


def study(source, store, args, progress=None):
    state = store.read()
    config = state['config']
    if type(args.get('revision')) is not int or state['revision'] != args.get('revision'):
        raise ValueError('策略选项已变化，请刷新再运行')
    sync = latest(source)
    start, end = args.get('start'), args.get('end')
    if not sync or not isinstance(end, str) or end > sync['day']:
        raise ValueError('结束日期不能晚于最近核验收盘')
    first = source.execute('SELECT min(day) FROM bars').fetchone()[0]
    if not isinstance(start, str) or not first or start < first:
        raise ValueError(f'本地全 A 日线最早为 {first}，另需预热 60 个交易日')
    initial = strategy_store.amount(args.get('initial'))
    if initial <= 0:
        raise ValueError('模拟本金须大于零')
    saved = strategy_store.selection(store.registry, config)
    if not store.registry.available(saved.spec.key, saved.spec.version):
        raise ValueError('旧版策略已停用，请先在资金与规则页保存当前策略')
    if not saved.spec.options and any(args.get(key) for key in ('compare','trial','rank_test','restart','resilience')):
        raise ValueError('当前策略为固定规则，仅需日期、本金和股票代码')
    if not saved.spec.options:
        if 'codes' in args and args.get('code'):
            raise ValueError('请只填写一组股票代码')
        codes = checked_codes(args.get('codes', args.get('code')), config)
        strategy_data.trading_days(source, start, end)
        for code in codes:
            if not source.execute('SELECT 1 FROM bars WHERE code=? AND day BETWEEN ? AND ? AND vol>0 AND cl>0 LIMIT 1',
                                  (code, start, end)).fetchone():
                raise ValueError(f'{code} 在该区间没有有效行情，请核对代码和日期')
        result = strategy_portfolio.run(source, saved, start, end, initial, config['boards'], codes, progress)
        strategy_health.reconcile_study(result, '待保存', Counter())
        label = f"{result['model']['name']} v{result['model']['version']} · {result['focus']} · {result['start']} 至 {result['end']}"
        index = store.save('study', result['end'], label, result, revision=state['revision'])
        return dict(result, id=index)
    focus = checked_code(args['code']) if args.get('code') else ''
    if focus and (board_rule(focus)[0] not in config['boards'] or not source.execute(
            'SELECT 1 FROM bars WHERE code=? AND day BETWEEN ? AND ? LIMIT 1', (focus, start, end)).fetchone()):
        raise ValueError('指定代码未在已选交易板或区间无有效行情')
    trial = args.get('trial', {})
    if not isinstance(trial, dict):
        raise ValueError('试验参数必须是当前策略注册的参数键值对')
    selected = store.registry.select(saved.spec.key, {**saved.params, **trial}) if trial else saved
    toggle = args.get('compare')
    restart = None if args.get('restart') == '' else args.get('restart')
    batch = toggle == '*'
    resilience = args.get('resilience', False)
    if type(resilience) is not bool or resilience and (focus or batch or not toggle):
        raise ValueError('稳健性复核需要全市场选一，请清空股票代码并选择一个开关或日常与试验组合')
    notify = progress
    if resilience and progress:
        def notify(step, total, day):
            progress(step, 2*total, day)
    if batch:
        alternatives, skipped = store.registry.variations(selected)
        result, pairs = strategy_study.run_set(source,selected,start,end,initial,config['boards'],focus,progress,
            comparisons=alternatives,restart=restart,rank_test=args.get('rank_test',False))
    elif toggle == TRIAL_KEY:
        result = strategy_study.run(source, saved, start, end, initial, config['boards'], focus, notify,
                                    trial=selected, restart=restart, rank_test=args.get('rank_test',False))
    else:
        other = None if toggle in (None, '') else store.registry.toggle(selected, toggle)
        result = strategy_study.run(source, selected, start, end, initial, config['boards'], focus, notify,
                                    comparison=other, restart=restart, rank_test=args.get('rank_test',False))
    if resilience:
        import strategy_resilience
        selections = (saved, selected) if toggle == TRIAL_KEY else (selected, other)
        result['comparison']['resilience'] = strategy_resilience.run(source, result, selections, progress)
        result.pop('fingerprint')
        result['fingerprint'] = signature(result)
    label = f"{config['name']} · {focus or '全市场选一'} · {result['start']} 至 {result['end']}"
    if selected.params != saved.params and toggle != TRIAL_KEY:
        label += ' · 试验参数'
    if result.get('comparison'):
        label += ' · 对照：' + result['comparison']['label']
    if restart:
        label += ' · 重启：' + result['restart']['start']
    if result.get('ranks'):
        label += ' · 候选顺位 1–5'
    if resilience:
        label += ' · 稳健性复核'
        if toggle == TRIAL_KEY:
            label += ' · ' + '、'.join(item['label'] for item in result['comparison']['changes'])
    if batch:
        return store.save_batch(state['revision'],label,result,pairs,skipped)
    index = store.save('study', result['end'], label, result, revision=state['revision'])
    return dict(result, id=index)


def handle(action, args, source, store):
    if action == 'forward-status':
        return strategy_forward.status(store)
    if action == 'forward-end':
        return strategy_forward.end(store, args)
    if action in ('forward-start','forward-capture'):
        if market_sources.sync_locked():
            raise ValueError('正在核验行情，完成后再操作前瞻对照')
        receipt = latest(source)
        if action == 'forward-start':
            if not receipt or not source.execute(decision_market.DUAL_CHECK+' LIMIT 1',
                                                 (receipt['day'],receipt['completed'])).fetchone():
                raise ValueError('F01 未确认当期双源行情，请核验后再登记')
            return strategy_forward.start(store, receipt, args)
        message = strategy_forward.capture(source, store, receipt)
        return dict(strategy_forward.status(store), message=message or '尚未登记前瞻对照')
    if action == 'overview':
        return overview(source, store)
    if action == 'replay':
        if not args.get('day'):
            raise ValueError('请选择要重算的交易日')
        return overview(source, store, args['day'])
    if action == 'inspect':
        return inspect_stock(source, store, args)
    if action == 'sector':
        return inspect_sector(source,store,args)
    if action == 'configure':
        config = strategy_store.configure(store.registry, args)
        store.update(args.get('revision'), config=config)
        return overview(source, store)
    if action == 'basket':
        return change_basket(source, store, args)
    if action == 'pin':
        return pin(source, store, args)
    if action == 'release':
        return release(source, store, args)
    if action == 'watch':
        return watch(source, store)
    if action == 'history':
        if args.get('scope') not in (None, 'current'):
            raise ValueError('历史范围无效')
        return store.history(args.get('before'), args.get('kind'), 'current')
    if action == 'record':
        return store.get(args.get('id'), current=True)
    if action in ('study-review','export-review','resilience-review','export-resilience'):
        import strategy_resilience
        import strategy_review
        module = strategy_resilience if 'resilience' in action else strategy_review
        data = module.review(store,args.get('id'))
        if not action.startswith('export-'):
            return data
        if args.get('digest') != data['digest']:
            raise ValueError('历史对照范围已经变化，请重新查看后导出')
        if module is strategy_resilience:
            import strategy_report
            return strategy_report.export_resilience(data,market.ROOT/'output')
        return strategy_review.export(data,market.ROOT/'output')
    if action == 'options':
        return dict(state=store.read(), strategies=store.registry.catalog(), boards=strategy_data.BOARDS)
    if action == 'export':
        import strategy_report
        return strategy_report.export(store.get(args.get('id'), current=True), market.ROOT / 'output')
    raise ValueError('不支持的操作')


def save_close():
    import strategy_report
    with closing(maintenance.readonly(market.DATA/'market.sqlite3')) as reader, strategy_store.connect(REGISTRY) as store:
        reader.execute('BEGIN')
        saved = overview(reader, store)
        if not saved.get('id') or saved.get('warning'):
            return '；决策未发布：' + (saved.get('warning') or '没有可用的收盘记录')
        message = f"；收盘决策快照 #{saved['id']}"
        record = store.get(saved['id'])
    try:
        path = strategy_report.export(record, market.ROOT/'output')['file']
        return message + '；已导出 ' + Path(path).name
    except Exception as error:
        maintenance.record('daily-export', error)
        return message + '；Excel 未导出，请在历史复盘重新导出'


def sync(source, kind):
    message = feed.run(source, kind)
    if kind != 'full':
        return message
    try:
        message += '；' + refresh_calendar(source)
    except Exception as error:
        maintenance.record('calendar-sync', error)
        message += '；交易所日历未确认，请运行 calendar 重试'
    try:
        from rdagent import replay
        message += replay.after_close(source)
    except Exception as error:
        maintenance.record('close-archive', error)
        message += '；研究快照封存失败，请查维修手册'
    try:
        day = latest(source)['day']
        with market_sources.sync_lock():
            message += '；' + strategy_indices.collect(source, day)
    except Exception as error:
        maintenance.record('index-sync', error)
        message += '；辅助指数核对失败，缺失时只使用沪深300和全 A 宽度'
    try:
        day = latest(source)['day']
        with market_sources.sync_lock():
            message += '；' + strategy_topics.import_today(source, day)
    except Exception as error:
        maintenance.record('topic-sync', error)
        message += '；概念快照未导入'
    try:
        message += save_close()
    except Exception as error:
        maintenance.record('daily-snapshot', error)
        message += '；决策未保存，请打开策略台查看原因'
    return message
