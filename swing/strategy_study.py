"""Signal after close, one preselected ticket at the following open. Never book a broker trade."""

from collections import Counter, defaultdict, deque
from dataclasses import asdict, replace
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from math import sqrt
from statistics import mean, median

from decision_market import flagged, verified_close
from execution_rules import board_rule, check_ticket, fee, price_band
from strategy_api import Exposure, entry_checks, signature, trial_descriptor
from strategy_data import BOARDS, session_sets, trading_days
from strategy_engine import Budget, Decisions, SharedScan, Ticket, defensive_limit, exit_quantity, profitable_take, protected_add, restore_cap


STRESS = ('both', '双费 + 双边各滑点 10 bp', 2, 10)
SCENARIOS = (('normal', '常规费用', 1, 0), ('double', '双倍费用', 2, 0),
             ('slip', '双边各滑点 10 bp', 1, 10), STRESS)


class OpeningConflict(ValueError):
    pass


def rounded(value):
    return int(Decimal(str(value)).to_integral_value(rounding=ROUND_HALF_UP))


def average(values):
    return mean(values) if values else None


def added_profit(events):
    """Allocate the first sales to the added shares of a completed round, never to account cash again."""
    remaining = 0
    profit = 0
    for event in events:
        if event['kind'] == 'adjust':
            return None
        if event['status'] != '模拟成交':
            continue
        if event['kind'] == 'add':
            remaining = event['quantity']
            profit = -event['gross'] - event['fee']
        elif remaining and event['side'] == '卖':
            matched = min(remaining, event['quantity'])
            profit += (event['gross'] - event['fee']) * matched // event['quantity']
            remaining -= matched
            if not remaining:
                return profit
    return None


def statistics(cycles):
    returns = [item['net'] for item in cycles]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value < 0]
    return dict(cycles=len(cycles), wins=len(wins), losses=len(losses),
                rate=len(wins)/len(cycles) if cycles else None, gain=average(wins), loss=average(losses),
                ratio=-mean(wins)/mean(losses) if wins and losses else None, expected=average(returns),
                expected_cash=average([item['pnl'] for item in cycles]),
                duration=average([item['duration'] for item in cycles]))


def reliability(cycles):
    winners = [row['pnl'] for row in cycles if row['pnl'] > 0]
    losers = [-row['pnl'] for row in cycles if row['pnl'] < 0]
    gain = average(winners)
    loss = average(losers)
    longest = streak = 0
    for row in cycles:
        streak = streak + 1 if row['pnl'] < 0 else 0
        longest = max(longest, streak)
    count = len(cycles)
    bounds = None
    if count:
        rate = len(winners) / count
        critical = 1.96
        scale = 1 + critical**2/count
        center = (rate + critical**2/(2*count)) / scale
        radius = critical * sqrt(rate*(1-rate)/count + critical**2/(4*count**2)) / scale
        bounds = [max(0.,center-radius), min(1.,center+radius)]
    return dict(win_cash=gain, loss_cash=loss, longest_loss=longest, wilson95=bounds,
                breakeven=loss/(loss+gain) if gain and loss else None,
                excess_losses=sum(row['pnl'] < -row['risk_budget'] for row in cycles if row.get('risk_budget')))


def evidence(decisions, choice):
    frame = decisions.frame
    signal, stock = choice.signal, choice.stock
    values = stock.values
    direction = frame.directions.get(stock.industry)
    group = frame.sectors.get(stock.industry) or {}
    checks = entry_checks(decisions.strategy, dict(values=values, price=stock.price,
                          direction=asdict(direction) if direction else None, signal=dict(confirmations=signal.confirmations)))
    return dict(market=frame.environment.label, market_score=frame.environment.score,
                sector=asdict(direction) if direction else None, confirmations=signal.confirmations,
                score=signal.score, attribution=signal.attribution, components=signal.components, entry_checks=checks,
                topics=stock.topics, index20=frame.market.get('index20'), sector20=group.get('ret20'),
                indicators={key: values.get(key) for key in ('ma10','ma20','support','peak','atr','hist','hist_prev',
                            'cci','rsi','fast','slow','kdj','ret20','volume_ratio','pull_volume','break_volume')})


