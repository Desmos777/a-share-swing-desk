"""Reproducible reports made from stored results, never a fresh strategy run."""

import io
import os
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from strategy_api import encode, signature


STAGES = dict(entry='计划买入', add='浮盈加仓', take='分批止盈', restore='低吸接回', trim='高抛减仓',
              exit='退出', hold='持有', wait='等待', adjust='权益调整')
PLAN = ['范围', '代码', '名称', '行业', '行动', '股数', '参考价', '限价下界', '限价上界', '费用估算', '含费支出或净回款',
        '止损', '目标观察位', '止损预算含费', '执行时段', '策略理由', '拦截原因', '可减股数示例', '保留底仓示例', '到观察位净差', '空间/风险', '方向']
PERCENT = '0.00%;[Red]-0.00%;0.00%'
MONEY = '#,##0.00;[Red]-#,##0.00;0.00'


def yuan(value):
    return value/100 if value is not None else None


def clean(value):
    if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
        return "'" + value
    return value


def sheet(book, title, header, rows, note, amounts=(), percentages=()):
    page = book.create_sheet(title)
    page.freeze_panes = 'B4'
    page.sheet_view.showGridLines = False
    page.sheet_view.zoomScale = 85
    page.sheet_properties.pageSetUpPr.fitToPage = True
    page.page_setup.orientation = 'landscape'
    page.page_setup.fitToWidth = 1
    page.page_setup.fitToHeight = 0
    page.print_title_rows = '1:3'
    for index, content, color in ((1, title, '17304D'), (2, note, '295DC5')):
        page.merge_cells(start_row=index, start_column=1, end_row=index, end_column=len(header))
        cell = page.cell(index, 1, clean(content))
        cell.font = Font(name='Microsoft YaHei', color='FFFFFF', size=14 if index == 1 else 10, bold=index == 1)
        cell.fill = PatternFill('solid', fgColor=color)
        cell.alignment = Alignment(vertical='center', wrap_text=True, indent=1)
        page.row_dimensions[index].height = 30 if index == 1 else 48
    page.append(header)
    for row in rows:
        page.append([clean(item) for item in row])
    for column in range(1, len(header)+1):
        wide = column == len(header) and len(header) <= 4
        width = max((len(str(cell.value or '').encode('gb18030', 'replace')) for cell in page[get_column_letter(column)][2:]), default=10)
        page.column_dimensions[get_column_letter(column)].width = 88 if wide else min(52, max(15, width+5))
    for cells in page.iter_rows(min_row=3):
        index = cells[0].row
        page.row_dimensions[index].height = 42 if index > 3 and any(len(str(cell.value or ''))>25 for cell in cells) else 26
        for cell in cells:
            cell.font = Font(name='Microsoft YaHei', color='FFFFFF' if index == 3 else '233D5A', size=10, bold=index==3)
            cell.fill = PatternFill('solid', fgColor='217868' if index==3 else ('EFF5FA' if index%2==0 else 'FFFFFF'))
            cell.alignment = Alignment(vertical='center', horizontal='center', wrap_text=True)
            if cell.column-1 in amounts:
                cell.number_format = MONEY
            elif cell.column-1 in percentages:
                cell.number_format = PERCENT
    page.auto_filter.ref = f'A3:{get_column_letter(len(header))}{page.max_row}'


def parameters(book, config, digest, extra, prefix=''):
    rows = [['结果摘要', digest], ['策略标识', config['key']], ['版本', config['version']],
            ['范围', '、'.join(config['boards'])], *extra]
    rows.extend([key, value] for key, value in sorted(config['params'].items()))
    sheet(book, prefix+'参数与口径', ['参数', '取值或说明'], rows, '使用保存时的策略版本及参数。价格、费用与损益单位为元。')


def plan_rows(payload):
    target = payload['pinned']
    read_only = payload.get('read_only_reason')
    if target and 'execution_day' not in payload:
        read_only = '旧版锁定快照，未保存执行日'
    plans = []
    if target:
        if target['plan']:
            plans.append(('锁定目标 · 模拟', target['plan']))
    else:
        scope = '候选 · 单独试算' if 'model' in payload or 'basket' in payload else '候选 · 只选一只'
        plans.extend((scope, item['plan']) for item in payload['snapshot']['candidates'])
    result = []
    for scope, plan in plans:
        action = '拦截' if plan['blocked'] else STAGES[plan['kind']]
        split = plan.get('split') or None
        window = '等待复核' if not plan['quantity'] else '下一交易日优先核对可卖量' if plan['kind']=='exit' else '下一交易日 09:30–09:35 核对开盘'
        waiting = plan['kind'] == 'wait' and ('execution_day' in payload or read_only)
        actionable = bool(plan['quantity'] and not plan['blocked'])
        if read_only:
            window = '仅回看，不执行'
            actionable = False
            if plan['quantity']:
                action = '历史试算'
        elif 'execution_day' in payload:
            if not payload['execution_day']:
                window = '缺交易日历，只回看'
                actionable = False
            elif waiting:
                window = payload['execution_day'] + ' 收盘后再评估'
            else:
                window = window.replace('下一交易日', payload['execution_day'])
        no_entry = waiting or (plan['kind'] == 'entry' and not plan['quantity'])
        result.append([scope, plan['code'], plan['name'], plan['industry'], action, plan['quantity'],
                       yuan(plan['reference']), None if no_entry else yuan(plan['low'] or None), None if no_entry else yuan(plan['high'] or None),
                       yuan(plan['cost']), yuan(plan['total']), None if no_entry else yuan(plan['stop']), None if no_entry else yuan(plan['target'] or None),
                       yuan(plan['risk'] or None), window, plan['reason'], plan['blocked'], split,
                       plan['quantity']-split if split else None, yuan(plan.get('upside')),
                       plan['upside']/plan['risk'] if plan.get('upside') is not None and plan['risk'] else None,
                       plan['side'] if actionable else '无'])
    return result


def signal_sheet(book, result, prefix):
    rows = []
    for point in result['curve']:
        if not point.get('evidence'):
            continue
        evidence = point['evidence']
        values = evidence['indicators']
        sector = evidence['sector'] or {}
        plan = point['plan']
        rows.append([point['day'], plan['code'], plan['name'], STAGES[plan['kind']], plan['quantity'], plan['reason'],
                     plan['blocked'], evidence['market'], evidence['market_score'], plan['industry'], sector.get('rank'),
                     sector.get('phase'), sector.get('score'), evidence['score'], '、'.join(evidence['confirmations']),
                     yuan(plan['reference']), *[yuan(values[key]) for key in ('ma10','ma20','support','peak','atr','hist','hist_prev')],
                     *[values[key] for key in ('cci','rsi','fast','slow','kdj','volume_ratio','pull_volume','break_volume','ret20')],
                     evidence['sector20'], evidence['index20'], '、'.join(evidence['topics']),
                     '、'.join(f'{name} {value:.2f}' for name,value in evidence['attribution'])])
    if rows:
        note = ('常规费用路径 · 含有读数的等待日。按信号日和代码关联执行明细。价格单位元，技术分不是胜率。'
                if result['scenarios'][0].get('entry_review') else
                '常规费用路径 · 仅列有指标证据的调仓判断；按信号日和代码关联执行明细。价格单位元，技术分不是胜率。')
        sheet(book,prefix+'信号依据',['信号日','代码','名称','计划','股数','理由','拦截','环境','市场分','行业','排名','阶段',
                                    '行业分','策略分','辅助确认','收盘价','MA10','MA20','前低','前高','ATR14','MACD柱','前一柱',
                                    'CCI','RSI','K','D','J','量比','回踩量比','突破量比','个股20日','行业20日','沪深300同期',
                                    '同日概念','得分贡献'],rows,
              note, range(15,21), (31,32,33))


