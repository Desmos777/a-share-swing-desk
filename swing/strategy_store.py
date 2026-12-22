"""Local strategy settings, selected stocks and immutable result snapshots."""

import json
import re
from contextlib import contextmanager, closing
from decimal import Decimal
from pathlib import Path

import market
from strategy_api import TRIAL_KEY, encode, signature, trial_descriptor
from strategy_data import BOARDS
from strategy_engine import Budget


REVIEW_REASONS = ('未归类','观察未交易','按计划完成','按计划亏损','模型判断待复核','执行偏差','数据异常')
DESK_KINDS = ('daily', 'replay', 'pin', 'release', 'settings', 'study', 'basket')
DESK_RECORD = '''kind IN ('daily','replay','pin','release','settings','basket') OR
    (kind='study' AND json_extract(payload,'$.selection.key')=? AND json_extract(payload,'$.selection.version')=?
    AND json_type(payload,'$.comparison') IS NULL AND json_type(payload,'$.batch') IS NULL
    AND json_type(payload,'$.ranks') IS NULL AND json_type(payload,'$.restart') IS NULL)'''


SCHEMA = '''
CREATE TABLE IF NOT EXISTS preferences(
    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots(
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, day TEXT NOT NULL, created TEXT NOT NULL,
    label TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(kind,digest)
);
CREATE INDEX IF NOT EXISTS snapshot_history ON snapshots(kind,id DESC);
'''


def amount(value):
    if not re.fullmatch(r'\d{1,10}(?:\.\d{1,2})?', str(value)):
        raise ValueError('金额请用元填写，最多两位小数')
    return int(Decimal(str(value)) * 100)


def configure(registry, args):
    if not isinstance(args.get('key'), str) or not isinstance(args.get('params'), dict):
        raise ValueError('请选择策略并填写参数')
    if not registry.available(args['key']):
        raise ValueError('该策略未启用，旧版本仅供原目标和历史记录复核')
    selected = registry.select(args['key'], args['params'])
    if selected.spec.version != args.get('version'):
        raise ValueError('策略版本已更新，请刷新后重新确认参数')
    boards = args.get('boards')
    if not isinstance(boards, list) or not boards or any(board not in BOARDS for board in boards):
        raise ValueError('请至少选择一个有交易权限的板块')
    nav, cash, peak = (amount(args.get(key)) for key in ('nav', 'cash', 'peak'))
    if not nav or cash > nav or nav > peak:
        raise ValueError('净值须大于零，可用现金不超过净值，历史峰值不小于净值')
    return dict(selected.info(), boards=[board for board in BOARDS if board in boards], nav=nav, cash=cash, peak=peak)


def selection(registry, config):
    item = registry.select(config['key'], config['params'], version=config['version'])
    if item.spec.version != config['version']:
        raise ValueError('已存策略版本与当前插件不同，请在策略选项中确认新版本；原记录仍可回看')
    return item


def trial_selection(registry, original, paired):
    other = selection(registry, paired['result']['selection'])
    expected = trial_descriptor(original, other)
    if (signature({key:paired.get(key) for key in expected}) != signature(expected)
            or signature(other.info()) != signature(paired['result']['selection'])):
        raise ValueError('D03 试验组合与记录的参数差异不符')
    return other


def budget(config):
    return Budget(config['nav'], config['cash'], config['peak'])


def default_config(registry):
    return dict(registry.select().info(), boards=list(BOARDS), nav=10_000_000, cash=10_000_000, peak=10_000_000)


def constraints(config):
    return {key: config[key] for key in ('boards', 'nav', 'cash', 'peak')}


