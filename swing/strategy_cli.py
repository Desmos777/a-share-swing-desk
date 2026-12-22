"""Terminal entry points for the same strategy service used by the desktop."""

import argparse
import json
import sys
import unicodedata
from contextlib import closing

import maintenance
import market
import market_sources
import strategy_calendar
import strategy_health
import strategy_store
from strategy_api import TRIAL_KEY


def parser():
    root = argparse.ArgumentParser(description='波段策略台 · 本机研究与手动执行')
    commands = root.add_subparsers(dest='command', required=True)
    commands.add_parser('doctor', help='只读自检')
    commands.add_parser('checkpoint', help='创建并核验策略、行情及工具库备份')
    commands.add_parser('verify-backup', help='只读复核策略台备份').add_argument('--name')
    commands.add_parser('coverage', help='显示多源采集覆盖率')
    commands.add_parser('calendar', help='核验或补齐深交所下一交易日安排，不改变行情与策略设置')
    commands.add_parser('check', help='只读复核已锁定目标的盘中报价')
    commands.add_parser('forward-status', help='查看可选前瞻对照的封存进度，不启动新一轮')
    commands.add_parser('forward-capture', help='重试已登记前瞻对照的当日收盘封存，不补历史')
    commands.add_parser('tushare-config', help='通过本地加密存储设置访问凭据')
    sync = commands.add_parser('sync-all', aliases=['update'], help='限速多源行情更新，收盘后保存决策')
    sync.add_argument('--scheduled', action='store_true')
    daily = commands.add_parser('daily', help='最近收盘决策和 Excel')
    replay = commands.add_parser('replay', help='按当前策略重算指定日，不改变锁定目标')
    replay.add_argument('day')
    study = commands.add_parser('backtest', help='按当前策略运行波段回测')
    study.add_argument('--start')
    study.add_argument('--end')
    study.add_argument('--cash')
    study.add_argument('--code', help='指定一只或多只股票代码，逗号分隔；省略则使用当前自选组合')
    study.add_argument('--trial', action='append', default=[], help=argparse.SUPPRESS)
    options = study.add_mutually_exclusive_group()
    options.add_argument('--compare', help=argparse.SUPPRESS)
    options.add_argument('--compare-all', dest='compare', action='store_const', const='*', help=argparse.SUPPRESS)
    options.add_argument('--compare-trial', dest='compare', action='store_const', const=TRIAL_KEY, help=argparse.SUPPRESS)
    study.add_argument('--restart', help=argparse.SUPPRESS)
    study.add_argument('--rank-test', action='store_true', help=argparse.SUPPRESS)
    study.add_argument('--resilience', action='store_true', help=argparse.SUPPRESS)
    record = commands.add_parser('export', help='输出已保存的快照，不重新计算')
    record.add_argument('id', type=int)
    review = commands.add_parser('review', help='核对同条件单项试验或一份组合试验并导出 Excel，不重算行情')
    review.add_argument('id', type=int)
    audit = commands.add_parser('audit-prices', help='收盘后按报告编号向腾讯和新浪逐笔复核历史行情，不改库')
    audit.add_argument('ids', type=int, nargs='+', metavar='ID')
    for command in (daily, replay, study, record):
        command.add_argument('--json', action='store_true', help='同时输出可复核的 JSON（金额及价格单位分）')
    return root


def trial_options(items):
    result = {}
    for item in items:
        key, separator, text = item.partition('=')
        if not key or not separator or key in result:
            raise ValueError('每项 --trial 按 参数=值 填写，不可重复指定同一参数')
        try:
            value = json.loads(text)
        except ValueError:
            value = None
        if type(value) not in (bool, int, float):
            raise ValueError('--trial 仅接受 true、false 或数字')
        result[key] = value
    return result


def table(rows):
    def width(value):
        return sum(2 if unicodedata.east_asian_width(letter) in ('F', 'W') else 1 for letter in value)
    values = [[str(value) if value is not None else '—' for value in row] for row in rows]
    sizes = [max(map(width,column)) for column in zip(*values,strict=True)]
    for row in values:
        print('  '.join(value+' '*(size-width(value)) for value,size in zip(row,sizes)).rstrip())


def show_changes(changes):
    def text(value):
        return ('开' if value else '关') if type(value) is bool else value
    table([['参数', '原组 · 当时日常', '对照 · 试验组合']] +
          [[row['label'], text(row['original']), text(row['changed'])] for row in changes])