def event_sheet(book, events, prefix='', *, ladder=False):
    if ladder:
        sheet(book, prefix+'模拟执行明细', ['模拟日','代码','名称','动作','结果','计划股数','成交价','费用','余股','余款',
                                  '信号日','开盘参考','下界','上界','保护价','金额','信号','结果说明'],
              [[row['day'],row['code'],row.get('name'),STAGES[row['kind']],row['status'],row['quantity'],
                yuan(row.get('price')),yuan(row.get('fee')),row.get('remaining'),yuan(row['cash']),row.get('signal'),
                *[yuan(row.get(key) or None) for key in ('opening','low','high','stop','gross')],
                row.get('trigger') or row['reason'],row['reason']] for row in events],
              '按时间顺序列出全部尝试。未成交不动用资金，不消耗加仓或止盈次数。权益调整日撤销区间计划。',
              (6,7,9,11,12,13,14,15))
        return
    sheet(book, prefix+'模拟执行明细', ['信号日', '模拟日', '代码', '名称', '动作', '结果', '计划股数', '开盘参考', '模拟成交价', '金额',
                                '费用', '余款', '余股', '下界', '上界', '止损', '信号', '结果说明','对应减仓日','减仓价','配对净差','限价依据'],
          [[row.get('signal'), row['day'], row['code'], row.get('name'), STAGES[row['kind']], row['status'], row['quantity'],
            *[yuan(row.get(key)) for key in ('opening', 'price', 'gross', 'fee', 'cash')], row.get('remaining'),
            *[yuan(row.get(key) or None) for key in ('low', 'high', 'stop')], row.get('trigger') or row['reason'], row['reason'],
            row.get('trim_day'), yuan(row.get('trim_price')), yuan(row.get('matched_pnl')),
            '当日记录' if row.get('exact') else '板别估算' if 'exact' in row else None]
           for row in events], '配对净差只计已接回部分，含减仓和接回费用，不另加到波段损益。未成交行不产生现金变动。', (7, 8, 9, 10, 11, 13, 14, 15, 19, 20))


def daily(book, payload, digest, replay=False):
    data = payload['snapshot']
    config = data['config']
    target = payload['pinned']
    applied = target['config'] if target else config
    message = f"{data['day']} 收盘 · {applied['name']} v{applied['version']} · 仅核对一个目标，非多笔委托。开盘越界不追，核对资金、限价、交易权限及 T+1。分仓只在后续出现减仓信号时考虑。"
    basket = payload.get('basket')
    if not target and 'model' in payload:
        message = f"{data['day']} 收盘 · 每只候选为独立试算，不可直接累加。加入自选后按组合现金、行业与换手重新分配。"
    if basket:
        message = f"{data['day']} 收盘 · 此表仅用于全市场筛选，候选股的独立试算不可累加。实际组合限额、模拟持仓和逐只计划见「自选组合」。"
        notice = basket['paused'] or payload.get('read_only_reason') or (
            f"模拟净值 {yuan(basket['nav']):,.2f} 元 · 现金 {yuan(basket['cash']):,.2f} 元 · 买入预留 {yuan(basket['reserved']):,.2f} 元。"
            '仅为下一交易日开盘试算，不代替实际持仓。')
        names = {row['code']:row['name'] for row in basket['members']}
        level_sheet(book, '自选组合', [(data['day'], code, names[code], stock) for code,stock in basket['stocks'].items()], notice)
        event_sheet(book, basket['events'], ladder=True)
    if replay or not data['market'].get('dual') or data['market'].get('issues') or target and 'execution_day' not in payload:
        payload = dict(payload,read_only_reason=payload.get('read_only_reason') or '历史快照没有可核验的执行条件')
    if payload.get('read_only_reason'):
        message = '仅回看，不执行：' + payload['read_only_reason'] + '。' + message
    elif 'execution_day' in payload:
        execution_day = payload['execution_day']
        if not execution_day:
            message = '日历未核验，仅供回看。' + message
        elif target and not (target.get('plan') or {}).get('quantity'):
            message = f"{data['day']} 收盘 · {target['name']} 已锁定 · {execution_day} 无可执行计划。"
        else:
            condition = '09:00 前留存，开盘越界不追。' if 'model' in payload else '09:00 前锁定，过期作废。'
            message = f'{execution_day} 有效，' + condition + message
    if target:
        message += ' 目标锁定：' + target['name'] + ' · ' + ('已结束' if target['closed'] else target['reason'])
    sheet(book, '次日计划', PLAN, plan_rows(payload), message + ('' if target else data['why']), (*range(6, 14),19,20))
    items = ([target['item']] if target['item'] else []) if target else data['candidates']
    checks = [[item['code'], item['name'], check['path'], check['label'], check['observed'], check['required'],
               '通过' if check['passed'] else '未通过', item['signal']['entry'] or '无买点']
              for item in items for check in (*item.get('opening_checks', ()), *item.get('entry_checks', ()))]
    if checks:
        sheet(book,'买点核对',['代码','名称','路径','条件','当前读数','要求','该项','收盘买点'],checks,
              '首次开仓条件如有则必须满足。技术路径任选一条、同一路径内逐项核对。还要通过市场、板块、趋势及资金风控，最终以「次日计划」为准。')
    price_cases = [[item['code'],item['name'],item['plan']['quantity'], yuan(case['price']),yuan(case['total']),
                    yuan(item['plan']['stop']),yuan(case['risk']),yuan(item['plan']['target']),yuan(case['upside']),case['ratio']]
                   for item in items for case in item.get('price_cases',())]
    if price_cases:
        sheet(book,'买价试算',['代码','名称','股数','假设买价','含费支出','保护价','保护价含费损失','目标观察位','观察位含费净差','空间/风险'],
              price_cases, '同一计划的不同假设买价，不是分批指令。止损、观察位按该价一次卖出估算，不保证能按该价成交。',range(3,10))
    sheet(book, '目标依据' if target else '候选依据', ['代码', '名称', '板块排名', '综合分', '技术确认', 'MA10', 'MA20', 'ATR14', 'MACD柱', 'CCI',
                            'RSI', 'K', 'D', 'J', '量比', '20日超行业', '20日超指数', '公告日', '可用日', 'PE快照', 'EPS','得分构成'],
          [[item['code'], item['name'], (item['direction'] or {}).get('rank'), item['signal']['score'],
            ' / '.join(item['signal']['confirmations']), *[yuan(item['values'][key]) for key in ('ma10', 'ma20', 'atr', 'hist')],
            *[item['values'][key] for key in ('cci', 'rsi', 'fast', 'slow', 'kdj', 'volume_ratio')],
            item['relative_sector'], item['relative_index'], *[item['fundamentals'][key] for key in ('notice', 'usable', 'pe', 'eps')],
            '、'.join(f'{name} {value:.2f}' for name,value in item['signal'].get('attribution',()))]
           for item in items], '综合分为策略排序分数，不是概率。公告按可用日，估值仅供查看。', (5, 6, 7), (15, 16))
    sheet(book, '板块轮动', ['排名', '行业', '阶段', '强势', '得分', '排名变动', '样本数', '5日超额', '10日超额', '20日超额',
                            '上涨宽度', 'MA20宽度', '成交额占比', '占比变化', '持续性'],
          [[row[key] for key in ('rank', 'industry', 'phase', 'strong', 'score', 'move', 'count', 'excess5', 'excess10',
                                 'excess20', 'breadth', 'above', 'share', 'flow', 'persistence')] for row in data['groups']],
          '以公告可见行业重建等权组合；成交额占比不是净流入。', percentages=range(7, 15))
    if target:
        event_sheet(book, target['events'], ladder=target['config']['key']=='trend_ladder')
    extra = [['收盘核验时刻', data.get('completed') or '无当日核验留痕'], ['适用时段', '仅限信号日后的首个交易日，过期作废'],
             ['环境', data['regime']['label']], ['环境说明', data['regime']['reason']], ['净值试算', yuan(config['nav'])],
             ['可用现金', yuan(config['cash'])], ['峰值', yuan(config['peak'])],
             ['行情有效 / 双源留痕', f"{data['market']['total']} / {'是' if data['market'].get('dual') else '否'}"],
             ['成交额估算条数', data['market']['estimated']], ['同日概念数', len(data['themes'])],
             ['费用口径', '佣金万2.5最低5元，过户费十万分之一，卖出印花税万5；价格跳空可能使实际损失超过预算。']]
    if target:
        extra.extend([['锁定日期', target['since']], ['锁定策略', target['config']['name']],
                      ['锁定版本', target['config']['version']], ['锁定参数', encode(target['config']['params'])],
                      ['锁定试算净值', yuan(target['config']['nav'])], ['锁定试算现金', yuan(target['config']['cash'])],
                      ['锁定峰值', yuan(target['config']['peak'])], ['锁定交易板', '、'.join(target['config']['boards'])],
                      ['本轮状态', '已结束' if target['closed'] else target['reason']]])
    else:
        extra.extend([['未买原因',data['why']],['技术买点 / 试算通过', f"{data.get('counts',{}).get('signals',0)} / {data.get('counts',{}).get('executable','—')}"]])
    if 'execution_day' in payload:
        extra.append(['深交所日历 · 下一交易日', payload['execution_day'] or '未核验，不执行'])
    parameters(book, config, digest, extra)


