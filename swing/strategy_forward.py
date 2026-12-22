"""Opt-in paired paper trials. Only the verified close of the scheduled day may advance a trial."""

import inspect
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import decision_market
import execution_rules
import market
import strategy_api
import strategy_calendar
import strategy_data
import strategy_engine
import strategy_indices
import strategy_native
import strategy_store
import strategy_study
import strategy_topics
import style_data
from strategy_api import TRIAL_KEY, Exposure, signature
from strategy_engine import Decisions, Ticket


SAVED = ('nav', 'cash', 'peak', 'last', 'fees', 'distributions', 'days', 'held', 'stale', 'attempts',
         'estimated_limits', 'forced', 'current', 'last_trim_day', 'origin', 'quality')
COUNTERS = ('fill_counts', 'blocks', 'idle')


def implementation(selection):
    files = (decision_market, market, execution_rules, strategy_api, strategy_calendar, strategy_data, strategy_engine,
             strategy_indices, strategy_native, strategy_study, strategy_topics, style_data, type(selection.strategy))
    return signature([Path(inspect.getfile(module)).read_text(encoding='utf8') for module in files]
                     + [Path(__file__).read_text(encoding='utf8')])


def latest(store):
    row = store.db.execute("SELECT max(id) FROM snapshots WHERE kind='forward'").fetchone()
    return store.get(row[0]) if row[0] else None


def active(record):
    return bool(record and record['payload']['event'] != 'end')


def append(store, previous, payload, label, revision=None):
    with store.db:
        store.db.execute('BEGIN IMMEDIATE')
        last = latest(store)
        if (last or {}).get('id') != (previous or {}).get('id'):
            raise ValueError('F01 另一窗口已推进前瞻对照，请刷新')
        if revision is not None and store.read()['revision'] != revision:
            raise ValueError('F01 设置已变化，请重新确认')
        moment = market.now()
        data = dict(payload, parent=last['digest'] if last else '', sealed=moment.isoformat(timespec='seconds'))
        day = moment.date().isoformat()
        validate(data, last, day)
        return store._insert('forward', day, label, data)


def validate(data, previous, day):
    moment = datetime.fromisoformat(data['sealed'])
    if (moment.utcoffset() != market.CHINA.utcoffset(None) or moment.date().isoformat() != day
            or moment > market.now() or data['parent'] != (previous['digest'] if previous else '')
            or previous and data['sealed'] < previous['payload']['sealed']):
        raise ValueError('F01 前瞻对照的时间或上次封存摘要不一致')
    event = data['event']
    if event == 'start':
        if (active(previous) or data['next_day'] != data['protocol']['start']
                or data['sealed'] >= data['next_day']+'T09:00:00' or data['days'] != 0):
            raise ValueError('F01 须在首日 09:00 之前登记，不允许同时开启两轮')
        return
    if not active(previous) or data['protocol'] != previous['payload']['protocol']:
        raise ValueError('F01 前瞻起点或策略不一致')
    prior = previous['payload']
    if event == 'end':
        if data['next_day'] is not None or any(data.get(key) != prior.get(key) for key in ('days','day','groups','completed')):
            raise ValueError('F01 结束记录与此前封存内容不一致')
        return
    if (event != 'close' or data['days'] != prior['days']+1 or not day == prior['next_day'] == data['day']
            or not day+'T15:30:00' <= data['completed'] <= data['sealed'] or data['next_day'] <= day
            or len(data['groups']) != 2):
        raise ValueError('F01 前瞻对照只能按交易日逐日封存当日收盘，不允许事后补造')


def status(store):
    record = latest(store)
    if not record:
        return dict(active=False)
    data = record['payload']
    enabled = active(record)
    moment = market.now()
    today = moment.date().isoformat()
    expected = data['next_day']
    missed = enabled and today > expected
    return dict(active=enabled, id=record['id'], protocol=data['protocol'], days=data['days'],
                day=data.get('day'), next_day=expected, groups=data.get('groups', []), sealed=data['sealed'],
                index_close=data.get('index_close'), index_ma20=data.get('index_ma20'),
                missed=missed, due=enabled and today == expected and moment.strftime('%H:%M') >= '15:30')


