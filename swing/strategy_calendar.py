"""Exchange schedules for pinned targets and upcoming sessions. Backtests use confirmed historical bars."""

import calendar
import hashlib
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

import feed
import market
from strategy_api import encode


SOURCE = 'https://www.szse.cn/api/report/exchange/onepersistenthour/monthList?month='


def validate(month, payload, received):
    if (received.utcoffset() != market.CHINA.utcoffset(None) or not isinstance(payload, dict)
            or payload.get('nowdate') != received.date().isoformat()):
        raise ValueError('C01 交易所日历日期与本机接收日不一致')
    first = date.fromisoformat(month + '-01')
    length = calendar.monthrange(first.year, first.month)[1]
    rows = payload.get('data')
    if not isinstance(rows, list) or len(rows) != length:
        raise ValueError(f'C01 {month} 交易日历未发布或不完整')
    sessions = []
    for offset, row in enumerate(rows):
        day = first + timedelta(days=offset)
        if (not isinstance(row, dict) or row.get('jyrq') != day.isoformat() or row.get('jybz') not in ('0', '1')
                or row.get('zrxh') != day.isoweekday() % 7 + 1 or day.weekday() >= 5 and row['jybz'] == '1'):
            raise ValueError(f'C01 {day} 交易日期、星期或开市标记异常')
        if row['jybz'] == '1':
            sessions.append(day.isoformat())
    if not sessions:
        raise ValueError(f'C01 {month} 未确认任何交易日')
    return tuple(sessions)


def read(month, now):
    folder = market.ROOT / 'quant_data' / 'sessions'
    matches = list(folder.glob(f'szse-{month}-*.json'))
    if not matches:
        return None
    path = matches[0]
    if len(matches) != 1 or path.is_symlink() or path.stat().st_size > 65536:
        raise ValueError(f'C01 {month} 交易日历重复或文件异常')
    raw = path.read_bytes()
    if path.stem != f'szse-{month}-{hashlib.sha256(raw).hexdigest()[:16]}':
        raise ValueError(f'C01 {month} 交易日历摘要不符，请核对备份')
    record = json.loads(raw)
    if not isinstance(record, dict) or record.get('source') != SOURCE + month:
        raise ValueError(f'C01 {month} 交易日历来源异常')
    received = datetime.fromisoformat(str(record.get('received')))
    sessions = validate(month, record.get('payload'), received)
    if received > now:
        raise ValueError('C01 交易日历接收时间晚于当前时间')
    return sessions


def collect(month):
    url = SOURCE + month
    request = Request(url, headers={'Referer': 'https://www.szse.cn/', 'Accept': 'application/json'})
    with urlopen(request, timeout=10) as response:
        if response.geturl() != url:
            raise ValueError('C01 交易所日历地址发生变化')
        payload = json.loads(response.read(65536))
    received = market.now()
    sessions = validate(month, payload, received)
    raw = encode(dict(source=url, received=received.isoformat(timespec='seconds'), payload=payload)).encode('utf8')
    folder = market.ROOT / 'quant_data' / 'sessions'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'szse-{month}-{hashlib.sha256(raw).hexdigest()[:16]}.json'
    with NamedTemporaryFile(dir=folder, delete=False, suffix='.tmp') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        if list(folder.glob(f'szse-{month}-*.json')):
            raise ValueError(f'C01 {month} 已有日历，不覆盖原件')
        os.rename(stream.name, path)
    finally:
        Path(stream.name).unlink(missing_ok=True)
    return sessions


def next_session(day, now, *, refresh=False):
    first = date.fromisoformat(day)
    for month in (day[:7], (first.replace(day=28) + timedelta(days=4)).isoformat()[:7]):
        sessions = read(month, now)
        if sessions is None:
            if not refresh:
                return None
            sessions = collect(month)
        if month == day[:7] and day not in sessions:
            raise ValueError(f'C01 {day} 已核验收盘与交易所日历冲突')
        following = next((value for value in sessions if value > day), None)
        if following:
            return following
    raise ValueError('C01 未找到下一交易日')


def tracked_sessions(start, through, now):
    """Resolve a pinned target's elapsed sessions from the verified exchange files, not local bar presence."""
    sessions = []
    month = date.fromisoformat(start).replace(day=1)
    while month.isoformat() <= through:
        label = month.isoformat()[:7]
        stamps = read(label, now)
        if not stamps:
            raise ValueError(f'C01 缺少 {label} 的交易所日历')
        sessions.extend(stamp for stamp in stamps if start <= stamp <= through)
        month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    if not sessions or sessions[0] != start or sessions[-1] != through:
        raise ValueError(f'C01 跟踪起止日 {start} 至 {through} 与交易所日历不符')
    return tuple(sessions)


def window(day, now):
    today = now.date().isoformat()
    try:
        following = next_session(day, now)
    except (OSError, ValueError) as error:
        return dict(stage='unknown', session=None, warning=f'交易所日历异常，暂停锁定与盘中提示：{error}')
    if not following:
        return dict(stage='unknown', session=None, warning='C01 下一交易日日历未核验。请运行 calendar，暂时只可回看')
    if (today < day or today == day and now.strftime('%H:%M') < '15:30'
            or today > following or today == following and now.hour >= 15):
        return dict(stage='expired', session=following, warning='最近收盘较旧或已过下一交易时段，先核对收盘同步；仅可回看')
    stage = 'ready'
    if today == following and now.hour >= 9:
        stage = 'locked_only' if now.strftime('%H:%M') < '09:35' else 'risk_only'
    period = dict(stage=stage, session=following, warning='')
    return dict(period, notice=pin_warning(period))


def pin_warning(period):
    if period['warning']:
        return period['warning']
    if period['stage'] == 'locked_only':
        return '已到下一交易日 09:00，只复核事先锁定的目标，不能倒签计划'
    if period['stage'] == 'risk_only':
        return '已过 09:30–09:35 开盘复核窗口，不追买、不接回、不补减仓；仍须监测止损及退出'
    return ''


def holiday(now):
    today = now.date().isoformat()
    try:
        sessions = read(today[:7], now)
    except (OSError, ValueError):
        return False
    return sessions is not None and today not in sessions


def manual_status(source, busy=False):
    if holiday(market.now()):
        return dict(state='closed', message='交易所日历确认今日休市，不更新行情。')
    return feed.manual_status(source, busy=busy)


def due(source, now):
    return None if holiday(now) else feed.due(source, now)


def status(source, busy=False):
    result = feed.status(source, busy)
    now = datetime.fromisoformat(result['checked'])
    if holiday(now):
        result.update(open=False, phase='closed', fresh=0, manual=manual_status(source, busy))
    if result['close']:
        result['window'] = window(result['close'], now)
    return result