def opening_bar(source, day, code, prior, *, require_verified=False):
    """Only opening terms. A later price conflict invalidates the replay, never cancels a losing trade."""
    row = source.execute('SELECT op,dividend,bonus FROM bars WHERE day=? AND code=? AND vol>0 AND op>0', (day, code)).fetchone()
    if source.execute('''SELECT 1 FROM raw_bars WHERE code=? AND day<=? UNION ALL
        SELECT 1 FROM feed_issues WHERE code=? AND day=? UNION ALL
        SELECT 1 FROM price_checks WHERE code=? AND day=? AND coalesce(detail,'')!='' LIMIT 1''',
                      (code,day,code,day,code,day)).fetchone():
        raise OpeningConflict(f'M06 {day} {code} 行情被隔离，暂停推演，不能用盘后冲突决定开盘是否成交')
    checked = require_verified or source.execute('SELECT 1 FROM price_checks WHERE day=? LIMIT 1', (day,)).fetchone()
    if checked and not verified_close(source, day, code, suspended=row is None):
        problem = '当日双源核验缺失或价量不一致' if row else '无有效开盘记录且未核实停牌'
        raise OpeningConflict(f'M06 {day} {code} {problem}，暂停推演，不跳过原开盘计划')
    if not row:
        if source.execute('SELECT 1 FROM quotes WHERE day=? AND code=? AND volume>0', (day, code)).fetchone():
            raise OpeningConflict(f'M06 {day} {code} 有成交量但无有效开盘记录，暂停推演')
        return None
    opening, dividend, bonus = row
    try:
        dividend, bonus = Decimal(dividend), Decimal(bonus)
    except (ArithmeticError, TypeError):
        dividend = bonus = Decimal('NaN')
    if not dividend.is_finite() or not bonus.is_finite() or not 0 <= dividend < prior or bonus < 0:
        if checked:
            raise OpeningConflict(f'M06 {day} {code} 权益调整与前收不符，暂停推演')
        return None
    reference = rounded((Decimal(prior) - dividend) / (1 + bonus))
    limits = source.execute('SELECT lower,upper,name,prev FROM quotes WHERE day=? AND code=?', (day, code)).fetchone()
    if require_verified and not dividend and not bonus and (not limits or limits['prev'] != prior):
        raise OpeningConflict(f'M06 {day} {code} 昨收与计划前收不符，暂停推演并核对除权记录')
    if limits and flagged(limits['name']):
        return None
    lower, upper = limits[:2] if limits else price_band(reference, code)
    return opening, dividend, bonus, lower, upper, bool(limits)