def read_state(db):
    row = db.execute('SELECT revision,payload FROM preferences WHERE id=1').fetchone()
    if not row:
        raise ValueError('D01 策略设置缺失，保留原库并核对备份')
    revision, payload = row
    state = json.loads(payload)
    config = state['config']
    budget(config)
    if not config['boards'] or any(board not in BOARDS for board in config['boards']):
        raise ValueError('D01 交易板设置无效，请核对备份')
    if state['pinned']:
        target = state['pinned']
        original = target['original']
        if (target['code'] != original['code'] or target['day'] != original['day']
                or original['digest'] != signature([original['plan'], original['signal'], original['risks']])):
            raise ValueError('D02 锁定方案校验失败，停止推演并核对备份')
        budget(target['config'])
    last = db.execute("SELECT kind,digest,payload FROM snapshots WHERE kind IN ('pin','release','settings','basket') ORDER BY id DESC LIMIT 1").fetchone()
    if revision or last or state['pinned'] or state['saved'] or state.get('basket'):
        saved = json.loads(last['payload']) if last else {}
        if (not last or revision <= 0 or signature(saved) != last['digest'] or saved.get('revision') != revision
                or signature(state) != saved.get('state_digest')):
            raise ValueError('D02 策略版本与历史不一致，保留原库并核对备份')
    return dict(state, revision=revision)


def published_plans(db, target, through):
    """Return timely decisions saved since the current pin, never a historical recomputation."""
    plans = {}
    query = '''SELECT id,day,created,digest,payload FROM snapshots
        WHERE kind='daily' AND day>=? AND day<=? AND id>(SELECT coalesce(max(id),0) FROM snapshots WHERE kind='pin')
        ORDER BY id'''
    for index, day, created, digest, raw in db.execute(query, (target['day'], through)):
        row = json.loads(raw)
        if signature(row) != digest or row['snapshot']['day'] != day:
            raise ValueError(f'D02 跟踪快照 #{index} 校验失败，请保留原库并核对备份')
        view = row.get('pinned')
        execution = row.get('execution_day')
        if not view or view['code'] != target['code'] or view['original']['digest'] != target['original']['digest']:
            continue
        if (not execution or execution <= day or not created.endswith('+08:00')
                or not day+'T15:30:00' <= created < execution+'T09:30:00'):
            continue
        market_state = row['snapshot']['market']
        if row.get('read_only_reason') or view['stale'] or market_state['issues'] or not market_state.get('dual'):
            if day == target['day']:
                plans[day] = dict(execution=execution, plan=None)
            else:
                plans.pop(day, None)
            continue
        plans[day] = dict(execution=execution, plan=view['plan'])
    return plans


def basket_plans(db, basket, through, *, current_only=False):
    plans = {}
    query = '''SELECT id,day,created,kind,digest,payload FROM snapshots
               WHERE (kind='daily' AND day BETWEEN ? AND ? OR kind='basket')
               AND id>=(SELECT min(id) FROM snapshots WHERE kind='basket' AND json_extract(payload,'$.revision')=?)
               ORDER BY id'''
    first = through if current_only else basket['day']
    for index, day, created, kind, digest, raw in db.execute(query, (first, through, basket['token'])):
        record = json.loads(raw)
        if signature(record) != digest or not created.endswith('+08:00'):
            raise ValueError(f'D02 组合快照 #{index} 摘要或时间异常')
        if kind == 'basket':
            for stamp, item in list(plans.items()):
                if created < item['execution']+'T09:00:00':
                    del plans[stamp]
            continue
        view = record.get('basket')
        execution = record.get('execution_day')
        if not view or view['token'] != basket['token'] or not execution or execution <= day:
            continue
        if not day+'T15:30:00' <= created < execution+'T09:00:00':
            continue
        if day != record['snapshot']['day'] or view['day'] != day:
            raise ValueError(f'D02 组合快照 #{index} 日期异常')
        quality = record['snapshot']['market']
        if record.get('read_only_reason') or view['paused'] or quality['issues'] or not quality.get('dual'):
            plans.pop(day, None)
            continue
        if (set(view['stocks']) != {member['code'] for member in view['members']}
                or any(stock['plan'] and (stock['plan']['code'] != code or stock['plan']['day'] != day)
                       for code, stock in view['stocks'].items())):
            raise ValueError(f'D02 组合快照 #{index} 成员或计划不一致')
        plans[day] = dict(execution=execution, stocks=view['stocks'], nav=view['nav'], cash=view['cash'])
    return plans


