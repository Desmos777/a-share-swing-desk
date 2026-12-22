"""Independent position ledgers with one cash account, one drawdown and one opening auction."""

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, replace
from statistics import mean

import strategy_data
import strategy_study as study
from execution_rules import board_rule, check_ticket, fee
from strategy_api import signature
from strategy_engine import Budget, Ticket, partial_quantity, protected_add
from strategy_plugins import selected_wave


MAX_CODES = 10
ORDER = {'exit': 0, 'take': 1, 'add': 2, 'entry': 3}


@dataclass(frozen=True, slots=True)
class Auction:
    raw: tuple | None
    base: int
    available: int
    used: int
    other_sector: int
    peak: int


def priority(book):
    plan = book.pending
    return (ORDER[plan.kind], -(book.quality or 0), book.focus) if plan else (-1, 0, book.focus)


def restrict(plan, book, budget, cash, used, peers):
    minimum = board_rule(plan.code)[2]
    price = plan.high or plan.reference
    held = book.active.quantity if book.active else 0
    capacity = min(plan.quantity, max(0, budget.nav//2-used)//price)
    problem = '组合当日双边换手剩余额度不足'
    if plan.side == '买':
        if plan.kind == 'entry' and not plan.defensive:
            capacity = min(capacity, max(minimum, budget.nav*2//(15*price)))
        for limit, reason in ((cash//price, '组合可用现金不足，不预支卖款'),
                              ((budget.nav*2//5-peers)//price-held, '组合单行业剩余额度不足')):
            if limit < capacity:
                capacity, problem = limit, reason
    quantity = capacity//100*100
    while quantity >= minimum:
        problem = check_ticket(plan.side, quantity, price, held, cash, used, budget.nav, held*price,
                               peers+held*price, budget.stopped, '', budget.multiplier, minimum)
        if not problem and plan.kind == 'add' and not protected_add(
                book.active, quantity, price, plan.stop, budget.multiplier, plan.gap_buffer):
            problem = '组合缩量后无法覆盖加仓保护成本'
        if not problem:
            if plan.quantity == quantity:
                return plan
            cost = fee((price if plan.side == '买' else plan.low or plan.reference)*quantity, plan.side, budget.multiplier)
            risk = upside = split = 0
            if plan.side == '买':
                risk = (quantity+held)*(price-plan.stop)+cost+fee((quantity+held)*plan.stop, '卖', budget.multiplier)
            if plan.kind == 'entry':
                upside = quantity*(plan.target-price)-cost-fee(quantity*plan.target, '卖', budget.multiplier)
                split = partial_quantity(quantity, 1/3, minimum)
            return replace(plan, quantity=quantity, cost=cost, risk=risk, split=split,
                           upside=upside if plan.kind == 'entry' else None)
        quantity -= 100
    return replace(plan, quantity=0, cost=0, risk=0, split=0, upside=None, blocked=problem)


def levels(choice, exposure=None):
    point, signal = choice.stock.values, choice.signal
    lower, upper = signal.buy_low, signal.buy_high
    first = second = None
    stop = max(signal.stop, exposure.stop) if exposure else signal.stop
    if exposure and exposure.unit_risk:
        first = exposure.entry_price + exposure.unit_risk
        second = first + exposure.unit_risk
    return dict(support=round(point['support']), peak=round(point['peak']), ma20=round(point['ma20']),
                atr=point['atr'], buy_low=max(lower, stop+1), buy_high=upper, stop=stop, target=signal.target,
                sell_low=max(stop+1, signal.sell_low), sell_high=signal.sell_high, first=first, second=second)


def component(book):
    review = study.entry_review(book)
    opened = book.open_cycle()
    realized = sum(row['pnl'] for row in book.cycles)
    floating = opened['pnl'] if opened else 0
    if realized+floating != book.cash+book.curve[-1]['value']:
        raise ArithmeticError(f'{book.focus} 分账与持仓盈亏不平')
    reasons = Counter()
    for point in book.curve[:-1]:
        if not point['code'] and not (point['plan'] and point['plan']['quantity']):
            reasons[point['decision'].split('；')[0]] += 1
    return dict(code=book.focus, pnl=realized+floating, realized=realized, floating=floating,
                contribution=(realized+floating)/book.initial, fees=book.fees, distributions=book.distributions,
                held=book.held, counts=dict(book.fill_counts), fills=sum(book.fill_counts.values()),
                attempts=book.attempts, skipped=dict(book.blocks.most_common()), reasons=dict(reasons.most_common()),
                review=review, opened=opened, **study.statistics(book.cycles))


class Portfolio:
    def __init__(self, initial, codes, multiplier=1, slip=0, *, cash=None, peak=None, compact=False):
        self.initial = self.nav = initial
        self.cash = initial if cash is None else cash
        self.reserve = initial-self.cash
        self.peak = peak or initial
        self.multiplier, self.slip, self.compact = multiplier, slip, compact
        self.books = {}
        self.names = {}
        self.industries = {}
        self.curve, self.events, self.cycles = [], [], []
        for code in codes:
            self.include(code)

    def include(self, code):
        if code not in self.books:
            self.books[code] = study.Simulation(self.initial, self.multiplier, self.slip, code, cash=0)

    def open(self, source, day, cache, *, verified=False):
        ordered = sorted((book for book in self.books.values() if book.active or book.pending), key=priority)
        self.auction = {}
        if not ordered:
            return
        opening = self.cash+self.reserve
        peers, values, terms = Counter(), Counter(), {}
        for book in ordered:
            code = book.focus
            prior = book.last if book.active else book.pending.reference
            key = day, code, prior, verified
            if key not in cache:
                cache[key] = study.opening_bar(source, day, code, prior, require_verified=verified)
            raw = terms[code] = cache[key]
            if book.active:
                quantity = book.active.quantity
                value = quantity*prior
                if raw:
                    price, dividend, bonus = raw[:3]
                    value = (quantity+study.rounded(quantity*bonus))*price + study.rounded(quantity*dividend)
                opening += value
                peers[self.industries[code]] += value
                values[code] = value
                self.auction[code] = value
        base, available, used = min(opening, self.nav), self.cash, 0
        for book in ordered:
            code = book.focus
            industry = self.industries.get(code, '')
            other = peers[industry]-values[code]
            first_event, completed, balance = len(book.events), len(book.cycles), book.cash
            book.open(source, day, account=Auction(terms[code], base, available, used, other, self.peak))
            for event in book.events[first_event:]:
                self.cash += event['cash']-balance
                balance = event['cash']
                if event['status'] == '模拟成交':
                    event.update(available=available, used=used, industry=industry, peers=other)
                    used += event['gross']
                    if event['side'] == '买':
                        available -= event['gross']+event['fee']
                        peers[industry] += event['gross']
                self.events.append(dict(event, cash=self.cash, flow=balance))
            self.cycles.extend(book.cycles[completed:])
        if min(self.cash, available) < 0 or used*2 > base:
            raise ArithmeticError('组合现金或当日双边换手超限')

    def close(self, decisions, last_day=False, *, members=None, published=None, sealed=None):
        session, frame = decisions.session, decisions.frame
        codes = list(self.books) if members is None else members
        sector, values = Counter(), Counter()
        for code, book in self.books.items():
            if code not in codes and not book.active:
                continue
            bar = session.bar(code)
            if bar and bar.name:
                self.names[code] = bar.name
            if bar and bar.industry:
                self.industries[code] = bar.industry
            if book.active:
                values[code] = book.active.quantity*(bar.close if bar else book.last)
                sector[self.industries[code]] += values[code]
        value = sum(values.values())
        self.nav = self.cash+self.reserve+value
        self.peak = max(self.nav, self.peak)
        budget = Budget(self.nav, self.cash, self.peak, self.multiplier)
        books = [self.books[code] for code in codes]
        for book in books:
            book.close(decisions, last_day, account=budget)
            if sealed is not None and book.pending and book.focus not in sealed:
                book.pending = None
                reason = '09:00 前没有留存该计划，等下一收盘，不倒签'
                book.next_plan = replace(book.next_plan, blocked=reason, quantity=0, cost=0, risk=0, split=0, upside=None)
                book.curve[-1]['decision'] = reason
        available, used = self.cash, 0
        for book in sorted((book for book in books if book.pending), key=priority):
            plan = book.pending
            peers = sector[plan.industry]-values[plan.code]
            actual = restrict(plan, book, budget, available, used, peers)
            book.next_plan = actual
            if not actual.quantity:
                book.pending = None
                book.curve[-1]['decision'] = actual.blocked
                if not last_day and not book.active:
                    book.idle[actual.blocked] += 1
                continue
            book.pending = actual
            gross = actual.quantity*(actual.high or actual.reference)
            used += gross
            if actual.side == '买':
                available -= gross+actual.cost
                sector[actual.industry] += gross
        index = {key:frame.market.get(key) for key in ('index_close','index_ma20','index_ma60')}
        row = dict(day=frame.day, nav=self.nav, cash=self.cash, value=value, drawdown=1-self.nav/self.peak,
                   exposure=value/self.nav, market=frame.environment.label, code=','.join(sorted(code for code in values if values[code])),
                   index=index, stocks={}, auction=getattr(self,'auction',{}), reserved=self.cash-available, turnover=used)
        self.curve.append(row)
        if self.compact:
            return
        for book in books:
            code = book.focus
            point = book.curve[-1]
            plan = book.next_plan
            if published is not None:
                recorded = published.get(code)
                if recorded and recorded['quantity'] and not recorded['blocked']:
                    if not book.pending or Ticket.from_public(recorded) != book.pending:
                        raise study.OpeningConflict(f'M06 {frame.day} {code} 留存计划与重算不一致，暂停模拟')
                else:
                    book.pending = None
            point['plan'] = plan.public() if plan else None
            choice = decisions.inspect(code)
            stock = dict(plan=point['plan'], decision=point['decision'], score=point['score'], stop=point['stop'],
                         value=point['value'], quantity=book.active.quantity if book.active else 0,
                         mark=book.last if book.active else plan.reference if plan else None, stale=point['stale'],
                         industry=self.industries.get(code, ''), phase='数据不足')
            if choice:
                stock['levels'] = levels(choice, book.active)
                stock['phase'] = decisions.strategy.phase(choice.stock.values, choice.stock.price)
                if plan and (plan.kind in ORDER or members is not None and published is None) and not self.slip and self.multiplier == 1:
                    stock['evidence'] = study.evidence(decisions, choice)
                    stock['opening_checks'] = choice.opening_evidence(plan.kind)
            row['stocks'][code] = stock

    def summary(self):
        books = list(self.books.values())
        if self.cash+self.reserve != self.initial+sum(book.cash for book in books):
            raise ArithmeticError('组合逐笔现金与分账不符')
        counts = sum((book.fill_counts for book in books), Counter())
        skipped = sum((book.blocks for book in books), Counter())
        held = sum(bool(row['code']) for row in self.curve)
        realized = sum(row['pnl'] for row in self.cycles)
        best = max((row['pnl'] for row in self.cycles), default=0)
        floating = sum(book.open_cycle()['pnl'] for book in books if book.active)
        if self.nav-self.initial != realized+floating:
            raise ArithmeticError('组合波段与期末净值不平')
        return dict(initial=self.initial, nav=self.nav, net=self.nav/self.initial-1, pnl=self.nav-self.initial,
                    realized=realized, floating=floating, best=best, without_best=realized-max(0,best),
                    fees=sum(book.fees for book in books), drawdown=max(row['drawdown'] for row in self.curve),
                    cash=self.cash, usage=mean(row['exposure'] for row in self.curve), held=held, flat=len(self.curve)-held,
                    days=len(self.curve), attempts=sum(book.attempts for book in books), fills=sum(counts.values()),
                    counts=dict(counts), skipped=dict(skipped.most_common()), open_count=sum(bool(book.active) for book in books),
                    max_held=max(len(row['code'].split(',')) if row['code'] else 0 for row in self.curve),
                    stale=sum(book.stale for book in books), estimated_limits=sum(book.estimated_limits for book in books),
                    distributions=sum(book.distributions for book in books), reliability=study.reliability(self.cycles),
                    **study.statistics(self.cycles))


def run(source, saved, start, end, initial, boards, codes, progress=None):
    selected = selected_wave.selection(saved)
    _, days = strategy_data.trading_days(source, start, end)
    if len(days) < 2:
        raise ValueError('至少需要两个交易日，收盘信号只能在下一交易日模拟')
    if not 1 <= len(codes) <= MAX_CODES or len(set(codes)) != len(codes):
        raise ValueError(f'请输入 1 至 {MAX_CODES} 只不同的股票')
    codes = sorted(codes)
    accounts = {key:Portfolio(initial, codes, multiplier, slip, compact=key!='normal')
                for key, _, multiplier, slip in study.SCENARIOS}
    active, rows, prices = deque(), [], []
    size = selected.strategy.review_window
    measured = estimated = verified = dual = topics = 0
    for step, session in enumerate(strategy_data.sessions(source, start, end, selected, boards), 1):
        frame = session.frame
        cache = {}
        metrics = frame.market
        prices.append(metrics['index_close'])
        measured += metrics['measured'] or 0
        estimated += metrics['estimated'] or 0
        verified += int(metrics['verified'])
        dual += int(metrics['dual'])
        topics += int(bool(session.topic_rows))
        if step+size-1 <= len(days):
            active.append((Portfolio(initial, codes, compact=True), Portfolio(initial, codes, *study.STRESS[2:], compact=True)))
        replay = [*accounts.values(), *(account for pair in active for account in pair)]
        for account in replay:
            account.open(source, session.day, cache)
        session.stocks(codes)
        decisions = selected_wave.SelectedDecisions(session, selected)
        for account in replay:
            account.close(decisions, step == len(days))
        if active and len(active[0][0].curve) == size:
            normal, stressed = active.popleft()
            rows.append(dict(start=normal.curve[0]['day'], end=session.day, **study.window_result(normal),
                             stress=study.window_result(stressed)))
        if progress:
            progress(step, len(days), session.day)
    if active or len(prices) != len(days):
        raise ArithmeticError('组合历史行情或滚动复核未完成')
    main = accounts['normal']
    scenarios = [dict(key=key, name=name, delta=accounts[key].nav-main.nav, **accounts[key].summary())
                 for key, name, _, _ in study.SCENARIOS]
    benchmark = [price/prices[0]-1 if price and prices[0] else None for price in prices]
    stocks = [dict(component(book), name=main.names.get(code, ''), industry=main.industries.get(code, ''))
              for code, book in main.books.items()]
    result = dict(selection=saved.info(), model=selected_wave.MODEL, portfolio=stocks, boards=list(boards),
                  start=days[0], end=days[-1], requested=[start,end], focus=','.join(codes), benchmark=benchmark,
                  measured=measured, estimated=estimated, verified=verified, dual_days=dual, topic_days=topics,
                  exposure_benchmark=study.exposure_benchmark(main.curve, benchmark), scenarios=scenarios,
                  paths={key:[row['nav'] for row in account.curve] for key,account in accounts.items()},
                  curve=main.curve, cycles=main.cycles, events=main.events, quarters=study.quarters(main),
                  rolling=dict(size=size, rows=rows, **study.window_statistics(rows)))
    return dict(result, fingerprint=signature(result))