class Simulation:
    def __init__(self, initial, multiplier=1, slip=0, focus='', peak=None, cash=None, single_cycle=False, *, rank=1):
        if type(rank) is not int or not 1 <= rank <= 5 or (focus and rank != 1):
            raise ValueError('候选顺位仅用于全市场选一，须为 1 至 5 的整数')
        self.rank = rank
        self.initial = self.nav = initial
        self.cash = initial if cash is None else cash
        self.reserve = initial - self.cash
        self.peak = peak or initial
        self.multiplier = multiplier
        self.slip = slip
        self.focus = focus
        self.single_cycle = single_cycle
        self.active = None
        self.closed = False
        self.forced = ''
        self.pending = None
        self.next_plan = None
        self.last = 0
        self.fees = 0
        self.distributions = 0
        self.days = 0
        self.held = 0
        self.stale = 0
        self.attempts = 0
        self.estimated_limits = 0
        self.fill_counts = Counter()
        self.blocks = Counter()
        self.idle = Counter()
        self.events = []
        self.curve = []
        self.cycles = []
        self.current = None
        self.last_trim_day = None
        self.origin = ''
        self.quality = ''

    @property
    def budget(self):
        return Budget(self.nav, self.cash, self.peak, self.multiplier)

    def adjust(self, day, code, dividend, bonus):
        held = self.active
        payment = rounded(held.quantity * dividend)
        extra = rounded(held.quantity * bonus)
        self.cash += payment
        self.distributions += payment
        self.active = replace(held, quantity=held.quantity + extra,
                              unit_risk=0,
                              stop=max(1, rounded((held.stop - dividend) / (1 + bonus))),
                              released=rounded(held.released * (1 + bonus)),
                              release_price=max(0, rounded((held.release_price - dividend) / (1 + bonus))))
        self.last = rounded((self.last - dividend) / (1 + bonus))
        self.events.append(dict(day=day, code=code, kind='adjust', cash=self.cash, gross=payment,
                                quantity=extra, fee=0, status='权益调整', reason='按除权日记税前派息及送转，旧区间撤销'))

    def reject(self, day, plan, reason, opening=None):
        self.blocks[reason] += 1
        self.events.append(dict(day=day, code=plan.code, name=plan.name, kind=plan.kind, status='未成交',
                                signal=plan.day, side=plan.side, quantity=plan.quantity, opening=opening,
                                low=plan.low, high=plan.high, reason=reason, trigger=plan.reason, cash=self.cash))

    def cancel(self, day, reason):
        plan, self.pending = self.pending, None
        if plan:
            self.attempts += 1
            self.reject(day, plan, reason)

    def open(self, source, day, *, require_verified=False, account=None):
        plan = self.pending
        if not plan and not self.active:
            return
        code = self.current['code'] if self.active else plan.code
        if plan and (plan.day >= day or plan.code != code):
            raise ValueError('模拟委托标的或信号时序错误')
        raw = account.raw if account else opening_bar(source, day, code, self.last if self.active else plan.reference,
                                                     require_verified=require_verified)
        self.pending = None
        if not raw:
            if plan:
                self.attempts += 1
                self.reject(day, plan, '停牌、风险标记、行情隔离或无开盘记录')
            return
        opening, dividend, bonus, lower, upper, exact = raw
        if dividend or bonus:
            if self.active:
                self.adjust(day, code, dividend, bonus)
            if plan:
                self.attempts += 1
                self.reject(day, plan, '除权日撤销原价计划', opening)
            return
        if self.active and (not plan or plan.kind != 'exit') and 0 < opening <= self.active.stop:
            self.forced = '开盘跌破前一日止损'
            if plan:
                self.attempts += 1
                self.reject(day, plan, '开盘触及止损，撤销区间计划，下一开盘处理退出', opening)
            return
        if not plan:
            return
        self.attempts += 1
        self.estimated_limits += int(not exact)
        if opening <= 0 or lower <= 0 or lower >= upper:
            return self.reject(day, plan, '无可靠开盘价或涨跌停价', opening)
        if not lower < opening < upper:
            return self.reject(day, plan, '开盘涨跌停或超限', opening)
        if plan.kind != 'exit' and not plan.low <= opening <= plan.high:
            return self.reject(day, plan, '开盘低于区间' if opening < plan.low else '高开超区间', opening)
        move = (opening * self.slip + 9999) // 10000
        price = opening + move if plan.side == '买' else opening - move
        if not lower < price < upper or (plan.kind != 'exit' and not plan.low <= price <= plan.high):
            return self.reject(day, plan, '滑点后超出价格限制', opening)
        available = self.active.quantity if self.active and self.active.since < day else 0
        value = available * price
        base = account.base if account else min(self.nav, self.cash + self.reserve + value)
        cash = account.available if account else self.cash
        used = account.used if account else 0
        sector = account.other_sector + value if account else value
        peak = account.peak if account else self.peak
        quantity = plan.quantity
        if plan.kind == 'exit':
            quantity = exit_quantity(quantity, price, max(0, base-2*used))
        problem = check_ticket(plan.side, quantity, price, available, cash, used, base, value, sector,
                               base * 100 < peak * 85, plan.blocked, self.multiplier, board_rule(code)[2])
        if problem:
            return self.reject(day, plan, problem, opening)
        gross = quantity * price
        cost = fee(gross, plan.side, self.multiplier)
        matched = {}
        if plan.side == '买':
            risk = (price-plan.stop)*(available+quantity) + cost + fee((available+quantity)*plan.stop, '卖', self.multiplier)
            if price <= plan.stop or risk * 100 > base:
                return self.reject(day, plan, '开盘止损预算超限', opening)
            if plan.defensive and (plan.kind != 'entry' or not defensive_limit(base,price,quantity,cost,risk)):
                return self.reject(day, plan, '开盘超过防守期风险限制', opening)
            if plan.kind == 'entry':
                if self.active:
                    raise ValueError('同一时间不能开启第二个波段')
                self.current = dict(code=code, name=plan.name, industry=plan.industry, signal=plan.day, start=day,
                                    basis=self.cash, market=self.origin, entry=plan.reason,
                                    score=self.quality, duration=0, trims=0, restores=0, matched_pnl=0, risk_budget=plan.risk)
                self.active = Exposure(quantity, plan.stop, 0, 0, day, entry_price=price,
                                       unit_risk=price-plan.stop, bought=quantity, invested=gross+cost)
            elif plan.kind == 'add':
                if not available or not protected_add(self.active, quantity, price, plan.stop, self.multiplier, plan.gap_buffer):
                    return self.reject(day, plan, '浮盈、加仓数量或全仓保护条件不满足', opening)
                self.active = replace(self.active, quantity=available+quantity, bought=available+quantity,
                                      invested=self.active.invested+gross+cost, stop=plan.stop, adds=1)
            else:
                if not self.active or price > restore_cap(self.active, quantity, self.multiplier):
                    return self.reject(day, plan, '不满足先减后接', opening)
                remaining = self.active.released-quantity
                remaining_fee = self.active.release_fee * remaining // self.active.released
                difference = (self.active.release_price-price)*quantity - cost - (self.active.release_fee-remaining_fee)
                matched = dict(trim_day=self.last_trim_day, trim_price=self.active.release_price, matched_pnl=difference)
                self.active = replace(self.active, quantity=available+quantity, released=remaining,
                                      release_price=self.active.release_price if remaining else 0,
                                      release_fee=remaining_fee, stop=plan.stop)
                self.current['restores'] += 1
                self.current['matched_pnl'] += difference
            self.cash -= gross + cost
            self.last = price
        else:
            if plan.kind == 'take' and (available - quantity < board_rule(code)[2]
                                        or not profitable_take(self.active, quantity, price, self.multiplier)):
                return self.reject(day, plan, '分批止盈未覆盖成本或剩余底仓不足', opening)
            self.cash += gross - cost
            if quantity == available:
                pnl = self.cash - self.current['basis']
                self.cycles.append(dict(self.current, **self.active.outcome(), end=day, pnl=pnl,
                                        net=pnl/self.active.invested, exit=plan.reason))
                self.current = self.active = None
                self.closed = self.single_cycle
                self.forced = ''
            elif plan.kind == 'take':
                self.active = replace(self.active, quantity=available-quantity, takes=self.active.takes+1)
            elif plan.kind == 'trim':
                self.last_trim_day = day
                self.active = replace(self.active, quantity=available-quantity, released=quantity, release_price=price,
                                      release_fee=cost)
                self.current['trims'] += 1
            else:
                self.active = replace(self.active, quantity=available-quantity)
                self.forced = plan.reason
        self.fees += cost
        self.fill_counts[plan.kind] += 1
        self.events.append(dict(day=day, signal=plan.day, code=code, name=plan.name, kind=plan.kind, side=plan.side,
                                status='模拟成交', quantity=quantity, price=price, opening=opening, fee=cost, cash=self.cash,
                                gross=gross, reason=plan.reason, low=plan.low, high=plan.high, stop=plan.stop,
                                target=plan.target, exact=exact, base=base, remaining=self.active.quantity if self.active else 0,
                                **matched))
        if not self.active and self.cycles[-1].get('adds'):
            cycle = self.cycles[-1]
            cycle['add_pnl'] = added_profit(event for event in self.events if event['day'] >= cycle['start'])

    def close(self, decisions, last_day=False, first_plan=None, first_score=None, unpublished='', *, compact=False, account=None):
        frame, session = decisions.frame, decisions.session
        day = frame.day
        self.days += 1
        value = 0
        stale = False
        if self.active:
            self.held += 1
            self.current['duration'] += 1
            bar = session.bar(self.current['code'])
            if bar:
                self.last = bar.close
                if self.last <= self.active.stop:
                    self.forced = self.forced or '收盘触及跟踪止损'
                elif bar.low <= self.active.stop:
                    self.forced = self.forced or '盘中触及原保护价，下一开盘退出'
                if flagged(bar.name):
                    self.forced = self.forced or '风险警示或退市标记'
            else:
                stale = True
                self.stale += 1
            if frame.environment.emergency:
                self.forced = self.forced or frame.environment.reason
            value = self.active.quantity * self.last
        self.nav = account.nav if account else self.cash + self.reserve + value
        self.peak = account.peak if account else max(self.peak, self.nav)
        self.curve.append(dict(day=day, nav=self.nav, cash=account.cash if account else self.cash, value=value,
                               drawdown=1-self.nav/self.peak, exposure=value/self.nav, market=frame.environment.label, stale=stale,
                               code=self.current['code'] if self.current else '', stop=self.active.stop if self.active else 0))
        plan = choice = None
        idle_reason = ''
        if unpublished and not self.closed:
            idle_reason = unpublished
            self.events.append(dict(day=day, code=self.focus, kind='wait', quantity=0, cash=self.cash,
                                    status='未发布', reason=unpublished))
        elif first_plan:
            if first_plan['code'] != self.focus or first_plan['day'] != day:
                raise ValueError('目标快照与跟踪起点不一致')
            plan = Ticket.from_public(first_plan)
        elif self.active or self.focus and not self.closed:
            code = self.current['code'] if self.active else self.focus
            choice, plan = decisions.follow(code, account or self.budget, self.active, self.forced)
            if not plan:
                idle_reason = '跟踪股停牌、行情隔离或连续日线不足'
                if self.active and bar and not self.forced:
                    plan = Ticket(day, code, self.current['name'], self.current['industry'], 'hold',
                                  '连续日线不足，不新增；保留原保护价并监测风险', 0, 0, 0, self.last,
                                  self.active.stop, 0, 0, 0)
                if self.active and self.forced:
                    quantity = exit_quantity(self.active.quantity,self.last,self.nav)
                    problem = idle_reason if not bar else bar.blocked(self.last)
                    if bar and decisions.policy.queue_exit and bar.at_limit:
                        problem = ''
                    if bar and flagged(bar.name):
                        problem = '风险标记，暂停模拟交易'
                    problem = check_ticket('卖', quantity, self.last, self.active.quantity, self.cash, 0,
                                           self.nav, 0, 0, False, problem, self.multiplier, board_rule(code)[2])
                    if problem:
                        quantity = 0
                    cost = fee(self.last*quantity,'卖',self.multiplier) if quantity else 0
                    plan = Ticket(day, code, self.current['name'], self.current['industry'], 'exit', self.forced,
                                  quantity, 0, 0, self.last, self.active.stop, 0, cost, 0, problem)
            elif self.active:
                self.active = replace(self.active, stop=plan.stop)
                self.curve[-1]['stop'] = plan.stop
                if plan.kind == 'exit' and not self.forced:
                    self.forced = plan.reason
        elif not self.closed:
            if self.budget.stopped:
                idle_reason = '回撤超过 15%，只允许减仓'
            elif not frame.environment.allow:
                idle_reason = frame.environment.label + '暂停新增'
            else:
                selected, idle_reason, _ = decisions.scan(self.budget, limit=self.rank)
                if self.rank>1 and (len(selected)<self.rank or not selected[-1][1].quantity):
                    idle_reason = idle_reason or f'可执行候选不足 {self.rank} 只，不降序补选'
                elif selected:
                    choice, plan = selected[self.rank-1]
        self.next_plan = plan
        if plan and plan.quantity and not plan.blocked:
            self.pending = plan
            self.origin = frame.environment.label
            self.quality = choice.signal.score if choice else first_score
        elif not last_day and not self.active and not self.closed:
            self.idle[idle_reason or (plan.blocked or plan.reason if plan else '没有计划')] += 1
        if compact or account:
            self.curve[-1].update(decision=(plan.blocked or plan.reason) if plan else idle_reason,
                                  score=choice.signal.score if choice else first_score)
            return
        if self.multiplier == 1 and not self.slip:
            if decisions.policy.reserve_atr:
                self.curve[-1]['index'] = {key:frame.market.get(key) for key in ('index_close','index_ma20','index_ma60')}
            checks = choice.opening if choice else decisions.opening
            if checks and (not self.active or plan and plan.kind == 'add'):
                self.curve[-1]['opening_checks'] = (choice.opening_evidence(plan.kind) if choice and plan and decisions.policy.reserve_atr
                                                     else [asdict(check) for check in checks])
            if choice and plan and plan.kind in ('entry','restore','trim','add','take','exit','wait'):
                self.curve[-1]['evidence'] = evidence(decisions, choice)
        self.curve[-1].update(decision=(plan.blocked or plan.reason) if plan else idle_reason,
                              plan=plan.public() if plan else None,
                              score=choice.signal.score if choice else first_score)

    def summary(self):
        if self.cash + self.reserve + self.curve[-1]['value'] != self.nav:
            raise ArithmeticError('模拟现金与净值不平')
        calculated = self.initial + self.distributions + sum(
            (item['gross'] if item['side'] == '卖' else -item['gross']) - item['fee']
            for item in self.events if item['status'] == '模拟成交')
        if calculated != self.cash + self.reserve:
            raise ArithmeticError('逐笔费用与现金不平')
        best = max((item['pnl'] for item in self.cycles), default=0)
        realized = sum(item['pnl'] for item in self.cycles)
        floating = self.nav-self.initial-realized
        if (self.current is None and floating) or (self.current and floating != self.nav-self.reserve-self.current['basis']):
            raise ArithmeticError('波段盈亏与净值不平')
        return dict(initial=self.initial, nav=self.nav, net=self.nav/self.initial-1, pnl=self.nav-self.initial,
                    matched_pnl=sum(event.get('matched_pnl',0) for event in self.events),
                    realized=realized, floating=floating, best=best, without_best=realized-max(best, 0),
                    fees=self.fees, drawdown=max(item['drawdown'] for item in self.curve), cash=self.cash,
                    usage=mean(item['exposure'] for item in self.curve), held=self.held, flat=self.days-self.held,
                    days=self.days, attempts=self.attempts, fills=sum(self.fill_counts.values()),
                    counts=dict(self.fill_counts), estimated_limits=self.estimated_limits, stale=self.stale,
                    skipped=dict(self.blocks.most_common()), idle=dict(self.idle.most_common()),
                    distributions=self.distributions, reliability=reliability(self.cycles), **statistics(self.cycles))

    def open_cycle(self):
        if not self.current:
            return None
        return dict(self.current, **asdict(self.active), mark=self.last, pnl=self.cash+self.active.quantity*self.last-self.current['basis'],
                    forced=self.forced)


