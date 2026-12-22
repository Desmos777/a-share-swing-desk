"""Small filesystem and SQLite helpers shared by the local strategy desk."""

import hashlib
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / 'data'
CHINA = timezone(timedelta(hours=8))
LOG = ROOT / 'output' / '故障记录.log'


def clock():
    return datetime.now(CHINA)


def record(action, error):
    """Append an error category only; exception messages and user data stay out of logs."""
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 1024 * 1024:
            LOG.replace(LOG.with_suffix('.previous.log'))
        safe = action if isinstance(action, str) and re.fullmatch(r'[a-z-]{1,40}', action) else 'request'
        code = getattr(error, 'code', None)
        reason = type(error).__name__ + (f' HTTP {code}' if isinstance(code, int) else '')
        with LOG.open('a', encoding='utf8') as stream:
            stream.write(f'{clock().isoformat(timespec="seconds")} | {safe} | {reason}\n')
    except OSError:
        pass


def readonly(path):
    if not path.is_file() or not path.stat().st_size:
        raise ValueError('文件缺失或为空，未创建替代库')
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=4)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    db.execute('PRAGMA trusted_schema=OFF')
    return db


def integrity(db):
    if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
        raise ValueError('SQLite 完整性或外键检查失败')


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()