def opening_sheets(book, result, prefix):
    groups = [('全段', result)]
    if result.get('restart'):
        groups.append(('空仓重启',result['restart']))
    rows = []
    for group, data in groups:
        for scenario in data['scenarios']:
            review = scenario['entry_review']
            reasons = '；'.join(f'{key} {count} 次' for key,count in review['missed'].items())
            rows.append([group, scenario['name'], review['days'], review['held'], review['flat'], review['waiting'],
                         review['blocked'], review['orders'], sum(review['missed'].values()), review['fills'],
                         review['match_rate'], scenario['cycles'], int(review['open_cycle']), int(review['pending']), reasons])
    sheet(book,prefix+'首买核对',['区间','情景','有次日的收盘','已持有日','空仓日','未产生首买','首买拦截','已发计划',
                            '开盘未成交','首买成交','开盘成交率','完整波段','未平波段','末日另有计划','首买未成交原因'],rows,
          '仅计区间内还有下一开盘的收盘日。空仓日＝未产生首买＋首买拦截＋已发计划；首买成交＝已发计划−开盘未成交＝完整波段＋未平波段。末日不判成败。',
          percentages=(10,))
    events = {event['signal']:event for event in result['events'] if event['kind']=='entry'}
    cycles = {cycle['signal']:cycle for cycle in result['cycles']}
    if result['opened']:
        cycles[result['opened']['signal']] = result['opened']
    rows = []
    for point in result['curve']:
        plan = point['plan']
        if not plan or plan['kind'] != 'entry' or not plan['quantity'] or plan['blocked']:
            continue
        trade = events.get(point['day'], {})
        cycle = cycles.get(point['day'], {})
        rows.append([point['day'],plan['code'],plan['name'],plan['industry'],point['market'],plan['reason'],
                     plan['quantity'],yuan(plan['low']),yuan(plan['high']),yuan(plan['total']),yuan(plan['stop']),yuan(plan['risk']),
                     trade.get('day'),yuan(trade.get('opening')),trade.get('status','区间末日待验证'),yuan(trade.get('price')),
                     yuan(cycle.get('invested')),cycle.get('end') or ('未平' if cycle else None),yuan(cycle.get('pnl')),
                     cycle.get('exit') or ('按期末收盘计价' if cycle else trade.get('reason'))])
    if rows:
        sheet(book,prefix+'首买逐笔追溯',['信号日','代码','名称','行业','环境','买点','股数','下界','上界','含费上限','保护价',
                                   '首次风险','次日','开盘','结果','模拟成交价','首次含费投入','退出日','波段净损益','退出或未成原因'],rows,
              '常规费用 · 按首次开仓计划关联下一交易日及整轮净损益，含减仓接回，不把做 T 拆成多次胜负。未平按末日市值计，不计胜率。',
              (*range(7,12),13,15,16,18))


def rank_sheets(book, result, prefix):
    trials = result['ranks']
    rows = []
    events = []
    for trial in trials:
        number = trial['rank']
        for key, label in (('normal','常规费用'),('both','双费 + 双边各滑点 10 bp')):
            outcome = trial[key]
            review = outcome['entry_review']
            rows.append([number,label,review['orders'],review['fills'],outcome['fills'],outcome['wins'],outcome['cycles'],
                         outcome['rate'],yuan(outcome['nav']),outcome['net'],outcome['drawdown'],outcome['usage'],
                         yuan(outcome['best']),yuan(outcome['without_best']),yuan(outcome['floating'])])
        for row in (trial['events'] if number>1 else result['events']):
            events.append([number,row.get('signal'),row['day'],row['code'],row.get('name'),STAGES[row['kind']],
                           row['status'],row['quantity'],yuan(row.get('opening')),yuan(row.get('price')),yuan(row.get('fee')),
                           yuan(row['cash']),row['reason']])
    sheet(book,prefix+'候选顺位',['固定顺位','情景','首买计划','首买成交','全部成交','盈利','完整波段','胜率','期末净值','净收益','最大回撤',
                               '资金使用率','最大一轮','已平扣最大盈利','未平损益'],rows,
          '全段各自空仓起步，每次只取当日可执行的第 N 名。没有这一名就等，不降序补选。顺位一是主路径。不可把五条净值相加或逐日挑选最优。',
          (8,12,13,14),(7,9,10,11))
    sheet(book,prefix+'顺位执行',['固定顺位','信号日','模拟日','代码','名称','动作','状态','股数','开盘','成交价','费用','模拟现金','原因'],events,
          '常规费用 · 相同市场输入，不同模拟现金、首买和退出路径，未成交不改现金。权益调整行的股数是新增股数。',(8,9,10,11))
    sheet(book,prefix+'顺位分季',['固定顺位','季度','起始','截至','期初','期末','收益','完整波段','盈利','胜率'],
          [[trial['rank'],period['label'],period['start'],period['end'],yuan(period['initial']),yuan(period['nav']),period['net'],
            period['cycles'],period['wins'],period['rate']] for trial in trials for period in trial['quarters']],
          '常规费用 · 逐季连续持有，不切换顺位，不重新分配现金。五条路径共享股票池，不是五组独立样本。',(4,5),(6,9))