def window_statistics(rows):
    returns = [row['net'] for row in rows]
    stressed = [row['stress']['net'] for row in rows]
    return dict(count=len(rows), positive=sum(value > 0 for value in returns),
                resilient=sum(row['net'] > 0 and row['stress']['net'] > 0 for row in rows),
                stress_median=median(stressed) if stressed else None, stress_worst=min(stressed, default=None),
                inactive=sum(not row['fills'] for row in rows), median=median(returns) if rows else None,
                worst=min(returns, default=None), max_drawdown=max((row['drawdown'] for row in rows), default=None))


def window_result(account):
    values = account.summary()
    return dict(path=[point['nav'] for point in account.curve],
                **{key:values[key] for key in ('net','drawdown','pnl','floating','fills','held','cycles','wins')})


class RollingReview:
    """Start flat after each close. Each account sees only its own holdings and past prices."""

    def __init__(self, initial, focus, size):
        self.initial = initial
        self.focus = focus
        self.size = size
        self.active = deque()
        self.rows = []

    def step(self, source, decisions, days_left):
        day = decisions.frame.day
        if days_left >= self.size:
            self.active.append((Simulation(self.initial, focus=self.focus),
                                Simulation(self.initial, STRESS[2], STRESS[3], self.focus)))
        for pair in self.active:
            for account in pair:
                account.open(source, day)
                account.close(decisions, last_day=account.days+1 == self.size, compact=True)
        if self.active and self.active[0][0].days == self.size:
            normal, stressed = self.active.popleft()
            self.rows.append(dict(start=normal.curve[0]['day'], end=day, **window_result(normal),
                                  stress=window_result(stressed)))

    def result(self):
        if self.active:
            raise ArithmeticError('滚动起点复核未完成，停止保存')
        return dict(size=self.size, rows=self.rows, **window_statistics(self.rows))


