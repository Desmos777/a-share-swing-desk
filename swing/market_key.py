"""当前 Windows 用户的本地行情凭据。"""

import ctypes
import getpass
import os
import re
import sys
import tempfile
from ctypes import wintypes
from pathlib import Path


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.c_void_p)]


def location():
    return Path(os.environ['LOCALAPPDATA']) / 'SwingDesk' / 'tushare.dpapi'


def protect(value, decrypt=False):
    if os.name != 'nt':
        raise ValueError('行情凭据需要 Windows 当前用户保护')
    source = ctypes.create_string_buffer(value)
    payload = Blob(len(value), ctypes.addressof(source))
    output = Blob()
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    release = ctypes.WinDLL('kernel32').LocalFree
    release.argtypes = [ctypes.c_void_p]
    release.restype = ctypes.c_void_p
    try:
        if not function(ctypes.byref(payload), None, None, None, None, 1, ctypes.byref(output)):
            raise ValueError('无法使用 Windows 凭据，请在当前用户下重新配置')
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.memset(source, 0, len(value))
        if output.data:
            ctypes.memset(output.data, 0, output.size)
            release(output.data)


def save(token):
    if not isinstance(token, str) or not re.fullmatch('[0-9a-fA-F]{56}', token.strip()):
        raise ValueError('Tushare 凭据格式不正确')
    secret = token.strip().encode('ascii')
    encrypted = protect(secret)
    if protect(encrypted, decrypt=True) != secret:
        raise ValueError('本机加密自检未通过')
    path = location()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(encrypted)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(stream.name, path)
    finally:
        Path(stream.name).unlink(missing_ok=True)


def load():
    path = location()
    if not path.is_file():
        raise ValueError('请先在本机配置 Tushare 凭据')
    return protect(path.read_bytes(), decrypt=True).decode('ascii')


def configure():
    if not sys.stdin.isatty():
        raise ValueError('请在交互式 Windows 终端内配置凭据')
    save(getpass.getpass('输入 Tushare Token（隐藏输入） '))
    print('Tushare 凭据已使用 Windows 当前用户加密保存')
