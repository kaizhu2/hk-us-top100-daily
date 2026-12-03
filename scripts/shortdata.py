#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
shortdata.py — 卖空 / 淡仓（short selling）数据采集与计算

港股两个口径
  (1) 当日卖空成交占比（日频）
      数据源 A：港交所「每日市场行情」(dayquot) 内 SHORT SELLING TURNOVER - DAILY REPORT
                https://www.hkex.com.hk/eng/stat/smstat/dayquot/dYYMMDDe.htm
                每行同时给出 卖空股数/金额 与 总成交股数/金额，可算出真正的
                卖空成交额 / 总成交额，且可回溯历史交易日 → 支持「今日 vs 过去 10 日均值」。
      数据源 B（兜底）：https://www.hkex.com.hk/chi/stat/smstat/ssturnover/ncms/ashtmain_c.htm
                只有卖空金额，没有当日总成交额，此时分母改用榜内行情成交额并标注口径。
  (2) 淡仓存量占比（周频）
      SFC「Aggregated reportable short positions of specified shares」
      https://www.sfc.hk/-/media/EN/pdf/spr/YYYY/MM/DD/Short_Position_Reporting_Aggregated_Data_YYYYMMDD.csv
      只取最新一期；淡仓金额 ÷ 总市值、÷ 流通市值（港股以行情接口的流通市值近似，全流通股为同一值）。

美股两个口径
  (1) 当日卖空成交占比（日频）
      FINRA Reg SHO 每日合并卖空成交文件
      https://cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt
      字段：Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market
      做空比例 = ShortVolume / TotalVolume
  (2) Short interest 存量占比（双周频）
      Nasdaq 做空兴趣接口 https://api.nasdaq.com/api/quote/{sym}/short-interest
      最新一期 settlementDate 的 interest（股数）× 现价 ÷ 总市值 / 流通市值

输出
  {PROJECT}/data/{market}_{date}_short.json
  {PROJECT}/data/{market}_{date}_short.csv

用法
  python3 shortdata.py --market hk --date 2026-11-30
  python3 shortdata.py --market us --date 2026-11-30
  python3 shortdata.py --market all --date 2026-11-30
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import time
import zipfile

import requests

from paths import OUT
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36",
      "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8"}

LOOKBACK = 21          # 港股回看自然日数（确保至少 10 个交易日）
US_LOOKBACK = 24
SLEEP = 0.25


def _get(url, timeout=40, **kw):
    try:
        r = requests.get(url, headers=UA, timeout=timeout, **kw)
        if r.status_code == 200:
            return r
    except Exception:
        pass
    return None


def load_pool(market, date):
    p = os.path.join(OUT, f"{market}_{date}.json")
    obj = json.load(open(p, encoding="utf-8"))
    return obj.get("meta") or {}, obj.get("data") or []


# --------------------------------------------------------------------------
# 港股 ① 当日卖空成交占比
# --------------------------------------------------------------------------
HK_ROW = re.compile(r"^\s*(\d{1,5})\s+(\S.{0,22}?)\s{2,}"
                    r"([\d,]+|-)\s+([\d,]+|-)\s+([\d,]+|-)\s+([\d,]+|-|-)\s*$")


def hk_dayquot_url(d):
    return f"https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{d:%y%m%d}e.htm"


# dayquot 是按交易日归档的历史文件，内容一经发布不再变化，
# 因此按日期做磁盘缓存：40 天窗口里只有最新一两天是新的，
# 其余 38 天直接读缓存，把每次运行几十个 HTTP 请求降到 1~2 个。
_DAYQUOT_CACHE = os.path.join(OUT, "cache", "hk_dayquot")


def load_dayquot_cached(d, timeout=60):
    """返回某交易日的 dayquot 解析结果；命中缓存则不发起网络请求。"""
    day = d.isoformat()
    cp = os.path.join(_DAYQUOT_CACHE, f"{day}.json")
    try:
        with open(cp, encoding="utf-8") as f:
            o = json.load(f)
        if isinstance(o.get("recs"), dict) and o["recs"]:
            return o["recs"]
    except Exception:
        pass

    r = _get(hk_dayquot_url(d), timeout=timeout)
    if r is None:
        return None
    recs = parse_hk_dayquot(r.content.decode("latin1", errors="replace"))
    if not recs:
        return None
    try:
        os.makedirs(_DAYQUOT_CACHE, exist_ok=True)
        # 原子写：避免并发/中断留下半个文件被当成有效缓存
        tmp = cp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"date": day, "recs": recs}, f, ensure_ascii=False)
        os.replace(tmp, cp)
    except Exception:
        pass
    return recs