def breakdown(simulation, key):
    groups = defaultdict(list)
    for item in simulation.cycles:
        label = ' · '.join(item[part] for part in key) if isinstance(key, tuple) else item[key]
        groups[label].append(item)
    return [dict(label=name, **statistics(items), pnl=sum(item['pnl'] for item in items))
            for name, items in sorted(groups.items())]


def compare_cost_path(first, other):
    fills = [[event for event in item.events if event['status'] == '模拟成交'] for item in (first, other)]
    for index in range(max(map(len, fills))):
        pair = [rows[index] if len(rows) > index else None for rows in fills]
        keys = ('day','code','kind','quantity')
        compact = [{key: event[key] for key in keys} if event else None for event in pair]
        if compact[0] != compact[1]:
            return dict(sequence=index+1, normal=compact[0], other=compact[1])
    return None


def compare_cycles(first, other):
    """Pair like-for-like completed rounds, leaving different sizing, dates and open risk in the residual."""
    def complete(group):
        entries = {event['signal']: event for event in group['events']
                   if event['kind'] == 'entry' and event['status'] == '模拟成交'}
        result = {}
        for cycle in group['cycles']:
            entry = entries[cycle['signal']]
            key = (cycle['code'], cycle['signal'], cycle['start'], cycle['end'], cycle['invested'],
                   entry['quantity'], entry['price'], entry['fee'])
            if key in result:
                raise ArithmeticError('出现重复的完整波段')
            result[key] = (cycle,entry['quantity'])
        return result

    original, alternative = complete(first), complete(other)
    rows = []
    for key, (left, quantity) in original.items():
        if key not in alternative:
            continue
        right, _ = alternative[key]
        rows.append(dict(code=left['code'], name=left['name'], signal=left['signal'], start=left['start'], end=left['end'],
                         quantity=quantity, invested=left['invested'],
                         original={field:left[field] for field in ('pnl','trims','restores','matched_pnl')},
                         alternative={field:right[field] for field in ('pnl','trims','restores','matched_pnl')},
                         delta=left['pnl']-right['pnl']))
    base, variant = first['scenarios'][0], other['scenarios'][0]
    aligned = sum(row['delta'] for row in rows)
    unmatched = (sum(cycle['pnl'] for key,(cycle,_) in original.items() if key not in alternative)
                 - sum(cycle['pnl'] for key,(cycle,_) in alternative.items() if key not in original))
    floating = base['floating']-variant['floating']
    total = base['nav']-variant['nav']
    if total != aligned + unmatched + floating:
        raise ArithmeticError('同期开平、未配对和未平损益与净值差不符')
    return dict(rows=rows, first_only=len(original)-len(rows), other_only=len(alternative)-len(rows),
                aligned=aligned, unmatched=unmatched, floating=floating, total=total)


