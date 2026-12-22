"""Compare archived switches on one baseline or inspect one isolated parameter trial."""

from collections import Counter
from datetime import datetime

from openpyxl import Workbook

import strategy_health
import strategy_report
import strategy_store
from strategy_api import TRIAL_KEY, signature


ENTRY_GROUPS = ('对照新增','原组独有','同日不同票','原组已持仓','对照已持仓','同日同票')


def baseline(registry, result):
    selection = strategy_store.selection(registry, result['selection'])
    return signature([selection.info(),strategy_health.study_sample(result),result['paths'],result['events']])


def mismatch(registry, base, group, original):
    if any(group['selection'][field]!=base['selection'][field] for field in ('key','version')):
        return '策略标识或版本不同'
    if group['focus'] != base['focus'] or group['boards'] != base['boards']:
        return '股票代码、全市场范围或交易板不同'
    if group['start'] != base['start'] or group['end'] != base['end']:
        return '回测区间不同'
    if group['scenarios'][0]['initial'] != base['scenarios'][0]['initial']:
        return '模拟本金不同'
    if set(group['paths']) != set(base['paths']):
        return '成本情景不同，不能把未测试的压力结果当作零'
    if baseline(registry,group) != original:
        return '参数、行情覆盖、原组执行或净值路径不同'
    return ''


def path_effect(original, alternative):
    if original['paths']['normal'] != alternative['paths']['normal']:
        return '常规净值变化'
    if original['paths'] != alternative['paths']:
        return '常规净值相同，成本情景变化'
    if original['events'] != alternative['events']:
        return '净值相同，执行记录不同'
    return '执行和净值相同'


def entry_outcomes(result):
    """Tie a first-entry attempt to its whole cycle, including an open cycle's final mark."""
    rounds = {cycle['signal']:cycle for cycle in result['cycles']}
    if result['opened']:
        rounds[result['opened']['signal']] = result['opened']
    outcomes = {}
    for event in result['events']:
        if event['kind'] != 'entry':
            continue
        day = event['signal']
        cycle = rounds.pop(day,None)
        if (day in outcomes or (cycle is not None) != (event['status']=='模拟成交')
                or cycle and (cycle['code']!=event['code'] or cycle['start']!=event['day'])):
            raise ValueError(f'D03 {day} 首买与波段不匹配')
        outcomes[day] = dict(code=event['code'], name=event['name'], quantity=event['quantity'],
                             opening=event.get('opening'), price=event.get('price'), day=event['day'],
                             reason=event['reason'], end=cycle.get('end') if cycle else None,
                             pnl=cycle['pnl'] if cycle else None,
                             status='未成交' if not cycle else '已平' if cycle.get('end') else '期末未平')
    normal = result['scenarios'][0]
    closed = [item for item in outcomes.values() if item['end']]
    if (rounds or len(closed)!=normal['cycles'] or sum(item['pnl'] for item in closed)!=normal['realized']
            or sum(item['pnl'] or 0 for item in outcomes.values())!=normal['pnl']):
        raise ValueError('D03 逐次首买损益与已平波段或期末净值不匹配')
    return outcomes


def entry_changes(original, alternative):
    """Compare plans only where both paths were flat; distinguish the effects of earlier holdings."""
    first, other = entry_outcomes(original), entry_outcomes(alternative)
    buckets = {label:[] for label in ENTRY_GROUPS}

    def no_plan(point):
        held = point['code']
        return dict(code=held, name='', status='已持仓' if held else '无首买', reason=point['decision'],
                    quantity=None, price=None, opening=None, pnl=None, end=None)

    def stats(items, side):
        plans = [item[side] for item in items if item[side]['quantity']]
        closed = [entry['pnl'] for entry in plans if entry['end']]
        return dict(orders=len(plans), fills=sum(entry['price'] is not None for entry in plans),
                    wins=sum(profit>0 for profit in closed), cycles=len(closed), realized=sum(closed),
                    floating=sum(entry['pnl'] or 0 for entry in plans if not entry['end']))

    for left,right in zip(original['curve'][:-1],alternative['curve'][:-1],strict=True):
        day = left['day']
        before, after = first.pop(day,None), other.pop(day,None)
        if not before and not after:
            continue
        if left['day']!=right['day'] or before and after and before['day']!=after['day']:
            raise ValueError(f'D03 {day} 两组首买交易日不符')
        if before and after:
            label = '同日同票' if before['code']==after['code'] else '同日不同票'
        elif before:
            label = '对照已持仓' if right['code'] else '原组独有'
        else:
            label = '原组已持仓' if left['code'] else '对照新增'
        first_side, other_side = before or no_plan(left), after or no_plan(right)
        buckets[label].append(dict(signal=day, day=(before or after)['day'], original=first_side, alternative=other_side,
                                   delta=(other_side['pnl'] or 0)-(first_side['pnl'] or 0)))
    groups = [dict(label=label, items=items, original=stats(items,'original'), alternative=stats(items,'alternative'),
                   delta=sum(item['delta'] for item in items)) for label,items in buckets.items() if items]
    if first or other or sum(group['delta'] for group in groups) != alternative['scenarios'][0]['nav']-original['scenarios'][0]['nav']:
        raise ValueError('D03 两组首买差异未对平期末净值')
    return groups


