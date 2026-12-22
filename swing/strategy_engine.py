"""One strategy boundary for the desk, locked-target replay, and historical simulations."""

from collections import Counter
from dataclasses import asdict, dataclass, replace
from math import ceil

from execution_rules import board_rule, check_ticket, fee
from strategy_api import EntryCheck, Exposure, Intent, RiskPolicy, Signal, Sizing, Stock, opening_checks, priority_for, setup_checks


@dataclass(frozen=True, slots=True)
class Budget:
    nav: int
    cash: int
    peak: int
    multiplier: int = 1

    def __post_init__(self):
        if (any(type(value) is not int for value in (self.nav, self.cash, self.peak, self.multiplier))
                or not 0 <= self.cash <= self.nav <= self.peak or self.nav <= 0 or self.multiplier < 1):
            raise ValueError('试算净值、现金、峰值或费率异常')

    @property
    def stopped(self):
        return self.nav * 100 < self.peak * 85


@dataclass(frozen=True, slots=True)
class Ticket:
    day: str
    code: str
    name: str
    industry: str
    kind: str
    reason: str
    quantity: int
    low: int
    high: int
    reference: int
    stop: int
    target: int
    cost: int
    risk: int
    blocked: str = ''
    split: int = 0
    upside: int | None = None
    defensive: bool = False
    gap_buffer: int = 0

    @property
    def side(self):
        return '买' if self.kind in ('entry', 'restore', 'add') else '卖' if self.kind in ('exit', 'trim', 'take') else ''

    @classmethod
    def from_public(cls, plan):
        return cls(**{key: plan[key] for key in cls.__dataclass_fields__ if key in plan})

    def buy_block(self, budget, boards, existing=0):
        if self.side != '买' or not self.quantity:
            return ''
        board, _, minimum = board_rule(self.code)
        if board not in boards:
            return '该交易板现已停用，不新增风险'
        value = existing * self.high
        problem = check_ticket('买', self.quantity, self.high, 0, budget.cash, 0, budget.nav,
                               value, value, budget.stopped, self.blocked, budget.multiplier, minimum)
        if problem:
            return '当前试算限制：' + problem
        if self.defensive and not defensive_limit(budget.nav, self.high, self.quantity, self.cost, self.risk):
            return '防守期单票超过 10% 或含费止损预算超过 0.5%'
        if self.risk * 100 > budget.nav:
            return '当前试算净值不足，含费止损预算超过 1%'
        return ''

    def price_cases(self):
        if self.kind != 'entry' or not self.quantity or self.blocked:
            return []
        cases = []
        for price in sorted({self.low, self.reference, self.high}):
            if not self.low <= price <= self.high:
                continue
            buy = price*self.quantity
            total = buy + fee(buy,'买')
            at_stop, at_target = self.stop*self.quantity, self.target*self.quantity
            risk = total - at_stop + fee(at_stop,'卖')
            upside = at_target - fee(at_target,'卖') - total
            cases.append(dict(price=price, total=total, risk=risk, upside=upside, ratio=upside/risk))
        return cases

    def public(self):
        price = self.high if self.side == '买' else self.reference if self.kind == 'exit' else self.low
        gross = self.quantity * price
        values = asdict(self)
        if not self.defensive:
            values.pop('defensive')
        if not self.gap_buffer:
            values.pop('gap_buffer')
        return dict(values, side=self.side, gross=gross,
                    total=gross+self.cost if self.side == '买' else gross-self.cost)