def entry_review(simulation):
    """Reconcile flat closes with first-entry orders and the following opens, excluding the final close."""
    openings = [event for event in simulation.events if event['kind'] == 'entry']
    filled = [event for event in openings if event['status'] == '模拟成交']
    missed = Counter(event['reason'] for event in openings if event['status'] == '未成交')
    expected = []
    waiting = blocked = 0
    for point, following in zip(simulation.curve[:-1], simulation.curve[1:], strict=True):
        if point['code']:
            continue
        plan = point['plan']
        if not plan or plan['kind'] == 'wait':
            waiting += 1
        elif plan['kind'] != 'entry':
            raise ArithmeticError('空仓日出现非首买计划')
        elif not plan['quantity'] or plan['blocked']:
            blocked += 1
        else:
            expected.append((point['day'], following['day'], plan['code'], plan['quantity']))
    actual = [(event['signal'],event['day'],event['code'],event['quantity']) for event in openings]
    closed = [(row['signal'],row['start'],row['code']) for row in simulation.cycles]
    if simulation.current:
        closed.append(tuple(simulation.current[key] for key in ('signal','start','code')))
    if (expected != actual or sum(missed.values()) + len(filled) != len(expected)
            or closed != [(event['signal'],event['day'],event['code']) for event in filled]
            or waiting + blocked != sum(simulation.idle.values())):
        raise ArithmeticError('首买信号、次日成交与完整波段对不上')
    days = len(simulation.curve) - 1
    flat = waiting + blocked + len(expected)
    final = simulation.curve[-1]['plan']
    return dict(days=days, held=days-flat, flat=flat, waiting=waiting, blocked=blocked, orders=len(expected),
                fills=len(filled), missed=dict(missed.most_common()), open_cycle=bool(simulation.current),
                match_rate=len(filled)/len(expected) if expected else None,
                pending=bool(final and final['kind']=='entry' and final['quantity'] and not final['blocked']))


