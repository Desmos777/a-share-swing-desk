# -*- coding: utf-8 -*-
"""
A 股免费数据源采集层（2026-12-14 全部实测可用）

覆盖：全A/ETF 列表快照、个股与指数日线、ETF 日线、新浪近期分钟线、财报。
不覆盖：完整历史分钟线、tick、资金流、指数历史成分、退市股。

用法示例（python sources.py）见文件末尾。
"""
import json
import os
import random
import threading
import time
import urllib.request
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "*/*",
}


class RateLimited(OSError):
    code = 429


class Channel:
    def __init__(self, name, interval):
        self.name = name
        self.interval = interval
        self.lock = threading.Lock()
        self.next_request = 0.0
        self.until = 0.0
        self.path = (Path(os.environ['LOCALAPPDATA']) / 'SwingDesk' / (name + '.cooldown')
                     if os.environ.get('LOCALAPPDATA') else None)

    def pause(self, seconds):
        self.until = max(self.until, time.time() + seconds)
        if self.path:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(str(self.until), encoding='ascii')
            except OSError:
                pass

    @contextmanager
    def request(self):
        with self.lock:
            if self.path and self.path.is_file():
                try:
                    self.until = max(self.until, float(self.path.read_text(encoding='ascii')))
                except (OSError, ValueError):
                    pass
            remaining = self.until - time.time()
            if remaining > 0:
                raise RateLimited(f'{self.name} 限流冷却中，约 {int(remaining)+1} 秒后可重试')
            time.sleep(max(0, self.next_request - time.monotonic()))
            try:
                yield
            except HTTPError as error:
                delay = retry_after(error.headers.get('Retry-After') if error.headers else None)
                if error.code in (403, 429, 501) or delay:
                    self.pause(max(delay, 900 if error.code in (403, 501) else 60))
                raise
            finally:
                self.next_request = time.monotonic() + self.interval


def retry_after(value):
    if not value:
        return 0
    if value.isdigit():
        return int(value)
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return 0


CHANNELS = {name: Channel(name, delay) for name, delay in (
    ('tencent', 0.25), ('sina', 0.35), ('eastmoney', 0.4), ('tushare', 1.5),
    ('ths', 0.4), ('other', 0.4))}


def channel_for(url):
    host = urlsplit(url).hostname or ''
    for suffix, name in (('gtimg.cn', 'tencent'), ('sina.com.cn', 'sina'), ('sinajs.cn', 'sina'),
                         ('eastmoney.com', 'eastmoney'), ('10jqka.com.cn', 'ths'), ('tushare.pro', 'tushare')):
        if host == suffix or host.endswith('.' + suffix):
            return CHANNELS[name]
    return CHANNELS['other']


def get(url, enc="utf-8", tries=3, timeout=10, headers=None):
    """每个供应商串行取数，独立限速。"""
    channel = channel_for(url)
    request = urllib.request.Request(url, headers=UA | (headers or {}))
    for attempt in range(tries):
        try:
            with channel.request():
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    return response.read().decode(enc)
        except RateLimited:
            raise
        except (OSError, HTTPException) as error:
            if isinstance(error, HTTPError) and (error.code < 500 or error.code == 501 or channel.until > time.time()):
                raise
            if attempt + 1 == tries:
                if tries >= 3:
                    with channel.lock:
                        channel.pause(180)
                raise OSError(f'行情请求失败：{error}') from error
            time.sleep(0.8 * 2 ** attempt + random.random() * 0.4)


_get = get


# ---------------------------------------------------------------- 1. 列表快照
def sina_list(node="hs_a", max_pages=80, sort="symbol"):
    """
    新浪 行情列表。
      node: hs_a 全A | etf_hq_fund ETF | sh_a 沪A | sz_a 深A | hs_bjs 北交所
      sort: symbol | amount | changepercent | turnoverratio | mktcap
    返回 list[dict]，关键字段：
      symbol(sh510300) code name trade changepercent volume(股) amount(元)
      per(PE) pb mktcap(万元) nmc(万元) turnoverratio(%)
    实测：hs_a 5581 只 / 56 页；etf_hq_fund 1748 只 / 18 页。
    """
    rows, page = [], 1
    while page <= max_pages:
        u = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             f"Market_Center.getHQNodeData?page={page}&num=100&sort={sort}&asc=1"
             f"&node={node}&symbol=&_s_r_a=page")
        txt = _get(u, enc="gbk", headers={"Referer": "https://finance.sina.com.cn/"}).strip()
        if txt in ("null", "[]", ""):
            break
        diff = json.loads(txt)
        if not isinstance(diff, list) or len(diff) > 100:
            raise ValueError('新浪快照分页结构异常')
        rows += diff
        if len(diff) < 100:
            break
        page += 1
    return rows