def trial_sheet(book, changes):
    sheet(book,'组合参数差异',['参数','标识','原组 · 当时日常','对照 · 试验组合'],
          [[row['label'],row['key'],row['original'],row['changed']] for row in changes],
          '仅列实际差异。其余参数不变；TRUE 为开，FALSE 为关。不修改日常选股或锁定目标。')


def resilience_sheets(book, result):
    from statistics import median
    from strategy_resilience import title
    paired = result['comparison']
    checks = paired['resilience']
    cases = checks['cases']
    windows = [case for case in cases if case['kind'] == 'window']
    groups = [('原组','original',result), ('对照','alternative',paired['result'])]
    first, other = (group['scenarios'][0] for _, _, group in groups)
    headline = []
    for label, side, group in groups:
        row = group['scenarios'][0]
        restart = group.get('restart',{}).get('scenarios')
        returns = [item[side]['normal']['net'] for item in windows]
        headline.append([label, yuan(row['pnl']), row['net'], row['drawdown'], row['wins'], row['cycles'], row['rate'],
                         group['scenarios'][-1]['net'], yuan(row['without_best']), restart[0]['net'] if restart else None,
                         sum(value>0 for value in returns), len(returns), median(returns) if returns else None])
    setting = ('、'.join(f"{change['label']} {change['original']}→{change['changed']}" for change in paired['changes'])
               if paired.get('changes') else paired['label'] + (' 开→关' if paired['original'] else ' 关→开'))
    restart = result.get('restart',{}).get('start','未选')
    sheet(book,'稳健性总览',['组别','净损益','净收益','回撤','盈利','完整轮','胜率','压力净收益','扣最佳已平','重启净收益',
                            '60日盈利窗口','60日窗口数','窗口收益中位数'],headline,
          f"{result['start']} 至 {result['end']} · {setting} · 对照减原组 {yuan(other['nav']-first['nav']):+,.2f} 元，"
          f"空仓重启 {restart}。双源核验留痕 {result['dual_days']}/{first['days']} 日。窗口重叠，均为样本内试验。",
          (1,8),(2,3,6,7,9,12))
    rows = []
    events = []
    for case in cases:
        condition = title(case)
        for key, cost in (('normal','常规'), ('both','双费 + 滑点')):
            before, after = case['original'][key], case['alternative'][key]
            rows.append([condition,case['start'],case['end'],cost,before['net'],after['net'],yuan(after['nav']-before['nav']),
                         *[value for row in (before, after) for value in (row['wins'],row['cycles'],row['rate'],row['drawdown'],
                           yuan(row['fees']),yuan(row['without_best']),yuan(row['floating']))]])
        for label, side, _ in groups:
            path = case[side]
            rounds = {cycle['signal']:cycle for cycle in path['cycles']}
            if path['opened']:
                rounds[path['opened']['signal']] = path['opened']
            for event in path['events']:
                cycle = rounds.get(event.get('signal'),{}) if event['kind']=='entry' else {}
                events.append([condition,label,event.get('signal'),event['day'],event['code'],event.get('name'),STAGES[event['kind']],
                               event['status'],event['quantity'],yuan(event.get('opening')),yuan(event.get('price')),yuan(event.get('fee')),
                               yuan(event['cash']),cycle.get('end','未平' if cycle else None),yuan(cycle.get('pnl')),event['reason']])
    sheet(book,'复核路径',['复核条件','开始','结束','情景','原组净收益','对照净收益','对照减原组（元）',
                         *[label+field for label, _, _ in groups for field in ('盈利','完整轮','胜率','回撤','费用','扣最佳已平','浮动损益')]],rows,
          '事后排除对照常规最佳盈利轮的代码，两组全段重选。每次暂停一个信号月的首买，保留已有仓位管理。每月从区间内首日空仓跑满 60 个交易日。压力为双费和双边各 10 bp 不利滑点。',
          (6,11,12,13,18,19,20),(4,5,9,10,16,17))
    sheet(book,'复核执行',['复核条件','组别','信号日','模拟日','代码','名称','动作','结果','股数','开盘','成交价','费用','模拟现金',
                         '整轮清仓日','整轮损益','说明'],events,
          '仅常规路径。整轮损益列在首买成交行，含权益与费用。未平仓按各自窗口末日估值，不计入完整波段。按复核条件、组别分别核对，不跨路径求和。',
          (9,10,11,12,14))
    sheet(book,'首买归因',['信号日情况','信号日数','对照减原组（元）','核对范围'],
          [[item['label'],item['count'],yuan(item['delta']),'全段原始路径'] for item in checks['attribution']] +
          [['合计',sum(item['count'] for item in checks['attribution']),yuan(other['nav']-first['nav']),'常规期末净值差']],
          '按首买信号日归属整轮净损益。所有分类之和等于常规净值差额，包含持仓占用引起的后续交易变化以及期末未平。',(2,))


def export_resilience(data, folder):
    book = Workbook()
    book.remove(book.active)
    book.properties.creator = '波段助手'
    book.properties.created = datetime.fromisoformat(data['end'])
    rows = data['rows']
    period = f"{data['start']} 至 {data['end']} · 每组 {yuan(data['initial']):,.2f} 元 · {data['selection']['name']}"
    sheet(book,'同原组复核',['报告','相对原组改动','净损益','净收益','压力收益','盈利','完整轮','胜率','最大回撤','较原组多赚',
                          '已平扣最佳','重启净收益','重启压力','60日盈利窗口','窗口总数','窗口中位数'],
          [[row['id'],row['label'],yuan(row['pnl']),row['net'],row['pressure'],row['wins'],row['cycles'],row['rate'],row['drawdown'],
            yuan(row['delta']),yuan(row['without_best']),row['restart'],row['restart_stress'],row['positive'],row['windows'],row['median']]
           for row in rows],period+f"。空仓重启 {data['restart'] or '未选'}。压力为双倍费用和每边 10 bp 不利滑点。各组独立模拟，共用历史，收益不能相加。",
          (2,9,10),(3,4,7,8,11,12,15))
    sheet(book,'换股与换起点',['报告','相对原组改动','排除代码','重选净收益','重选压力','暂停首买后收益最低的月份','暂停后全段收益',
                           '重启盈利','重启完整轮','60日盈利窗口','窗口总数','窗口中位数'],
          [[row[key] for key in ('id','label','excluded','reselected','reselected_stress','minimum_month','minimum',
                                  'restart_wins','restart_cycles','positive','windows','median')] for row in rows],
          '排除各对照自身常规最大盈利轮的代码，原组在各报告内同步排除。此页共同原组不填重选结果。月份取各组暂停首买后常规净收益最低值。月初空仓 60 日窗口重叠。',
          percentages=(3,4,6,11))
    sheet(book,'首买价格余量',['报告','首买日','代码','名称','开盘价','计划上限','加 10 bp 后','上限减试算价','价格核对','常规整轮损益','状态','最大盈利轮'],
          [[row['id'] or '原组',entry['day'],entry['code'],entry['name'],
            *[yuan(entry[key]) for key in ('opening','high','slipped','margin')],
            '越界' if entry['margin']<0 else '未越界',yuan(entry['pnl']),'已平' if entry['closed'] else '未平',
            '是' if entry['best'] else ''] for row in rows for entry in row['prices']],
          '仅对常规已成交首买做静态核对，开盘价加 10 bp 后向上取整到分。负余量表示超出原计划买价上限。压力账户会另外重选、变更股数或持有其他股票，实际压力收益见总表。',
          (4,5,6,7,9))
    sheet(book,'来源与核验',['报告','相对原组改动','原组指纹或报告摘要'],
          [[row['id'],row['label'],row['digest']] for row in rows],
          f"仅纳入原组指纹一致的双组复核。选中报告及同原组最近 20 份，按对照指纹去重。双源留痕 {data['dual']}/{data['days']} 日。历史成交额实测 {data['measured']} 条、估算 {data['estimated']} 条。样本内。")
    parameters(book,dict(data['selection'],boards=data['boards']),data['digest'],[['原组指纹',rows[0]['digest']]])
    folder.mkdir(parents=True,exist_ok=True)
    path = folder / f"策略台_稳健性横评_{data['end']}_{data['digest'][:12]}.xlsx"
    return save_file(path,pack(book,data['end']))


