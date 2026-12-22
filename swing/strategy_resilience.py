"""Paired, retrospective entry and start-date checks for full-market studies."""

from collections import Counter
from statistics import median

import strategy_study as study
from strategy_api import signature
from strategy_engine import Decisions, SharedScan


WINDOW = 60


class NoEntries(Decisions):
    def scan(self, budget, limit=5, industry=None):
        return [], '本月暂停首买信号', Counter()


class Reselect(Decisions):
    def __init__(self, session, selection, excluded):
        super().__init__(session, selection)
        self.excluded = excluded

    def ranked(self):
        return [choice for choice in super().ranked() if choice.stock.code != self.excluded]


def design(report):
    days = [point['day'] for point in report['curve']]
    alternative = report['comparison']['result']
    winner = max(alternative['cycles'], key=lambda item: item['pnl'], default=None)
    if winner and winner['pnl'] > 0:
        yield dict(kind='stock', value=winner['code'], start=days[0], end=days[-1])
    starts = {}
    for index, day in enumerate(days[:-1]):
        starts.setdefault(day[:7], index)
    for month in starts:
        yield dict(kind='month', value=month, start=days[0], end=days[-1])
    for month, index in starts.items():
        if index + WINDOW <= len(days):
            yield dict(kind='window', value=month, start=days[index], end=days[index+WINDOW-1])


def account(initial):
    return {key: study.Simulation(initial, multiplier, slip)
            for key, _, multiplier, slip in study.SCENARIOS if key in ('normal', 'both')}


def summarize(group):
    normal = group['normal']
    return dict(normal=normal.summary(), both=group['both'].summary(), events=normal.events,
                cycles=normal.cycles, opened=normal.open_cycle(),
                paths={key: [point['nav'] for point in simulation.curve] for key, simulation in group.items()})


def attribution(report):
    from strategy_review import entry_changes
    return [dict(label=row['label'], count=len(row['items']), delta=row['delta'])
            for row in entry_changes(report, report['comparison']['result'])]


def run(source, report, selections, progress=None):
    start, end = report['requested']
    days = [point['day'] for point in report['curve']]
    initial = report['scenarios'][0]['initial']
    cases = list(design(report))
    portfolios = [[account(initial) for _ in selections] for _ in cases]
    controls = [account(initial) for _ in selections]
    groups = study.session_sets(source, start, end, selections, report['boards'])
    for step, (day, sessions) in enumerate(zip(days, groups, strict=True), 1):
        for index, (session, selection) in enumerate(zip(sessions, selections, strict=True)):
            if session.day != day:
                raise ValueError('复核交易日与原回测不一致，未保存')
            regular = SharedScan(session, selection)
            paused = NoEntries(session, selection)
            for simulation in controls[index].values():
                simulation.open(source, day)
                simulation.close(regular, last_day=day == days[-1])
            for case, accounts in zip(cases, portfolios, strict=True):
                if not case['start'] <= day <= case['end']:
                    continue
                if case['kind'] == 'stock':
                    decisions = Reselect(session, selection, case['value'])
                elif case['kind'] == 'month' and day[:7] == case['value']:
                    decisions = paused
                else:
                    decisions = regular
                for simulation in accounts[index].values():
                    simulation.open(source, day)
                    simulation.close(decisions, last_day=day == case['end'])
        if progress:
            progress(len(days)+step, 2*len(days), day)
    for expected, group in zip((report, report['comparison']['result']), controls, strict=True):
        check = summarize(group)
        if check['events'] != expected['events'] or any(
                path != expected['paths'][key] for key, path in check['paths'].items()):
            raise ValueError('复核未能复现两组常规成交及常规、压力净值，未保存')
    results = [dict(case, original=summarize(original), alternative=summarize(alternative))
               for case, (original, alternative) in zip(cases, portfolios, strict=True)]
    return dict(cases=results, attribution=attribution(report))


def title(case):
    if case['kind'] == 'stock':
        return '排除 ' + case['value']
    if case['kind'] == 'month':
        return '暂停首买 ' + case['value']
    return '空仓起步 60 日 ' + case['value']


