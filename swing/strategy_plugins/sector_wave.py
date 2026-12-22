"""Follow leading industries via pullbacks, resumption and volume-confirmed breakouts."""

import math

from strategy_api import Direction, EntryCheck, Intent, Option, Regime, Signal, Spec


SPEC = Spec(
    key='sector_wave', name='强势板块波段', version='1.2',
    description='先找持续走强的板块，回踩企稳或放量突破就发出试算计划；趋势完整时不因换榜离场。',
    holding='趋势未破不换股。MACD 上扬、CCI 超买且远离 MA10，或板块退潮且冲高回落时考虑高抛。仅在回踩再确认且覆盖费用后接回。',
    rules=(
        '全 A 宽度、成交额变化、创新高低、指数趋势与风险扩散综合分档。常规切换连续两日确认，极端风险立即暂停。',
        '可选指数择时仅约束从空仓首次买入，指数等于或低于 MA20、读数缺失均不新开；已有底仓仍按原信号管理。',
        '行业按公告可见日每日重新分组，近5/20日超额、成交额占比变化、上涨覆盖、持续性、领涨联动、修复能力权重为20/20/15/15/15/10/5%。',
        '行业排名达标且有相对强度，个股站在 MA20 上方、均线走强，不跌穿前10日低点，5日或20日相对表现达标。无估值上限，公告和交易风险仍检查。',
        '回踩：ATR 动态靠近均线或支撑。MACD 回落、CCI 低位、RSI 降温、KDJ 企稳默认四选一，可选择确认项与所需数量；缩量、支撑、深度、企稳打分。企稳默认另需 30 分，可改为只计入总分。',
        '突破：站上前20日高点或突破后两日内仍守住，量比达标、收强且偏离不过大。负柱连续恶化、低点加速下移均禁止低吸。',
        '排序：行业强度 35%、对应形态质量 35%、相对强度 20%、低点抬高和量比各 5%；同日概念共振最多加 2 分。分数不是胜率。',
        '止损只上移，触线、跌穿前10日低点、关键均线失守或极端风险优先退出。启用波段做 T 时，冲高转弱或高位过热可减约三分之一，低于上次减仓价且重新出现回踩买点才接回。',
    ),
    options=(
        Option('industry_top', '板块排名前 (%)', 30, '按当日合格行业数量计算，仍需相对强度', 10, 50, 5),
        Option('weak_market', '弱市允许逆势强股', True, '开启时需板块和个股近 5 日均上涨、行业宽度至少 55%；关闭时弱市只管理原目标，不开仓或接回'),
        Option('weak_breakout', '弱市首买只看放量突破', False, '只在弱势下跌时跳过归为回踩的首次买点。两种形态同时达标仍归回踩。已有底仓按原规则管理，不覆盖弱市禁买开关'),
        Option('index_ma20', '沪深 300 站上 MA20 才开仓', False, '仅首次开仓要求指数收盘高于含当日的 20 日均线。不影响减仓、接回和退出；可在回测中单独对照'),
        Option('prefer_payoff', '优先空间覆盖风险', False, '同为可买时，先看区间上沿到观察位的扣费净差是否至少等于保护价风险，再比较能否分仓和策略分。不删除其他合格机会'),
        Option('prefer_split', '优先可分仓做 T', True, '只管排序，股数够分两份的优先。是否做 T 另设开关；不为凑手数放大风险'),
        Option('liquidity', '日均成交额下限 (亿)', 1., '20 日均成交额，历史缺少实测时用典型价格估算', .5, 10., .5),
        Option('pullback', '启用回踩买点', True, '接近支撑并有技术确认，不要求恰好站上 MA10'),
        Option('tolerance', '支撑容差 (ATR)', 1.5, '数值越大，允许离均线或前期支撑越远', .5, 2.5, .1),
        Option('quality', '回踩最低分', 43, '缩量、支撑、深度和企稳的平均分', 30, 80, 1),
        Option('soft_stability', '企稳只计分', False, '开启后企稳仍占回踩总分的 25%，不再单独要求 30 分。仍拒绝急跌、负柱连续下陷及低点加速下移'),
        Option('breakout', '启用突破买点', True, '允许强势放量突破，不必等到深度回踩'),
        Option('volume', '突破最低量比', 1.15, '突破日成交量 ÷ 前5日均量', 1., 2.5, .05),
        Option('gap', '开盘上浮容差 (ATR)', .35, '给次日正常波动留空间，最高不超过信号收盘价的2%', 0., .8, .05),
        Option('trailing', '跟踪止损距离 (ATR)', 2.2, '离收盘价的波幅倍数；上移止损不会下调', 1., 3.5, .1),
        Option('swing_t', '启用波段做 T', True, '关闭后只持有到退出，不做部分高抛或接回。保留相同的选股排序、过热防追和保护价规则，可单项对照'),
        Option('trim', '过热偏离 (ATR)', 1.2, 'MACD 上扬和 CCI 超买时，偏离 MA10 到这一水平才考虑减仓', .5, 3., .1),
        Option('macd', 'MACD 回落', True, '柱体低于昨日，连续三根负柱下陷仍禁止新增'),
        Option('cci', 'CCI 低位', True, 'CCI14 不高于此前 20 日的 35% 分位'),
        Option('rsi', 'RSI 降温', True, 'RSI14 下降且不高于此前 20 日的 55% 分位'),
        Option('kdj', 'KDJ 企稳', True, 'J 值不再下行且 K 值低于 85'),
        Option('confirm_count', '回踩至少确认几项', 1, '默认任一满足。选满 4 项即全部同时满足，不影响突破买点', 1, 4, 1),
    ))