def comparison_sheets(book, result):
    comparison = result['comparison']
    pairs = comparison['paired_cycles']
    first = result['scenarios'][0]
    other = comparison['result']['scenarios'][0]
    rows = []
    for label, group in (('原组',first), ('对照',other)):
        counts = group['counts']
        rows.append([label,counts.get('entry',0),counts.get('trim',0),counts.get('restore',0),counts.get('exit',0),
                     *[yuan(group[key]) for key in ('matched_pnl','fees','realized','floating','nav')]])
    sheet(book,'净值差核对',['组别','首买','减仓','接回','退出','接回配对净差','交易费用','已平损益','未平损益','期末净值'],rows,
          '常规费用 · 接回配对净差仅统计确实接回部分的价差扣费，已包含在净值内。只减未接的影响要看同波段对照。',range(5,10))
    sheet(book,'净值差分解',['差异来源','原组轮数','对照轮数','原组减对照（元）'],[
        ['同波段',len(pairs['rows']),len(pairs['rows']),yuan(pairs['aligned'])],
        ['其他已平',pairs['first_only'],pairs['other_only'],yuan(pairs['unmatched'])],
        ['未平',int(bool(result['opened'])),int(bool(comparison['result']['opened'])),yuan(pairs['floating'])],
        ['期末净值差',None,None,yuan(pairs['total'])]],
        '同波段差额 + 其他已平差额 + 未平差额 = 期末净值差。不同路径不能只看已接回价差。',(3,))
    if pairs['rows']:
        sheet(book,'同波段对照',['代码','名称','信号日','首买日','清仓日','首买股数','首买含费投入','原减','原接','原配对净差',
                              '原组损益','对照减','对照接','对照配对净差','对照损益','原组减对照'],
              [[row['code'],row['name'],row['signal'],row['start'],row['end'],row['quantity'],yuan(row['invested']),
                *[value for group in (row['original'],row['alternative']) for value in
                  (group['trims'],group['restores'],yuan(group['matched_pnl']),yuan(group['pnl']))],yuan(row['delta'])]
               for row in pairs['rows']],
              '同股、同信号日、同首买日、股数、价格、费用及同清仓日才配对。整轮损益包含所有交易与权益，未平或条件不同不强行配对。',
              (6,9,10,13,14,15))


def diagnostics(book, result, prefix):
    scenarios = result['scenarios']
    if not scenarios[0].get('reliability'):
        return
    if scenarios[0].get('entry_review'):
        opening_sheets(book, result, prefix)
    if result.get('ranks'):
        rank_sheets(book, result, prefix)
    rows = []
    for row in scenarios:
        stats = row['reliability']
        interval = stats['wilson95'] or (None, None)
        rows.append([row['name'], row['wins'], row['losses'], row['cycles'], row['rate'], *interval,
                     yuan(stats['win_cash']), yuan(stats['loss_cash']), stats['breakeven'],
                     stats['longest_loss'], stats['excess_losses'], yuan(row['best']), yuan(row['without_best'])])
    sheet(book, prefix+'收益诊断', ['情景','盈利','亏损','完整轮','胜率','95% 下沿','95% 上沿','平均盈利额','平均亏损额',
                               '按金额打平胜率','最长连亏','亏超首次预算','最大一轮','已平扣最佳'], rows,
          'Wilson 区间仅反映样本量，假设独立且不含选参偏差；按非零轮均盈亏估算打平胜率。亏超预算按每轮实际模拟净亏与首次含费计划风险比较。',
          (7,8,12,13), (4,5,6,9))
    checks = [[row['day'], check['path'], check['label'], check['observed'], check['required'],
               '通过' if check['passed'] else '未通过', (row['plan'] or {}).get('code'), row['decision']]
              for row in result['curve'] for check in row.get('opening_checks', ())]
    if checks:
        sheet(book, prefix+'首次开仓核对', ['收盘日','阶段','条件','当前读数','要求','该项','试算代码','收盘判断'], checks,
              '仅空仓时核验，不改变已有底仓的减仓、接回与退出。通过本项不代表其余条件已满足。')
    restart = result.get('restart')
    if restart:
        sheet(book, prefix+'空仓重启', ['情景','起始日','期初','期末','净收益','回撤','成交','盈利','完整波段','胜率','已平扣最佳','未平损益'],
              [[item['name'],restart['start'],yuan(item['initial']),yuan(item['nav']),item['net'],item['drawdown'],item['fills'],
                item['wins'],item['cycles'],item['rate'],yuan(item['without_best']),yuan(item['floating'])] for item in restart['scenarios']],
              f"从 {restart['requested']} 起首个交易日以原始本金空仓重启，不继承前日委托。常规路径不断仓同期收益 {restart['continuous']:+.3%}。同样本分段，非样本外验证。",
              (2,3,10,11),(4,5,9))
        event_sheet(book, restart['events'], prefix+'重启·')


