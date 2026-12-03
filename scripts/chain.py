#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
chain.py — 期权链（option chain）明细解析
================================================================================
把「按标的汇总」升级为「按行权价 + 到期日」的明细，供报告展示异动的期权行权价与到期日。

两个市场都要产出同一套结构（每个标的一条 chain 摘要 + 若干活跃行权价）：

  {
    "code": "00700",
    "symbol": "TX",
    "underlying": 372.0,            # 正股现价（用于判断虚值/实值）
    "asof": "2026-11-27",
    "expiries": ["2026-11-27", ...],       # 到期日列表（已排序）
    "n_expiries": 8,
    "n_strikes": 96,
    "top_volume": [                  # 成交最活跃的行权价
      {"expiry": "2026-11-27", "dte": 1, "strike": 372.0, "type": "C",
       "volume": 1234, "oi": 5678, "iv": 0.0, "moneyness": "ATM",
       "label": "2026-11-27 372.0 Call"}
    ],
    "call_wall": {"strike": 400.0, "oi": 12345, "label": "..."},   # 最大 call 持仓阻力
    "put_wall":  {"strike": 340.0, "oi": 23456, "label": "..."},   # 最大 put 持仓支撑
    "atm": {"strike": 372.0, "expiry": "2026-11-27"},
    "expiry_vol": [{"expiry": "...", "vol": 123, "oi": 456}],      # 按到期日分布
    "expiry_dist": [{"expiry": "...", "label": "11月27日", "dte": 1, "vol": 123}],
    "pcr": 0.85,                     # put/call 成交比（链内口径）
  }

港股  港交所《STOCK OPTIONS DAILY MARKET REPORT》同一份 HTML 里的 CLASS 明细段
      格式：<到期日> <行权价> <C|P> 开 高 低 结算 结算涨跌 IV% 成交量 未平仓 未平仓变动
      （汇总段与明细段在同一文件，已有的 hk_daily() 只解析了汇总段）

美股  Nasdaq option-chain API，drillDownURL 里含 OCC 符号：
      nvda--261130c00085000  → 标的 NVDA / 到期 26-11-30 / Call / 行权价 85.000
