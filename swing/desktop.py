"""Local strategy desk. Research only: manual order entry, no broker connection or account ledger."""

import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from contextlib import closing
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

import feed
import market
import market_sources
import maintenance
import strategy_calendar
import strategy_desk
import strategy_store


WEB = Path(__file__).with_name('web')
REPORT_NAME = re.compile(r'output/(?:[\w-]+/)*[\w-]+\.(?:xlsx|json|txt)')
MANUAL = market.ROOT / 'docs' / 'USAGE.md'
HOST = '127.0.0.1'
PORT = 18731
TOKEN = secrets.token_urlsafe(32)
LOCK = threading.Lock()
SYNC_LOCK = threading.Lock()
SYNC_MESSAGE = ''
JOB_LOCK = threading.Lock()
LAST_ACTIVE = time.monotonic()
JOB = dict(running=False, done=0, total=0, day='', message='', error='')
ASSETS = {'/': ('index.html', 'text/html'), '/style.css': ('style.css', 'text/css'),
          '/mark.svg': ('mark.svg', 'image/svg+xml'), '/studio.css': ('studio.css', 'text/css'),
          '/studio.js': ('studio.js', 'text/javascript'), '/desk.css': ('desk.css', 'text/css'),
          '/tools.js': ('tools.js', 'text/javascript')}


def snapshot(db):
    latest = db.execute('SELECT * FROM sync ORDER BY day DESC LIMIT 1').fetchone()
    return dict(latest) if latest else None


def sync_worker(kind):
    global SYNC_MESSAGE
    try:
        with closing(strategy_store.market_writer()) as source:
            SYNC_MESSAGE = strategy_desk.sync(source, kind)
    except Exception as error:
        SYNC_MESSAGE = '同步未完成，请核对同步记录与策略台自检报告'
        maintenance.record('sync-' + kind, error)
    finally:
        SYNC_LOCK.release()


def start_sync(source, manual=False, workbuddy=False):
    if not SYNC_LOCK.acquire(blocking=False):
        if manual:
            return dict(strategy_calendar.manual_status(source, busy=True), started=False)
        return
    started = False
    try:
        if manual:
            gate = strategy_calendar.manual_status(source, busy=market_sources.sync_locked())
            if workbuddy and gate.get('kind'):
                feed.route_sync()
                gate = strategy_calendar.manual_status(source, busy=market_sources.sync_locked())
            if not gate.get('kind'):
                return dict(gate, started=False)
            kind = gate['kind']
        else:
            kind = strategy_calendar.due(source, market.now())
            if not kind or market_sources.sync_locked():
                return
        threading.Thread(target=sync_worker, args=(kind,), daemon=True).start()
        started = True
    finally:
        if not started:
            SYNC_LOCK.release()
    return dict(started=True, state='running', message='已启动多源行情更新，完成后自动刷新。')


def tools_api(action, args):
    from quant_tools.workbench import bar_count, handle, normalize_stock_code
    strategy_store.guard_database(market.DATA / 'tool_lab.sqlite3')
    paths = dict(database=market.DATA / 'market.sqlite3', history_db=market.DATA / 'tool_lab.sqlite3')
    if action in ('tools-catalog', 'tools-run'):
        with closing(maintenance.readonly(paths['database'])) as source:
            source.execute('BEGIN')
            receipt = strategy_desk.latest(source)
            if not receipt:
                raise ValueError('请先完成首次收盘核验')
            latest = receipt['day']
            day = date.fromisoformat(args.get('as_of') or latest).isoformat()
            if day > latest or not source.execute('SELECT 1 FROM calendar WHERE day=?', (day,)).fetchone():
                raise ValueError('选择的日期不是已覆盖的交易日')
            if action == 'tools-run':
                code = normalize_stock_code(args.get('code'))
                strategy_desk.verify_tool_window(source, code, day, latest, bar_count(args))
            return handle(action, dict(args, as_of=day), snapshot=source, **paths)
    return handle(action, args, **paths)