def ladder_report(book, result, digest):
    main = result['scenarios'][0]
    counts = main['counts']
    total = result['measured'] + result['estimated']
    review = result.get('rolling')
    title = f"{result['selection']['name']} v{result['selection']['version']} · {result['focus'] or '全市场选一'} · {result['start']} 至 {result['end']} · {main['days']} 个交易日"
    sheet(book, '回测结果', ['本金','期末净值','净损益','净收益','最大回撤','盈利轮数','完整波段','胜率','加仓次数','分批止盈次数',
                           '总费用','已平净损益','未平损益','去掉最佳轮后已平损益','最长连亏'],
          [[yuan(main['initial']),yuan(main['nav']),yuan(main['pnl']),main['net'],main['drawdown'],main['wins'],main['cycles'],
            main['rate'],counts.get('add',0),counts.get('take',0),yuan(main['fees']),yuan(main['realized']),yuan(main['floating']),
            yuan(main['without_best']),main['reliability']['longest_loss']]],
          title + '。净损益含费用及未平损益。仅清仓后统计一次胜负。历史样本内模拟，跳空可能超过预算。', (0,1,2,10,11,12,13),(3,4,7))
    rounds = result['cycles'] + ([result['opened']] if result['opened'] else [])
    sheet(book, '波段复盘', ['代码','名称','首买日','清仓日','净损益','波段收益','累计含费买入','浮盈加仓','其中加仓股净损益','分批止盈','持有日','买点','退出依据','行业'],
          [[row['code'],row['name'],row['start'],row.get('end','未平仓'),yuan(row['pnl']),row.get('net'),yuan(row['invested']),
            row.get('adds',0),yuan(row.get('add_pnl')),row.get('takes',0),row['duration'],row['entry'],row.get('exit',row.get('forced')),row['industry']]
           for row in rounds], '波段收益按全部含费买入额计算。加仓股按后进先出配对，按股数分摊卖出费用，已含在本轮损益中。未平或配对中途除权时留空。', (4,6,8),(5,))
    event_sheet(book,result['events'],ladder=True)
    sheet(book, '每日决策', ['日期','市场','代码','持仓市值','剩余现金','净值','回撤','保护价','次日计划','计划股数','计划风险含费','收盘判断',
                            '沪深 300 收盘','指数 MA20','指数 MA60','风险档','加仓压力价'],
          [[point['day'],point['market'],point['code'],yuan(point['value']),yuan(point['cash']),yuan(point['nav']),point['drawdown'],
            yuan(point['stop'] or None),STAGES.get(plan.get('kind')),plan.get('quantity'),yuan(plan.get('risk') or None),point['decision'],
            *[point.get('index',{}).get(key) for key in ('index_close','index_ma20','index_ma60')],
            ('防守' if plan.get('defensive') else '常规') if plan.get('side')=='买' and plan.get('quantity') else None,
            yuan(plan['stop']-plan['gap_buffer']) if plan.get('gap_buffer') else None]
           for point in result['curve'] for plan in (point['plan'] or {},)],
          '收盘定计划，次日开盘验证；盘中触及保护价后只在下一开盘尝试退出，最后一日计划不算成交。',(3,4,5,7,10,16),(6,))
    checks = []
    if review:
        checks.extend([['新增风险','沪深 300 高于 MA20 才买；MA60 不足不买、未站上时不加仓，单票 10%、含费止损预算 0.5%。'],
                       ['浮盈加仓','浮盈 ≥ 1R，保护价再低 1 ATR 仍覆盖全仓含费买入。该压力价不替代保护价。'],
                       ['滚动复核', f"{review['size']} 日窗口盈利 {review['positive']}/{review['count']}，无成交 {review['inactive']} 个。" if review['count'] else '不足 60 个交易日']])
        if review['count']:
            checks.append(['窗口收益',f"中位 {review['median']:+.2%}，最差 {review['worst']:+.2%}，最近 {review['rows'][-1]['net']:+.2%}。"])
            checks.append(['滚动成本压力',f"双费及每边 10 bp 滑点后，原盈利窗口仍盈利 {review['resilient']} 个，所有窗口中位 {review['stress_median']:+.2%}，最差 {review['stress_worst']:+.2%}。"])
            sheet(book,'滚动复核',['起始日','截止日','本金','期末净值','净收益','最大回撤','净损益','其中未平','持有日','成交笔数','已平轮数','盈利轮数',
                              '压力净收益','压力回撤','压力成交笔数'],
                  [[row['start'],row['end'],yuan(main['initial']),yuan(row['path'][-1]),row['net'],row['drawdown'],
                    yuan(row['pnl']),yuan(row['floating']),row['held'],row['fills'],row['cycles'],row['wins'],
                    row['stress']['net'],row['stress']['drawdown'],row['stress']['fills']] for row in review['rows']],
                  f"同一策略每天从空仓起步，完整模拟 {review['size']} 个交易日，期末含浮动盈亏。压力列按双费及每边 10 bp 滑点独立重跑。窗口重叠，不代表未来胜率。",
                  (2,3,6,7),(4,5,12,13))
    bounds = main['reliability'].get('wilson95')
    if bounds:
        checks.append(['胜率 95% Wilson 区间',f'{bounds[0]:.2%} 至 {bounds[1]:.2%}；仅基于完整轮次估计，不是未来胜率预测。'])
    stressed = result['scenarios'][-1]
    parameters(book,dict(result['selection'],boards=result['boards']),digest,
               [['结果指纹',result['fingerprint']],*checks,['费用','佣金万 2.5，最低 5 元；过户费十万分之一，卖出印花税万 5。'],
                ['双费及每边 10 bp 滑点',f"独立重算净收益 {stressed['net']:+.2%}，最大回撤 {stressed['drawdown']:.2%}"],
                ['历史覆盖',f"双源留痕 {result['dual_days']} 日，按板别估算历史涨跌停 {main['estimated_limits']} 次。"],
                ['成交额估算占比',f"{result['estimated']/total:.2%}" if total else '无记录'],
                ['限制','历史 ST、退市及行业覆盖不完整，权益按税前模拟。按保护价计算的风险不保证成交。']])