def present(record, as_json):
    import strategy_report
    data = record['payload']
    if record['kind'] == 'study':
        model = data.get('model') or data['selection']
        print(f"{model['name']} v{model['version']} · {data['start']} 至 {data['end']} · {data['focus'] or '全市场选一'}")
        ladder = data['selection']['key'] == 'trend_ladder'
        base = data['scenarios'][0]
        if ladder:
            win_rate = f"{base['rate']:.2%}" if base['cycles'] else '—'
            print(f"扣费净损益 {base['pnl']/100:+,.2f} 元 · 收益 {base['net']:+.2%} · 最大回撤 {base['drawdown']:.2%} · "
                  f"胜率 {win_rate}（{base['wins']}/{base['cycles']}）")
            if review := data.get('rolling'):
                if review['count']:
                    print(f"每日空仓起步 {review['size']} 日 · 盈利 {review['positive']}/{review['count']}，无成交 {review['inactive']}，"
                          f"中位 {review['median']:+.2%}，最差 {review['worst']:+.2%}，最近 {review['rows'][-1]['net']:+.2%}。窗口重叠。")
                    print(f"双费及每边滑点 10 bp 后仍盈利 {review['resilient']} 个，全部窗口中位 {review['stress_median']:+.2%}，最差 {review['stress_worst']:+.2%}。")
                else:
                    print(f"不足 {review['size']} 个交易日，暂无滚动复核。")
        else:
            table([['情景','净值(元)','收益','回撤','成交','已平波段','胜率','差额(元)']] +
                  [[row['name'], f"{row['nav']/100:,.2f}", f"{row['net']:.2%}", f"{row['drawdown']:.2%}",
                    row['fills'], row['cycles'], f"{row['rate']:.2%}" if row['cycles'] else '—', f"{row['delta']/100:+,.2f}"]
                   for row in data['scenarios']])
        counts = base['counts']
        actions = ('entry','add','take','exit') if ladder else ('entry','trim','restore','exit')
        stages = dict(strategy_report.STAGES, entry='建仓')
        print('常规成交 · ' + '、'.join(f'{stages[key]} {counts.get(key,0)}' for key in actions))
        print(f"持有 {base['held']} 日、空仓 {base['flat']} 日；去最大盈利后的已平损益 {base['without_best']/100:+,.2f} 元")
        print(f"{base['days']} 日中有 {data['verified']} 日收盘留痕、{data.get('dual_days',0)} 日双源核验、{data['topic_days']} 日有同日概念。")
        if data.get('portfolio'):
            print(f"共用一份本金，未平不计胜率 · 双费及每边滑点 10 bp 后净收益 {data['scenarios'][-1]['net']:+.2%}")
            table([['代码','名称','首买信号','通过','建仓','加仓','止盈','退出','胜/已平','净损益(元)']] +
                  [[item['code'],item['name'],review['blocked']+review['orders'],review['orders'],review['fills'],
                    *[item['counts'].get(key,0) for key in ('add','take','exit')],f"{item['wins']}/{item['cycles']}",
                    f"{item['pnl']/100:+,.2f}"] for item in data['portfolio'] for review in [item['review']]])
            for item in data['portfolio']:
                if not item['fills']:
                    print(item['code'],'未建仓 · 首因天数：',item['reasons'],'开盘未成交：',item['skipped'])
        if data.get('comparison'):
            paired = data['comparison']
            other = paired['result']['scenarios'][0]
            if paired.get('changes'):
                show_changes(paired['changes'])
                print('组合对照：期末净值差（试验减日常）' + f"{(other['nav']-base['nav'])/100:+,.2f} 元 · 不更改设置")
                table([['成本情景','原组净收益','试验净收益','试验减原组(元)']] +
                      [[first['name'],f"{first['net']:+.3%}",f"{second['net']:+.3%}",f"{(second['nav']-first['nav'])/100:+,.2f}"]
                       for first,second in zip(data['scenarios'],paired['result']['scenarios'],strict=True)])
            else:
                print(f"开关对照：{paired['label']} {'开' if paired['original'] else '关'} → {'开' if paired['changed'] else '关'} · 不更改设置")
            rate = f"{other['rate']:.2%}" if other['cycles'] else '—'
            print(f"对照净值 {other['nav']/100:,.2f} 元，收益 {other['net']:.3%}，回撤 {other['drawdown']:.3%}，{other['fills']} 笔，{other['cycles']} 轮，胜率 {rate}")
            if pairs := paired.get('paired_cycles'):
                print('同股、同首买投入、同开平日期 · 原组减对照（元）')
                print(f"可比 {len(pairs['rows'])} 轮 {pairs['aligned']/100:+,.2f}；其余已平 {pairs['unmatched']/100:+,.2f}；"
                      f"期末未平 {pairs['floating']/100:+,.2f}；净值差 {pairs['total']/100:+,.2f}")
                print(f"已接回部分的配对净差：原组 {base['matched_pnl']/100:+,.2f}，对照 {other['matched_pnl']/100:+,.2f}，已计入损益。")
        if checks := data.get('comparison',{}).get('resilience'):
            from strategy_resilience import title
            print('同样本稳健性复核 · 每行两组独立重跑，压力含双费和双边各 10 bp 滑点')
            table([['复核条件','原组','对照','原组压力','对照压力','对照盈利/完整']] +
                  [[title(case),f"{first['normal']['net']:+.3%}",f"{second['normal']['net']:+.3%}",
                    f"{first['both']['net']:+.3%}", f"{second['both']['net']:+.3%}",
                    f"{second['normal']['wins']}/{second['normal']['cycles']}"]
                   for case in checks['cases'] for first,second in [(case['original'],case['alternative'])]])
        if base.get('entry_review') and not ladder:
            rows = [('原组', base)]
            if data.get('comparison'):
                rows.append(('对照', other))
            print('首买核对 · 只看区间内还有下一开盘的收盘日，不含减仓、接回和末日计划')
            table([['组别','有次日','已持有','空仓','无首买','首买拦截','已发计划','未成交','首买成交','开盘成交率','已平/未平']] +
                  [[label, check['days'],check['held'],check['flat'],check['waiting'],check['blocked'],check['orders'],
                    sum(check['missed'].values()),check['fills'],f"{check['match_rate']:.2%}" if check['orders'] else '—',
                    f"{row['cycles']}/{int(check['open_cycle'])}"] for label,row in rows for check in [row['entry_review']]])
            for label, row in rows:
                check = row['entry_review']
                if check['missed']:
                    print(label+'首买未成交：' + '、'.join(f'{key} {count} 次' for key,count in check['missed'].items()))
                if check['pending']:
                    print(label+'末日另有首买计划，尚无下一开盘，不计为成交或失败。')
        if data.get('restart'):
            groups = [('当前', data)]
            if data.get('comparison'):
                groups.append(('对照', data['comparison']['result']))
            print(f"{data['restart']['start']} 起空仓重启，仍用原始本金 · 不是样本外验证")
            table([['组别','同期连续收益','重启收益','重启回撤','重启盈利/完整','重启双费+滑点']] +
                  [[label, f"{tail['continuous']:+.3%}", f"{normal['net']:+.3%}", f"{normal['drawdown']:.3%}",
                    f"{normal['wins']}/{normal['cycles']}", f"{tail['scenarios'][-1]['net']:+.3%}"]
                   for label, result in groups for tail in [result['restart']] for normal in [tail['scenarios'][0]]])
        if data.get('ranks'):
            groups = [('原组',data)]
            if data.get('comparison'):
                groups.append(('对照',data['comparison']['result']))
            print('固定候选顺位，逐组独立试算，顺位不足则等待，不按结果改选。')
            table([['组别','顺位','首买','盈利/完整','胜率','净收益','最大回撤','双费+滑点','去最佳已平(元)']] +
                  [[label, trial['rank'], normal['entry_review']['fills'], f"{normal['wins']}/{normal['cycles']}",
                    f"{normal['rate']:.2%}" if normal['cycles'] else '—', f"{normal['net']:+.3%}",
                    f"{normal['drawdown']:.3%}",f"{trial['both']['net']:+.3%}",f"{normal['without_best']/100:+,.2f}"]
                   for label,group in groups for trial in group['ranks'] for normal in [trial['normal']]])
        if not base['fills'] and not data.get('portfolio'):
            print('未成交：',base['skipped'],'空仓：',base['idle'])
    elif record['kind'] in ('daily','replay'):
        snapshot = data['snapshot']
        regime = snapshot['regime']
        print(f"{snapshot['day']} · {snapshot['config']['name']} · {regime['label']} / {regime['route']} · {regime['reason']}")
        print('强势行业：', '、'.join([item['industry'] for item in snapshot['groups'] if item['strong']][:5]) or '暂无')
        if data['pinned']:
            print('只跟踪：',data['pinned']['code'], '已结束' if data['pinned']['closed'] else data['pinned']['reason'])
        rows = strategy_report.plan_rows(data)
        columns = (0, 1, 2, 21, 4, 5, 6, 7, 8, 10, 11, 12, 13, 14, 15, 16)
        table([[strategy_report.PLAN[index] for index in columns]] +
              [[f'{row[index]:.2f}' if isinstance(row[index], float) else row[index] for index in columns] for row in rows])
        print((not data['pinned'] and snapshot['why']) or '开盘越界不追。请核对实际资金、股数及 T+1。')
        if data.get('basket'):
            basket = data['basket']
            print('自选组合 ·',basket['paused'] or f"模拟净值 {basket['nav']/100:,.2f} 元")
            for code, stock in basket['stocks'].items():
                print(code, stock['phase'], '持有',stock['quantity'], '股 ·',stock['decision'])
        if record['kind'] == 'replay':
            print('历史重算，不是当前计划。')
    else:
        raise ValueError('请选择收盘决策、历史回放或回测记录')
    for use_json in ([False, True] if as_json else [False]):
        print(strategy_report.export(record, market.ROOT/'output', as_json=use_json)['file'])