def study_background(args):
    global JOB
    if set(args).difference({'revision', 'start', 'end', 'initial', 'code', 'codes'}):
        raise ValueError('当前策略为固定规则，仅需日期、本金和股票代码')
    args = dict(args)
    if 'codes' not in args:
        args['codes'] = args.pop('code', '')
    if not JOB_LOCK.acquire(blocking=False):
        raise ValueError('已有回测在运行，请等待完成')
    JOB = dict(running=True, done=0, total=0, day='', message='正在准备历史行情', error='', token=secrets.token_hex(8))

    def notify(step, total, day):
        global JOB
        message = f'正在回放 {day} · {step}/{total} 交易日'
        JOB = dict(JOB, done=step, total=total, day=day, message=message)

    def work():
        global JOB
        try:
            with closing(maintenance.readonly(market.DATA / 'market.sqlite3')) as source, strategy_store.connect(strategy_desk.REGISTRY) as store:
                source.execute('BEGIN')
                result = strategy_desk.study(source, store, args, notify)
            JOB = dict(JOB, running=False, message='回测完成', id=result['id'])
        except Exception as error:
            if not isinstance(error, ValueError):
                maintenance.record('study', error)
            JOB = dict(JOB, running=False, error=str(error) or '回测未完成')
        finally:
            JOB_LOCK.release()
    try:
        threading.Thread(target=work, daemon=True).start()
    except Exception:
        JOB_LOCK.release()
        JOB = dict(JOB, running=False, error='回测线程启动失败')
        raise
    return dict(JOB)


def serve_api(action, args, source, store):
    if action == 'feed-status':
        busy = SYNC_LOCK.locked() or market_sources.sync_locked()
        if args.get('brief') is True:
            return {'manual': strategy_calendar.manual_status(source, busy)}
        return dict(strategy_calendar.status(source, busy), busy=busy, sync_message=SYNC_MESSAGE)
    if action in ('feed-start', 'update'):
        return start_sync(source, manual=True, workbuddy=action == 'feed-start' and args.get('workbuddy') is True)
    return strategy_desk.handle(action, args, source, store)


def manual_report(name):
    if not isinstance(name,str) or not REPORT_NAME.fullmatch(name):
        raise ValueError('仅可定位手册列出的本地报告')
    manual = MANUAL.read_text(encoding='utf-8-sig')
    if name not in re.findall(r'\[[^\]\n]+\]\(([^)\n]+)\)', manual):
        raise ValueError('这份报告未列入当前手册，请重新打开手册')
    root = market.ROOT.resolve()
    path = root/name
    if path.resolve() != path or not path.is_file():
        raise ValueError(f'报告缺失、已移动或为链接，请核对 {name}')
    return path