def parse_hk_dayquot(txt):
    """返回 {code: {'sv_sh','sv_val','tv_sh','tv_val'}}"""
    lines = txt.replace("\r", "").split("\n")
    try:
        i0 = max(i for i, l in enumerate(lines) if "SHORT SELLING TURNOVER - DAILY REPORT" in l)
    except ValueError:
        return {}
    res = {}
    for l in lines[i0:i0 + 6000]:
        if "PREVIOUS DAY" in l or "Total No. of" in l:
            break
        m = HK_ROW.match(l)
        if not m:
            continue
        code, _name, s1, s2, t1, t2 = m.groups()

        def num(x):
            x = (x or "").replace(",", "")
            return float(x) if x.replace(".", "").isdigit() else 0.0

        res[code.lstrip("0") or "0"] = dict(sv_sh=num(s1), sv_val=num(s2),
                                            tv_sh=num(t1), tv_val=num(t2))
    return res


def hk_alt_asht(path="chi"):
    """兜底：只有卖空金额，无总成交额。"""
    url = {"chi": "https://www.hkex.com.hk/chi/stat/smstat/ssturnover/ncms/ashtmain_c.htm",
           "eng": "https://www.hkex.com.hk/eng/stat/smstat/ssturnover/ncms/ashtmain.htm"}[path]
    r = _get(url)
    if not r:
        return {}, None
    enc = "big5" if path == "chi" else "latin1"
    txt = r.content.decode(enc, errors="replace")
    res = {}
    for line in txt.splitlines():
        m = re.match(r"^\s*(\d{1,5})\s+(.{2,30}?)\s+([\d,]+)\s+([\d,]+)\s*$", line)
        if not m:
            continue
        code = m.group(1).lstrip("0") or "0"
        res[code] = dict(sv_val=float(m.group(4).replace(",", "")),
                         sv_sh=float(m.group(3).replace(",", "")))
    return res, txt


