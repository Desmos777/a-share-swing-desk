"""Single operating profile for entry, protected pyramiding and staged profit taking."""

import math

from strategy_api import EntryCheck, Intent, RiskPolicy, Spec
from . import sector_wave


FROZEN = Spec(
    key='trend_ladder', name='趋势加仓波段', version='2.0', options=(),
    description='沪深 300 在 MA20 上方才买。只做强势行业的回踩或突破，持仓盈利后再考虑加仓。',
    holding='浮盈达到 1R 且保护价能覆盖全仓成本才加一次，最多加首仓一半。过热或跌破 MA10 分批止盈，触及保护价优先退出。',
    rules=(
        '首次买入与加仓均要求沪深 300 收盘高于 20 日均线，行业和个股保持强势。1R 为首买成交价减初始保护价。',
        '浮盈至少 1R、未止盈、未过热才考虑加仓。次日开盘仍须满足浮盈条件，按保护价卖出应覆盖两次买入及全部费用。',
        '盈利后过热或板块转弱冲高回落，或达到 2R 后收盘跌破 MA10，先卖约三分之一。再出现信号且浮盈至少 2R，卖剩余的一半。留足底仓，止盈后不接回。',
        '保护价只上移。触线、破位或极端风险优先退出，按下一交易日开盘试算；跳空、跌停可能使损失超过预算。',
    ))


class FrozenLadder(sector_wave.SectorWave):
    def __init__(self, options):
        super().__init__(sector_wave.SPEC.resolve(dict(index_ma20=True)))
        self.holding = FROZEN.holding

    def manage(self, frame, stock, signal, position):
        if signal.exit_reason:
            return Intent('exit', signal.exit_reason)
        if position.unit_risk <= 0:
            return Intent('hold', '缺少可比的初始风险，保留底仓并跟踪保护价')
        profit = stock.price - position.entry_price
        below_ma10 = stock.price < stock.values['ma10']
        extended = profit >= 2 * position.unit_risk
        weakness = signal.trim_reason or ('收盘跌破 MA10' if extended and below_ma10 else '')
        if weakness and profit > 0:
            if not position.takes:
                return Intent('take', f'第 1 批止盈 · {weakness}', 1/3)
            if position.takes == 1 and extended:
                return Intent('take', f'第 2 批止盈 · 浮盈达到 2R，{weakness}', 1/2)
        if (position.can_add and not weakness and not below_ma10 and profit >= position.unit_risk and signal.qualified
                and max(position.stop, signal.stop) > position.entry_price):
            return Intent('add', '浮盈达到 1R，趋势仍强，按保护价核算加仓后的全仓成本')
        return Intent('hold', signal.hold_reason)


SPEC = Spec(
    key=FROZEN.key, name=FROZEN.name, version='3.0', options=(),
    description='强势行业回踩或突破。沪深 300 未站上 MA20 不买；站上 MA20 但未站上 MA60，减半首仓风险，不加仓。',
    holding='只在双均线之上考虑加仓一次，需浮盈 ≥ 1R 且预留 1 ATR 跳空后仍覆盖全仓成本。分两批止盈，触线优先退出。',
    rules=(
        '沪深 300 收盘须严格高于 MA20，且有连续 60 日有效收盘。高于 MA60 时单票上限 20%、含费止损预算 1%；否则降至 10% 和 0.5%，禁止加仓。',
        '1R 为首买成交价减初始保护价。趋势仍强、未过热、未止盈，收盘与次日开盘浮盈均达到 1R，才可加一次，最多为首仓的一半。',
        '按保护价再低 1 个信号日 ATR14 试算，全仓卖出净额仍须覆盖两次含费买入。只作加仓压力检查，不下调保护价。',
        FROZEN.rules[2],
        '浮盈使单票收盘市值超过净值 20% 时，也触发分批止盈。仍须满足批次、整手、底仓和含费盈利要求，开盘越界不成交。',
        '保护价只上移。触线、破位或极端风险优先退出，信号日封板不取消次日退出检查。开盘封板、停牌不计成交；跳空、连续跌停可能超预算。',
    ))


def medium_trend(frame):
    close, average = frame.market.get('index_close'), frame.market.get('index_ma60')
    if not all(type(value) in (float,int) and math.isfinite(value) and value > 0 for value in (close,average)):
        return None
    return close > average and not math.isclose(close, average, rel_tol=1e-12)


class TrendLadder(FrozenLadder):
    review_window = 60

    def __init__(self, options):
        super().__init__(options)
        self.holding = SPEC.holding

    def opening_checks(self, frame):
        trend = medium_trend(frame)
        observed = '数据不完整' if trend is None else (
            f"{frame.market['index_close']:.2f} / {frame.market['index_ma60']:.3f} · " + ('常规' if trend else '防守'))
        return (*super().opening_checks(frame), EntryCheck('首次开仓','沪深 300 收盘 / MA60',observed,
                '连续 60 日有效；未站上则首仓风险减半、禁止加仓',trend is not None))

    def risk_policy(self, frame):
        return RiskPolicy(defensive=medium_trend(frame) is not True, reserve_atr=True, queue_exit=True)

    def manage_sized(self, frame, stock, signal, position, nav):
        intent = self.manage(frame, stock, signal, position)
        if (intent.kind in ('exit','take') or position.unit_risk <= 0 or stock.price <= position.entry_price
                or position.quantity * stock.price * 5 <= nav):
            return intent
        if not position.takes:
            return Intent('take', '第 1 批止盈 · 单票市值超过净值 20%', 1/3)
        if position.takes == 1 and stock.price >= position.entry_price + 2 * position.unit_risk:
            return Intent('take', '第 2 批止盈 · 浮盈达到 2R 且单票市值超过净值 20%', 1/2)
        return intent