def trim_review(result):
    """Trace actual simulated reductions; the sale proceeds alone are not a round-trip gain."""
    rows = []
    cycle = []
    pending = None
    for event in result['events']:
        kind = event['kind']
        if kind == 'adjust':
            if pending:
                pending['adjusted'] = True
            continue
        if event['status'] != '模拟成交':
            if pending and kind == 'restore':
                pending['missed'].append(event['day']+' '+event['reason'])
            continue
        if kind == 'trim':
            pending = dict(code=event['code'], name=event['name'], day=event['day'], price=event['price'],
                           quantity=event['quantity'], fee=event['fee'], reason=event['reason'],
                           restored=0, paired=0, matches=[], missed=[], adjusted=False, end=None, exit='')
            cycle.append(pending)
            rows.append(pending)
        elif kind == 'restore':
            if not pending or event['code']!=pending['code'] or event['trim_day']!=pending['day']:
                raise ValueError('D03 接回记录与最近一次实际减仓不匹配')
            pending['restored'] += event['quantity']
            pending['paired'] += event['matched_pnl']
            pending['matches'].append({key:event[key] for key in ('day','trim_price','price','quantity','fee','matched_pnl')})
            if not pending['adjusted'] and pending['restored']==pending['quantity']:
                pending = None
        elif kind == 'exit' and not event['remaining']:
            for row in cycle:
                row.update(end=event['day'],exit=event['reason'])
            cycle = []
            pending = None
    for row in rows:
        if row['adjusted']:
            row['outcome'] = '跨权益调整，核对股数'
        elif row['restored']==row['quantity']:
            row['outcome'] = '全部接回'
        else:
            row['outcome'] = ('部分接回' if row['restored'] else '未接回') + ('，已退出' if row['end'] else '，期末未平')
    return rows


def line(record, result, label, base, effect='基准'):
    main = result['scenarios'][0]
    pressure = next((scenario for scenario in result['scenarios'] if scenario['key']=='both'), None)
    restart = result.get('restart')
    tail = restart['scenarios'][0] if restart else None
    adverse = next((row for row in restart['scenarios'] if row['key']=='both'),None) if restart else None
    entries = [row for row in result['events'] if row['kind']=='entry']
    ranks = result.get('ranks', [])
    return dict(id=record['id'], digest=record['digest'], label=label, effect=effect,
                orders=len(entries), buys=main['counts'].get('entry',0), trims=main['counts'].get('trim',0),
                restores=main['counts'].get('restore',0), paired=main.get('matched_pnl'), reductions=trim_review(result),
                cycles=main['cycles'], wins=main['wins'], rate=main['rate'], nav=main['nav'], net=main['net'],
                delta=main['nav']-base['nav'], drawdown=main['drawdown'], without_best=main['without_best'],
                fees=main['fees'], usage=main['usage'], held=main['held'], flat=main['flat'], floating=main['floating'],
                stressed=pressure['net'] if pressure else None, quarters=result.get('quarters',[]),
                restart_day=restart['start'] if restart else None, restarted=tail['net'] if tail else None,
                restart_wins=tail['wins'] if tail else None, restart_cycles=tail['cycles'] if tail else None,
                restart_stress=adverse['net'] if adverse else None,
                rank_wins=sum(trial['both']['net']>0 for trial in ranks) if ranks else None)


