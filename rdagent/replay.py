"""Freeze a verified, market-only close snapshot for local offline replay.

Only the first verified closing snapshot of a day is archived.  The archive
never contains account, trade, research or screenshot data.
"""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory


LAB = Path(__file__).resolve().parent
ARCHIVE = LAB / 'replays'
TIME_FIELDS = {
    'calendar': 'day', 'pools': 'day', 'stocks': 'seen', 'reports': 'usable',
    'bars': 'day', 'quotes': 'day', 'sync': 'day', 'downloads': 'through',
    'listings': 'day', 'pulses': 'day', 'feed_jobs': 'day', 'feed_issues': 'day',
    'raw_bars': 'day', 'sina_snapshots': 'day', 'minute_bars': 'stamp',
    'hour_marks': 'day', 'source_status': 'day', 'price_checks': 'day',
}

if __name__ == '__main__':
    sys.path.insert(0, str(LAB.parent / 'swing'))

import market


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def snapshot_day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError('快照日期须为 YYYY-MM-DD')
    return value


def next_date(day):
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()


def available(end, folder=ARCHIVE):
    days = []
    for entry in folder.glob('close-????-??-??'):
        try:
            day = snapshot_day(entry.name[6:])
        except ValueError:
            continue
        if day <= end and entry.is_dir() and not entry.is_symlink():
            days.append(day)
    return sorted(days, reverse=True)


def check_structure(database, *, frozen):
    tables = set(TIME_FIELDS)
    if frozen:
        tables.add('index_history')
    objects = database.execute(
        "SELECT type,name FROM sqlite_master WHERE type!='index' AND name NOT GLOB 'sqlite_stat[1-4]'")
    if set(map(tuple, objects)) != {('table', table) for table in tables}:
        raise ValueError('R06 行情库存在未知表、视图、触发器或缺表，不归档其他业务数据')
    with closing(sqlite3.connect(':memory:')) as template:
        template.executescript(market.SCHEMA)
        for table in tables:
            query = f'PRAGMA table_xinfo({table})'
            fields = tuple(row[1] for row in database.execute(query))
            expected = (('day', 'cl') if table == 'index_history'
                        else tuple(row[1] for row in template.execute(query)))
            if fields != expected:
                raise ValueError(f'R06 {table} 字段与行情白名单不符，先核对数据版本')


def check_receipt(manifest, day):
    try:
        completed = datetime.fromisoformat(manifest['completed'])
        archived = datetime.fromisoformat(manifest['archived'])
        cutoff = datetime.fromisoformat(day + 'T15:30:00+08:00')
        valid = (completed.utcoffset() == archived.utcoffset() == cutoff.utcoffset()
                 and completed.date() == cutoff.date() and cutoff <= completed <= archived <= market.now()
                 and (archived.date() == cutoff.date() or 'schema' not in manifest))
    except (TypeError, KeyError, ValueError):
        valid = False
    if not valid:
        raise ValueError('R06 收盘入库与封存时间不符，请检查北京时间和原始清单')


