"""One point-in-time execution model for a named stock or a basket of stocks."""

from dataclasses import replace

from strategy_api import EntryCheck, Intent
from strategy_engine import Decisions
from .trend_ladder import SPEC, TrendLadder, medium_trend


MODEL = dict(name='自选波段', version='1.1', rules=[
    '指定的股票逐只判断。行业和相对强度用于评分与资金排序，不再用全市场行业排名淘汰自选股。',
    '上行趋势等回踩企稳或放量突破，缩量只参与评分，加速期另需缩量降温。区间与弱势只管理已有仓位，不新买。',
    '沪深 300 须站上 MA20 且有完整 MA60。未站上 MA60 时只接受放量突破，单票上限 10%、止损风险 0.5%，不加仓。',
    '趋势首仓预留加仓空间；浮盈达 1R、保护价下移 1 ATR 试算仍覆盖全仓成本才加一次，最多加首仓的一半。',
    '接近前高转弱、过热或仓位过重时分批止盈，最多两批。触及保护价、收盘失守 MA20 或极端风险优先退出。',
    '同一账户先退出、再减仓、再加仓、再建仓；同类按评分降序、代码升序。信号只用于下一开盘，不预支卖款。',
])


def selection(saved):
    if saved.spec != SPEC:
        raise ValueError('请先在资金与规则中确认当前趋势加仓策略')
    return replace(saved, strategy=SelectedWave(saved.params))


class SelectedWave(TrendLadder):
    def scope(self, frame):
        return None

    def filters(self, frame, stock):
        return super().filters(frame, stock, screen=False)

    def setup_checks(self, frame, stock, signal):
        checks = super().setup_checks(frame, stock, signal)
        if medium_trend(frame) is not False:
            return checks
        return (*checks, EntryCheck('首次开仓', '防守期买点类型', signal.entry,
                                    '指数未站上 MA60 时仅放量突破', signal.entry == '放量突破'))

    @classmethod
    def phase(cls, point, close):
        if cls.trending(point, close):
            return '趋势'
        atr = point['atr']
        if abs(point['ma20_slope']) <= .6*atr and point['ma20'] >= point['ma40']-atr:
            return '区间'
        return '弱势'

    def explain_entry(self, values, close, direction, confirmations):
        phase = self.phase(values, close)
        if phase != '趋势':
            return [EntryCheck('趋势', '个股状态', phase, '恢复上行趋势', False)]
        return super().explain_entry(values, close, direction, confirmations)

    def signal(self, frame, stock):
        signal = super().signal(frame, stock)
        point, close = stock.values, stock.price
        phase = self.phase(point, close)
        if phase == '区间':
            exits = signal.exit_reason if frame.environment.emergency or close < max(point['ma20'], round(point['support'], 6)) else ''
            unmet = tuple('区间只管理原持仓，等待上行趋势' if reason=='中期趋势未恢复' else reason for reason in signal.unmet)
            signal = replace(signal, unmet=unmet, reason='；'.join(unmet), exit_reason=exits)
        hold = '守住保护价，等待下一次调整' if phase != '趋势' else '趋势未破，跟踪上移的保护价'
        return replace(signal, hold_reason=hold)

    def manage(self, frame, stock, signal, position):
        if signal.exit_reason:
            return Intent('exit', signal.exit_reason)
        point, close = stock.values, stock.price
        if (close >= point['peak'] - .35*point['atr'] and close < point['peak']
                and (point['upper_shadow'] >= .5 or point['kdj'] < point['kdj_prev'])):
            signal = replace(signal, entry='', trim_reason='接近前 20 日高点后转弱')
        action = super().manage(frame, stock, signal, position)
        if action.kind == 'add' and self.phase(point, close) != '趋势':
            return Intent('hold', '趋势未恢复，不加仓')
        return action


class SelectedDecisions(Decisions):
    def __init__(self, session, selected):
        if not isinstance(selected.strategy, SelectedWave):
            raise ValueError('自选组合必须使用自选模型')
        super().__init__(session, selected)