def overview(rows):
    variants = rows[1:]
    if not variants:
        return '还没有同条件单项试验。'
    positive = sum(row['net']>0 for row in variants)
    parts = [f'{len(variants)} 组单项改动中，常规净收益为正 {positive} 组']
    def count(field, label, sample):
        values = [row[field] for row in sample if row[field] is not None]
        if values:
            parts.append(f'{label}为正 {sum(value>0 for value in values)}/{len(values)} 组')
    count('stressed','双费加滑点后',variants)
    count('without_best','扣最佳后已平损益',variants)
    restart = rows[0]['restart_day']
    if restart:
        same_start = [row for row in variants if row['restart_day']==restart]
        count('restarted',f'{restart} 空仓重启后',same_start)
    identical = sum(row['effect']=='执行和净值相同' for row in variants)
    same = f'其中 {identical} 组的全段首选执行和净值与原组相同。' if identical else ''
    return '，'.join(parts)+'。'+same


def review(store, index):
    anchor = store.get(index)
    if anchor['kind'] != 'study':
        raise ValueError('请从一份已保存的策略回测开始横向对照')
    base = anchor['payload']
    strategy_health.check_study(base,index,anchor['day'])
    if 'portfolio' in base:
        raise ValueError('自选回测请查看分仓损益、逐轮买卖和滚动复核，不使用旧版横向对照')
    original = baseline(store.registry,base)
    normal = base['scenarios'][0]
    rows = [line(anchor,base,'原组',normal)]
    checked = Counter()
    seen = {}
    excluded = []
    batch = base.get('batch')
    trial = base.get('comparison',{}).get('key') == TRIAL_KEY
    if trial:
        numbers = [index]
        limited = False
    elif batch is not None:
        strategy_health.check_batch(store.db,base,index)
        numbers = [member['id'] for member in batch['members']]
        limited = False
    else:
        others = list(store.db.execute("""SELECT id FROM snapshots WHERE kind='study' AND day=? AND id<>?
                                       ORDER BY id DESC LIMIT 51""", (anchor['day'],index)))
        numbers = [index, *(row[0] for row in others[:50])]
        limited = len(others)>50
    for number in numbers:
        record = anchor if number == index else store.get(number)
        group = record['payload']
        paired = group.get('comparison')
        if not paired:
            if number != index:
                excluded.append([number,'没有单项对照'])
            continue
        if number != index:
            strategy_health.check_study(group,number,record['day'])
            if paired['key'] == TRIAL_KEY:
                if batch:
                    raise ValueError('D03 组合对照不能计入单开关批次')
                excluded.append([number,'日常与试验组合单独核对，不并入单项开关'])
                continue
            reason = mismatch(store.registry,base,group,original)
            if reason:
                if batch:
                    raise ValueError(f'D03 回测 #{number} 与本批原组不符：{reason}')
                excluded.append([number,reason])
                continue
        alternative = paired['result']
        selected = strategy_store.selection(store.registry,group['selection'])
        if trial:
            strategy_store.trial_selection(store.registry,selected,paired)
            label = '试验组合'
        else:
            changed = store.registry.toggle(selected,paired['key'])
            option = next(item for item in selected.spec.options if item.key == paired['key'])
            if (strategy_store.selection(store.registry,alternative['selection']).info() != changed.info()
                    or paired['original'] is not selected.params[paired['key']] or paired['changed'] is not changed.params[paired['key']]
                    or paired['label'] != option.label):
                raise ValueError(f'D03 回测 #{number} 不是相同条件的单开关对照')
            label = paired['label'] + (' · 开→关' if paired['original'] else ' · 关→开')
        strategy_health.reconcile_study(group,number,checked)
        key = signature([paired['key'],alternative['events'],alternative['paths']])
        if key in seen:
            excluded.append([number,f'与 #{seen[key]} 同开关、全段执行与净值路径相同，不重复统计'])
            continue
        seen[key] = number
        rows.append(dict(line(record,alternative,label,normal,path_effect(group,alternative)),
                         entry_changes=entry_changes(group,alternative)))
    if not base.get('comparison'):
        strategy_health.reconcile_study(base,index,checked)
    config = dict(base['selection'], boards=base['boards'])
    options = strategy_store.selection(store.registry, config).spec.options
    data = dict(id=index, name=config['name'], version=config['version'], config=config,
                labels={option.key:option.label for option in options},
                focus=base['focus'], start=base['start'], end=base['end'], initial=normal['initial'],
                days=normal['days'], dual=base.get('dual_days'), topic_days=base['topic_days'],
                rows=rows, excluded=excluded, limited=limited, baseline=original, overview=overview(rows))
    if batch:
        data['batch'] = batch
    if trial:
        data['changes'] = base['comparison']['changes']
        data['overview'] = (f"仅比较本报告的日常原组和试验组合，改变 {len(data['changes'])} 项，"
                            f"期末净值差 {rows[1]['delta']/100:+,.2f} 元。差额来自整套组合，不能归到单项。")
    return dict(data, digest=signature(data))