def build_hk_short_turnover(data, date):
    from concurrent.futures import ThreadPoolExecutor
    target = dt.date.fromisoformat(date)
    codes = {(r.get("code") or "").lstrip("0") for r in data}
    by_code = [r.get("code") for r in data]

    # 先列出候选交易日（周末跳过），再并发抓取
    # 取 45 个候选日 → 剔除假期无数据日后仍可覆盖约 40 个交易日，满足「近一月折线」需要
    cands = []
    d = target
    while len(cands) < 45:
        if d.weekday() < 5:
            cands.append(d)
        d -= dt.timedelta(days=1)
        if (target - d).days > 75:
            break

    # 历史日走磁盘缓存；当日始终实拉（收盘数据可能延迟发布，不能缓存成残缺值）
    def fetch(dd):
        if dd == target:
            r = _get(hk_dayquot_url(dd), timeout=60)
            if r is None:
                return None
            recs = parse_hk_dayquot(r.content.decode("latin1", errors="replace"))
            if recs:
                try:      # 当日成功后同样落缓存，供次日作为历史日直接命中
                    os.makedirs(_DAYQUOT_CACHE, exist_ok=True)
                    with open(os.path.join(_DAYQUOT_CACHE, f"{dd.isoformat()}.json"), "w",
                              encoding="utf-8") as f:
                        json.dump({"date": dd.isoformat(), "recs": recs}, f, ensure_ascii=False)
                except Exception:
                    pass
            return (dd.isoformat(), recs) if recs else None
        recs = load_dayquot_cached(dd)
        return (dd.isoformat(), recs) if recs else None

    with ThreadPoolExecutor(max_workers=5) as ex:
        got = [x for x in ex.map(fetch, cands) if x]

    history = {k: v for k, v in got}
    src_kind = "dayquot" if history else None

    # 兜底：dayquot 全失败时用 ashtmain（仅当日）
    if not history:
        alt, _ = hk_alt_asht()
        if alt:
            history[target.isoformat()] = alt
            src_kind = "ashtmain"

    days = sorted(history.keys(), reverse=True)
    today = history.get(target.isoformat()) or (history.get(days[0]) if days else {})

    # 明细表用 10 日均值（保持原口径）
    prev_days = [dd for dd in days if dd != target][:10]
    if not prev_days and len(days) > 1:
        prev_days = days[1:11]
    # 折线图用近一月窗口（最多 40 个交易日，按日期升序）
    series_days = sorted([dd for dd in days if dd <= target.isoformat()])[-40:]

    def day_series(code):
        """该标的在 series_days 上的每日卖空占比，缺失日记为 None。"""
        out = []
        for dd in series_days:
            h = history.get(dd, {}).get(code)
            tv = (h or {}).get("tv_val") or 0
            out.append(round(h["sv_val"] / tv * 100, 2) if (h and tv > 0) else None)
        return out

    rows = []
    for code_full in by_code:
        code = (code_full or "").lstrip("0")
        t = today.get(code)
        if not t:
            rows.append(dict(code=code_full, has_data=False))
            continue
        if src_kind == "dayquot":
            tv = t.get("tv_val") or 0
            sv = t.get("sv_val") or 0
            ratio = (sv / tv * 100) if tv > 0 else None
            ratios_hist = []
            for dd in prev_days:
                h = history[dd].get(code)
                if h and (h.get("tv_val") or 0) > 0:
                    ratios_hist.append(h["sv_val"] / h["tv_val"] * 100)
            avg10 = sum(ratios_hist) / len(ratios_hist) if ratios_hist else None
            turn_ref = tv
        else:
            # ashtmain 兜底：分母用行情成交额
            q = next((x for x in data if x.get("code") == code_full), {})
            tv = (q.get("turnover") or 0)
            sv = t.get("sv_val") or 0
            ratio = (sv / tv * 100) if tv > 0 else None
            avg10 = None
            turn_ref = tv
        rows.append(dict(
            code=code_full, has_data=True,
            sv_val=sv, sv_sh=t.get("sv_sh"), tv_val=turn_ref,
            ratio=ratio, avg10=avg10,
            delta=(ratio - avg10) if (ratio is not None and avg10 is not None) else None,
            n_hist=len(ratios_hist) if src_kind == "dayquot" else 0,
            series=day_series(code) if src_kind == "dayquot" else [],
        ))

    vals = [r["ratio"] for r in rows if r.get("ratio") is not None]
    meta = dict(
        market="HK", kind="turnover", date=target.isoformat(),
        source=("HKEX 每日市场行情 dayquot（卖空成交额/总成交额）" if src_kind == "dayquot"
                else "HKEX ashtmain（仅卖空额，分母为行情成交额）"),
        basis="卖空成交额 ÷ 总成交额（当日）",
        hist_days=[dd for dd in prev_days],
        series_days=series_days,
        latest_date=target.isoformat(),
        hist_n=len(prev_days),
        coverage=len(vals),
        total=len(rows),
        avg_ratio=(sum(vals) / len(vals)) if vals else None,
        wavg_ratio=(sum(r["sv_val"] for r in rows if r.get("ratio") is not None) /
                    sum(r["tv_val"] for r in rows if r.get("ratio") is not None) * 100
                    if any(r.get("ratio") is not None for r in rows) else None),
    )
    return meta, rows


