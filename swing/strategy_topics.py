"""Read same-day iFinD concepts, without an index-membership or valuation filter."""

import csv
import hashlib
import io
import re
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import decision_market
import market
import style_data
from strategy_api import encode


HEADER = ('日期','概念','代码','名称','收盘价')


def normalize(name):
    return unicodedata.normalize('NFKC', name).replace(' ', '').upper()


def parse(content, day):
    reader = csv.reader(io.StringIO(content.decode('utf-8-sig')))
    columns = next(reader, [])
    if tuple(columns[:5]) != HEADER:
        raise ValueError('S02 概念文件前五列应为 ' + ','.join(HEADER))
    for row in reader:
        if not row:
            continue
        if len(row) != len(columns):
            raise ValueError(f'S02 第 {reader.line_num} 行字段数不符')
        stamp, topic, code, name, price = [cell.strip() for cell in row[:5]]
        if (stamp != day or not re.fullmatch(r'(?:60|68|00|30|92)\d{4}', code)
                or not 1 <= len(name) <= 30 or not 1 <= len(topic) <= 50 or not topic.isprintable()
                or not re.fullmatch(r'\d{1,7}(?:\.\d{1,2})?', price) or market.fen(price) <= 0):
            raise ValueError(f'S02 第 {reader.line_num} 行日期、概念、代码、名称或收盘价异常')
        yield topic, code, normalize(name), market.fen(price)


def import_today(source, day):
    inputs = style_data.topic_inputs(day)
    if not inputs:
        return '没有同日概念文件，按行业分析'
    moment = market.now()
    if day != moment.date().isoformat() or moment.strftime('%H:%M') < '15:30':
        raise ValueError('S02 只允许当日收盘后封存，不能用现有名单补历史')
    folder = style_data.folder()
    if style_data.snapshots({day}):
        return '已保留同日概念原件，不覆盖'
    market.require_verified_close(source, day)
    raw, names, rows, accepted = {}, {}, {}, set()
    for path in inputs:
        if path.stat().st_size > 8*1024*1024 or path.is_symlink() or path.resolve().parent != market.ROOT/'quant_data':
            raise ValueError('S02 请核对 CSV 文件大小与位置')
        content = path.read_bytes()
        raw[path.name] = hashlib.sha256(content).hexdigest()
        for topic, code, name, price in parse(content, day):
            if code not in names:
                names[code] = (name,price)
                quote = decision_market.verified_quote(source, day, code)
                if quote and price == quote['price'] and name == normalize(quote['name']):
                    accepted.add(code)
            elif names[code] != (name,price):
                raise ValueError(f'S02 {code} 跨概念数据冲突')
            if code in accepted:
                rows[topic,code] = (topic,code,name,price,None,None,'')
    if not rows:
        raise ValueError('S02 概念成分未通过同日收盘核验')
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as temporary:
        path = Path(temporary) / 'topics.sqlite3'
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript('''CREATE TABLE metadata(day TEXT PRIMARY KEY, sources TEXT, created TEXT);
                CREATE TABLE topics(topic TEXT, code TEXT, name TEXT, price INTEGER, pe REAL, rate REAL,
                rejected TEXT, PRIMARY KEY(topic,code));''')
            created = market.now().isoformat(timespec='seconds')
            style_data.validate_receipt(day, created, 'S02')
            db.execute('INSERT INTO metadata VALUES(?,?,?)', (day, encode(raw), created))
            db.executemany('INSERT INTO topics VALUES (?,?,?,?,?,?,?)', rows.values())
        if list(folder.glob(f'topics-{day}-*.sqlite3')):
            raise ValueError('S02 已有同日概念，不覆盖')
        path.rename(folder / f'topics-{day}-{style_data.checksum(path)[:16]}.sqlite3')
    return f'已封存 {len(rows)} 条当日概念成员，{len(names)-len(accepted)} 只未通过校验'