def entry_sheets(book, rows, column='单项改动'):
    yuan = strategy_report.yuan
    summary, details = [], []
    for row in rows[1:]:
        for group in row['entry_changes']:
            key = [row['id'],row['label'],group['label']]
            counts = []
            for side in ('original','alternative'):
                totals = group[side]
                counts.extend([totals['orders'],totals['fills'],totals['wins'],totals['cycles'],
                               yuan(totals['realized']),yuan(totals['floating'])])
            summary.append([*key,len(group['items']),*counts,yuan(group['delta'])])
            for item in group['items']:
                pair = []
                for side in ('original','alternative'):
                    entry = item[side]
                    pair.extend([entry['code'],entry['name'],entry['status'],entry['quantity'],yuan(entry['opening']),
                                 yuan(entry['price']),entry['end'],yuan(entry['pnl']),entry['reason']])
                details.append([*key,item['signal'],item['day'],*pair,yuan(item['delta'])])
    if not summary:
        return
    def columns(fields):
        return [side+field for side in ('原组','对照') for field in fields]
    labels = ['编号',column,'首买分类']
    strategy_report.sheet(book,'首买差异',labels+['信号日数']+columns(['计划','成交','盈利','完整','已平损益','未平损益'])+['净值差（元）'],
        summary,'常规首选，对照减原组。仅两组都空仓时区分新增、独有、同票和不同票。一组已有持仓时单列，不归因给开关本身。按同一编号加总差额核对期末净值。',
        (8,9,14,15,16))
    strategy_report.sheet(book,'首买差异明细',labels+['信号日','开盘日']+columns(['代码','名称','状态','计划股数','开盘价','成交价','退出日','整轮损益','原因'])+['差额（元）'],
        details,'一行一个首买信号日。未平按期末收盘计价，不计胜负。无计划或未成交的损益留空；已持仓的盈亏只归到当初的首买日。末日没有下一开盘，不算尝试。',
        (9,10,12,18,19,21,23))