def check_days(database, day):
    cutoff = next_date(day)
    fields = [*TIME_FIELDS.items(), ('index_history', 'day'), ('reports', 'notice'), ('reports', 'period'),
              ('quotes', 'stamp')]
    for table, field in fields:
        if database.execute(f'SELECT 1 FROM {table} WHERE {field} IS NULL OR {field}>=? LIMIT 1',
                            (cutoff,)).fetchone():
            raise ValueError(f'快照包含缺少日期或晚于核验日的记录：{table}.{field}')
        if field == 'stamp':
            canonical = f"strftime('%Y-%m-%d %H:%M:%S',{field},'+0 days')"
        else:
            canonical = f"date({field},'+0 days')"
        if database.execute(
                f'SELECT 1 FROM (SELECT DISTINCT {field} FROM {table}) WHERE {field} IS NOT {canonical} LIMIT 1'
        ).fetchone():
            raise ValueError(f'快照包含无效交易日期或时刻：{table}.{field}')
    if database.execute('SELECT 1 FROM reports WHERE period>notice OR notice>=usable LIMIT 1').fetchone():
        raise ValueError('快照财务报告期、公告日与可用日顺序错误')
    if database.execute("SELECT 1 FROM quotes WHERE substr(stamp,1,10)!=day LIMIT 1").fetchone():
        raise ValueError('快照报价时刻与交易日不符')
    for recorded_day, completed in database.execute('SELECT day,completed FROM sync'):
        cutoff = datetime.fromisoformat(recorded_day + 'T15:30:00+08:00')
        try:
            received = datetime.fromisoformat(completed)
        except (TypeError, ValueError):
            raise ValueError('快照历史收盘入库时刻无效') from None
        if (received.utcoffset() != cutoff.utcoffset() or received.date() != cutoff.date()
                or received < cutoff or received.isoformat(timespec='seconds') != completed):
            raise ValueError('快照历史收盘入库时刻与交易日或北京时间不符')
    if database.execute("""SELECT 1 FROM quotes JOIN sync USING(day)
                           WHERE quotes.stamp<quotes.day||' 15:00:00'
                           OR quotes.stamp>replace(substr(sync.completed,1,19),'T',' ') LIMIT 1""").fetchone():
        raise ValueError('快照股票报价时刻不在收盘至当日入库之间')


def checked(day, folder=ARCHIVE):
    import maintenance
    home = folder / ('close-' + snapshot_day(day))
    path = home / 'market.sqlite3'
    if home.resolve() != folder.resolve() / home.name or path.is_symlink() or (home / 'manifest.json').is_symlink():
        raise ValueError('R06 研究快照路径异常，保留原目录并核查')
    if not path.is_file() or not (home / 'manifest.json').is_file():
        raise ValueError(f'R06 缺少 {day} 的完整收盘快照，不用新行情代替')
    manifest = json.loads((home / 'manifest.json').read_bytes())
    if (not isinstance(manifest, dict) or type(manifest.get('schema', 1)) is not int or manifest.get('schema', 1) != 1
            or manifest.get('day') != day or digest(path) != manifest.get('sha256')
            or any(Path(str(path) + suffix).exists() for suffix in ('-wal', '-journal'))):
        raise ValueError('研究行情快照内容或日期不符，保留原文件，不覆盖')
    check_receipt(manifest, day)
    with closing(maintenance.readonly(path)) as database:
        check_structure(database, frozen=True)
        market.require_verified_close(database, day)
        stamp = database.execute('SELECT completed FROM sync WHERE day=?', (day,)).fetchone()[0]
        if stamp != manifest['completed'] or database.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('行情快照入库时间或数据库校验失败')
        count, distinct_days, last = database.execute(
            'SELECT count(*),count(DISTINCT day),max(day) FROM index_history').fetchone()
        if (type(manifest.get('index_days')) is not int or count != manifest['index_days']
                or count != distinct_days or last != day
                or database.execute("SELECT 1 FROM index_history WHERE typeof(cl)!='integer' OR cl<=0 LIMIT 1").fetchone()):
            raise ValueError('快照指数日期范围或记录数不符')
        if database.execute("""SELECT 1 FROM sync LEFT JOIN quotes ON quotes.day=sync.day AND quotes.code='INDEX'
                               WHERE quotes.day IS NULL OR quotes.stamp IS NULL OR quotes.stamp<sync.day||' 15:00:00'
                               OR quotes.stamp>replace(substr(sync.completed,1,19),'T',' ') LIMIT 1""").fetchone():
            raise ValueError('快照缺少同步日指数报价，或指数报价时刻与收盘入库不符')
        if database.execute("""SELECT 1 FROM quotes LEFT JOIN index_history USING(day)
                             WHERE code='INDEX' AND (price IS NULL OR price<=0 OR cl IS NULL OR price!=cl) LIMIT 1""").fetchone():
            raise ValueError('快照指数与收盘报价不符')
        check_days(database, day)
    return path