def reference_fields(report):
    paired = report['comparison']
    details = ('changes',) if paired['key'] == TRIAL_KEY else ('original', 'changed')
    return dict(initial=report['scenarios'][0]['initial'], boards=report['boards'], focus=report['focus'],
                selections=[report['selection'], paired['result']['selection']],
                **{key:paired[key] for key in ('label','key',*details)})


def validate_reference(protocol, report):
    if not report.get('comparison'):
        raise ValueError('F01 所引回测缺少对照组')
    expected = reference_fields(report)
    if signature({key:protocol.get(key) for key in expected}) != signature(expected):
        raise ValueError('F01 前瞻参数、样本范围或本金与所引回测不符')


def start(store, receipt, args):
    last = latest(store)
    if active(last) or args.get('confirm') is not True:
        raise ValueError('F01 请先结束已有对照，确认后再登记')
    state = store.read()
    if type(args.get('revision')) is not int or args['revision'] != state['revision']:
        raise ValueError('策略设置已变，请刷新后确认')
    record = store.get(args.get('id'))
    report = record['payload']
    if record['kind'] != 'study' or not report.get('comparison'):
        raise ValueError('请选择一份带单项开关或日常与试验组合对照的回测')
    from strategy_health import check_study, reconcile_study
    check_study(report, record['id'], record['day'])
    paired = report['comparison']
    chosen = strategy_store.selection(store.registry, state['config'])
    if (chosen.info() != report['selection']
            or report['scenarios'][0]['initial'] != paired['result']['scenarios'][0]['initial']
            or state['config']['boards'] != report['boards'] or not receipt or report['end'] > receipt['day']):
        raise ValueError('F01 当前策略、交易板或数据日期与研究记录不符，请重跑对照后再登记')
    if paired['key'] == TRIAL_KEY:
        strategy_store.trial_selection(store.registry, chosen, paired)
        reconcile_study(report, record['id'], Counter())
    else:
        other = store.registry.toggle(chosen, paired['key'])
        if (other.info() != paired['result']['selection'] or paired['original'] is not chosen.params[paired['key']]
                or paired['changed'] is not other.params[paired['key']]):
            raise ValueError('F01 当前策略开关与对照记录不符')
    window = strategy_calendar.window(receipt['day'], market.now())
    if window['stage'] != 'ready' or window['session'] != args.get('session') or receipt['finance'] != '正常':
        raise ValueError('F01 需在核验收盘后、下一交易日 09:00 前确认首日及公告状态')
    protocol = dict(reference_fields(report), start=window['session'], reference=record['id'],
                    digest=record['digest'], implementation=implementation(chosen))
    append(store, last, dict(event='start', protocol=protocol, next_day=window['session'], days=0),
           '登记前瞻 · '+protocol['label'], state['revision'])
    return status(store)


def end(store, args):
    last = latest(store)
    if not active(last) or args.get('confirm') is not True or type(args.get('id')) is not int or args['id'] != last['id']:
        raise ValueError('F01 对照状态已变，请确认当前记录后再结束')
    data = last['payload']
    append(store, last, dict(data,event='end',next_day=None), '结束前瞻 · '+data['protocol']['label'])
    return status(store)


def restore(protocol, scenario, history):
    key, _, multiplier, slip = scenario
    simulation = strategy_study.Simulation(protocol['initial'], multiplier, slip, protocol['focus'])
    if not history:
        return simulation
    saved = history[-1]['paths'][key]
    for name in SAVED:
        setattr(simulation, name, saved[name])
    for name in COUNTERS:
        setattr(simulation, name, Counter(saved[name]))
    simulation.active = Exposure(**saved['active']) if saved['active'] else None
    simulation.pending = Ticket.from_public(saved['pending']) if saved['pending'] else None
    for group in history:
        step = group['paths'][key]
        simulation.events.extend(step['events'])
        simulation.cycles.extend(step['cycles'])
        simulation.curve.append(step['point'])
    if simulation.days != len(simulation.curve) or simulation.cash != saved['point']['cash']:
        raise ValueError('F01 前瞻路径的现金或天数不符，停止模拟')
    simulation.summary()
    return simulation