def partial_quantity(quantity, fraction, minimum):
    if not fraction or quantity < minimum * 2:
        return 0
    return min((quantity-minimum)//100*100, max(minimum, int(quantity * fraction) // 100 * 100))


def exit_quantity(quantity, price, nav):
    return min(quantity//100, nav//(200*price))*100


def restore_cap(exposure, quantity, multiplier):
    if not exposure or not 0 < quantity <= exposure.released:
        return 0
    proceeds = exposure.release_price * quantity - (exposure.release_fee * quantity + exposure.released-1) // exposure.released
    buy_cost = fee(quantity*exposure.release_price, '买', multiplier)
    return (proceeds - buy_cost - 1) // quantity


def defensive_limit(nav, price, quantity, cost, risk):
    return quantity * price * 10 <= nav - cost and risk * 200 <= nav


def protected_add(exposure, quantity, price, stop, multiplier, gap_buffer=0):
    if (not exposure or not exposure.can_add or not 0 < 2*quantity <= exposure.quantity
            or price < exposure.entry_price + exposure.unit_risk or not exposure.stop <= stop < price
            or type(gap_buffer) is not int or not 0 <= gap_buffer < stop):
        return False
    sale = (exposure.quantity + quantity) * (stop - gap_buffer)
    purchase = quantity * price
    return sale - fee(sale, '卖', multiplier) >= exposure.invested + purchase + fee(purchase, '买', multiplier)


def profitable_take(exposure, quantity, price, multiplier):
    if (not exposure or exposure.takes >= 2 or exposure.unit_risk <= 0 or exposure.released
            or not 0 < quantity < exposure.quantity or not exposure.bought):
        return False
    sale = quantity * price
    return (sale - fee(sale, '卖', multiplier)) * exposure.bought > exposure.invested * quantity


@dataclass(frozen=True, slots=True)
class Choice:
    stock: Stock
    signal: Signal
    opening: tuple[EntryCheck, ...] = ()
    policy: RiskPolicy = RiskPolicy()

    def opening_evidence(self, kind):
        if kind != 'add':
            return [asdict(check) for check in self.opening]
        checks = [dict(asdict(check), path='浮盈加仓') for check in self.opening]
        if self.policy.reserve_atr:
            checks.append(asdict(EntryCheck('浮盈加仓', '加仓风险档', '防守或数据不足' if self.policy.defensive else '常规',
                                            '沪深 300 收盘严格高于 MA60', not self.policy.defensive)))
        return checks

    def plan(self, budget, frame, exposure=None, intent=None):
        stock, signal = self.stock, self.signal
        kind = intent.kind if intent else 'entry' if signal.entry else 'wait'
        reason = intent.reason if intent else signal.reason
        stop = max(signal.stop, exposure.stop) if exposure else signal.stop
        defensive = self.policy.defensive and kind in ('entry','add')
        gap_buffer = max(1, ceil(stock.values['atr'])) if self.policy.reserve_atr and kind == 'add' else 0
        quantity = risk = cost = low = high = 0
        blocked = ''
        if kind in ('entry', 'restore', 'add'):
            low, high = max(stop + 1, signal.buy_low), signal.buy_high
            if kind == 'add' and exposure:
                low = max(low, exposure.entry_price + exposure.unit_risk)
            if (not signal.entry and kind != 'add') or signal.exit_reason or signal.trim_reason or not signal.qualified:
                blocked = '没有有效买点'
            elif kind == 'add' and (not exposure or not exposure.can_add or stock.price < exposure.entry_price + exposure.unit_risk):
                blocked = '浮盈不足 1R、已加仓或已分批卖出'
            elif stock.risks:
                blocked = '；'.join(stock.risks)
            elif not frame.environment.allow or frame.market['issues']:
                blocked = '环境或数据检查不允许新增'
            elif budget.stopped:
                blocked = '回撤超过 15%，只允许减仓'
            elif kind in ('entry', 'add') and (failed := next((item for item in self.opening if not item.passed), None)):
                action = '浮盈加仓' if kind == 'add' else '首次开仓'
                blocked = f'未通过{action}：{failed.label}，要求{failed.required}'
            elif defensive and kind == 'add':
                blocked = '沪深 300 未站上 MA60，防守期不加仓'
            elif low > high:
                blocked = '保护价已高于买入区间'
            elif kind == 'restore' and (not exposure or exposure.released < board_rule(stock.code)[2]):
                blocked = '未先减仓或可接回股数不足'
            else:
                if kind == 'restore':
                    high = min(high, restore_cap(exposure, exposure.released, budget.multiplier))
                    if high < low:
                        blocked = '回踩区间不足以覆盖高抛接回费用'
                if not blocked:
                    quantity, risk, cost, blocked = size_buy(stock.code, high, stop, budget, exposure, adding=kind == 'add',
                                                            defensive=defensive, gap_buffer=gap_buffer)
                if quantity and kind == 'restore':
                    high = min(high, restore_cap(exposure, quantity, budget.multiplier))
                    if high < low:
                        blocked = '可接回部分不足覆盖双边费用'
                    else:
                        cost = fee(high*quantity, '买', budget.multiplier)
                        risk = (high-stop)*(quantity+exposure.quantity) + cost + fee(stop*(quantity+exposure.quantity), '卖', budget.multiplier)
        elif kind in ('exit', 'trim', 'take'):
            minimum = board_rule(stock.code)[2]
            quantity = exit_quantity(exposure.quantity, stock.price, budget.nav)
            if kind in ('trim', 'take'):
                low, high = max(stop + 1, signal.sell_low), signal.sell_high
                quantity = partial_quantity(exposure.quantity, intent.portion, minimum)
                if not quantity:
                    blocked = '不足以拆分整手，保留底仓并跟踪止损'
                elif low > high:
                    blocked = '减仓区间低于保护价'
                elif kind == 'take' and not profitable_take(exposure, quantity, low, budget.multiplier):
                    blocked = '止盈区间未覆盖含费均价或已完成两批'
            if not blocked and stock.risks:
                blocked = '；'.join(stock.risks)
            if not blocked and kind == 'exit' and quantity != exposure.quantity:
                reason += '；按换手与整手限制分批，余股请人工核对'
            if not blocked:
                blocked = check_ticket('卖', quantity, high or stock.price, exposure.quantity,
                                       budget.cash, 0, budget.nav, 0, 0, False, '', budget.multiplier, minimum)
            cost = fee((low or stock.price) * quantity, '卖', budget.multiplier)
        if blocked:
            quantity = risk = cost = 0
        split = partial_quantity(quantity, signal.trim_fraction, board_rule(stock.code)[2]) if kind == 'entry' else 0
        upside = None
        if kind == 'entry' and quantity:
            upside = quantity*(signal.target-high)-cost-fee(quantity*signal.target,'卖',budget.multiplier)
        return Ticket(stock.day, stock.code, stock.name, stock.industry, kind, reason, quantity, low, high,
                      stock.price, stop, signal.target, cost, risk, blocked, split, upside, defensive, gap_buffer)


def size_buy(code, price, stop, budget, exposure=None, *, adding=False, defensive=False, gap_buffer=0):
    minimum = board_rule(code)[2]
    existing = exposure.quantity if exposure else 0
    if defensive and (adding or existing):
        return 0, 0, 0, '防守期不加仓'
    divisor = 2 if defensive else 1
    capacity = min(budget.cash // price, budget.nav // (5 * price * divisor) - existing,
                   budget.nav // (100 * (price - stop) * divisor) - existing)
    if exposure:
        capacity = min(capacity, existing // 2 if adding else exposure.released)
    quantity = capacity // 100 * 100
    problem = '首仓一半不足一手' if adding and existing < minimum * 2 else f'按单票20%、止损预算1%和可用现金，买不足{minimum}股'
    if defensive:
        problem = f'防守期单票10%、止损预算0.5%和可用现金下，买不足{minimum}股'
    while quantity >= minimum:
        value = existing * price
        gross = price * quantity
        cost = fee(gross, '买', budget.multiplier)
        risk = (quantity + existing) * (price - stop) + cost + fee(stop * (quantity + existing), '卖', budget.multiplier)
        problem = check_ticket('买', quantity, price, 0, budget.cash, 0, budget.nav, value, value,
                               budget.stopped, '', budget.multiplier, minimum)
        if defensive and not problem and not defensive_limit(budget.nav, price, quantity, cost, risk):
            problem = '防守期单票超过 10% 或含费止损预算超过 0.5%'
        if adding and not problem and not protected_add(exposure, quantity, price, stop, budget.multiplier, gap_buffer):
            problem = '保护价下跳 1 ATR 后不能覆盖全仓含费成本' if gap_buffer else '按保护价退出尚不能覆盖全仓含费成本'
        if not problem and risk <= budget.nav // 100:
            return quantity, risk, cost, ''
        problem = problem or '计入双边费用后止损预算超过1%'
        quantity -= 100
    return 0, 0, 0, problem


class Decisions:
    def __init__(self, session, selection):
        self.session = session
        self.frame = session.frame
        self.strategy = selection.strategy
        self.opening = opening_checks(self.strategy, self.frame)
        rule = getattr(self.strategy, 'risk_policy', None)
        self.policy = rule(self.frame) if callable(rule) else RiskPolicy()
        self._choices = {}
        self._ranked = None
        self.counts = Counter()
        self.rejected = Counter()

    def evaluate(self, stock):
        if stock.code not in self._choices:
            signal = self.strategy.signal(self.frame, stock)
            checks = self.opening + setup_checks(self.strategy, self.frame, stock, signal)
            self._choices[stock.code] = Choice(stock, signal, checks, self.policy)
        return self._choices[stock.code]

    def inspect(self, code):
        values = self.session.stocks([code])
        if not values:
            return None
        choice = self.evaluate(values[0])
        scope = self.strategy.scope(self.frame)
        if choice.signal.qualified and scope is not None and choice.stock.industry not in scope:
            reason = '不在当前策略选股范围'
            return replace(choice, signal=replace(choice.signal, qualified=False, entry='', reason=reason,
                                                  unmet=(reason, *choice.signal.unmet)))
        return choice

    def ranked(self):
        if self._ranked is None:
            items, self.counts = self.session.pool(self.strategy)
            self._ranked = []
            for stock in items:
                if stock.risks:
                    self.rejected.update(stock.risks)
                    continue
                self.counts['safe'] += 1
                choice = self.evaluate(stock)
                signal = choice.signal
                if not signal.qualified:
                    self.rejected.update(signal.unmet[:1])
                    continue
                self.counts['qualified'] += 1
                if signal.entry:
                    self.counts['signals'] += 1
                else:
                    self.rejected.update(signal.unmet[:1])
                self._ranked.append(choice)
        return self._ranked

    def scan(self, budget, limit=5, industry=None):
        ranked = self.ranked()
        ready, waiting = [], []
        blocked = Counter()
        for choice in ranked:
            if industry is not None and choice.stock.industry != industry:
                continue
            plan = choice.plan(budget, self.frame)
            if plan.quantity:
                ready.append((choice, plan))
            else:
                if plan.blocked:
                    blocked[plan.blocked] += 1
                waiting.append((choice, plan))
        if industry is None:
            self.counts['executable'] = len(ready)
        def priority(pair):
            choice, plan = pair
            sizing = Sizing(plan.quantity >= 2*board_rule(plan.code)[2], plan.risk, plan.upside)
            return priority_for(self.strategy, choice.signal, sizing), choice.stock.code
        ready.sort(key=priority)
        if len(ready) < limit:
            waiting.sort(key=priority)
        if ready:
            reason = ''
        elif not self.frame.environment.allow:
            reason = self.frame.environment.label + '：' + self.frame.environment.reason
        elif budget.stopped:
            reason = '回撤超过 15%，只允许减仓'
        elif not self.counts['scoped']:
            reason = '没有进入策略范围的行业或股票'
        elif not self.counts['ready']:
            reason = '连续日线不足，未完成预热'
        elif blocked:
            reason = blocked.most_common(1)[0][0]
        elif industry and not waiting:
            reason = '该行业未筛出符合当前策略和交易板条件的股票'
        elif not ranked and self.rejected:
            reason = '未通过筛选：' + self.rejected.most_common(1)[0][0]
        else:
            reason = '未出现策略买点'
        return (ready + waiting)[:limit], reason, blocked

    def follow(self, code, budget, exposure: Exposure | None = None, forced=''):
        choice = self.inspect(code)
        if not choice:
            return None, None
        intent = None
        if exposure:
            if forced or choice.stock.price <= exposure.stop:
                intent = Intent('exit', forced or '触及跟踪止损')
            elif callable(manage_sized := getattr(self.strategy, 'manage_sized', None)):
                intent = manage_sized(self.frame, choice.stock, choice.signal, exposure, budget.nav)
            else:
                intent = self.strategy.manage(self.frame, choice.stock, choice.signal, exposure)
            if intent.kind == 'exit' and self.policy.queue_exit and choice.stock.risks == ('涨跌停或价格超出限制',):
                bar = self.session.bar(code)
                if bar and bar.at_limit and bar.close == choice.stock.price:
                    order = replace(choice, stock=replace(choice.stock, risks=()))
                    return choice, order.plan(budget, self.frame, exposure, intent)
        return choice, choice.plan(budget, self.frame, exposure, intent)


class SharedScan(Decisions):
    def __init__(self, session, selection):
        super().__init__(session, selection)
        self.scans = {}

    def scan(self, budget, limit=5, industry=None):
        key = budget, limit, industry
        if key not in self.scans:
            self.scans[key] = super().scan(budget, limit, industry)
        return self.scans[key]