# --------------------------------------------------------------------------
# 港股 ② SFC 淡仓存量
# --------------------------------------------------------------------------
def hk_sfc_csv():
    """返回 (date_str, {code: (shares, value)})，date 为报表日期 (YYYY-MM-DD)。"""
    page = _get("https://www.sfc.hk/en/Regulatory-functions/Market/Short-position-reporting/"
                "Aggregated-reportable-short-positions-of-specified-shares")
    txt = page.text if page else ""
    m = re.search(r"/(\d{4})/(\d{2})/(\d{2})/"
                  r"Short_Position_Reporting_Aggregated_Data_(\d{8})\.csv\?rev=([0-9a-f]+)", txt)
    if m:
        y, mo, d, tag, rev = m.groups()
        url = (f"https://www.sfc.hk/-/media/EN/pdf/spr/{y}/{mo}/{d}/"
               f"Short_Position_Reporting_Aggregated_Data_{tag}.csv?rev={rev}")
        r = _get(url)
        if r is not None and len(r.content) > 5000:
            body = r.content.decode("utf-8", errors="replace")
            return f"{y}-{mo}-{d}", parse_sfc(body)
    # 兜底：Latest-CSV 重定向
    r = _get("https://www.sfc.hk/en/Regulatory-functions/Market/Short-position-reporting/"
             "Aggregated-reportable-short-positions-of-specified-shares/Latest-CSV")
    if r is not None and r.content:
        body = r.content.decode("utf-8", errors="replace")
        rows = parse_sfc(body, with_date=True)
        if isinstance(rows, tuple):
            return rows
    return None, {}


def parse_sfc(body, with_date=False):
    out = {}
    d0 = None
    rd = csv.reader(io.StringIO(body))
    for i, row in enumerate(rd):
        if i == 0 or len(row) < 5:
            continue
        raw_date, code, _name, sh, val = row[0], row[1], row[2], row[3], row[4]
        if d0 is None and re.match(r"\d{2}/\d{2}/\d{4}", raw_date):
            dd, mm, yy = raw_date.split("/")
            d0 = f"{yy}-{mm}-{dd}"
        try:
            out[(code or "").lstrip("0") or "0"] = (float(sh), float(val))
        except Exception:
            continue
    return (d0, out) if with_date else out


def build_hk_short_interest(data, sfc_date, sfc):
    rows = []
    for r in data:
        code = (r.get("code") or "").lstrip("0")
        rec = sfc.get(code)
        mcap = r.get("mcap")            # 亿港元
        fcap = r.get("mcap_free") or mcap
        if not rec:
            rows.append(dict(code=r.get("code"), has_data=False))
            continue
        sh, val = rec
        # SFC 金额为当期淡仓市值（港元）
        pct_cap = (val / (mcap * 1e8) * 100) if mcap else None
        pct_free = (val / (fcap * 1e8) * 100) if fcap else None
        rows.append(dict(code=r.get("code"), has_data=True, si_sh=sh, si_val=val,
                         pct_cap=pct_cap, pct_free=pct_free,
                         mcap=mcap, fcap=fcap))
    vals = [x["si_val"] for x in rows if x.get("has_data")]
    mc = [x["mcap"] for x in rows if x.get("has_data") and x.get("mcap")]
    fc = [x["fcap"] for x in rows if x.get("has_data") and x.get("fcap")]
    meta = dict(
        market="HK", kind="interest", date=sfc_date,
        source="证监会 SFC 淡仓申报汇总（Aggregated reportable short positions）",
        basis="淡仓金额 ÷ 总市值 / 流通市值",
        coverage=len(vals), total=len(rows),
        sum_value=sum(vals) if vals else None,
        agg_pct_cap=(sum(vals) / (sum(mc) * 1e8) * 100) if vals and mc else None,
        agg_pct_free=(sum(vals) / (sum(fc) * 1e8) * 100) if vals and fc else None,
    )
    return meta, rows


# --------------------------------------------------------------------------
# 美股 ① FINRA 每日卖空成交占比
# --------------------------------------------------------------------------
def finra_date(date):
    """返回 (YYYYMMDD, 实际取到的日期)；最近 5 个自然日内回溯。"""
    d = dt.date.fromisoformat(date)
    for _ in range(7):
        tag = d.strftime("%Y%m%d")
        url = f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{tag}.txt"
        r = _get(url, timeout=45)
        if r is not None and len(r.content) > 10000:
            return tag, r.text
        d -= dt.timedelta(days=1)
    return None, None


def parse_finra(txt):
    out = {}
    for line in txt.splitlines()[1:]:
        p = line.strip().split("|")
        if len(p) < 6:
            continue
        try:
            out[p[1].upper()] = (float(p[2]), float(p[4]))   # short, total
        except Exception:
            continue
    return out