def quarters(simulation):
    groups = defaultdict(list)
    for point in simulation.curve:
        day = point['day']
        groups[f'{day[:4]} Q{(int(day[5:7])-1)//3+1}'].append(point)
    opening = simulation.initial
    result = []
    for label, points in groups.items():
        first, last = points[0]['day'], points[-1]['day']
        completed = [item for item in simulation.cycles if first <= item['end'] <= last]
        closing = points[-1]['nav']
        result.append(dict(label=label, start=first, end=last, days=len(points), initial=opening, nav=closing,
                           pnl=closing-opening, net=closing/opening-1, held=sum(bool(row['code']) for row in points),
                           **statistics(completed)))
        opening = closing
    return result


def exposure_benchmark(curve, returns):
    if not returns or any(value is None for value in returns):
        return None
    level = 1.
    for point, before, after in zip(curve[:-1], returns[:-1], returns[1:], strict=True):
        level *= 1 + point['exposure']*((1+after)/(1+before)-1)
    return level-1


def scenario_results(simulations):
    baseline = simulations['normal']
    scenarios = [dict(key=key, name=name, **simulations[key].summary(), entry_review=entry_review(simulations[key]),
                      delta=simulations[key].nav-baseline.nav)
                 for key, name, _, _ in SCENARIOS]
    for row in scenarios[1:]:
        row['divergence'] = compare_cost_path(baseline, simulations[row['key']])
    return scenarios


def rank_results(paths):
    rows = []
    for rank, group in enumerate(paths,1):
        normal = group['normal']
        stress = group['both']
        main = dict(normal.summary(),entry_review=entry_review(normal))
        adverse = dict(stress.summary(),entry_review=entry_review(stress))
        rows.append(dict(rank=rank,normal=main,both=adverse,quarters=quarters(normal),
                         events=normal.events if rank>1 else [],cycles=normal.cycles if rank>1 else [],
                         opened=normal.open_cycle()))
    return rows


def summarize(simulations, selection, common, restart=None, restarted=None, alternatives=None):
    baseline = simulations['normal']
    paths = {key:[point['nav'] for point in simulation.curve] for key,simulation in simulations.items()}
    scenarios = scenario_results(simulations)
    index_return = common['benchmark'][-1]
    result = dict(common, selection=selection.info(), scenarios=scenarios, events=baseline.events, curve=baseline.curve,
                  exposure_benchmark=exposure_benchmark(baseline.curve, common['benchmark']),
                  paths=dict(paths), cycles=baseline.cycles, opened=baseline.open_cycle(),
                  excess=scenarios[0]['net']-index_return if index_return is not None else None,
                  fixed_double=baseline.nav-baseline.fees,
                  markets=breakdown(baseline, 'market'), triggers=breakdown(baseline, 'entry'),
                  market_entries=breakdown(baseline, ('market', 'entry')),
                  regimes=dict(Counter(row['market'] for row in baseline.curve)), quarters=quarters(baseline))
    if restarted:
        tail = restarted['normal']
        before = baseline.curve[-tail.days-1]
        result['restart'] = dict(requested=restart, start=tail.curve[0]['day'], previous=before['day'],
                                 continuous=baseline.nav/before['nav']-1, scenarios=scenario_results(restarted),
                                 cycles=tail.cycles, opened=tail.open_cycle(), events=tail.events)
    if alternatives:
        result['ranks'] = rank_results([simulations,*alternatives])
    return result


