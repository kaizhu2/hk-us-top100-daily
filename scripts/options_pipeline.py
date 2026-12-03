#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
options_pipeline.py — 港美股期权成交分析
================================================================================
为每日 Top50+10 报告提供两个维度的期权数据：
  1) 最近一天（latest）：当日期权成交量 / 成交额 / call-put 比 / 未平仓 / IV / 隐含波动
  2) 近一周（week）   ：过去 5 个交易日的期权成交均值，用来看「放量」是否成立

数据源
  港股  HKEX《STOCK OPTIONS DAILY MARKET REPORT》每日报表（dqe{YYMMDD}.htm）
        - 每只标的：总成交张数、call/put 成交、总未平仓、call/put 未平仓、IV%
        - 历史可取（按日期拼接 URL），因此 1 周对比是「真实历史」
  美股  Nasdaq 官方 option-chain API
        - 只提供「当日」快照，没有历史接口
        - 因此 1 周对比靠本地每日快照累积（snapshots.jsonl），满 5 个交易日后自动生效

异常判定（重点标注）
  放量倍数  = 当日成交量 / 近 5 日均量      （≥2.0 视为放量，≥3.0 视为显著放量）
  期权热度  = 期权成交量 / 正股成交量       （衡量期权相对活跃度）
  CP 比     = put 成交 / call 成交          （>1.5 偏空，<0.6 偏多）
  IV 变动   = 当日 IV - 近 5 日 IV 均值
  综合异常分 anomaly_score（0-100），超过阈值在报告里高亮

用法
  python3 options_pipeline.py --market hk          # 采集当日
  python3 options_pipeline.py --market us
  python3 options_pipeline.py --market hk --date 2026-11-30
输出
  {PROJECT}/data/{market}_{date}_options.csv
  {PROJECT}/data/{market}_{date}_options.json