class Store:
    def __init__(self, db, registry):
        self.db = db
        self.registry = registry
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables:
            if not {'preferences', 'snapshots'} <= tables:
                raise ValueError('D01 不是完整的策略库，拒绝初始化。请核对文件和备份')
            if not db.execute('SELECT 1 FROM preferences WHERE id=1').fetchone():
                raise ValueError('D01 策略设置缺失，拒绝自动重置')
            return
        config = default_config(registry)
        with db:
            db.executescript('BEGIN IMMEDIATE;\n' + SCHEMA)
            db.execute('INSERT OR IGNORE INTO preferences VALUES (1,0,?)',
                       (encode(dict(config=config, pinned=None, saved={})),))

    def read(self):
        if self.db.in_transaction:
            return read_state(self.db)
        with self.db:
            self.db.execute('BEGIN')
            return read_state(self.db)

    def update(self, revision, *, config=None, pinned=None, release=None, basket=None, archive=None):
        state = self.read()
        if type(revision) is not int or revision != state.pop('revision'):
            raise ValueError('另一个窗口已更新，请刷新后重试')
        if config is not None:
            if state.get('basket') and config != state['config']:
                raise ValueError('组合正在按原有资金与权限推演，请先归档组合；独立回测可直接使用其他本金')
            if state['pinned'] and constraints(config) != constraints(state['config']):
                changes = state['pinned'].setdefault('constraints', [])
                stamp = market.now().isoformat(timespec='microseconds')
                if changes and changes[-1]['at'] > stamp:
                    raise ValueError('系统时钟早于上次风控调整，请核对北京时间')
                changes.append(dict(constraints(config), at=stamp))
            state['config'] = config
            state['saved'][config['key']] = config
            kind, label, record = 'settings', config['name'] + ' · 更新参数及试算条件', config
        elif pinned:
            if state.get('basket'):
                raise ValueError('组合跟踪中，请直接把股票加入组合')
            if state['pinned']:
                raise ValueError('已有目标，请先结束本轮跟踪')
            state['pinned'] = pinned
            kind, label, record = 'pin', '锁定 ' + pinned['code'] + ' · ' + pinned['name'], pinned
        elif basket is not None:
            if state['pinned']:
                raise ValueError('请先结束旧目标并复盘，原跟踪记录不会被覆盖')
            previous = state.get('basket') or {}
            if not previous and not basket:
                raise ValueError('没有可归档的组合')
            state['basket'] = basket or None
            kind = 'basket'
            label = '更新自选组合 · ' + '、'.join(row['code'] for row in basket['members']) if basket else '归档自选组合'
            record = dict(before=previous, after=basket, archive=archive)
        elif release is not None and state['pinned']:
            active = state['pinned']
            category = release.get('category', REVIEW_REASONS[0])
            if category not in REVIEW_REASONS:
                raise ValueError('请选择有效的复盘分类')
            state['pinned'] = None
            kind, label = 'release', '结束 ' + active['code'] + ' · ' + active['name'] + ' · ' + category
            record = dict(pinned=active, review=dict(release, category=category))
        else:
            raise ValueError('没有可结束的目标')
        with self.db:
            written = self.db.execute('UPDATE preferences SET revision=revision+1,payload=? WHERE id=1 AND revision=?',
                                      (encode(state), revision))
            if written.rowcount != 1:
                raise ValueError('策略状态已变化，刷新后重试')
            created = market.now().isoformat(timespec='seconds')
            if kind == 'pin' and pinned.get('execution_day') and not (
                    pinned['day']+'T15:30:00' <= created < pinned['execution_day']+'T09:00:00'):
                raise ValueError('锁定写入已超出时段，不允许倒签计划')
            self._insert(kind, created[:10], label, dict(record, revision=revision+1, state_digest=signature(state)),
                         created=created)
        return self.read()

    def _insert(self, kind, day, label, result, *, created=None):
        digest = signature(result)
        self.db.execute('INSERT OR IGNORE INTO snapshots(kind,day,created,label,digest,payload) VALUES(?,?,?,?,?,?)',
                        (kind, day, created or market.now().isoformat(timespec='seconds'), label, digest, encode(result)))
        return self.db.execute('SELECT id FROM snapshots WHERE kind=? AND digest=?', (kind, digest)).fetchone()[0]

    def _begin_study(self, revision):
        self.db.execute('BEGIN IMMEDIATE')
        if type(revision) is not int or self.read()['revision'] != revision:
            raise ValueError('回测期间策略设置或目标已变化，本批未保存，请刷新后重试')

    def save(self, kind, day, label, result, *, revision=None):
        with self.db:
            if revision is not None:
                self._begin_study(revision)
            return self._insert(kind, day, label, result)

    def save_batch(self, revision, label, original, pairs, skipped):
        day = original['end']
        members = []
        with self.db:
            self._begin_study(revision)
            for report in pairs:
                option = report['comparison']
                if option['key'] == TRIAL_KEY:
                    raise ValueError('D03 组合对照不能计入单开关批次')
                if option['original_digest'] != original['fingerprint']:
                    raise ValueError('D03 本批对照的原组不一致')
                index = self._insert('study',day,label+' · 对照：'+option['label'],report)
                members.append(dict(id=index,key=option['key'],label=option['label'],digest=signature(report)))
            result = dict(original,batch=dict(members=members,skipped=skipped))
            result.pop('fingerprint')
            result['fingerprint'] = signature(result)
            index = self._insert('study',day,f'逐项对照 {len(members)} 组 · '+label,result)
        return dict(result,id=index)

    def _visibility(self, current):
        if not current:
            return '1', ()
        active = self.registry.select().spec
        return DESK_RECORD, (active.key, active.version)

    def history(self, before=None, kind=None, scope=None):
        if before is not None and (type(before) is not int or before <= 0):
            raise ValueError('历史游标无效')
        if scope not in (None, 'current') or scope and kind is not None and kind not in DESK_KINDS:
            raise ValueError('历史范围无效')
        visible, params = self._visibility(scope == 'current')
        rows = self.db.execute(f'''SELECT id,kind,day,label,created,digest FROM snapshots
                              WHERE id<? AND (? IS NULL OR kind=?) AND ({visible})
                              ORDER BY id DESC LIMIT 31''',
                               (before or 2**63-1, kind, kind, *params)).fetchall()
        result = dict(rows=[dict(row) for row in rows[:30]], more=len(rows)>30)
        if kind == 'release':
            counts = dict(self.db.execute('''SELECT coalesce(json_extract(payload,'$.review.category'),?),count(*)
                FROM snapshots WHERE kind='release' GROUP BY 1''',(REVIEW_REASONS[0],)))
            result['categories'] = {label:counts.get(label,0) for label in REVIEW_REASONS}
        return result

    def get(self, index, *, current=False):
        if type(index) is not int or not 0 < index < 2**63:
            raise ValueError('历史编号无效')
        visible, params = self._visibility(current)
        row = self.db.execute(f'SELECT * FROM snapshots WHERE id=? AND ({visible})', (index, *params)).fetchone()
        if not row:
            raise ValueError('找不到该记录')
        value = json.loads(row['payload'])
        if signature(value) != row['digest']:
            raise ValueError('快照校验失败，请保留原库，核实备份')
        return dict(row, payload=value)


def guard_database(path):
    if path.exists() and not path.stat().st_size:
        raise ValueError(f'D01 {path.name} 为空，拒绝覆盖。请核对备份')
    if not path.exists() and any((path.parent / 'backups').glob('desk-*/'+path.name)):
        raise ValueError(f'D01 曾有 {path.name} 备份，拒绝创建空库。请核对原件')


def market_writer():
    path = market.DATA / 'market.sqlite3'
    guard_database(path)
    return market.connect(path)


@contextmanager
def connect(registry, path=None):
    path = Path(path) if path is not None else market.DATA / 'strategy_desk.sqlite3'
    guard_database(path)
    with closing(market.connect(path)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA busy_timeout=10000')
        yield Store(db, registry)