def export(data, folder):
    if signature({key:value for key,value in data.items() if key!='digest'}) != data.get('digest'):
        raise ValueError('同条件对照摘要已变化，请重新查看后再导出')
    book = Workbook()
    book.remove(book.active)
    book.properties.creator = '波段助手'
    book.properties.created = datetime.fromisoformat(data['end'])
    yuan = strategy_report.yuan
    title = f"#{data['id']} · {data['name']} v{data['version']} · {data['focus'] or '全市场选一'} · {data['start']} 至 {data['end']} · 本金 {yuan(data['initial']):,.2f} 元"
    rows = data['rows']
    column = '组别' if data.get('changes') else '单项改动'
    strategy_report.sheet(book,'同条件对照',['编号',column,'首买成交','盈利','完整波段','胜率','净收益','最大回撤','双费加滑点',
                           '本行减原组（元）','期末净值','已平扣最佳','未平损益','重启日','空仓重启收益','压力下盈利顺位数 / 5','全段首选对比原组'],
        [[row['id'],row['label'],row['buys'],row['wins'],row['cycles'],row['rate'],row['net'],row['drawdown'],row['stressed'],
          yuan(row['delta']),yuan(row['nav']),yuan(row['without_best']),yuan(row['floating']),row['restart_day'],row['restarted'],
          row['rank_wins'],row['effect']] for row in rows],title+'。'+data['overview']+' 各组共用历史样本，不能相加。空白表示未测试或无完整波段。',
        (9,10,11,12),(5,6,7,8,14))
    strategy_report.sheet(book,'交易与成本',['编号',column,'首买计划','首买成交','减仓','接回','接回配对净差','常规费用','资金使用率','持有日','空仓日'],
        [[row['id'],row['label'],row['orders'],row['buys'],row['trims'],row['restores'],yuan(row['paired']),yuan(row['fees']),
          row['usage'],row['held'],row['flat']] for row in rows],'首买只算区间内还有下一个开盘的计划。持有、空仓按全部收盘计。接回配对净差已含在净值内，不能再加一次。',(6,7),(8,))
    if data.get('changes'):
        strategy_report.trial_sheet(book,data['changes'])
    entry_sheets(book,rows,column)
    if any(row['restart_day'] for row in rows):
        strategy_report.sheet(book,'空仓重启',['编号',column,'重启日','盈利','完整波段','常规净收益','双费加滑点'],
            [[row['id'],row['label'],row['restart_day'],row['restart_wins'],row['restart_cycles'],row['restarted'],
              row['restart_stress']] for row in rows if row['restart_day']],
            '仅在相同重启日之间比较。按原本金从空仓开始，不沿用前段持仓、委托、盈亏和峰值。不是新样本。',(),(5,6))
    strategy_report.sheet(book,'分季复核',['编号',column,'季度','开始','截止','净收益','净损益','盈利','完整波段','胜率'],
        [[row['id'],row['label'],period['label'],period['start'],period['end'],period['net'],yuan(period['pnl']),period['wins'],
          period['cycles'],period['rate']] for row in rows for period in row['quarters']],
        '各路径连续计价，不按季重置资金。历史回测在相同区间反复研究，不是样本外检验。',(6,),(5,9))
    reductions = [(row,item) for row in rows for item in row['reductions']]
    if reductions:
        strategy_report.sheet(book,'减仓去向',['编号',column,'代码','名称','减仓日','减仓股数','减仓价','减仓费','已接股数','接回笔数',
                              '配对净差','结果','整轮退出日','退出原因','减仓原因','接回未成交原因'],
            [[row['id'],row['label'],item['code'],item['name'],item['day'],item['quantity'],yuan(item['price']),yuan(item['fee']),
              item['restored'],len(item['matches']),yuan(item['paired']),item['outcome'],item['end'],item['exit'],item['reason'],
              '；'.join(item['missed'])] for row,item in reductions],
            '常规首选路径，每次减仓成交一行。只减未接不计做 T 差价。整轮退出日留空表示尚未平仓。跨权益调整的股数不可直接比较。',(6,7,10))
    matches = [(row,item,fill) for row,item in reductions for fill in item['matches']]
    if matches:
        strategy_report.sheet(book,'接回配对',['编号',column,'代码','名称','减仓日','接回日','配对股数','配对减仓价','接回价','毛差额','接回费','配对净差'],
            [[row['id'],row['label'],item['code'],item['name'],item['day'],fill['day'],fill['quantity'],yuan(fill['trim_price']),
              yuan(fill['price']),yuan((fill['trim_price']-fill['price'])*fill['quantity']),yuan(fill['fee']),yuan(fill['matched_pnl'])]
             for row,item,fill in matches],
            '配对净差＝毛差额−接回费−本次分摊的减仓费，已计入整轮损益。分次接回按剩余股数分摊；权益调整后使用调整后的配对价格。',(7,8,9,10,11))
    scope = '仅本批次的独立单开关对照。' if data.get('batch') else '仅检查同截止日最近 50 份其他报告。'
    rule = '每行对照只反转一个开关'
    if data.get('changes'):
        scope = '仅本报告的两组参数，不与单项试验混合。'
        rule = '对照变化见「组合参数差异」'
    strategy_report.sheet(book,'原始记录',['编号','试验','来源摘要'],[[row['id'],row['label'],row['digest']] for row in rows],
        f"{data['days']} 日中，双源留痕 {data['dual'] if data['dual'] is not None else '未知'} 日，同日概念 {data['topic_days']} 日。{scope}未验证历史全市场名单或公告完整性。")
    config = data['config']
    strategy_report.sheet(book,'原组参数',['参数名','标识','报告原值'],
        [['策略','key',config['key']],['版本','version',config['version']],['交易板','boards','、'.join(config['boards'])],
         *[[label,key,config['params'].get(key,'旧报告未记录')] for key,label in data['labels'].items()]],
        f"原组 #{data['id']} 保存时的参数，不读取当前设置。{rule}，TRUE 为开，FALSE 为关。")
    if data.get('batch',{}).get('skipped'):
        strategy_report.sheet(book,'本批跳过',['开关','标识','原因'],
            [[row['label'],row['key'],row['reason']] for row in data['batch']['skipped']],
            '只改这项会使策略参数不合法；未运行，不作零成交或零收益统计。')
    if data['excluded']:
        strategy_report.sheet(book,'未合并',['编号','原因'],data['excluded'],
            '仅查同一截止日期的最近 50 份其他报告；原组口径不同、无单项开关、同路径重复时不合并。保留各原报告。')
    folder.mkdir(parents=True,exist_ok=True)
    path = folder / f"策略台_同条件对照_{data['focus'] or '全市场'}_{data['end']}_{data['digest'][:12]}.xlsx"
    return strategy_report.save_file(path, strategy_report.pack(book,data['end']))