# ---------------------------------------------------------------- 2. 腾讯日线
def tencent_kline(code, start="2024-01-01", end="2026-12-14", count=800, fq="qfq"):
    """
    腾讯 日/周/月 K 线（个股、指数）。
      code: sh600519 / sz000001 / sh000300 / sz399006 / bj920000
      count: 最多 800。传 1000 会被截断到 640，传 3000 直接 param error。
      fq: qfq 前复权 | hfq 后复权 | "" 不复权
    返回 list[[date, open, close, high, low, volume]]  ★顺序是 开/收/高/低/量
    沪深普通股票通常是手，科创板实测为股；北交所历史不可靠。此函数保留原始单位。
    """
    u = (f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
         f"?param={code},day,{start},{end},{count},{fq}")
    j = json.loads(_get(u))
    data = j.get("data") or {}
    if fq not in ("", "qfq", "hfq") or not isinstance(data, dict) or code not in data:
        raise ValueError(f'{code} 腾讯日线响应异常')
    node = data[code]
    if not fq and "day" not in node:
        raise ValueError(f'{code} 腾讯未返回不复权日线')
    return node.get(fq + "day") or node.get("day") or []


# ---------------------------------------------------------------- 3. 新浪日K
def sina_kline(symbol, datalen=800, scale=240):
    """
    新浪 K 线。ETF 只有这条路能走（腾讯对 ETF 的 qfq 返回 param error）。
      symbol: sh510300 / sz159915
      scale: 5/15/30/60 分钟，240=日
      datalen: 最多约 1023
    返回 list[{day, open, high, low, close, volume(股)}]，**不复权**，无成交额。
    """
    u = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         f"CN_MarketData.getKLineData?symbol={symbol}&scale={scale}&ma=no&datalen={datalen}")
    txt = _get(u, enc="gbk", headers={"Referer": "https://finance.sina.com.cn/"}).strip()
    return json.loads(txt) if txt and txt != "null" else []


# ---------------------------------------------------------------- 4. 东财财报
FIN_COLS = ("SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_MARKET,REPORTDATE,NOTICE_DATE,"
            "BASIC_EPS,DEDUCT_BASIC_EPS,TOTAL_OPERATE_INCOME,PARENT_NETPROFIT,"
            "WEIGHTAVG_ROE,YSTZ,SJLTZ,BPS,MGJYXJJE,XSMLL,QDATE,PUBLISHNAME")


def em_financial(reportdate="2026-09-30", page_size=500, max_pages=30):
    """
    东财 业绩报表（全市场单期一次拉完）。
      reportdate: 2026-09-30 / 2026-06-30 / 2026-03-31 / 2025-12-31 ...
      page_size: 上限 500，必须翻页。单期 5854（季报）~11500 行（半年报/年报，
                 含 B 股/新三板，用 TRADE_MARKET 过滤「交所」）。
    关键字段：NOTICE_DATE 公告日（防未来函数）、YSTZ 营收同比、SJLTZ 净利同比、
              WEIGHTAVG_ROE 加权ROE、PUBLISHNAME 东财行业。
    """
    out, page = [], 1
    while page <= max_pages:
        u = ("https://datacenter-web.eastmoney.com/api/data/v1/get"
             f"?reportName=RPT_LICO_FN_CPD&columns={FIN_COLS}"
             f"&filter=(REPORTDATE%3D%27{reportdate}%27)"
             f"&pageSize={page_size}&pageNumber={page}"
             "&sortColumns=SECURITY_CODE&sortTypes=1")
        j = json.loads(_get(u, headers={"Referer": "https://quote.eastmoney.com/"}))
        res = j.get("result") or {}
        data = res.get("data") or []
        if not data:
            break
        out += data
        if len(out) >= (res.get("count") or 0) or len(data) < page_size:
            break
        page += 1
    return out


# ---------------------------------------------------------------- 已知限制
LIMITS = """
【实测不可用 / 受限】
  东财 push2his 日K      RemoteDisconnected（直连必断）
  东财 clist pz>100 分页  连续请求触发限流，整段断连；单只 stock/get 可用
  网易 chddata CSV       502 Bad Gateway
  腾讯 ETF + qfq         param error（ETF 改走新浪）
  任何"自动下单"接口      三家都不提供；SuperMind 免费版仅模拟账户

【频率】无官方配额。实测 0.10~0.15s 间隔、300 只单只请求可跑完；
        连续几千次大批量会断，必须退避重试，别并发。
【时点】15:30 后取当日数据。盘中取个股日K会残缺（实测某日仅 18/300 只有记录）。
【编码】新浪 GBK（中文会乱码），腾讯/东财 UTF-8。
【单位】新浪 volume=股、mktcap/nmc=万元；腾讯沪深普通股票通常为手，科创板为股。
【复权】腾讯 qfq 前复权；新浪不复权。跨源对比收益前必须统一。
【停牌】无记录不等于停牌；需同日收盘快照确认，不能用前值填补可交易日线。
"""

if __name__ == "__main__":
    a = sina_list("hs_a", max_pages=1)
    print("列表样例:", {k: a[0][k] for k in ("symbol", "code", "name", "trade", "amount", "per")})
    k = tencent_kline("sh600519", "2026-12-01", "2026-12-14")
    print("个股日线尾行:", k[-1] if k else "空")
    e = sina_kline("sh510300", datalen=5)
    print("ETF日线尾行:", e[-1] if e else "空")
    f = em_financial("2026-09-30", max_pages=1)
    print("财报样例:", {x: f[0][x] for x in ("SECURITY_CODE", "NOTICE_DATE", "WEIGHTAVG_ROE", "YJ") if x in f[0]})
    print(LIMITS)