def run(source, selection, start, end, initial, boards=BOARDS, focus='', progress=None, *, comparison=None, restart=None,
        rank_test=False, trial=None):
    comparisons = () if comparison is None else (comparison,)
    base, pairs = run_set(source, selection, start, end, initial, boards, focus, progress,
                          comparisons=comparisons, restart=restart, rank_test=rank_test, trial=trial)
    return pairs[0] if pairs else base


def run_set(source, selection, start, end, initial, boards=BOARDS, focus='', progress=None, *, comparisons, restart=None,
            rank_test=False, trial=None):
    """Read each day once for a set of independent switches or a single parameter trial."""
    if type(rank_test) is not bool or rank_test and focus:
        raise ValueError('候选顺位对照仅限全市场选一，请清空股票代码或关闭顺位对照')
    _, days = trading_days(source, start, end)
    if len(days) < 2:
        raise ValueError('至少需要两个交易日，收盘信号只能在下一交易日模拟')
    if restart is not None and (not isinstance(restart, str) or not days[0] < restart <= days[-2]
                                or date.fromisoformat(restart).isoformat() != restart):
        raise ValueError('空仓重启日须晚于首个交易日，重启后至少保留两个交易日')
    selections = [selection]
    descriptors = []
    if trial is not None:
        if comparisons:
            raise ValueError('组合对照和单项开关对照不能混用')
        descriptors.append(trial_descriptor(selection, trial))
        selections.append(trial)
    for comparison in comparisons:
        changes = [option for option in selection.spec.options if selection.params[option.key] != comparison.params.get(option.key)]
        if (comparison.spec != selection.spec or len(changes) != 1 or type(changes[0].default) is not bool
                or type(comparison.params.get(changes[0].key)) is not bool):
            raise ValueError('同一策略对照只允许切换一个开关')
        option = changes[0]
        if any(item['key'] == option.key for item in descriptors):
            raise ValueError('同一批次不得重复测试同一开关')
        descriptors.append(dict(key=option.key, label=option.label, original=selection.params[option.key],
                                changed=comparison.params[option.key]))
        selections.append(comparison)
    def portfolio(rank=1):
        return {key: Simulation(initial, multiplier, slip, focus, rank=rank) for key, _, multiplier, slip in SCENARIOS
                if rank == 1 or key in ('normal','both')}
    trials = [portfolio() for _ in selections]
    tails = [portfolio() if restart else None for _ in selections]
    positions = [[portfolio(rank) for rank in range(2,6)] if rank_test else [] for _ in selections]
    size = getattr(selection.strategy, 'review_window', 0)
    review = RollingReview(initial, focus, size) if size else None
    measured = estimated = verified = dual_days = topic_days = 0
    benchmark = []
    for step, sessions in enumerate(session_sets(source, start, end, selections, boards), 1):
        metrics = sessions[0].frame.market
        benchmark.append(metrics['index_close'])
        measured += metrics['measured'] or 0
        estimated += metrics['estimated'] or 0
        verified += int(metrics['verified'])
        dual_days += int(metrics['dual'])
        topic_days += int(bool(sessions[0].topic_rows))
        for session, selected, simulations, tail, extra in zip(sessions, selections, trials, tails, positions, strict=True):
            decisions = SharedScan(session, selected) if review and selected is selection else Decisions(session, selected)
            portfolios = [simulations,*extra]
            if tail and session.day >= restart:
                portfolios.append(tail)
            for group in portfolios:
                for simulation in group.values():
                    simulation.open(source, session.day)
                    simulation.close(decisions, last_day=step == len(days))
            if review and selected is selection:
                review.step(source, decisions, len(days)-step+1)
        if progress:
            progress(step, len(days), sessions[0].day)
    cumulative = [price/benchmark[0]-1 if price and benchmark[0] else None for price in benchmark]
    common = dict(boards=list(boards), start=days[0], end=days[-1], focus=focus, requested=[start, end],
                  benchmark=cumulative, measured=measured, estimated=estimated, verified=verified,
                  dual_days=dual_days, topic_days=topic_days)
    base = summarize(trials[0], selection, common, restart, tails[0], positions[0])
    if review:
        base['rolling'] = review.result()
    fingerprint = signature(base)
    pairs = []
    for index,descriptor in enumerate(descriptors,1):
        comparison = selections[index]
        alternative = summarize(trials[index], comparison, common, restart, tails[index], positions[index])
        paired = dict(descriptor, original_digest=fingerprint,
                      divergence=compare_cost_path(trials[0]['normal'], trials[index]['normal']),
                      paired_cycles=compare_cycles(base,alternative),
                      result=dict(alternative, fingerprint=signature(alternative)))
        result = dict(base,comparison=paired)
        pairs.append(dict(result,fingerprint=signature(result)))
    return dict(base, fingerprint=fingerprint), pairs