"""
import argparse
import csv
import datetime as dt
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from paths import OUT, CACHE
import chain as chainmod

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SNAP = os.path.join(OUT, "options_snapshots.jsonl")
os.makedirs(OUT, exist_ok=True)
os.makedirs(CACHE, exist_ok=True)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

# 美股期权 API 的 TLS 指纹要求，必须走 curl
def curl(url, timeout=45):
    cmd = ["curl", "-sL", "--compressed", "--max-time", str(timeout),
           "-H", f"User-Agent: {UA}",
           "-H", "Accept: application/json, text/plain, */*",
           "-H", "Accept-Language: en-US,en;q=0.9"]
    cmd.append(url)
    r = subprocess.run(cmd, capture_output=True, timeout=timeout + 20)
    return r.stdout


def num(x):
    """把 '1,234' / '--' / None 之类统一转成 float。"""
    if x is None:
        return 0.0
    s = str(x).strip().replace(",", "")
    if s in ("", "--", "N/A", "nan", "None"):
        return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


# =========================================================== 港股：HKEX
HKE_PAT = re.compile(
    r"^([A-Z0-9]{3})\s+(.{1,24}?)\s*\((\d{4,5})\)\s+"
    r"([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+"      # total vol, calls, puts
    r"([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+"      # total oi,  calls, puts
    r"(\d+)\s*$"                               # IV%
)


def hk_daily(date, cache_only=False):
    """抓某一天的 HKEX 股票期权日报，返回 {code: {...}}。"""
    yy = date.strftime("%y%m%d")
    cf = os.path.join(CACHE, f"dqe_{yy}.htm")
    raw = None
    if os.path.exists(cf) and os.path.getsize(cf) > 100000:
        raw = open(cf, "rb").read()
    if raw is None and not cache_only:
        url = f"https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/dqe{yy}.htm"
        try:
            b = curl(url, timeout=90)
            if b and len(b) > 100000:
                open(cf, "wb").write(b)
                raw = b
        except Exception as e:
            print(f"  [hk-opt] {date} 拉取失败 {e}", file=sys.stderr)
    if not raw:
        return {}

    h = raw.decode("utf-8", errors="ignore")
    # 数据在最后一个 <pre> 里，按定宽文本解析（比 DOM 表格稳定）
    pres = re.findall(r"<pre[^>]*>(.*?)</pre>", h, re.S | re.I)
    txt = pres[-1] if pres else h
    txt = re.sub(r"<[^>]+>", "", txt)
    txt = (txt.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
              .replace("&nbsp;", " "))
    i = txt.find("STOCK OPTIONS DAILY MARKET REPORT")
    if i < 0:
        return {}

    out = {}
    for line in txt[i:].split("\n"):
        m = HKE_PAT.match(line.rstrip())
        if not m:
            continue
        code = m.group(3).zfill(5)
        vol, cv, pv = (num(m.group(4)), num(m.group(5)), num(m.group(6)))
        oi, coi, poi = (num(m.group(7)), num(m.group(8)), num(m.group(9)))
        out[code] = {
            "opt_vol": vol, "opt_call_vol": cv, "opt_put_vol": pv,
            "opt_oi": oi, "opt_call_oi": coi, "opt_put_oi": poi,
            "opt_iv": num(m.group(10)),
            "symbol": m.group(1), "opt_name": m.group(2).strip(),
        }
    return out


# --------------------------------------------------- 港股：逐行权价 / 到期日明细
HK_SUM_PAT = re.compile(
    r"^(\S+)\s+(.+?)\s+\((\d{4,5})\)\s+"
    r"([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+"      # total vol, calls, puts
    r"([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+"      # total oi, calls, puts
    r"(\d+)\s*$"                               # IV%
)


def hk_raw_text(date, cache_only=False):
    """取回港交所日报并剥掉标签，返回纯文本（汇总段 + CLASS 明细段）。"""
    yy = date.strftime("%y%m%d")
    cf = os.path.join(CACHE, f"dqe_{yy}.htm")
    raw = None
    if os.path.exists(cf) and os.path.getsize(cf) > 100000:
        raw = open(cf, "rb").read()
    if raw is None and not cache_only:
        url = f"https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/dqe{yy}.htm"
        try:
            b = curl(url, timeout=90)
            if b and len(b) > 100000:
                open(cf, "wb").write(b)
                raw = b
        except Exception as e:
            print(f"  [hk-chain] {date} 拉取失败 {e}", file=sys.stderr)
    if not raw:
        return ""
    h = raw.decode("utf-8", errors="ignore")
    pres = re.findall(r"<pre[^>]*>(.*?)</pre>", h, re.S | re.I)
    txt = pres[-1] if pres else h
    txt = re.sub(r"<[^>]+>", "\n", txt)
    txt = (txt.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
              .replace("&nbsp;", " "))
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{2,}", "\n", txt)
    return txt


def hk_chains(date, board_codes, board_names=None):
    """解析港股期权链明细，返回 {code5: chain 摘要}。

    只保留 board_codes 里的标的（榜内），避免为全市场 170 个 CLASS 做无用的汇总计算。
    board_names: {code: 中文名}，用于与报告其余部分保持一致的标的名称。
    """
    txt = hk_raw_text(date)
    if not txt:
        return {}
    lines = txt.split("\n")

    # 汇总段：symbol -> (code, name)
    sym2code = {}
    sym2name = {}
    i = next((k for k, l in enumerate(lines)
              if "HKATS UNDERLYING SUMMARY" in l), None)
    if i is not None:
        for l in lines[i + 2: i + 400]:
            m = HK_SUM_PAT.match(l.strip())
            if m:
                sym2code[m.group(1)] = m.group(3).zfill(5)
                sym2name[m.group(1)] = m.group(2).strip()

    want = {c for c in board_codes}
    out = {}
    for blk in chainmod.parse_hk_detail(txt):
        sym = blk["symbol"]
        code = sym2code.get(sym)
        if not code or code not in want:
            continue
        # 名称优先用榜单中文名，其次用港交所英文名
        nm = (board_names or {}).get(code) or sym2name.get(sym, sym)
        c = chainmod.build_chain(code, nm,
                                 blk["contracts"], blk["underlying"],
                                 date.isoformat() if hasattr(date, "isoformat") else str(date))
        if c:
            out[code] = c
    return out


# =========================================================== 美股：Nasdaq
def us_chain(sym, timeout=45):
    """取单只美股的全链快照，返回聚合结果 + 逐行权价明细。"""
    u = (f"https://api.nasdaq.com/api/quote/{sym}/option-chain"
         f"?assetclass=stocks&limit=20000&fromdate=2026-01-01&todate=2035-01-01")
    raw = curl(u, timeout=timeout)
    if not raw:
        return None
    try:
        d = json.loads(raw)
    except Exception:
        return None
    data = d.get("data")
    if not data or not data.get("table"):
        return None
    rows = [r for r in data["table"]["rows"] if r.get("strike")]
    if not rows:
        return None

    cv = pv = coi = poi = 0.0
    expiries = set()
    near_cv = near_pv = 0.0
    # 「近月」= 最近一个到期日
    near = None
    for r in rows:
        e = r.get("expiryDate") or ""
        if e:
            expiries.add(e)
    # 挑成交量最大的到期日作为近月，更贴近实际交易关注
    by_exp = {}
    for r in rows:
        e = r.get("expiryDate") or "?"
        a = by_exp.setdefault(e, [0.0, 0.0])
        a[0] += num(r.get("c_Volume"))
        a[1] += num(r.get("p_Volume"))
    if by_exp:
        near = max(by_exp.items(), key=lambda kv: kv[1][0] + kv[1][1])[0]
        near_cv, near_pv = by_exp[near]

    # 正股现价
    underlying = 0.0
    lt = data.get("lastTrade") or ""
    m = re.search(r"\$\s*([\d,]+(?:\.\d+)?)", str(lt))
    if m:
        underlying = num(m.group(1))

    # 逐行权价明细：expiry / strike / type / volume / oi
    # 注意：Nasdaq 的 drillDownURL 里 c/p 只表示该行是 call-put 配对页，
    # 同一行同时带有 c_* 与 p_* 数据，因此每行要拆成 Call + Put 两条合约。
    contracts = []
    for r in rows:
        occ = chainmod.parse_us_occ(r.get("drillDownURL"))
        if not occ:
            continue
        exp, strike = occ
        cv_, coi_ = num(r.get("c_Volume")), num(r.get("c_Openinterest"))
        pv_, poi_ = num(r.get("p_Volume")), num(r.get("p_Openinterest"))
        if cv_ or coi_:
            contracts.append({"expiry": exp, "strike": strike, "type": "C",
                               "volume": int(cv_), "oi": int(coi_),
                               "iv": num(r.get("c_IV")), "oi_chg": 0})
        if pv_ or poi_:
            contracts.append({"expiry": exp, "strike": strike, "type": "P",
                               "volume": int(pv_), "oi": int(poi_),
                               "iv": num(r.get("p_IV")), "oi_chg": 0})

    for r in rows:
        cv += num(r.get("c_Volume"))
        pv += num(r.get("p_Volume"))
        coi += num(r.get("c_Openinterest"))
        poi += num(r.get("p_Openinterest"))

    res = {
        "opt_vol": cv + pv,
        "opt_call_vol": cv,
        "opt_put_vol": pv,
        "opt_oi": coi + poi,
        "opt_call_oi": coi,
        "opt_put_oi": poi,
        "opt_near_vol": near_cv + near_pv,
        "opt_near_exp": near or "",
        "opt_expiries": len(expiries),
        "opt_strikes": len(rows),
        "opt_iv": 0.0,   # Nasdaq 链不含 IV，留空
        "_contracts": contracts,
        "_underlying": underlying,
    }
    return res


def us_daily(symbols, workers=8):
    res = {}
    def work(s):
        try:
            r = us_chain(s)
            return s, r
        except Exception as e:
            return s, None
    with ThreadPoolExecutor(workers) as ex:
        for s, r in ex.map(work, symbols):
            if r:
                res[s] = r
    return res


# =========================================================== 快照累积（美股 1 周）
def load_snaps():
    snaps = {}
    if not os.path.exists(SNAP):
        return snaps
    with open(SNAP, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
                snaps.setdefault(o["date"], {})[o["symbol"]] = o
            except Exception:
                continue
    return snaps


def save_snaps(date, market, data):
    """把当日快照追加进 jsonl（同 key 覆盖由 load 时的后写覆盖实现）。"""
    with open(SNAP, "a", encoding="utf-8") as f:
        for sym, d in data.items():
            o = {"date": date, "market": market, "symbol": sym}
            o.update({k: v for k, v in d.items() if k.startswith("opt_")})
            f.write(json.dumps(o, ensure_ascii=False) + "\n")


# =========================================================== 异常打分
def enrich(rows, hist, date, market):
    """
    rows: {code: latest dict}
    hist: {code: [过去 N 日 dict, ...]}  用于算均量与量比
    返回加上衍生指标与异常分的列表
    """
    out = []
    for code, d in rows.items():
        vol = d.get("opt_vol", 0) or 0
        cv = d.get("opt_call_vol", 0) or 0
        pv = d.get("opt_put_vol", 0) or 0
        oi = d.get("opt_oi", 0) or 0

        hv = [h.get("opt_vol", 0) for h in hist.get(code, []) if h.get("opt_vol", 0) > 0]
        avg = sum(hv) / len(hv) if hv else 0

        r = dict(d)
        r["code"] = code
        r["opt_avg5"] = round(avg, 0)
        r["opt_days"] = len(hv)
        r["opt_ratio"] = round(vol / avg, 2) if avg > 0 else 0
        r["opt_cp"] = round(pv / cv, 2) if cv > 0 else (99.0 if pv > 0 else 0)
        r["opt_oi_ratio"] = round(oi / vol, 2) if vol > 0 else 0

        # 量比可信度：周均量来自真实历史（港股）还是自建快照（美股）
        # 美股无历史接口，快照不足 3 天时量比不可信，改用「成交/未平仓」这一当日可自证的活跃度
        r["opt_basis"] = "历史" if len(hv) >= 3 else ("快照%d日" % len(hv) if len(hv) else "无历史")
        r["opt_turnover_oi"] = round(vol / oi, 3) if oi > 0 else 0

        # IV 变化（港股有 IV）
        iv = d.get("opt_iv", 0) or 0
        hiv = [h.get("opt_iv", 0) for h in hist.get(code, []) if h.get("opt_iv", 0) > 0]
        if hiv and iv > 0:
            r["opt_iv_avg"] = round(sum(hiv) / len(hiv), 1)
            r["opt_iv_chg"] = round(iv - r["opt_iv_avg"], 1)
        else:
            r["opt_iv_avg"] = 0
            r["opt_iv_chg"] = 0

        # ---- 异常分（0-100）
        score = 0.0
        tags = []

        ratio = r["opt_ratio"]
        hist_ok = len(hv) >= 3          # 有足够历史才信赖量比
        if hist_ok and vol >= 2000:     # 太小量的量比没有意义
            if ratio >= 3.0:
                score += 45; tags.append("显著放量")
            elif ratio >= 2.0:
                score += 32; tags.append("放量")
            elif ratio >= 1.5:
                score += 18; tags.append("温和放量")
        elif not hist_ok:
            # 无历史时用「当日成交 / 未平仓」判断是否有大量新开仓
            to = r["opt_turnover_oi"]
            if to >= 0.8:
                score += 32; tags.append("单日高换手")
            elif to >= 0.5:
                score += 20; tags.append("换手偏高")
            elif to >= 0.3:
                score += 10; tags.append("换手活跃")

        # 绝对量级（榜内期权成交绝对量）
        if vol >= 50000:
            score += 20; tags.append("成交活跃")
        elif vol >= 20000:
            score += 12; tags.append("成交较大")
        elif vol >= 8000:
            score += 6

        # CP 比极端 → 多空一边倒
        cp = r["opt_cp"]
        if cv > 0 and pv > 0 and vol >= 5000:
            if cp >= 2.0:
                score += 18; tags.append("看跌偏重")
            elif cp >= 1.5:
                score += 10; tags.append("略偏看跌")
            elif cp <= 0.4:
                score += 15; tags.append("看涨偏重")
            elif cp <= 0.6:
                score += 8; tags.append("略偏看涨")

        # IV 异动（港股）
        if r["opt_iv_chg"] >= 6:
            score += 20; tags.append("IV急升")
        elif r["opt_iv_chg"] >= 3:
            score += 10; tags.append("IV上升")

        # 期权/正股 成交比（用正股成交额近似尺度的替代：期权量相对未平仓突发）
        if r["opt_oi_ratio"] >= 1.2:
            score += 12; tags.append("量超持仓")

        r["opt_score"] = round(min(score, 100), 1)
        r["opt_tags"] = "|".join(tags)
        r["opt_flag"] = "异常" if score >= 55 else ("关注" if score >= 30 else "")
        out.append(r)

    out.sort(key=lambda x: (-x["opt_score"], -x["opt_vol"]))
    return out


# =========================================================== 主流程
def hk_latest_available(date, max_back=12):
    """从 date 往前找最近一个真有 HKEX 期权日报的交易日。

    上游数据源的日期与真实报表日期可能错位（例如报告标注 11-30，
    但港交所实际只到 11-27），因此必须逐日回退，并把真实日期记下来。
    """
    d = dt.date.fromisoformat(date) if isinstance(date, str) else date
    for _ in range(max_back):
        if d.weekday() < 5:
            snap = hk_daily(d)
            if snap:
                return d, snap
        d -= dt.timedelta(days=1)
    return None, {}


def run(market, date):
    codes = {}
    names = {}
    pcts = {}
    pool = os.path.join(OUT, f"{market}_{date}_scored.csv")
    if os.path.exists(pool):
        with open(pool, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                codes[r["code"]] = r.get("turnover", 0)
                names[r["code"]] = r.get("name", "")
                try:
                    pcts[r["code"]] = float(r.get("pct") or 0)
                except Exception:
                    pcts[r["code"]] = 0.0
    else:
        raise SystemExit(f"找不到 {pool}，请先跑 market_pipeline.py 与 analyzer.py")

    print(f"[opt] {market} {date} 榜内标的={len(codes)}")

    if market == "hk":
        d0 = dt.date.fromisoformat(date)
        real, latest = hk_latest_available(d0)
        if real is None:
            print("[opt] 找不到任何可用的港交所期权日报，跳过")
            return []
        if real != d0:
            print(f"[opt] 注意：{d0} 报表尚未发布，实际采用 {real} 的期权日报")
        print(f"[opt] {real} 期权标的 {len(latest)}")

        # 回溯 5 个交易日（跳过周末）
        hist = {}
        back = []
        d = real
        while len(back) < 5:
            d -= dt.timedelta(days=1)
            if d.weekday() < 5:
                back.append(d)
        for bd in back:
            snap = hk_daily(bd)
            print(f"[opt]   {bd} 期权标的 {len(snap)}")
            for c, v in snap.items():
                hist.setdefault(c, []).append(v)

        rows = {c: v for c, v in latest.items() if c in codes}
        print(f"[opt] 港股期权标的 {len(latest)} 个，命中榜内 {len(rows)} 个")
        # 港股 1 周均值用真实历史
        for c in rows:
            rows[c]["opt_hist_days"] = len(hist.get(c, []))
            rows[c]["opt_asof"] = real.isoformat()
        enriched = enrich(rows, hist, date, market)

    else:
        syms = list(codes)
        latest = us_daily(syms)
        print(f"[opt] {date} 抓到 {len(latest)}/{len(syms)} 只")

        # 美股：先写入当日快照，再用历史快照算均量
        snaps = load_snaps()
        # 若当日已有旧快照，先剔除避免重复
        save_snaps(date, market, {k: v for k, v in latest.items() if k not in
                                  snaps.get(date, {})})

        snaps = load_snaps()
        hist = {}
        for c in latest:
            for dstr, m in snaps.items():
                if dstr == date:
                    continue
                if c in m:
                    hist.setdefault(c, []).append(m[c])

        rows = dict(latest)
        for c in rows:
            rows[c]["opt_hist_days"] = len(hist.get(c, []))
        enriched = enrich(rows, hist, date, market)

    # 补名称 / 正股成交额 / 正股涨跌
    for r in enriched:
        r["name"] = names.get(r["code"], r.get("opt_name", ""))
        r["stock_turnover"] = codes.get(r["code"], 0)
        r["pct"] = pcts.get(r["code"], 0.0)

    # ---------------- 期权链明细（逐行权价 / 到期日）
    chains = {}
    try:
        if market == "hk":
            chains = hk_chains(real, set(codes), names)
            print(f"[opt] 港股期权链明细 {len(chains)} 只（榜内命中）")
        else:
            for c, r in (latest or {}).items():
                ct = r.get("_contracts")
                if not ct:
                    continue
                name = names.get(c, "")
                ch = chainmod.build_chain(c, name, ct, r.get("_underlying", 0), date)
                if ch:
                    chains[c] = ch
            print(f"[opt] 美股期权链明细 {len(chains)} 只")
    except Exception as e:
        print(f"[opt] 期权链明细失败：{e}", file=sys.stderr)

    # 正股现价（港股从 CLASS 明细里的 CLOSING PRICE 取）
    for c, ch in chains.items():
        row = next((x for x in enriched if x["code"] == c), None)
        if row:
            ch["stock_pct"] = row.get("pct", 0)
            ch["opt_score"] = row.get("opt_score", 0)
            ch["opt_flag"] = row.get("opt_flag", "")
            ch["opt_tags"] = row.get("opt_tags", "")
            ch["opt_ratio"] = row.get("opt_ratio", 0)

    # 落盘
    cols = ["code", "name", "opt_vol", "opt_call_vol", "opt_put_vol",
            "opt_oi", "opt_call_oi", "opt_put_oi", "opt_iv", "opt_iv_avg", "opt_iv_chg",
            "opt_avg5", "opt_days", "opt_hist_days", "opt_ratio", "opt_cp", "opt_oi_ratio",
            "opt_score", "opt_flag", "opt_tags", "stock_turnover", "pct"]
    extra = [k for k in (enriched[0] if enriched else {}) if k not in cols and k.startswith("opt_")]
    cols += extra

    cf = os.path.join(OUT, f"{market}_{date}_options.csv")
    with open(cf, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in enriched:
            w.writerow(r)
    jf = os.path.join(OUT, f"{market}_{date}_options.json")
    json.dump(enriched, open(jf, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    # 期权链落盘（单独文件，避免主 options.json 过大）
    cj = os.path.join(OUT, f"{market}_{date}_chain.json")
    json.dump({"asof": (real.isoformat() if market == "hk" else date),
               "market": market, "chains": chains},
              open(cj, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    flag = [r for r in enriched if r["opt_flag"]]
    print(f"[opt] 输出 {len(enriched)} 行 -> {cf}")
    print(f"[opt] 异常 {sum(1 for r in enriched if r['opt_flag']=='异常')} 只｜"
          f"关注 {sum(1 for r in enriched if r['opt_flag']=='关注')} 只")
    for r in flag[:6]:
        print(f"      {r['code']} {r['name'][:12]:12s} vol={int(r['opt_vol']):>8,d} "
              f"ratio={r['opt_ratio']:>5.2f} cp={r['opt_cp']:>5.2f} score={r['opt_score']:>5.1f} {r['opt_tags']}")
    return enriched


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", default="hk", choices=["hk", "us"])
    ap.add_argument("--date", default=dt.date.today().isoformat())
    a = ap.parse_args()
    run(a.market, a.date)