def advance(source, simulation, decisions):
    fills = len(simulation.events)
    cycles = len(simulation.cycles)
    prior_idle = simulation.idle.copy()
    simulation.open(source, decisions.frame.day, require_verified=True)
    simulation.close(decisions)
    state = {name:getattr(simulation, name) for name in SAVED}
    state.update({name:dict(getattr(simulation, name)) for name in COUNTERS})
    simulation.idle = prior_idle
    return dict(state, active=asdict(simulation.active) if simulation.active else None,
                pending=asdict(simulation.pending) if simulation.pending else None, point=simulation.curve[-1],
                events=simulation.events[fills:], cycles=simulation.cycles[cycles:])


def history(store, last):
    records = []
    current = last
    while current['payload']['event'] == 'close':
        records.append(current['payload'])
        row = store.db.execute("SELECT id FROM snapshots WHERE kind='forward' AND digest=? AND id<?",
                               (current['payload']['parent'],current['id'])).fetchone()
        if not row:
            raise ValueError('F01 前瞻收盘链条不完整')
        prior = store.get(row[0])
        validate(current['payload'], prior, current['day'])
        current = prior
    if current['payload']['event'] != 'start' or last['payload']['days'] != len(records):
        raise ValueError('F01 缺少前瞻起点')
    return records[::-1]


def capture(source, store, receipt):
    last = latest(store)
    if not active(last):
        return ''
    prior = last['payload']
    protocol = prior['protocol']
    now = market.now()
    day = now.date().isoformat()
    if day < prior['next_day']:
        return '前瞻已封存，等待 '+prior['next_day'] if prior['days'] else '前瞻等待 '+prior['next_day']
    if day > prior['next_day']:
        raise ValueError('F01 未按时封存 '+prior['next_day']+'，保留原样本，结束对照后另起一轮')
    if not receipt or receipt['day'] != day or receipt['finance'] != '正常' or now.strftime('%H:%M') < '15:30':
        raise ValueError('F01 当日收盘与公告尚未核验，请在当日完成更新后重试')
    window = strategy_calendar.window(day, now)
    if window['stage'] != 'ready':
        raise ValueError('F01 下一交易日日历未确认，不能封存前瞻')
    selections = [strategy_store.selection(store.registry, config) for config in protocol['selections']]
    if ([selected.info() for selected in selections] != protocol['selections']
            or implementation(selections[0]) != protocol['implementation']):
        raise ValueError('F01 冻结后的策略或引擎发生变化，不用新代码续算旧样本')
    past = history(store, last)
    sessions = next(strategy_data.session_sets(source, day, day, selections, protocol['boards']))
    groups = []
    for index,(session,selected) in enumerate(zip(sessions, selections, strict=True)):
        metrics = session.frame.market
        if session.day != day or not metrics.get('dual') or metrics['issues']:
            raise ValueError('F01 当日全市场或双源核验不完整，暂停前瞻')
        service = Decisions(session, selected)
        previous = [record['groups'][index] for record in past]
        paths = {}
        simulations = {}
        for scenario in strategy_study.SCENARIOS:
            simulation = restore(protocol, scenario, previous)
            key = scenario[0]
            paths[key] = advance(source, simulation, service)
            simulations[key] = simulation
        normal = simulations['normal']
        picks = []
        if not protocol['focus'] and not normal.active and session.frame.environment.allow and not normal.budget.stopped:
            ranked, _, _ = service.scan(normal.budget)
            picks = [dict(code=plan.code, name=plan.name, score=choice.signal.score, reason=plan.blocked or plan.reason,
                          quantity=plan.quantity) for choice,plan in ranked]
        groups.append(dict(paths=paths, scenarios=strategy_study.scenario_results(simulations), candidates=picks))
    data = dict(event='close', day=day, protocol=protocol, completed=receipt['completed'], days=prior['days']+1,
                next_day=window['session'], groups=groups, index_close=metrics.get('index_close'), index_ma20=metrics.get('index_ma20'))
    number = append(store, last, data, '前瞻第 '+str(data['days'])+' 日 · '+protocol['label'])
    return f'前瞻第 {data["days"]} 日已封存 #{number}，下一交易日 {window["session"]}'