def price_checks(group):
    cycles = {cycle['signal']:cycle for cycle in group['cycles']}
    if group['opened']:
        cycles[group['opened']['signal']] = group['opened']
    best = max(group['cycles'],key=lambda cycle:cycle['pnl'],default=None)
    rows = []
    for event in group['events']:
        if event['kind'] != 'entry' or event['status'] != '模拟成交':
            continue
        cycle = cycles[event['signal']]
        opening = event['opening']
        slipped = opening + (opening*10 + 9999)//10000
        rows.append(dict(day=event['day'],code=event['code'],name=event['name'],opening=opening,high=event['high'],
                         slipped=slipped,margin=event['high']-slipped,closed=bool(cycle.get('end')),pnl=cycle['pnl'],
                         best=cycle is best and cycle['pnl']>0))
    return rows


def summary_row(record, side):
    report = record['payload']
    pair = report['comparison']
    cases = pair['resilience']['cases']
    original = side == 'original'
    group = report if original else pair['result']
    row = group['scenarios'][0]
    restart = group.get('restart',{}).get('scenarios')
    stock = next((case for case in cases if case['kind']=='stock' and not original),None)
    minimum = min((case for case in cases if case['kind']=='month'),key=lambda case:case[side]['normal']['net'])
    windows = [case[side]['normal']['net'] for case in cases if case['kind']=='window']
    def display(value):
        return ('开' if value else '关') if type(value) is bool else str(value)
    label = '共同原组' if original else '、'.join(
        f"{change['label']} {display(change['original'])}→{display(change['changed'])}"
        for change in pair.get('changes',[pair]))
    return dict(id=None if original else record['id'], label=label, digest=pair['original_digest'] if original else record['digest'],
                wins=row['wins'], cycles=row['cycles'], rate=row['rate'], pnl=row['pnl'], net=row['net'], drawdown=row['drawdown'],
                pressure=next(item['net'] for item in group['scenarios'] if item['key']=='both'),
                delta=row['nav']-report['scenarios'][0]['nav'], without_best=row['without_best'], prices=price_checks(group),
                excluded=stock['value'] if stock else None, reselected=stock[side]['normal']['net'] if stock else None,
                reselected_stress=stock[side]['both']['net'] if stock else None,
                minimum_month=minimum['value'], minimum=minimum[side]['normal']['net'],
                restart=restart[0]['net'] if restart else None, restart_stress=restart[-1]['net'] if restart else None,
                restart_wins=restart[0]['wins'] if restart else None, restart_cycles=restart[0]['cycles'] if restart else None,
                windows=len(windows), positive=sum(value>0 for value in windows), median=median(windows) if windows else None)


def review(store, index):
    import strategy_health
    anchor = store.get(index)
    report = anchor['payload']
    if anchor['kind'] != 'study' or not report.get('comparison',{}).get('resilience'):
        raise ValueError('请选择带稳健性复核的回测')
    baseline = report['comparison']['original_digest']
    related = list(store.db.execute('''SELECT id FROM snapshots WHERE kind='study' AND day=? AND id<>?
        AND json_extract(payload,'$.comparison.original_digest')=?
        AND json_type(payload,'$.comparison.resilience')='object' ORDER BY id DESC LIMIT 21''',
        (anchor['day'],index,baseline)))
    rows = []
    seen = set()
    for number in [index, *(item[0] for item in related[:20])]:
        record = anchor if number==index else store.get(number)
        payload = record['payload']
        strategy_health.check_study(payload,number,anchor['day'])
        strategy_health.reconcile_study(payload,number,Counter())
        if not rows:
            rows.append(summary_row(record,'original'))
        variant = payload['comparison']['result']['fingerprint']
        if variant not in seen:
            rows.append(summary_row(record,'alternative'))
            seen.add(variant)
    data = dict(start=report['start'],end=report['end'],initial=report['scenarios'][0]['initial'],
                restart=report.get('restart',{}).get('start'),dual=report['dual_days'],days=len(report['curve']),
                estimated=report['estimated'],measured=report['measured'],boards=report['boards'],
                selection=report['selection'],rows=[rows[0],*sorted(rows[1:],key=lambda item:item['id'])],limited=len(related)>20)
    return dict(data,digest=signature(data))
