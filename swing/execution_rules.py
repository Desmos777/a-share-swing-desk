"""Shared manual-plan and simulation limits. Prices, cash and expenses are integer fen."""


def board_rule(code):
    if code.startswith('68'):
        return '科创板', 20, 200
    if code.startswith('30'):
        return '创业板', 20, 100
    if code.startswith('92'):
        return '北交所', 30, 100
    return '沪深主板', 10, 100


def price_band(prev, code):
    span = board_rule(code)[1]
    return (prev * (100 - span) + 50) // 100, (prev * (100 + span) + 50) // 100


def fee(gross, side, multiplier=1):
    commission = max(500, (gross * 25 + 50000) // 100000)
    transfer = (gross + 50000) // 100000
    stamp = (gross * 5 + 5000) // 10000 if side == '卖' else 0
    return (commission + transfer + stamp) * multiplier


def check_ticket(side, qty, price, available, cash, gross_used, nav, holding_value, sector_value,
                 stop, blocked, multiplier=1, minimum=100):
    if blocked:
        return blocked
    if qty <= 0 or qty % 100 or qty < minimum:
        return f'数量须为 100 股整倍数且至少 {minimum} 股'
    gross = qty * price
    if price <= 0 or nav <= 0:
        return '价格或净值无效'
    if side not in ('买','卖'):
        return '方向无效'
    if side == '卖':
        if qty > available:
            return f'T+1 或持仓不足，可卖 {available} 股'
        if gross < fee(gross, side, multiplier):
            return '卖出不足覆盖费用'
    if gross + gross_used > nav // 2:
        return '单日双边换手超过 50%'
    if side == '买':
        if stop:
            return '回撤超过 15%，只允许减仓'
        cost = fee(gross, side, multiplier)
        if gross + cost > cash:
            return '现金不足（含费用，不预支卖款）'
        if holding_value + gross > (nav - cost) // 5:
            return '单票超过 20%'
        if sector_value + gross > (nav - cost) * 2 // 5:
            return '单行业超过 40%'
    return ''