def build_us_short_turnover(data, date):
    # 当前
    tag, txt = finra_date(date)
    cur = parse_finra(txt) if txt else {}
    # 历史：向前抓约 40 个交易日（近一月折线需要），同时预留前 10 日用于均量
    # FINRA 日文件是归档数据，发布后不再变化 → 按日期落盘缓存，
    # 40 天窗口每次只有最新一两天需要真实请求，其余直接读本地。
    _fcache = os.path.join(OUT, "cache", "finra_regsho")
    hist, hist_days = [], []
    d = dt.date(int(tag[0:4]), int(tag[4:6]), int(tag[6:8])) if tag else dt.date.fromisoformat(date)
    tries = 0
    while len(hist) < 40 and tries < 90:
        d -= dt.timedelta(days=1)
        tries += 1
        if d.weekday() >= 5:
            continue
        t2 = d.strftime("%Y%m%d")
        cp = os.path.join(_fcache, f"CNMSshvol{t2}.json")
        parsed = None
        try:
            with open(cp, encoding="utf-8") as f:
                parsed = json.load(f)
            if not (isinstance(parsed, dict) and parsed):
                parsed = None
        except Exception:
            parsed = None
        if parsed is None:
            r = _get(f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{t2}.txt", timeout=40)
            if not (r is not None and len(r.content) > 10000):
                time.sleep(SLEEP)
                continue
            parsed = parse_finra(r.text)
            try:
                os.makedirs(_fcache, exist_ok=True)
                tmp = cp + ".tmp"
                json.dump(parsed, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
                os.replace(tmp, cp)
            except Exception:
                pass
            time.sleep(SLEEP)
        if parsed:
            hist.append(parsed)
            hist_days.append(d.isoformat())
    # 均量只用最近 10 个交易日
    hist10 = hist[:10]
    # 折线窗口：升序，末尾追加当日
    series_days = list(reversed(hist_days)) + [f"{tag[:4]}-{tag[4:6]}-{tag[6:]}" if tag else date]

    rows = []
    for r in data:
        sym = (r.get("code") or "").upper()
        c = cur.get(sym)
        if not c or c[1] <= 0:
            rows.append(dict(code=sym, has_data=False))
            continue
        ratio = c[0] / c[1] * 100
        hv = [h[sym][0] / h[sym][1] * 100 for h in hist10 if sym in h and h[sym][1] > 0]

        def day_series(sym=sym):
            out = []
            for h in reversed(hist):
                v = h.get(sym)
                out.append(round(v[0] / v[1] * 100, 2) if (v and v[1] > 0) else None)
            out.append(round(ratio, 2))
            return out

        avg10 = sum(hv) / len(hv) if hv else None
        rows.append(dict(code=sym, has_data=True,
                         sv_val=c[0], tv_val=c[1], ratio=ratio, unit="shares",
                         avg10=avg10, delta=(ratio - avg10) if avg10 is not None else None,
                         n_hist=len(hv), series=day_series()))
    vals = [x["ratio"] for x in rows if x.get("ratio") is not None]
    meta = dict(
        market="US", kind="turnover", date=(f"{tag[:4]}-{tag[4:6]}-{tag[6:]}" if tag else date),
        source="FINRA Reg SHO 每日合并卖空成交（CNMSshvol，股数口径）",
        basis="卖空成交量 ÷ 总成交量（当日，股数口径）",
        hist_n=len(hist10), series_days=series_days,
        coverage=len(vals), total=len(rows),
        avg_ratio=(sum(vals) / len(vals)) if vals else None,
        wavg_ratio=(sum(x["sv_val"] for x in rows if x.get("ratio") is not None) /
                    sum(x["tv_val"] for x in rows if x.get("ratio") is not None) * 100
                    if any(x.get("ratio") is not None for x in rows) else None),
    )
    return meta, rows


# --------------------------------------------------------------------------
# 美股 ② Nasdaq short interest
# --------------------------------------------------------------------------
def nasdaq_si(sym):
    url = f"https://api.nasdaq.com/api/quote/{sym.lower()}/short-interest?assetClass=stocks"
    for _ in range(2):
        r = _get(url, timeout=25)
        if r is not None:
            try:
                j = r.json()
                rows = ((j.get("data") or {}).get("shortInterestTable") or {}).get("rows") or []
                if rows:
                    t = rows[0]
                    return dict(settle=t.get("settlementDate"),
                                interest=float(str(t.get("interest")).replace(",", "")),
                                avgvol=float(str(t.get("avgDailyShareVolume") or 0).replace(",", "")),
                                dtc=t.get("daysToCover"),
                                prev_interest=(float(str(rows[1].get("interest")).replace(",", ""))
                                               if len(rows) > 1 else None),
                                prev_settle=(rows[1].get("settlementDate") if len(rows) > 1 else None))
            except Exception:
                pass
        time.sleep(0.4)
    return None


def finra_si_one(sym, floor="2026-06-01"):
    """FINRA consolidated short interest：按 (settlementDate, symbolCode) 分区查询。
    分区键不支持降序排序，返回顺序不定，故取 6 个月窗口后在本地按日期排序。"""
    body = {"limit": 20,
            "compareFilters": [
                {"compareType": "equal", "fieldName": "symbolCode", "fieldValue": sym},
                {"compareType": "greater", "fieldName": "settlementDate", "fieldValue": floor},
            ]}
    try:
        r = requests.post("https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest",
                          headers={**UA, "Content-Type": "application/json", "Accept": "application/json"},
                          json=body, timeout=30)
        if r.status_code != 200:
            return None
        rows = r.json()
        if not rows:
            return None
        rows.sort(key=lambda x: x.get("settlementDate") or "", reverse=True)
        t = rows[0]
        prev = rows[1] if len(rows) > 1 else {}
        return dict(settle=t.get("settlementDate"),
                    interest=float(t.get("currentShortPositionQuantity") or 0),
                    avgvol=float(t.get("averageDailyVolumeQuantity") or 0),
                    dtc=t.get("daysToCoverQuantity"),
                    prev_interest=(float(prev.get("previousShortPositionQuantity")
                                         or prev.get("currentShortPositionQuantity") or 0)
                                   if prev else None))
    except Exception:
        return None


def _us_interest_cache_path(date, syms):
    """按「日期 + 股票池指纹」定位美股的做空兴趣缓存。

    FINRA 做空兴趣是双周披露，同一天内重跑结果必然相同；
    只有股票池变化（榜单换人）才需要重拉，因此把股票池哈希并入缓存键。
    """
    import hashlib
    h = hashlib.md5(",".join(syms).encode()).hexdigest()[:12]
    return os.path.join(OUT, "cache", f"us_interest_{date}_{h}.json")


def build_us_short_interest(data, workers=5):
    """美股做空存量：FINRA 官方 consolidated short interest（覆盖 NYSE/Nasdaq/AMEX），
    个别缺失时回退 Nasdaq 接口。"""
    from concurrent.futures import ThreadPoolExecutor
    syms = [(r.get("code") or "").upper() for r in data]

    cp = _us_interest_cache_path(dt.date.today().isoformat(), syms)
    try:
        cached = json.load(open(cp, encoding="utf-8"))
        if isinstance(cached, list) and len(cached) == len(syms):
            got = cached
            print("  US 做空兴趣：命中当日缓存")
        else:
            got = None
    except Exception:
        got = None

    if got is None:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            got = list(ex.map(finra_si_one, syms))
        try:
            os.makedirs(os.path.dirname(cp), exist_ok=True)
            tmp = cp + ".tmp"
            json.dump([g for g in got], open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
            os.replace(tmp, cp)
        except Exception:
            pass
    miss = [i for i, g in enumerate(got) if not g]
    if miss:
        with ThreadPoolExecutor(max_workers=6) as ex:
            alt = list(ex.map(lambda i: nasdaq_si(syms[i]), miss))
        for i, g in zip(miss, alt):
            if g:
                got[i] = g
    rows = []
    for r, g in zip(data, got):
        sym = (r.get("code") or "").upper()
        if not g or not g.get("interest"):
            rows.append(dict(code=sym, has_data=False))
            continue
        px = r.get("price") or 0
        val = g["interest"] * px
        mcap = r.get("mcap")            # 亿美元
        fcap = r.get("mcap_free") or mcap
        rows.append(dict(code=sym, has_data=True,
                         si_sh=g["interest"], si_val=val,
                         pct_cap=(val / (mcap * 1e8) * 100) if mcap else None,
                         pct_free=(val / (fcap * 1e8) * 100) if fcap else None,
                         mcap=mcap, fcap=fcap,
                         settle=g.get("settle"), dtc=g.get("dtc"),
                         chg_sh=(g["interest"] - g["prev_interest"]) / g["prev_interest"] * 100
                         if g.get("prev_interest") else None))
    vals = [x["si_val"] for x in rows if x.get("has_data")]
    mc = [x["mcap"] for x in rows if x.get("has_data") and x.get("mcap")]
    fc = [x["fcap"] for x in rows if x.get("has_data") and x.get("fcap")]
    settles = [x.get("settle") for x in rows if x.get("settle")]
    meta = dict(
        market="US", kind="interest",
        date=(max(settles) if settles else None),
        source="FINRA 合并做空兴趣（consolidated short interest，双周披露）",
        basis="做空股数 × 现价 ÷ 总市值 / 流通市值",
        coverage=len(vals), total=len(rows),
        sum_value=sum(vals) if vals else None,
        agg_pct_cap=(sum(vals) / (sum(mc) * 1e8) * 100) if vals and mc else None,
        agg_pct_free=(sum(vals) / (sum(fc) * 1e8) * 100) if vals and fc else None,
    )
    return meta, rows


# --------------------------------------------------------------------------
def save(market, date, payload):
    # 补上股票名称，便于摘要直接引用
    try:
        _m, pool = load_pool(market, date)
        nmap = {r.get("code"): r.get("name") for r in pool}
    except Exception:
        nmap = {}
    p = os.path.join(OUT, f"{market}_{date}_short.json")
    json.dump(payload, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for kind in ("turnover", "interest"):
        blk = payload.get(kind) or {}
        rows = blk.get("data") or []
        if not rows:
            continue
        keys = ["code"] + sorted({k for r in rows for k in r if k != "code"})
        cp = os.path.join(OUT, f"{market}_{date}_short_{kind}.csv")
        with open(cp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k) for k in keys})
    return p


def run(market, date):
    _meta, data = load_pool(market, date)
    if not data:
        print(f"[{market}] 无行情数据，跳过")
        return None
    payload = dict(market=market.upper(), date=date, generated=dt.datetime.now().isoformat(timespec="seconds"))
    if market == "hk":
        t0 = time.time()
        m1, d1 = build_hk_short_turnover(data, date)
        print(f"  HK 卖空成交：覆盖 {m1['coverage']}/{m1['total']}，加权 {m1.get('wavg_ratio') or 0:.2f}%  "
              f"({time.time()-t0:.1f}s)")
        sfc_date, sfc = hk_sfc_csv()
        m2, d2 = build_hk_short_interest(data, sfc_date, sfc)
        print(f"  HK 淡仓存量：{sfc_date} 覆盖 {m2['coverage']}/{m2['total']}")
    else:
        t0 = time.time()
        m1, d1 = build_us_short_turnover(data, date)
        print(f"  US 卖空成交：覆盖 {m1['coverage']}/{m1['total']}，加权 {m1.get('wavg_ratio') or 0:.2f}%  "
              f"({time.time()-t0:.1f}s)")
        m2, d2 = build_us_short_interest(data)
        print(f"  US 做空兴趣：{m2['date']} 覆盖 {m2['coverage']}/{m2['total']}")
    nmap = {r.get("code"): r.get("name") for r in data}
    for blk in (d1, d2):
        for r in blk:
            r["_name"] = nmap.get(r.get("code"))
    payload["turnover"] = dict(meta=m1, data=d1)
    payload["interest"] = dict(meta=m2, data=d2)
    p = save(market, date, payload)
    print(f"  → {p}")
    return payload


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", default="all", choices=["hk", "us", "all"])
    ap.add_argument("--date", default=dt.date.today().isoformat())
    a = ap.parse_args()
    for mk in (["hk", "us"] if a.market == "all" else [a.market]):
        print(f"[{mk}] short selling {a.date}")
        run(mk, a.date)


if __name__ == "__main__":
    main()