"""
import datetime as dt
import re

# ---------------------------------------------------------------- 港股：明细段
# CLASS <SYMBOL> - <NAME> CLOSING PRICE HK$ 14.650
HK_CLASS_RE = re.compile(r"^CLASS\s+(\S+)\s+-\s+(.*?)\s+CLOSING PRICE\s+HK\$\s*([\d.]+)\s*$", re.I)
# 27NOV26 14.00 C 0.47 0.47 0.47 0.65 +0.48 0 4 0 -9
HK_ROW_RE = re.compile(
    r"^(\d{2}[A-Z]{3}\d{2})\s+([\d.]+)\s+([CP])\s+"
    r"(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+"
    r"(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$"
)
MONTHS = {m: i + 1 for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
     "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}


def hk_exp_date(tok):
    """'27NOV26' -> '2026-11-27'"""
    m = re.fullmatch(r"(\d{2})([A-Z]{3})(\d{2})", tok)
    if not m:
        return None
    dd, mon, yy = m.groups()
    if mon not in MONTHS:
        return None
    return f"20{yy}-{MONTHS[mon]:02d}-{int(dd):02d}"


def _f(x, default=0.0):
    try:
        s = str(x).strip().replace(",", "")
        if s in ("", "--", "N/A", "-"):
            return default
        return float(s)
    except Exception:
        return default


def parse_hk_detail(text):
    """从港交所日报的明文里解析 CLASS 明细段。

    text: 去掉 HTML 标签后的纯文本（保留换行）
    返回 [(symbol, name, underlying, contracts), ...]，
    同一 symbol 的多个 CLASS 块已合并。
    """
    blocks = {}
    order = []
    cur = None
    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        m = HK_CLASS_RE.match(line)
        if m:
            symbol, name, px = m.groups()
            key = symbol.upper()
            if key not in blocks:
                blocks[key] = {"symbol": key, "name": name.strip(),
                               "underlying": _f(px), "contracts": []}
                order.append(key)
            cur = blocks[key]
            continue
        m = HK_ROW_RE.match(line)
        if m and cur is not None:
            (exp_tok, strike, typ, o, hi, lo, settle, chg,
             iv, vol, oi, oi_chg) = m.groups()
            exp = hk_exp_date(exp_tok)
            if not exp:
                continue
            cur["contracts"].append({
                "expiry": exp, "strike": _f(strike), "type": typ,
                "open": _f(o), "high": _f(hi), "low": _f(lo),
                "settle": _f(settle), "chg": _f(chg),
                "iv": _f(iv), "volume": int(_f(vol)), "oi": int(_f(oi)),
                "oi_chg": int(_f(oi_chg)),
            })
    return [blocks[k] for k in order]


# ------------------------------------------------------------ 美股：drillDownURL
# /market-activity/stocks/nvda/option-chain/call-put-options/nvda--261130c00085000
# 注意：这里的 c 是「call-put-options 配对页」的一部分，不代表该行只有 Call；
# 每行同时含 c_* 与 p_* 数据，调用方需拆成两条合约。
US_OCC_RE = re.compile(r"--(\d{6})[cp](\d{8})$", re.I)


def parse_us_occ(url):
    """从 drillDownURL 解析 OCC 符号 -> (expiry, strike_float)

    'nvda--261130c00085000' → ('2026-11-30', 85.0)
    格式：YYMMDD + c + 8 位行权价（×1000）
    """
    if not url:
        return None
    tail = url.rstrip("/").split("/")[-1]
    m = US_OCC_RE.search(tail)
    if not m:
        return None
    ymd, k = m.groups()
    try:
        yy = int(ymd[:2]); mm = int(ymd[2:4]); dd = int(ymd[4:6])
        strike = int(k) / 1000.0
    except Exception:
        return None
    if not (1 <= mm <= 12 and 1 <= dd <= 31):
        return None
    year = 2000 + yy
    return (f"{year:04d}-{mm:02d}-{dd:02d}", strike)


# ---------------------------------------------------------------- 汇总工具
def _moneyness(strike, underlying):
    if not underlying:
        return ""
    r = strike / underlying
    if abs(r - 1) <= 0.03:
        return "ATM"
    return "虚值" if strike > underlying else "实值"


def build_chain(code, name, contracts, underlying, asof, max_top=12):
    """把逐合约明细汇总成 chain 摘要。

    contracts: [{"expiry","strike","type","volume","oi","iv",...}]
    """
    if not contracts:
        return None
    today = dt.date.fromisoformat(asof) if asof else None

    exps = sorted({c["expiry"] for c in contracts})
    strikes = sorted({c["strike"] for c in contracts})

    def dte(e):
        if not today:
            return 0
        try:
            return (dt.date.fromisoformat(e) - today).days
        except Exception:
            return 0

    # 按到期日汇总成交 / 持仓
    ev = {}
    for c in contracts:
        a = ev.setdefault(c["expiry"], {"vol": 0, "oi": 0, "calls": 0, "puts": 0})
        a["vol"] += c.get("volume", 0)
        a["oi"] += c.get("oi", 0)
        if c["type"] == "C":
            a["calls"] += c.get("volume", 0)
        else:
            a["puts"] += c.get("volume", 0)
    expiry_dist = [{"expiry": e, "label": _exp_label(e), "dte": dte(e),
                    "vol": ev[e]["vol"], "oi": ev[e]["oi"],
                    "calls": ev[e]["calls"], "puts": ev[e]["puts"]}
                   for e in exps]
    expiry_dist.sort(key=lambda x: x["dte"])

    # 成交最活跃的合约行权价
    top = sorted(contracts, key=lambda c: -(c.get("volume", 0) * 1000 + c.get("oi", 0) // 100))[:max_top]
    top_rows = []
    for c in top:
        e = c["expiry"]
        top_rows.append({
            "expiry": e, "exp_label": _exp_label(e), "dte": dte(e),
            "strike": c["strike"], "type": c["type"],
            "volume": c.get("volume", 0), "oi": c.get("oi", 0),
            "iv": c.get("iv", 0), "oi_chg": c.get("oi_chg", 0),
            "moneyness": _moneyness(c["strike"], underlying),
            "label": f'{_exp_label(e)} {c["strike"]:g} {c["type"]}',
        })

    # Call / Put 持仓墙（阻力 / 支撑）
    call_oi = {}
    put_oi = {}
    for c in contracts:
        tgt = call_oi if c["type"] == "C" else put_oi
        tgt[c["strike"]] = tgt.get(c["strike"], 0) + c.get("oi", 0)
    cw = max(call_oi.items(), key=lambda kv: kv[1]) if call_oi else None
    pw = max(put_oi.items(), key=lambda kv: kv[1]) if put_oi else None

    # ATM：最接近现价的行权价
    atm = None
    if underlying and strikes:
        s = min(strikes, key=lambda x: abs(x - underlying))
        near_exp = min(exps, key=lambda e: dte(e))
        atm = {"strike": s, "expiry": near_exp, "label": _exp_label(near_exp)}

    cv = sum(c.get("volume", 0) for c in contracts if c["type"] == "C")
    pv = sum(c.get("volume", 0) for c in contracts if c["type"] == "P")

    return {
        "code": code, "name": name,
        "underlying": underlying, "asof": asof,
        "expiries": exps, "n_expiries": len(exps), "n_strikes": len(strikes),
        "top_volume": top_rows,
        "call_wall": ({"strike": cw[0], "oi": cw[1],
                       "label": f'{cw[0]:g} Call', "moneyness": _moneyness(cw[0], underlying)}
                      if cw else None),
        "put_wall": ({"strike": pw[0], "oi": pw[1],
                      "label": f'{pw[0]:g} Put', "moneyness": _moneyness(pw[0], underlying)}
                     if pw else None),
        "atm": atm,
        "expiry_dist": expiry_dist,
        "pcr": round(pv / cv, 2) if cv else (99.0 if pv else 0),
        "chain_vol": cv + pv, "chain_oi": sum(c.get("oi", 0) for c in contracts),
    }


def _exp_label(e):
    """'2026-11-27' -> '11月27日'"""
    try:
        _, m, d = e.split("-")
        return f"{int(m)}月{int(d)}日"
    except Exception:
        return e