WEIGHTS = {'excess5': .20, 'excess20': .20, 'flow': .15, 'breadth': .15, 'persistence': .15, 'link': .10, 'repair': .05}
ROUTES = {'强势上涨': '主线进攻', '震荡上涨': '回踩或突破', '横盘震荡': '区间波段',
          '弱势下跌': '只看逆势强股', '极端风险': '退出优先', '数据不足': '暂停新增', '等待确认': '暂停新增'}


def clip(value):
    return min(1., max(0., float(value)))


def percentiles(groups, key):
    ordered = sorted(groups, key=lambda row: row[key])
    result = {}
    start = 0
    while start < len(ordered):
        stop = start + 1
        while stop < len(ordered) and ordered[stop][key] == ordered[start][key]:
            stop += 1
        rank = .5 if len(ordered) == 1 else (start + stop - 1) / (2 * (len(ordered) - 1))
        result.update((item['industry'], rank) for item in ordered[start:stop])
        start = stop
    return result


def market_score(row):
    trend = (clip(.5 + row['index20'] / .16) + clip(.5 + row['index_gap'] / .08)) / 2
    if row['index_width'] is not None:
        trend = .75 * trend + .25 * row['index_width']
    return round(25 * trend + 25 * row['width3'] + 15 * row['rise3'] + 10 * clip(.5 + 3 * row['expansion3'])
                 + 10 * clip(.5 + 5 * row['amount5'] * (row['rise'] - .5)) + 10 * clip(1 - 4 * row['risk3'])
                 + 5 * clip(1 - row['volatility'] / .025), 2)


def phase(row):
    if row['excess5'] < -.015 and (row['breadth'] < .40 or row['ret5'] < 0):
        return '退潮期'
    if row['ret20'] > 0 and (row['breadth'] < .38 or row['above'] < .38):
        return '分化期'
    if row['ret5'] > .09 or row['ret20'] > .25:
        return '加速期'
    if row['excess20'] > 0 and row['ret20'] > 0 and row['above'] >= .5 and row['persistence'] >= .4:
        return '主升期' if row['excess10'] > 0 and row['ret10'] > 0 and row['above'] >= .60 else '确认期'
    if row['excess5'] > 0 and row['flow'] > 0 and row['breadth'] >= .45:
        return '启动期'
    return '沉寂期'