def present_review(index, registry):
    import strategy_review
    with closing(maintenance.readonly(market.DATA/'strategy_desk.sqlite3')) as history:
        history.execute('BEGIN')
        result = strategy_review.review(strategy_store.Store(history,registry),index)
    print(f"同条件对照 · 原组 #{index} · {result['focus'] or '全市场选一'} · {result['start']} 至 {result['end']}")
    print('原组交易板：'+'、'.join(result['config']['boards'])+'；原组参数：'+json.dumps(result['config']['params'],ensure_ascii=False))
    print(result['overview'])
    if result.get('changes'):
        show_changes(result['changes'])
    table([['编号','组别' if result.get('changes') else '单项改动','首买','盈利/完整','胜率','净收益','回撤','双费加滑点','较原组(元)']] +
          [[row['id'],row['label'],row['buys'],f"{row['wins']}/{row['cycles']}",
            f"{row['rate']:.2%}" if row['cycles'] else '—',f"{row['net']:+.3%}",f"{row['drawdown']:.3%}",
            f"{row['stressed']:+.3%}" if row['stressed'] is not None else '—', f"{row['delta']/100:+,.2f}"]
           for row in result['rows']])
    if result.get('batch'):
        print('仅统计这次运行的逐项对照，未改变策略。')
        for skipped in result['batch']['skipped']:
            print('跳过：'+skipped['label']+' · '+skipped['reason'])
    elif not result.get('changes'):
        print(f"另有 {len(result['excluded'])} 份未合并，原因见 Excel。只查同截止日的最近 50 份其他回测，不自动更改策略。")
    if len(result['rows'])>1:
        print('首买计划按信号日分类。双方均空仓时区分新增、原组独有或改选；较早已持仓的另列。逐笔见对照 Excel。')
        changes = [['编号',*strategy_review.ENTRY_GROUPS]]
        for row in result['rows'][1:]:
            counts = {group['label']:len(group['items']) for group in row['entry_changes']}
            changes.append([row['id'],*[counts.get(label,0) for label in strategy_review.ENTRY_GROUPS]])
        table(changes)
    print(strategy_review.export(result,market.ROOT/'output')['file'])