def dispatch(action, args):
    if action.startswith('tools-'):
        return tools_api(action, args)
    if action == 'manual':
        manual = MANUAL.read_text(encoding='utf-8-sig')
        report = market.ROOT / 'output' / '策略台自检.txt'
        return dict(manual=manual,
                    report=report.read_text(encoding='utf-8-sig') if report.is_file() else '')
    if action == 'study':
        return study_background(args)
    if action == 'study-status':
        return dict(JOB)
    if action == 'folder':
        if 'report' in args:
            path = manual_report(args['report'])
            explorer = Path(os.environ.get('SystemRoot',r'C:\Windows'))/'explorer.exe'
            subprocess.Popen([str(explorer),'/select,',str(path)])
            return dict(file=str(path))
        output = market.ROOT / 'output'
        output.mkdir(exist_ok=True)
        os.startfile(output)
        return {}
    if action in ('history', 'record', 'options', 'export'):
        with strategy_store.connect(strategy_desk.REGISTRY) as store:
            return strategy_desk.handle(action, args, None, store)
    if action not in ('overview', 'replay', 'configure', 'inspect', 'sector', 'basket', 'pin', 'release', 'watch', 'calendar',
                      'feed-status', 'update'):
        raise ValueError('接口已移除或不存在')
    with closing(maintenance.readonly(market.DATA / 'market.sqlite3')) as source:
        if action == 'calendar':
            return dict(message=strategy_desk.refresh_calendar(source))
        if action in ('feed-status', 'update'):
            return serve_api(action, args, source, None)
        with strategy_store.connect(strategy_desk.REGISTRY) as store:
            if action == 'watch':
                source.execute('BEGIN')
                return strategy_desk.watch(source, store)
            with LOCK:
                source.execute('BEGIN')
                return serve_api(action, args, source, store)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, payload, mime='application/json', status=200):
        if isinstance(payload, dict):
            payload = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf8')
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def valid_host(self):
        return self.headers.get('Host') == f'{HOST}:{self.server.server_port}'

    def do_GET(self):
        if not self.valid_host():
            return self.send_error(403)
        if self.path == '/health':
            return self.reply({'app': 'swing-desk-local'})
        if self.path not in ASSETS:
            return self.send_error(404)
        filename, mime = ASSETS[self.path]
        raw = (WEB / filename).read_bytes()
        if self.path == '/':
            raw = raw.replace(b'__SESSION__', TOKEN.encode())
        self.reply(raw, mime)

    def do_POST(self):
        global LAST_ACTIVE
        if (not self.valid_host() or self.headers.get('Origin') != f'http://{HOST}:{self.server.server_port}'
                or self.headers.get('X-Swing-Session') != TOKEN or not self.path.startswith('/api/')):
            return self.send_error(403)
        LAST_ACTIVE = time.monotonic()
        if self.path == '/api/ping':
            return self.reply({})
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if size < 2 or size > 125000:
                raise ValueError('请求大小异常')
            args = json.loads(self.rfile.read(size))
            if not isinstance(args, dict):
                raise ValueError('请求必须为对象')
            action = self.path[5:]
            result = dispatch(action, args)
            LAST_ACTIVE = time.monotonic()
            self.reply(result)
        except Exception as error:
            if not isinstance(error, (ValueError, sqlite3.Error, OSError)):
                maintenance.record('strategy', error)
            self.reply({'error': str(error) or '操作失败，请核对输入后重试'}, status=400)


def browser(url):
    for base in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA'):
        edge = Path(os.environ.get(base, '')) / 'Microsoft/Edge/Application/msedge.exe'
        if edge.exists():
            subprocess.Popen([str(edge), '--app=' + url, '--window-size=1500,970', '--no-first-run'])
            return
    webbrowser.open(url)


def main():
    by_hand = '--no-open' in sys.argv
    url = f'http://{HOST}:{PORT}/'
    try:
        try:
            server = ThreadingHTTPServer((HOST, PORT), Handler)
        except OSError:
            with urlopen(url + 'health', timeout=2) as response:
                if json.load(response).get('app') != 'swing-desk-local':
                    raise ValueError('本机端口被其他程序占用，请关闭冲突程序后重试')
            if not by_hand:
                browser(url)
            return 0
        with server:
            path = market.DATA / 'market.sqlite3'
            if not path.exists():
                with closing(strategy_store.market_writer()) as source:
                    market.seed(source)
                    market.ensure_public_history(source)
            if not by_hand:
                browser(url)
            server.timeout = 2
            next_sync = 0
            while time.monotonic() - LAST_ACTIVE < 180 or LOCK.locked() or SYNC_LOCK.locked() or JOB_LOCK.locked():
                if time.monotonic() >= next_sync and not LOCK.locked() and not SYNC_LOCK.locked():
                    next_sync = time.monotonic() + 15
                    if time.monotonic() - LAST_ACTIVE < 90:
                        with closing(maintenance.readonly(path)) as source:
                            start_sync(source)
                server.handle_request()
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        maintenance.record('desktop', error)
        if sys.stderr is None:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(error) + '\n请查看 output/故障记录.log 与 docs/USAGE.md。', '波段策略台 · 启动失败', 16)
        else:
            raise
        return 1
    return 0