class SectorWave:
    def __init__(self, options):
        if not (options['pullback'] or options['breakout']):
            raise ValueError('至少启用回踩或突破中的一种买点')
        if options['pullback'] and sum(options[key] for key in ('macd','cci','rsi','kdj')) < options['confirm_count']:
            raise ValueError('启用的辅助指标数量小于回踩所需确认数量')
        self.options = options
        self.holding = SPEC.holding if options['swing_t'] else '本轮只持有至退出，不做部分高抛和接回。触及保护价、破位或极端风险优先退出。'

    def regime(self, metrics, recent):
        if metrics['issues']:
            return Regime('数据不足', ROUTES['数据不足'], '数据不足', None, False, False, '；'.join(metrics['issues']))
        score = market_score(metrics)
        severe = (metrics['index_day'] <= -.035 or (metrics['rise'] < .12 and metrics['down3'] >= .30)
                  or (metrics['lower_rate'] is not None and metrics['limit_count'] >= .90*metrics['total'] and metrics['lower_rate'] >= .06))
        raw = '极端风险' if severe else '强势上涨' if score >= 72 else '震荡上涨' if score >= 57 else '横盘震荡' if score >= 40 else '弱势下跌'
        label = '等待确认'
        last = None
        for candidate in [item.raw for item in recent[-5:]] + [raw]:
            if candidate == '数据不足':
                label = '等待确认'
            elif candidate == '极端风险' or last == candidate:
                label = candidate
            last = candidate
        reason = '风险优先，停止新增' if severe else f'当日为{raw}，等待连续两日确认' if raw != label else '连续两日确认'
        if label == '弱势下跌' and not self.options['weak_market']:
            return Regime(label, '弱市不新增', raw, score, False, False, reason + '；弱市只管理原目标')
        return Regime(label, ROUTES[label], raw, score, label not in ('等待确认', '极端风险'), label == '极端风险', reason)

    def rank(self, groups, prior):
        ranks = {key: percentiles(groups, key) for key in WEIGHTS}
        scores = {row['industry']: sum(weight * ranks[key][row['industry']] for key, weight in WEIGHTS.items())
                  for row in groups}
        ranked = sorted(groups, key=lambda item: (-scores[item['industry']], item['industry']))
        result = []
        limit = math.ceil(len(ranked) * self.options['industry_top'] / 100)
        for rank, row in enumerate(ranked, 1):
            name = row['industry']
            stage = phase(row)
            strong = (rank <= limit and stage not in ('分化期','退潮期','沉寂期')
                      and (row['excess5'] > 0 or row['excess10'] > 0) and row['above'] >= .45
                      and (row['ret5'] > 0 or row['ret20'] > 0))
            result.append(Direction(name, scores[name] * 100, stage, strong, rank, prior[name]-rank if name in prior else None))
        return tuple(result)

    def scope(self, frame):
        return frozenset(item.industry for item in frame.directions.values() if item.strong)

    def opening_checks(self, frame):
        if not self.options['index_ma20']:
            return ()
        close = frame.market.get('index_close')
        average = frame.market.get('index_ma20')
        valid = all(isinstance(value, (float, int)) and math.isfinite(value) and value > 0 for value in (close, average))
        observed = f'{close:.2f} / {average:.3f}' if valid else '缺少有效指数或均线'
        passed = valid and close > average and not math.isclose(close, average, rel_tol=1e-12)
        return (EntryCheck('首次开仓', '沪深 300 收盘 / MA20', observed, '收盘严格高于 MA20', passed),)

    def setup_checks(self, frame, stock, signal):
        if not self.options['weak_breakout'] or frame.environment.label != '弱势下跌':
            return ()
        return (EntryCheck('首次开仓', '弱市买点类型', signal.entry, '放量突破', signal.entry == '放量突破'),)

    def _entry_paths(self, point, close, phase, confirmations, checks=None):
        settings = self.options
        atr = point['atr']
        support = min(abs(close-point['ma10']), abs(close-point['support'])) / atr
        deviation = (close - point['ma10']) / atr
        shrink = (clip(1.5 - point['pull_volume']) + 1 - point['volume_rank']) / 2
        support_score = (clip(1 - support/2.4) + clip(1 - point['touch']/1.8)) / 2
        depth_score = clip(1 - abs(point['depth']-1.8)/3.5)
        stable = (clip(.5 + point['change_atr']) + point['location'] + clip(.5 + (point['kdj']-point['kdj_prev'])/30)) / 3
        parts = (('缩量', shrink), ('支撑', support_score), ('深度', depth_score), ('企稳', stable))
        quality = sum(value for _, value in parts) * 25
        tolerance = settings['tolerance']
        distance = min(support, point['touch'])
        depth_ok = .35 <= point['depth'] <= 5
        support_ok = distance <= tolerance and deviation <= tolerance
        stable_ok = stable >= .30
        quality_ok = quality >= settings['quality']
        count_ok = len(confirmations) >= settings['confirm_count']
        cooling = deviation <= .8 and point['pull_volume'] <= 1.1
        pullback = []
        if not depth_ok or not support_ok:
            pullback.append('尚未回到动态支撑区')
        soft = settings['soft_stability']
        if not quality_ok or not (stable_ok or soft):
            pullback.append('回踩评分或企稳程度不足')
        if not count_ok:
            pullback.append(f"回踩辅助确认 {len(confirmations)}/{settings['confirm_count']}")
        if phase == '加速期' and not cooling:
            pullback.append('加速期只等缩量回落')
        level_ok = bool(point['break_level'])
        volume_ok = level_ok and point['break_volume'] >= settings['volume']
        heat_ok = deviation <= 2.3 and point['daily'] <= .075
        close_ok = point['location'] >= .55 and point['change_atr'] >= 0
        breakout = []
        if not volume_ok:
            breakout.append('尚无放量突破')
        if not heat_ok or not close_ok:
            breakout.append('突破过热或未收强')
        if phase == '加速期':
            breakout.append('不追加速板块')
        if checks is not None:
            if settings['pullback']:
                checks.extend((
                    EntryCheck('回踩企稳', '企稳分', f'{stable*100:.2f}', '只计入总分' if soft else '≥ 30', stable_ok or soft),
                    EntryCheck('回踩企稳', '回踩总分', f'{quality:.2f}', f"≥ {settings['quality']}", quality_ok),
                    EntryCheck('回踩企稳', '辅助确认', f"{len(confirmations)} 项 · {'、'.join(confirmations) or '无'}",
                               f"≥ {settings['confirm_count']} 项", count_ok),
                    EntryCheck('回踩企稳', '回撤深度', f"{point['depth']:.2f} ATR", '0.35 至 5 ATR', depth_ok),
                    EntryCheck('回踩企稳', '支撑距离 / 高出 MA10', f'{distance:.2f} / {deviation:+.2f} ATR',
                               f'均 ≤ {tolerance:g} ATR', support_ok)))
                if phase == '加速期':
                    checks.append(EntryCheck('回踩企稳', '加速期偏离 / 回踩量比', f"{deviation:+.2f} ATR / {point['pull_volume']:.2f}",
                                             '≤ 0.8 ATR 且量比 ≤ 1.1', cooling))
            if settings['breakout']:
                level = f"已守住 {point['break_level']/100:.2f} 元" if level_ok else f"未触发 · 前高 {point['peak']/100:.2f} 元"
                checks.extend((
                    EntryCheck('放量突破', '突破前 20 日高点', level, '近 3 日内突破且收盘守住', level_ok),
                    EntryCheck('放量突破', '突破日量比', f"{point['break_volume']:.2f}" if level_ok else '尚无突破日',
                               f"≥ {settings['volume']:g}", volume_ok),
                    EntryCheck('放量突破', '收盘位置 / 日涨跌', f"{point['location']:.1%} / {point['daily']:+.2%}",
                               '≥ 55% 且不下跌', close_ok),
                    EntryCheck('放量突破', '高出 MA10 / 日涨幅', f"{deviation:+.2f} ATR / {point['daily']:+.2%}",
                               '≤ 2.3 ATR 且涨幅 ≤ 7.5%', heat_ok),
                    EntryCheck('放量突破', '行业阶段', phase or '未知', '不追加速期', phase != '加速期')))
        return parts, quality, stable, deviation, pullback, breakout

    def explain_entry(self, values, close, direction, confirmations):
        checks = []
        self._entry_paths(values, close, (direction or {}).get('phase'), confirmations, checks)
        return checks

    @staticmethod
    def trending(point, close):
        return (close > point['ma20'] and point['ma20_slope'] > 0 and point['ma10'] >= point['ma20'] - .35*point['atr']
                and (point['ma20'] > point['ma40'] or close > point['ma40']))

    def filters(self, frame, stock, *, screen=True):
        point, env = stock.values, frame.environment
        direction = frame.directions.get(stock.industry)
        group = frame.sectors.get(stock.industry)
        hard = []
        if not env.allow:
            hard.append(env.label + '暂停开仓')
        if screen and (not direction or not direction.strong):
            hard.append('行业不在强势组')
        if not self.trending(point, stock.price):
            hard.append('中期趋势未恢复')
        if stock.price < round(point['support'], 6):
            hard.append('收盘跌穿前10日低点')
        if screen and not (group and frame.market['index20'] is not None and (
                (point['ret20'] > frame.market['index20'] and point['ret20'] >= group['ret20']) or
                (point['ret5'] > frame.market['index5'] and point['ret5'] >= group['ret5']))):
            hard.append('近5日和20日均未同时跑赢行业和大盘')
        if point['turnover'] < self.options['liquidity'] * 100_000_000:
            hard.append(f"20日均成交额不足{self.options['liquidity']:g}亿元")
        if env.label == '弱势下跌' and (not group or min(point['ret5'], group['ret5']) <= 0 or group['above'] < .55):
            hard.append('弱市只看板块与个股近5日均上涨且行业宽度≥55%的方向')
        if point['negative_deepening']:
            hard.append('MACD 负柱连续三根下陷')
        if point['accelerating']:
            hard.append('低点加速下移')
        if point['daily'] <= -.065 or point['fading']:
            hard.append('急跌或冲高回落')
        return hard

    def signal(self, frame, stock):
        settings = self.options
        point = stock.values
        env = frame.environment
        direction = frame.directions.get(stock.industry)
        group = frame.sectors.get(stock.industry)
        close, atr = stock.price, point['atr']
        hard = self.filters(frame, stock)
        broken = close < round(point['support'], 6)
        confirmations = tuple(label for key, label, yes in (
            ('macd','MACD 回落', point['hist'] < point['hist_prev']), ('cci','CCI 低位', point['cci_rank'] <= .35),
            ('rsi','RSI 降温', point['rsi_rank'] <= .55 and point['rsi'] < point['rsi_prev']),
            ('kdj','KDJ 企稳', point['kdj'] >= point['kdj_prev'] and point['fast'] < 85)) if settings[key] and yes)
        parts, quality, stable, deviation, pullback, breakout = self._entry_paths(
            point, close, direction.phase if direction else None, confirmations)
        trigger = '回踩企稳' if settings['pullback'] and not pullback else '放量突破' if settings['breakout'] and not breakout else ''
        if trigger == '放量突破':
            parts = (('放量', clip(point['break_volume'] / 2)), ('收强', point['location']),
                     ('守位', clip(1 - (close-point['break_level'])/(2*atr))), ('企稳', stable))
            quality = sum(value for _, value in parts) * 25
        stop = max(1, min(close-1, round(max(point['ma20'] - .8*atr, close - settings['trailing']*atr))))
        floor = max(stop+1, math.ceil(round(point['ma20'], 6)), math.ceil(round(point['support'], 6)), round(close-.8*atr))
        if trigger == '放量突破':
            floor = max(floor, round(point['break_level']-.25*atr))
        cap = math.floor(close + min(.02*close, settings['gap']*atr))
        if floor > cap:
            hard.append('开盘保护价超过上限')
        soft = (pullback if settings['pullback'] else []) + (breakout if settings['breakout'] else [])
        sector_score = direction.score if direction else 0
        strength = clip(.5 + (point['ret20'] - group['ret20']) / .20) if group else 0
        attribution = (('行业强度', .35*sector_score), ('形态质量', .35*quality), ('相对强度', 20*strength),
                       ('低点抬高', 5*int(point['lows_rising'])), ('活跃量比', 5*clip(point['volume_ratio']/2)))
        score = sum(value for _,value in attribution)
        theme = any(frame.themes[name]['count'] >= 5 and frame.themes[name]['breadth'] >= .5
                    and frame.themes[name]['daily'] > max(0, frame.market['index_day'] or 0) for name in stock.topics)
        if theme:
            attribution += (('概念共振', min(2,100-score)),)
            score = min(100, score+2)
        parts += (('板块', sector_score/100), ('相对强度', strength), ('低点抬高', point['lows_rising']),
                  ('量比', clip(point['volume_ratio']/2)))
        if theme:
            parts += (('同日概念共振', 1.),)
        exit_reason = ''
        if env.emergency:
            exit_reason = '极端风险优先离场'
        elif broken:
            exit_reason = '收盘跌穿前10日低点'
        elif close < point['ma20'] or (point['ma10'] < point['ma20'] and point['ma20_slope'] <= 0):
            exit_reason = '收盘跌破 MA20 或均线转弱'
        fade = direction and direction.phase in ('退潮期', '分化期') and (point['fading'] or point['upper_shadow'] > .7)
        hot = point['hist'] > point['hist_prev'] and point['cci'] >= 100
        threshold = settings['trim'] + (.6 if env.label == '强势上涨' and direction and direction.strong else 0)
        trim = '板块退潮且冲高回落' if fade else '动能上扬、CCI 超买且偏离均线' if hot and deviation >= threshold else ''
        if trim:
            hard.append(trim + '，不追高')
        unmet = tuple(hard + ([] if trigger else soft))
        entry = trigger if not hard else ''
        hold = '趋势仍强，保留底仓' if direction and direction.strong else '主线减弱，守住止损，不换股'
        return Signal(round(score, 2), not hard, entry, entry or '；'.join(unmet), unmet, confirmations, parts,
                      floor, cap, stop, max(cap + 1, round(point['peak']), round(close+2*atr)),
                      max(1, round(close - (.9 if fade else .35)*atr)), round(close + 1.2*atr), exit_reason, trim, hold,
                      1/3 if settings['swing_t'] else 0., attribution)

    def priority(self, signal, can_split):
        return not bool(signal.entry), self.options['prefer_split'] and not can_split, -signal.score

    def sized_priority(self, signal, sizing):
        standard = self.priority(signal, sizing.can_split)
        if not self.options['prefer_payoff']:
            return standard
        covered = sizing.upside is not None and sizing.risk > 0 and sizing.upside >= sizing.risk
        return standard[0], not covered, *standard[1:]

    def manage(self, frame, stock, signal, position):
        if signal.exit_reason:
            return Intent('exit', signal.exit_reason)
        if not self.options['swing_t']:
            return Intent('hold', '波段做 T 已关闭，继续持有并跟踪保护价' if signal.trim_reason else signal.hold_reason)
        if signal.trim_reason and not position.released:
            return Intent('trim', signal.trim_reason, signal.trim_fraction)
        if position.released:
            if signal.entry == '回踩企稳' and signal.buy_low < position.release_price:
                return Intent('restore', '高抛后回踩企稳，只在低于前次减仓净价的区间内接回')
            return Intent('hold', '保留底仓，等待低于减仓价的回踩买点，不追高接回')
        return Intent('hold', signal.hold_reason)