def backtest(book, result, digest, prefix=''):
    if result['selection']['key'] == 'trend_ladder':
        return ladder_report(book, result, digest)
    base = result['scenarios'][0]
    if result.get('comparison',{}).get('resilience'):
        resilience_sheets(book, result)
    sheet(book, prefix+'回测结果', ['情景', '期初', '期末', '净收益', '最大回撤', '费用', '较常规差额', '成交笔数', '完整波段', '胜率',
                            '平均盈利', '平均亏损', '盈亏比', '单笔期望', '平均占用', '持有日', '空仓日', '已平损益', '浮动损益', '已平扣最大盈利'],
          [[row['name'], yuan(row['initial']), yuan(row['nav']), row['net'], row['drawdown'], yuan(row['fees']),
            yuan(row['delta']), *[row[key] for key in ('fills', 'cycles', 'rate', 'gain', 'loss', 'ratio', 'expected', 'usage', 'held', 'flat')],
            yuan(row['realized']), yuan(row['floating']), yuan(row['without_best'])] for row in result['scenarios']],
          f"{result['start']} 至 {result['end']} · {result['selection']['name']} · {result['focus'] or '全市场选一'} · 不同情景独立重算，未平仓不计胜率。",
          (1, 2, 5, 6, 17, 18, 19), (3, 4, 9, 10, 11, 13, 14))
    if result.get('batch'):
        batch = result['batch']
        sheet(book,'本批索引',['开关','标识','状态','单项报告编号','摘要或跳过原因'],
              [[item['label'],item['key'],'已测',item['id'],item['digest']] for item in batch['members']] +
              [[item['label'],item['key'],'跳过',None,item['reason']] for item in batch['skipped']],
              '本文件为原组。策略台点「同条件对照 → 导出对照 Excel」查看本批汇总。单项报告可按编号查询，跳过项未运行。')
    paired = result.get('comparison')
    if paired:
        rows = []
        if paired.get('changes'):
            title, labels = '组合对照', ('日常参数', '试验组合')
            note = '同日期及本金，两组独立重算。详见「组合参数差异」。不修改日常设置，不将组合效果归到单项。'
        else:
            title = '单项开关对照'
            labels = ['开' if paired[key] else '关' for key in ('original','changed')]
            note = '同日期及本金，仅反转一个开关，独立重算两组路径。该对照为样本内研究，不自动更换策略或修改设置。'
        for label, setting, outcome in [('当前', labels[0], result), ('对照', labels[1], paired['result'])]:
            for item in outcome['scenarios']:
                rows.append([label, setting, item['name'], yuan(item['nav']), item['net'], item['drawdown'],
                             item['fills'], item['cycles'], item['wins'], item['losses'], item['rate'], item['usage'],
                             yuan(item['fees']), yuan(item['without_best']), yuan(item['floating'])])
        sheet(book, title, ['组别', paired['label'], '情景', '期末净值', '净收益', '回撤', '成交', '完整波段', '盈利', '亏损',
                                  '胜率', '资金使用率', '费用', '已平扣最大盈利', '未平损益'], rows,
              note, (3,12,13,14), (4,5,10,11))
        if paired.get('changes'):
            trial_sheet(book,paired['changes'])
        if paired.get('paired_cycles'):
            comparison_sheets(book,result)
    diagnostics(book, result, prefix)
    if result.get('quarters'):
        sheet(book, prefix+'分季检验', ['区间', '开始', '结束', '交易日', '持有日', '期初净值', '期末净值', '净损益', '区间收益', '完整波段', '盈利', '胜率'],
              [[row['label'], row['start'], row['end'], row['days'], row['held'], yuan(row['initial']), yuan(row['nav']),
                yuan(row['pnl']), row['net'], row['cycles'], row['wins'], row['rate']] for row in result['quarters']],
              '按日终净值连续切分，不重置仓位；区间收益含未平损益。波段胜率按清仓日期归属，季度首尾可能不完整。', (5,6,7), (8,11))
    sheet(book, prefix+'波段复盘', ['代码', '名称', '行业', '信号日', '开仓环境', '形态', '评分', '开仓日', '清仓日', '持有日', '初始投入',
                            '减仓', '接回', '净损益', '波段收益', '退出依据','其中配对净差'],
          [[row['code'], row['name'], row['industry'], row['signal'], row['market'], row['entry'], row['score'], row['start'],
            row['end'], row['duration'], yuan(row['invested']), row['trims'], row['restores'], yuan(row['pnl']), row['net'], row['exit'],
            yuan(row.get('matched_pnl'))]
           for row in result['cycles']], '波段收益为该轮净损益除以首次含费投入。减仓、接回不分拆为新波段。', (10, 13, 16), (14,))
    event_sheet(book, result['events'], prefix)
    signal_sheet(book, result, prefix)
    combined = result['paths'].get('both') if base.get('entry_review') else None
    sheet(book, prefix+'每日决策', ['交易日', '环境', '模拟持有', '现金', '市值', '净值', '回撤', '保护价', '双费净值', '滑点净值', '缺价沿用', '日终决策',
                            '次日标的', '动作', '策略得分', '数量', '下界', '上界', '计划止损', '含费止损预算','沪深300累计收益',
                            *(['双费加滑点净值'] if combined else [])],
          [[row['day'], row['market'], row['code'], yuan(row['cash']), yuan(row['value']), yuan(row['nav']), row['drawdown'],
            yuan(row['stop'] or None), yuan(result['paths']['double'][index]), yuan(result['paths']['slip'][index]), row['stale'], row['decision'],
            plan.get('code'), STAGES.get(plan.get('kind')), row.get('score'), plan.get('quantity'),
            *[yuan(plan.get(field) or None) if not combined or plan.get('quantity') or row['code'] else None
              for field in ('low','high','stop','risk')],
            result['benchmark'][index] if result.get('benchmark') else None, *([yuan(combined[index])] if combined else [])]
           for index, row in enumerate(result['curve']) for plan in (row.get('plan') or {},)],
          '日终信号只在下一开盘模拟。盘中触及前一保护价，收盘记录风险，不按止损价倒填；最后一日计划不计成交。',
          (3, 4, 5, 7, 8, 9, 16, 17, 18, 19, 21), (6,20))
    sheet(book, prefix+'分组归因', ['维度', '分组', '盈利数', '完整波段', '胜率', '净损益', '盈亏比', '单笔期望'],
          [[label, row['label'], row['wins'], row['cycles'], row['rate'], yuan(row['pnl']), row['ratio'], row['expected']]
           for label, key in (('环境', 'markets'), ('买点', 'triggers'), ('环境 × 买点','market_entries'))
           for row in result.get(key, ())], '每组按开仓信号日归属。', (5,), (4, 7))
    parameters(book, dict(result['selection'], boards=result['boards']), digest,
               [['结果指纹', result['fingerprint']], ['保持成交路径仅加倍费用', yuan(result['fixed_double'])],
                ['开盘未成交次数', str(base['skipped'])], ['空仓原因天数', str(base['idle'])],
                ['估算限价次数', base['estimated_limits']], ['收盘核验天数', result['verified']],
                ['有双源核验留痕天数', result.get('dual_days')], ['概念覆盖天数', result['topic_days']],
                ['成交额实测记录', result['measured']], ['高抛接回配对净差（已包含在净值内）', yuan(base.get('matched_pnl'))],
                ['沪深300价格涨跌', f"{result['benchmark'][-1]:+.2%}" if result.get('excess') is not None else '未覆盖'],
                ['账户相对沪深300', f"{result['excess']:+.2%}" if result.get('excess') is not None else '未覆盖'],
                ['按前一收盘模拟仓位持有沪深300', f"{result['exposure_benchmark']:.3%}" if result.get('exposure_benchmark') is not None else '未覆盖'],
                ['仓位对照说明', '前一日收盘的股票市值占比 × 沪深300当日价格涨跌，逐日复合，余款无息，未扣指数调仓费用。'],
                *[[row['name']+'首次成交路径分歧', encode(row.get('divergence')) if row.get('divergence') else '数量与方向一致']
                  for row in result['scenarios'][1:]],
                ['估算成交额记录', result['estimated']], ['缺陷', '历史成分、ST 和退市覆盖不完整；权益按税前简化，日线不模拟盘中保证成交。'],
                ['费用口径', '佣金万2.5最低5元，过户费十万分之一，卖出印花税万5；滑点每边10bp向不利方向取整。']],prefix)
    if paired:
        backtest(book, paired['result'], digest, '对照·')


def level_sheet(book, title, records, notice):
    rows = []
    for day, code, name, stock in records:
        plan = stock['plan'] or {}
        levels = stock.get('levels', {})
        rows.append([day, code, name, stock['phase'], stock['quantity'], yuan(stock['mark']), yuan(stock['value']),
                     STAGES.get(plan.get('kind')), plan.get('quantity'),
                     yuan(plan.get('low') or None), yuan(plan.get('high') or None),
                     *[yuan(levels.get(key)) for key in ('support','ma20','peak','atr','first','second','stop','target')],
                     stock['decision'], plan.get('blocked'), stock['stale']])
    sheet(book, title, ['信号日','代码','名称','状态','模拟持股','标记价','市值','次日动作','计划股数','区间下沿','区间上沿',
                        '前10日低点','MA20','前20日高点','ATR14','浮盈1R价','浮盈2R价','保护参考','目标观察位','判断','暂停原因','沿用旧价'],
          rows, notice, (5,6,*range(9,19)))


