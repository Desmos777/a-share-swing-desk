"""Optional unpacker for a single historical session, using the caller's SQLite read snapshot."""

import ctypes
import os
from functools import lru_cache
from pathlib import Path

import numpy as np


@lru_cache(maxsize=1)
def decoder():
    if os.name != 'nt' or os.environ.get('SWING_PYTHON_ROWS') == '1':
        return None
    try:
        library = ctypes.CDLL(str(Path(__file__).resolve().with_name('strategy_rows.dll')))
        unpack = library.swing_unpack_v1
        unpack.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        unpack.restype = ctypes.c_int
        return unpack
    except (OSError, AttributeError):
        return None


def unpack(data, capacity):
    reader = decoder()
    if reader is None or not 0 < capacity <= 100000:
        return None
    codes = ctypes.create_string_buffer(7 * capacity)
    values = np.empty((capacity, 11), dtype=np.float64)
    count = reader(data, len(data), codes, values.ctypes.data, capacity)
    if count != capacity:
        return None
    return codes.raw.decode('ascii').splitlines(), values


def historical(source, day):
    if not decoder():
        return None
    count, raw = source.execute('''SELECT count(*),CAST(json_group_array(json_array(code,cl,dividend,bonus,hi,lo,op,vol)) AS BLOB)
        FROM (SELECT code,cl,dividend,bonus,hi,lo,op,vol FROM bars WHERE day=? AND vol>0 AND lo>0
              AND lo<=cl AND cl<=hi AND op BETWEEN lo AND hi ORDER BY code)''', (day,)).fetchone()
    result = unpack(raw, count)
    if not result:
        return None
    codes, values = result
    blocked = {row[0] for row in source.execute('''SELECT code FROM feed_issues WHERE day=?
        UNION SELECT code FROM price_checks WHERE day=? AND coalesce(detail,'')!=''
        UNION SELECT code FROM raw_bars WHERE day<=?''', (day, day, day))}
    if blocked.intersection(codes):
        good = [index for index,code in enumerate(codes) if code not in blocked]
        return [codes[index] for index in good], values[good]
    return result