def index_closes(source):
    """Return verified close history; an archive carries its own frozen index series."""
    if source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='index_history'").fetchone():
        return {day: price / 100 for day, price in source.execute('SELECT day,cl FROM index_history')}
    closes = {}
    reference = market.ROOT / 'quant_data' / 'index_kline.csv'
    if reference.is_file():
        import csv
        with reference.open(encoding='utf-8-sig', newline='') as stream:
            for row in csv.reader(stream):
                if len(row) >= 7 and row[0] == market.INDEX:
                    try:
                        price = float(row[6])
                    except ValueError:
                        continue
                    if price > 0:
                        closes[row[2]] = price
    closes.update({day: price / 100 for day, price in source.execute(
        "SELECT day,price FROM quotes WHERE code='INDEX' AND price>0")})
    return closes


def freeze(day, folder=ARCHIVE):
    import maintenance
    destination = folder / ('close-' + snapshot_day(day))
    folder.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        return checked(day, folder)
    if day != market.now().date().isoformat():
        raise ValueError('只能在核验当日首次封存研究收盘，不能事后补造')
    if shutil.disk_usage(folder).free < 2**30 + 4 * (market.DATA / 'market.sqlite3').stat().st_size:
        raise ValueError('R06 剩余空间不足，需预留至少 1 GiB 和四倍行情库大小，暂停新建快照')
    with TemporaryDirectory(dir=folder) as temporary:
        stage = Path(temporary) / destination.name
        stage.mkdir()
        path = stage / 'market.sqlite3'
        with closing(maintenance.readonly(market.DATA / 'market.sqlite3')) as source, closing(sqlite3.connect(path)) as database:
            source.execute('BEGIN')
            market.require_verified_close(source, day)
            if source.execute('SELECT max(day) FROM sync').fetchone()[0] != day:
                raise ValueError('只能首次封存最新核验收盘，不能在行情更新后补造过去的快照')
            check_structure(source, frozen=False)
            completed = source.execute('SELECT completed FROM sync WHERE day=?', (day,)).fetchone()[0]
            prices = {stamp: price for stamp, price in index_closes(source).items() if stamp <= day}
            if day not in prices or any(price <= 0 or round(price * 100) / 100 != price for price in prices.values()):
                raise ValueError('沪深 300 指数历史不完整或精度不符')
            source.backup(database)
            database.execute('PRAGMA journal_mode=DELETE')
            with database:
                for table, field in TIME_FIELDS.items():
                    database.execute(f'DELETE FROM {table} WHERE {field}>=?', (next_date(day),))
                database.execute('CREATE TABLE index_history(day TEXT PRIMARY KEY,cl INTEGER NOT NULL)')
                database.executemany('INSERT INTO index_history VALUES (?,?)',
                                     ((stamp, round(price * 100)) for stamp, price in prices.items()))
            database.execute('VACUUM')
            if database.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or index_closes(database) != prices:
                raise ValueError('只读快照未能复现指数和行情')
        record = dict(schema=1, day=day, completed=completed,
                      archived=market.now().isoformat(timespec='seconds'),
                      sha256=digest(path), index_days=len(prices))
        if record['archived'][:10] != day:
            raise ValueError('R06 研究封存已跨日，本次不发布')
        (stage / 'manifest.json').write_text(json.dumps(record, indent=2), encoding='utf-8')
        checked(day, stage.parent)
        if day != market.now().date().isoformat():
            raise ValueError('R06 快照核验时已跨日，本次不发布')
        stage.rename(destination)
    return destination / 'market.sqlite3'


def after_close(source):
    import market_sources
    path = source.execute('PRAGMA database_list').fetchone()[2]
    if not path or Path(path).resolve() != market.ROOT / 'data' / 'market.sqlite3':
        return ''
    day = market.now().date().isoformat()
    with market_sources.sync_lock():
        market.require_verified_close(source, day)
        archived = freeze(day)
    return f'；研究收盘已封存 {archived.parent.name}（同日保留首份）'


def main():
    parser = argparse.ArgumentParser(description='封存或核验仅含行情的本地收盘快照')
    parser.add_argument('job', choices=('freeze', 'check'))
    parser.add_argument('--day', required=True, type=snapshot_day)
    options = parser.parse_args()
    path = freeze(options.day) if options.job == 'freeze' else checked(options.day)
    print('已核验行情快照', path, flush=True)


if __name__ == '__main__':
    main()