def portfolio_report(book, result, digest):
    model = result['model']
    stocks = result['portfolio']
    names = {item['code']:item['name'] for item in stocks}
    title = f"{model['name']} v{model['version']} · {result['start']} 至 {result['end']} · {result['focus']}。所有股票共用一份本金，胜率只算已平波段，无已平时留空。"
    sheet(book, '回测结果', ['成本口径','本金','净损益','期末净值','期末现金','净收益','最大回撤','已平损益','未平损益','费用','尝试','成交','已平','胜','胜率','峰值持有只数'],
          [[item['name'], yuan(item['initial']), yuan(item['pnl']), yuan(item['nav']), yuan(item['cash']), item['net'],
            item['drawdown'], yuan(item['realized']), yuan(item['floating']), yuan(item['fees']), item['attempts'],
            item['fills'], item['cycles'], item['wins'], item['rate'], item['max_held']] for item in result['scenarios']],
          title, (1,2,3,4,7,8,9), (5,6,14))
    sheet(book, '分仓损益', ['代码','名称','行业','净损益','对本金贡献','已平损益','未平损益','费用','持有日','建仓','加仓','止盈','退出','已平','胜','胜率','期末股数','期末标记','首买形态','未通过','计划','首买未成','未建仓首因及天数'],
          [[item['code'], item['name'], item['industry'], yuan(item['pnl']), item['contribution'], yuan(item['realized']),
            yuan(item['floating']), yuan(item['fees']), item['held'], *[item['counts'].get(key,0) for key in ('entry','add','take','exit')],
            item['cycles'], item['wins'], item['rate'], (item['opened'] or {}).get('quantity',0), yuan((item['opened'] or {}).get('mark')),
            review['blocked']+review['orders'], review['blocked'], review['orders'], sum(review['missed'].values()),
            '；'.join(f'{name} {count}日' for name,count in sorted(item['reasons'].items(),key=lambda pair:-pair[1]))]
           for item in stocks for review in [item['review']]],
          '逐票损益之和等于总损益。首买只统计样本内仍有下一开盘的空仓日，未平不计输赢。', (3,5,6,7,17), (4,15))
    rounds = result['cycles']+[item['opened'] for item in stocks if item['opened']]
    sheet(book, '波段复盘', ['代码','名称','建仓日','退出日','净损益','累计含费买入','本轮回报','持有日','加仓股净损益','加仓次数','止盈次数','建仓依据','退出依据'],
          [[row['code'], row['name'], row['start'], row.get('end','未平'), yuan(row['pnl']), yuan(row['invested']),
            row.get('net'), row['duration'], yuan(row.get('add_pnl')), row.get('adds',0), row.get('takes',0), row['entry'],
            row.get('exit','期末按收盘估值')] for row in rounds],
          '同日不同股票独立成轮。加仓股损益是本轮损益的组成部分，不重复加总。', (4,5,8), (6,))
    event_sheet(book, result['events'], ladder=True)
    sheet(book, '每日总账', ['收盘日','市场','持有代码','现金','持仓市值','净值','仓位','回撤','次日预留','计划双边金额','沪深300','指数MA20','指数MA60'],
          [[row['day'], row['market'], row['code'], yuan(row['cash']), yuan(row['value']), yuan(row['nav']), row['exposure'],
            row['drawdown'], yuan(row['reserved']), yuan(row['turnover']), *[row['index'][key] for key in ('index_close','index_ma20','index_ma60')]]
           for row in result['curve']], '净值 = 模拟现金 + 各票收盘市值。次日预留按区间上沿含费计算，不预支卖款。', (3,4,5,8,9), (6,7))
    level_sheet(book, '每日分仓', ((row['day'], code, names[code], stock) for row in result['curve'] for code, stock in row['stocks'].items()),
                '技术位仅供解释。只有计划股数为正才尝试下一开盘；退出优先，未满足区间不成交。最后一天计划不计成交。')
    sheet(book, '滚动复核', ['起始日','截止日','净收益','压力净收益','最大回撤','模拟成交','盈利轮数','已平轮数'],
          [[row['start'],row['end'],row['net'],row['stress']['net'],row['drawdown'],row['fills'],row['wins'],row['cycles']]
           for row in result['rolling']['rows']], '每天从同一本金空仓开始，推演 60 个交易日。窗口高度重叠，不能当作独立样本。', percentages=(2,3,4))
    parameters(book, dict(result['selection'],boards=result['boards']),digest,
               [['自选模型', model['name']+' v'+model['version']], ['指定股票',result['focus']],
                ['指纹',result['fingerprint']],['收盘留痕 / 双源天数', f"{result['verified']} / {result['dual_days']}"],
                ['估算成交额记录',result['estimated']],['费用','佣金万2.5最低5元，过户费十万分之一，卖出印花税万5。'],
                ['局限','按指定清单回放，可能存在事后选股、历史成分与退市样本偏差，日线不模拟盘中保证成交。'],
                *[['规则',rule] for rule in model['rules']]])


def build(record):
    book = Workbook()
    book.remove(book.active)
    book.properties.creator = '波段助手'
    book.properties.created = datetime.fromisoformat(record['day'])
    if record['kind'] == 'study' and 'portfolio' in record['payload']:
        portfolio_report(book, record['payload'], record['digest'])
    elif record['kind'] == 'study':
        backtest(book, record['payload'], record['digest'])
    elif record['kind'] in ('daily', 'replay'):
        daily(book, record['payload'], record['digest'], record['kind']=='replay')
    else:
        raise ValueError('请选择收盘、回放或回测记录导出')
    return pack(book, record['day'])


def pack(book, day):
    source, output = io.BytesIO(), io.BytesIO()
    book.save(source)
    with ZipFile(source) as packed, ZipFile(output, 'w') as stable:
        for name in packed.namelist():
            raw = packed.read(name)
            if name == 'docProps/core.xml':
                import re
                raw = re.sub(rb'(<dcterms:modified[^>]*>)[^<]+', rb'\g<1>' + day.encode() + b'T00:00:00Z', raw)
            stable.writestr(ZipInfo(name), raw, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def export(record, folder, *, as_json=False):
    if signature(record['payload']) != record['digest']:
        raise ValueError('结果与保存摘要不一致，停止导出')
    raw = (encode({key: record[key] for key in ('kind','day','digest','payload')}).encode('utf8') if as_json
           else build(record))
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    label = {'daily': '次日计划', 'study': '策略回测', 'replay': '历史回放'}[record['kind']]
    extension = 'json' if as_json else 'xlsx'
    path = folder / f"策略台_{label}_{record['day']}_{record['digest'][:12]}.{extension}"
    return save_file(path, raw)


def save_file(path, raw):
    if path.exists():
        if path.read_bytes() == raw:
            return dict(file=str(path))
        raise ValueError('同名报告已被修改，请先为原文件改名后再导出')
    with NamedTemporaryFile(dir=path.parent, delete=False, suffix='.tmp') as temp:
        temp.write(raw)
        temp.flush()
        os.fsync(temp.fileno())
    try:
        os.rename(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    return dict(file=str(path))