def synchronize(args):
    import strategy_desk
    with closing(strategy_store.market_writer()) as source:
        market.seed(source)
        market.ensure_public_history(source)
        if args.scheduled:
            if strategy_calendar.due(source, market.now()) != 'full' or market_sources.sync_locked():
                print('无需重复同步，未改动决策')
                return 0
            kind = 'full'
        else:
            gate = strategy_calendar.manual_status(source, busy=market_sources.sync_locked())
            if not gate.get('kind'):
                print(gate['message'])
                return 1
            kind = gate['kind']
        message = strategy_desk.sync(source, kind)
        print(message)
        if any(issue in message for issue in ('决策未保存','决策未发布','Excel 未导出','前瞻未封存')):
            return 2
    return 0


def run(args):
    command = args.command
    if command == 'doctor':
        return strategy_health.report()
    if command == 'checkpoint':
        print('已备份并核验：', strategy_health.checkpoint())
        return 0
    if command == 'verify-backup':
        print('备份通过核验：',strategy_health.verify_backup(args.name))
        return 0
    if command in ('sync-all','update'):
        return synchronize(args)
    if command == 'tushare-config':
        import market_key
        market_key.configure()
        with closing(strategy_store.market_writer()) as source, source:
            market.seed(source)
            source.execute("DELETE FROM source_status WHERE provider='Tushare' AND status='denied'")
        return 0
    import strategy_desk as desk
    if command == 'review':
        present_review(args.id,desk.REGISTRY)
        return 0
    if command == 'export':
        with strategy_store.connect(desk.REGISTRY) as store:
            print('历史记录原样导出，请按信号日期核对，不作为实时提示。')
            present(store.get(args.id), args.json)
        return 0
    with closing(maintenance.readonly(market.DATA/'market.sqlite3')) as source:
        source.execute('BEGIN')
        if command == 'calendar':
            print(desk.refresh_calendar(source))
            return 0
        if command == 'coverage':
            print(json.dumps(strategy_calendar.status(source, busy=market_sources.sync_locked()),ensure_ascii=False,indent=2))
            return 0
        if command == 'audit-prices':
            import strategy_audit
            if len(args.ids) > 10:
                raise ValueError('一次最多复核 10 份报告')
            with closing(maintenance.readonly(market.DATA/'strategy_desk.sqlite3')) as history:
                history.execute('BEGIN')
                store = strategy_store.Store(history, desk.REGISTRY)
                records = [store.get(index) for index in dict.fromkeys(args.ids)]
            def notify(step, total):
                if step == total or step % 10 == 0:
                    print(f'已检查 {step}/{total} 个代码（含指数）',flush=True)
            summary, path = strategy_audit.audit(source, records, notify)
            table([['范围','核对行数','两源一致','待核对'],*summary])
            print('本次是事后复核，不替代原日留痕，不修改主库。')
            print(path)
            return 2 if any(row[-1] for row in summary) else 0
        with strategy_store.connect(desk.REGISTRY) as store:
            if command in ('forward-status','forward-capture'):
                trial = desk.handle(command, {}, source, store)
                if trial.get('message'):
                    print(trial['message'])
                if not trial['active']:
                    print('当前未启用前瞻对照')
                    return 0
                print(f"{trial['protocol']['label']} · 已封存 {trial['days']} 日 · 下一交易日 {trial['next_day']}")
                if trial['protocol'].get('changes'):
                    show_changes(trial['protocol']['changes'])
                if trial['missed']:
                    print('前瞻有缺口，不补造交易。请结束原轮后重新登记。')
                    return 2
                for label,group in zip(('原组','对照'),trial['groups']):
                    base=group['scenarios'][0]
                    print(f"{label}：净值 {base['nav']/100:,.2f} 元 · 盈利/完整 {base['wins']}/{base['cycles']} · 双费加滑点 {group['scenarios'][-1]['net']:+.2%}")
                return 0
            if command == 'check':
                print(json.dumps(desk.watch(source, store),ensure_ascii=False,indent=2))
                return 0
            receipt = desk.latest(source)
            if not receipt:
                raise ValueError('尚无收盘核验，请先运行 sync-all')
            if command == 'backtest':
                state = store.read()
                end = args.end or receipt['day']
                start = args.start or max(end[:4]+'-01-01', source.execute('SELECT min(day) FROM bars').fetchone()[0])
                initial = args.cash or f"{state['config']['nav']/100:.2f}"
                trial = trial_options(args.trial)
                codes = args.code if args.code is not None else [item['code'] for item in (state.get('basket') or {}).get('members', [])]
                result = desk.study(source, store, dict(start=start, end=end, initial=initial, codes=codes,
                                                       trial=trial, compare=args.compare, restart=args.restart, rank_test=args.rank_test,
                                                       resilience=args.resilience, revision=state['revision']))
                if trial:
                    role = '对照组' if args.compare == TRIAL_KEY else '原组'
                    print(f'仅本次回测{role}使用以下试验参数，未修改日常选股或锁定目标：',json.dumps(trial,ensure_ascii=False))
            else:
                result = desk.overview(source, store, args.day if command == 'replay' else None)
                if result['warning']:
                    print(result['warning'])
                elif result.get('window'):
                    period = result['window']
                    print('适用交易日：',period['session'], strategy_calendar.pin_warning(period) or '09:00 前锁定，09:30–09:35 复核。')
            present(store.get(result['id']), args.json)
            if command == 'backtest' and result.get('batch'):
                present_review(result['id'],desk.REGISTRY)
    return 0


def main():
    args = parser().parse_args()
    try:
        return run(args)
    except Exception as error:
        maintenance.record(args.command, error)
        message = str(error) if isinstance(error, (ValueError, PermissionError, FileNotFoundError)) else type(error).__name__
        print('操作失败：', message, '请查看 docs/USAGE.md',file=sys.stderr)
        return 1
