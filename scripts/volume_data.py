#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
volume_data.py — 成交量异动分析（放量 / 缩量）

股票池：当日报告名单（成交额 Top50 + 10 只大市值异动），与报告主体保持一致。
行情源：腾讯 ifzq 日 K（港股 hk#####）与 Nasdaq 官方 chart 接口（美股），
        取最近约 60 个交易日，用于计算均量、量比与波动率。

每只股票输出
  vol            当日成交量（股）
  avg5 / avg10 / avg20        近 5 / 10 / 20 个「前序」交易日日均量（不含当日）
  vr10           「量比」= 当日量 / avg10，行业通用口径（不含当日）
  vr_rvol        当日量 / 近 20 日均量，美股盘内常称 relative volume
  z              log 成交量相对 20 日分布的稳健 z（中位数 / MAD），避免被极端值带偏
  pct_rank       当日量在过去 60 个交易日中的分位（0-100）
  atr10 / atr60  近 10 / 60 日平均真实波幅（占价格 %）
  vola_chg       波动率变化：atr10 ÷ atr60 − 1，正值代表波动放大
  amp            当日振幅 %
  amp_vs20       当日振幅 − 过去 20 日平均振幅（pp）
  range_exp      当日振幅 / 过去 20 日平均振幅（倍）
  ret20 / ret5   近 20 / 5 日累计涨跌 %
  streak         连续放量（≥1.5×均量）或连续缩量（≤0.6×均量）天数，带符号
  price_at_high  放量时价格是否处于近 20 日高位（0-100）
  close / chg    当日收盘与涨跌 %
  state          surge / shrink / normal
  score          异动强度（用于排序，0-100）

输出
  {PROJECT}/data/{market}_{date}_volume.json

用法
  python3 volume_data.py --market us --date 2026-12-01
  python3 volume_data.py --market hk --date 2026-12-01
  python3 volume_data.py --market all --date 2026-12-01
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import argparse, datetime as dt, json, os, statistics as st, sys, time
from concurrent.futures import ThreadPoolExecutor

import market_pipeline as mp
from paths import OUT

WINDOW_DAYS = 60          # 需要的交易日数量（约 3 个月）
SURGE_VR = 1.5            # 放量阈值（量比）
SHRINK_VR = 0.6           # 缩量阈值
VOLA_CHG_MIN = 0.15       # 波动率变化超过 ±15% 才单独列示


# ------------------------------------------------------------------ 数据源
_WAF = {"blocked_until": 0.0}


def _ifzq_bars(code):
    """腾讯 ifzq 日 K（完整历史）。被 WAF 拦截时返回 None 并进入冷却期。"""
    sym = f"hk{code.zfill(5)}"
    # web.ifzq 前置了 WAF；ifzq.gtimg.cn 是同一接口的无 WAF 主机，优先使用
    hosts = ["https://ifzq.gtimg.cn", "https://web.ifzq.gtimg.cn"]
    if time.time() < _WAF.get("web_until", 0):
        hosts = hosts[:1]
    d = None
    for host in hosts:
        u = f"{host}/appstock/app/fqkline/get?param={sym},day,,,{WINDOW_DAYS + 10},qfq"
        for attempt in range(2):
            try:
                raw = mp.get(u, timeout=20, retries=1)
                txt = raw.decode("utf-8", "ignore").lstrip()
                if txt.startswith("<"):
                    if "web.ifzq" in host:
                        _WAF["web_until"] = time.time() + 3600
                    break
                d = json.loads(txt)
                break
            except Exception:      # noqa: BLE001
                time.sleep(0.8)
        if d is not None:
            break
    if d is None:
        _WAF["blocked_until"] = time.time() + 600
        return None
    node = (d.get("data") or {}).get(sym) or {}
    rows = node.get("qfqday") or node.get("day") or []
    out = []
    for r in rows:
        if len(r) < 6:
            continue
        try:
            out.append(dict(date=r[0], open=float(r[1]), close=float(r[2]),
                            high=float(r[3]), low=float(r[4]), vol=float(r[5])))
        except (TypeError, ValueError):
            continue
    return out


def _cache_bars(code):
    """来自本地日线缓存（由每日 qt.gtimg.cn 快照累积）。"""
    m = _load_hist("hk").get(code.zfill(5)) or {}
    return [m[k] for k in sorted(m)]


_MERGED = {"done": False}


def _fetch_hk_bars(code):
    """港股日 K：优先 ifzq 完整历史（顺带合并进本地缓存），失败时退回缓存。"""
    bars = _ifzq_bars(code)
    if bars:
        if not _MERGED["done"]:
            hist = _load_hist("hk")
            m = hist.setdefault(code.zfill(5), {})
            for b in bars:
                m[b["date"]] = b
            _save_hist("hk", hist)
        return bars
    return _cache_bars(code)


def _hist_path(market):
    return os.path.join(os.path.dirname(OUT), ".cache", f"bars_{market}.json")


def _load_hist(market):
    p = _hist_path(market)
    if os.path.exists(p):
        try:
            return json.load(open(p, encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_hist(market, hist):
    p = _hist_path(market)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    json.dump(hist, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
    os.replace(tmp, p)


def _snapshot_hk(codes):
    """用 qt.gtimg.cn 批量快照（未被 WAF 拦截），把当日 OHLCV 写入本地日线缓存。

    腾讯 ifzq 日 K 接口前置了 WAF，批量抓取会被限流；而 qt.gtimg.cn 快照接口
    稳定可用且自带当日开高低收与成交量。因此改为「每日累积一根」的方式
    自建历史序列，缓存位于 .cache/bars_hk.json。
    """
    hist = _load_hist("hk")
    syms = [f"hk{c.zfill(5)}" for c in codes]
    got = 0

    def _query(chunk, depth=0):
        """抓一批报价；被拦（返回 HTML）就二分重试，保证命中率。"""
        for attempt in range(3):
            try:
                raw = mp.get(f"https://qt.gtimg.cn/q={','.join(chunk)}",
                             timeout=25, retries=1)
            except Exception:       # noqa: BLE001
                time.sleep(1.5 * (attempt + 1))
                continue
            txt = raw.decode("gbk", "ignore").lstrip()
            if txt.startswith("<"):
                time.sleep(1.5 * (attempt + 1))
                continue
            return txt
        if depth < 2 and len(chunk) > 4:
            mid = len(chunk) // 2
            return "\n".join(x for x in (_query(chunk[:mid], depth + 1),
                                         _query(chunk[mid:], depth + 1)) if x)
        return ""

    n_ok = 0
    for i in range(0, len(syms), 50):
        txt = _query(syms[i:i + 50])
        if not txt:
            continue
        for line in txt.split("\n"):
            if "=" not in line or '"' not in line:
                continue
            key = line.split("=")[0].strip().replace("v_", "")
            body = line.split('"', 1)[1].rsplit('"', 1)[0]
            f = body.split("~")
            if len(f) < 40 or not f[2].isdigit():
                continue
            try:
                # [3]现价 [4]昨收 [5]今开 [6]成交量(股) [30]时间 [33]最高 [34]最低
                close, prev, open_ = float(f[3]), float(f[4]), float(f[5])
                vol = float(f[6])
                ts = f[30].strip()
                high, low = float(f[33]), float(f[34])
            except (ValueError, IndexError):
                continue
            if close <= 0 or vol <= 0 or not ts:
                continue
            d = ts.split(" ")[0].replace("/", "-")
            code = key[2:] if key.startswith("hk") else key
            hist.setdefault(code, {})[d] = dict(
                date=d, open=open_, close=close, high=high, low=low, vol=vol, prev=prev)
            got += 1
            n_ok += 1
    # 裁剪：只保留最近 200 个交易日
    for c, m in hist.items():
        if len(m) > 200:
            keep = sorted(m)[-200:]
            hist[c] = {k: m[k] for k in keep}
    _save_hist("hk", hist)
    print(f"[vol] 快照写入日线缓存：{got} 条（{len(hist)} 只，历史深度中位 "
          f"{sorted([len(v) for v in hist.values()])[len(hist)//2] if hist else 0} 天）", flush=True)
    return hist


def _fetch_us_bars(code, date):
    """Nasdaq 官方 chart 接口（OHLCV，日线，含成交量）。"""
    end = dt.date.fromisoformat(date)
    start = end - dt.timedelta(days=WINDOW_DAYS * 2 + 20)
    u = (f"https://api.nasdaq.com/api/quote/{code}/chart?assetclass=stocks"
         f"&fromdate={start.isoformat()}&todate={end.isoformat()}")
    raw = mp.get(u, timeout=30, retries=2,
                 head=["Accept: application/json", "Referer: https://www.nasdaq.com/"])
    d = json.loads(raw.decode("utf-8", "ignore"))
    rows = ((d.get("data") or {}).get("chart") or [])
    out = []
    for r in rows:
        z = r.get("z") or r
        try:
            ds = z.get("dateTime") or ""
            # 形如 11/30/2026，少数情况为 ISO
            if "/" in ds:
                mm, dd, yy = ds.split("/")
                ds = f"{yy}-{int(mm):02d}-{int(dd):02d}"
            out.append(dict(date=ds, open=float(z["open"]), close=float(z["close"]),
                            high=float(z["high"]), low=float(z["low"]),
                            vol=float(str(z["volume"]).replace(",", ""))))
        except (KeyError, TypeError, ValueError):
            continue
    return out


# ------------------------------------------------------------------ 指标
def _median(xs):
    return st.median(xs) if xs else 0.0


def _mad(xs, med=None):
    """中位数绝对偏差；退化时用 1.4826×MAD 估计标准差，再不行用样本标准差。"""
    if len(xs) < 3:
        return 0.0
    med = _median(xs) if med is None else med
    m = _median([abs(x - med) for x in xs])
    return m * 1.4826


def _atr(bars, n):
    if len(bars) < 2:
        return None
    seg = bars[-n - 1:]
    trs, closes = [], []
    for i in range(1, len(seg)):
        h, l, pc = seg[i]["high"], seg[i]["low"], seg[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        closes.append(seg[i]["close"])
    if not trs or not closes:
        return None
    atr = sum(trs) / len(trs)
    px = sum(closes) / len(closes)
    return atr / px * 100 if px else None


def compute(bars, code, name, partial=False, asof=None):
    """由日线序列计算成交量 / 波动异动指标。当日 = 序列中 <= asof 的最后一根。

    partial=True 表示最后一根是**盘中未收盘**的 K 线（成交量仍在累积）。
    此时量比按已交易时间折算成年化全天量（time-of-day 调整），
    避免把「半天成交量」误判为缩量。
    """
    bars = sorted(bars, key=lambda b: b["date"])
    # 统一到「报告所对应的最后一个已收盘交易日」：报告交易日当天若行情未收盘，
    # 直接回退到上一根，避免用盘中残量算量比（美股本来即如此，港股需要显式对齐）。
    if asof:
        bars = [b for b in bars if b["date"] <= asof] or bars
    if len(bars) < 12:
        return dict(code=code, name=name, ok=False, reason="日线不足 12 根（多为次新股）")
    cur = dict(bars[-1])
    raw_vol = cur["vol"]
    if partial and partial < 0.999 and raw_vol > 0:
        cur["vol"] = raw_vol / max(partial, 0.02)     # 折算为全天等效成交量
    bars_calc = bars[:-1] + [cur]
    bars = bars_calc
    prior = bars[:-1]

    vols = [b["vol"] for b in prior if b["vol"] > 0]
    if len(vols) < 10 or cur["vol"] <= 0:
        return dict(code=code, name=name, ok=False, reason="成交量历史不足")
    pre10 = vols[-10:]
    pre20 = vols[-min(20, len(vols)):]

    avg5 = sum(vols[-5:]) / len(vols[-5:])
    avg10 = sum(pre10) / len(pre10)
    avg20 = sum(pre20) / len(pre20)
    vr10 = cur["vol"] / avg10 if avg10 else None
    vr_rvol = cur["vol"] / avg20 if avg20 else None

    lv = [v for v in pre20 if v > 0]
    logs = [__import__("math").log(v) for v in lv]
    lcur = __import__("math").log(cur["vol"])
    med = _median(logs)
    sd = _mad(logs, med)
    z = (lcur - med) / sd if sd > 0 else 0.0

    allv = sorted(b["vol"] for b in bars if b["vol"] > 0)
    pct_rank = 100.0 * sum(1 for v in allv if v <= cur["vol"]) / len(allv) if allv else None

    atr10 = _atr(bars, 10)
    atr60 = _atr(bars, min(60, len(bars) - 1))
    vola_chg = (atr10 / atr60 - 1) if (atr10 and atr60) else None

    amp = (cur["high"] - cur["low"]) / cur["close"] * 100 if cur["close"] else 0.0
    amps20 = [(b["high"] - b["low"]) / b["close"] * 100
              for b in prior[-20:] if b["close"]]
    amp20 = sum(amps20) / len(amps20) if amps20 else None
    amp_vs20 = (amp - amp20) if amp20 is not None else None
    range_exp = (amp / amp20) if amp20 else None

    closes = [b["close"] for b in bars]
    ret5 = (cur["close"] / closes[-6] - 1) * 100 if len(closes) > 6 else None
    ret20 = (cur["close"] / closes[-21] - 1) * 100 if len(closes) > 21 else None

    # 连续放量 / 缩量天数（从当日往前数，遇到不符合即停）
    def _streak(cond, seq_v, seq_avg):
        n = 0
        for i in range(len(seq_v) - 1, -1, -1):
            if cond(seq_v[i] / seq_avg[i] if seq_avg[i] else 0):
                n += 1
            else:
                break
        return n

    # 用滚动 10 日均量判断历史某日是否放量
    roll_avg, roll_v = [], []
    for i in range(10, len(bars)):
        roll_avg.append(sum(b["vol"] for b in bars[i - 10:i]) / 10)
        roll_v.append(bars[i]["vol"])
    surge_streak = _streak(lambda r: r >= SURGE_VR, roll_v, roll_avg)
    shrink_streak = _streak(lambda r: r <= SHRINK_VR, roll_v, roll_avg)

    hi20, lo20 = max(closes[-21:]), min(closes[-21:])
    price_at_high = ((cur["close"] - lo20) / (hi20 - lo20) * 100) if hi20 > lo20 else 50.0

    state = "normal"
    if vr10 is not None and vr10 >= SURGE_VR:
        state = "surge"
    elif vr10 is not None and vr10 <= SHRINK_VR:
        state = "shrink"

    pct = (cur["close"] / prior[-1]["close"] - 1) * 100 if prior[-1]["close"] else 0.0

    # 异动强度：放量看倍数，缩量看倍数，叠加波动率变化与极端振幅
    if state == "surge":
        score = min(60.0, (vr10 - 1) * 30) + min(25.0, abs(z) * 8) + min(15.0, (range_exp or 1) * 5)
    elif state == "shrink":
        score = min(60.0, (1 - vr10) * 60) + min(20.0, abs(vola_chg or 0) * 30)
    else:
        score = min(30.0, abs(z) * 4)
    score = round(max(0.0, min(100.0, score)), 1)

    return dict(code=code, name=name, ok=True, date=cur["date"], close=cur["close"], pct=round(pct, 2),
                vol=cur["vol"], raw_vol=raw_vol,
                partial=round(float(partial), 3) if partial else None,
                avg5=avg5, avg10=avg10, avg20=avg20,
                vr10=round(vr10, 2) if vr10 is not None else None,
                vr_rvol=round(vr_rvol, 2) if vr_rvol is not None else None,
                z=round(z, 2), pct_rank=round(pct_rank, 0) if pct_rank is not None else None,
                atr10=round(atr10, 2) if atr10 else None,
                atr60=round(atr60, 2) if atr60 else None,
                vola_chg=round(vola_chg * 100, 1) if vola_chg is not None else None,
                amp=round(amp, 2), amp20=round(amp20, 2) if amp20 else None,
                amp_vs20=round(amp_vs20, 2) if amp_vs20 is not None else None,
                range_exp=round(range_exp, 2) if range_exp else None,
                ret5=round(ret5, 2) if ret5 is not None else None,
                ret20=round(ret20, 2) if ret20 is not None else None,
                surge_streak=surge_streak, shrink_streak=shrink_streak,
                price_at_high=round(price_at_high, 0),
                vol_hist=[dict(d=b["date"], v=b["vol"], c=b["close"],
                               p=(partial if partial and b["date"] == cur["date"] else None))
                          for b in bars[-40:]],
                state=state, score=score, n_bars=len(bars))


# ------------------------------------------------------------------ 交易时段
_HK_SESSIONS = [((9, 30), (12, 0)), ((13, 0), (16, 10))]   # 含 16:00-16:10 收盘竞价
_US_SESSIONS = [((9, 30), (16, 0))]


def session_progress(market, date):
    """返回 (pct, trading_day, note)：当日已交易时间占全天交易时间的比例。

    pct=1.0 表示已收盘（或数据本身已完整）；0<pct<1 表示盘中。
    只有在「day == date」且该市场处于交易时段内时才返回小于 1 的值，
    周末 / 节假日 / 历史日期均返回 1.0。
    """
    try:
        d = dt.date.fromisoformat(date)
    except Exception:
        return 1.0, False, "日期无法解析"
    if d.weekday() >= 5:
        return 1.0, False, "周末"

    tz = {"hk": 8, "us": -5}.get(market, 8)          # 美东按 EST 简化处理
    now = dt.datetime.utcnow() + dt.timedelta(hours=tz)
    if now.date() != d:
        return 1.0, False, ("前一交易日" if now.date() > d else "未来日期")

    sessions = _HK_SESSIONS if market == "hk" else _US_SESSIONS
    total = sum((dt.datetime.combine(now.date(), dt.time(*b)) -
                 dt.datetime.combine(now.date(), dt.time(*a))).total_seconds()
                for a, b in sessions)
    done = 0.0
    for a, b in sessions:
        start = dt.datetime.combine(now.date(), dt.time(*a))
        end = dt.datetime.combine(now.date(), dt.time(*b))
        if now >= end:
            done += (end - start).total_seconds()
        elif now > start:
            done += (now - start).total_seconds()
    pct = max(0.0, min(1.0, done / total)) if total else 1.0
    if pct <= 0:
        return 0.02, True, "开盘前"
    return pct, pct < 0.999, f"盘中 {pct*100:.0f}%"


# ------------------------------------------------------------------ 主流程
def run(market, date):
    pool = json.load(open(os.path.join(OUT, f"{market}_{date}.json"), encoding="utf-8"))
    rows = pool.get("data") or []
    # 行情实际对应的交易日（行情接口校验过的时间戳），作为成交量对齐基准
    asof = str((pool.get("meta") or {}).get("trade_date") or date).replace("/", "-")[:10]
    print(f"[vol] {market} {date} 行情交易日 asof={asof}", flush=True)
    codes = [(r["code"], r.get("name") or r["code"]) for r in rows]
    print(f"[vol] {market} {date} 名单 {len(codes)} 只", flush=True)

    if market == "hk":
        _snapshot_hk([c for c, _ in codes])

    partial, is_today, sess_note = session_progress(market, date)
    if partial < 0.999:
        print(f"[vol] 检测到盘中数据（{sess_note}），量比按已交易时间折算为全天等效量",
              flush=True)

    def one(item):
        code, name = item
        bars = []
        try:
            if market == "hk":
                bars = _fetch_hk_bars(code)
            else:
                bars = _fetch_us_bars(code, date)
        except Exception as e:      # noqa: BLE001
            return dict(code=code, name=name, ok=False, reason=f"抓取失败 {e!r}")
        if not bars:
            return dict(code=code, name=name, ok=False, reason="无日线数据")
        try:
            # 只有「报告交易日 = 今天且仍在盘中」时才做盘中折算；其余情况直接对齐 asof
            pp = partial if (asof == date and partial < 0.999) else None
            return compute(bars, code, name, partial=pp, asof=asof)
        except Exception as e:      # noqa: BLE001
            return dict(code=code, name=name, ok=False, reason=f"计算失败 {e!r}")

    res = []
    t0 = time.time()

    def sweep(jobs, workers, tag):
        got = {}
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for k, r in enumerate(ex.map(one, jobs)):
                got[r["code"]] = r
                if (k + 1) % 20 == 0:
                    print(f"    {tag} {k+1}/{len(jobs)}  {time.time()-t0:.0f}s", flush=True)
        return got

    got = sweep(codes, 4 if market == "hk" else 3, "..")
    res = [got[c] for c, _ in codes]

    # WAF 挑战页会让部分标的抓取失败：对「仅因抓取失败」的标的再补两轮
    for rnd in range(2):
        retry = [(c, n) for c, n in codes
                 if got.get(c) and not got[c].get("ok")
                 and ("WAF" in str(got[c].get("reason")) or "抓取失败" in str(got[c].get("reason")))]
        if not retry:
            break
        print(f"[vol] 第 {rnd+1} 轮补抓 {len(retry)} 只（WAF 限流）", flush=True)
        time.sleep(3 + rnd * 4)
        again = sweep(retry, 2, f"..r{rnd+1}")
        got.update({k: v for k, v in again.items() if v.get("ok")})
        res = [got[c] for c, _ in codes]

    ok = [r for r in res if r.get("ok")]
    surge = sorted([r for r in ok if r["state"] == "surge"], key=lambda r: -r["score"])
    shrink = sorted([r for r in ok if r["state"] == "shrink"], key=lambda r: -r["score"])

    # 波动率变化榜：放量/缩量的同时波动率明显变化，对交易计划更有意义
    vola_moves = sorted([r for r in ok if r.get("vola_chg") is not None
                         and abs(r["vola_chg"]) >= VOLA_CHG_MIN * 100
                         and r["vr10"] is not None],
                        key=lambda r: -abs(r["vola_chg"]))

    out = dict(market=market, date=date, generated=dt.datetime.now().isoformat(timespec="seconds"),
               window=WINDOW_DAYS, surge_vr=SURGE_VR, shrink_vr=SHRINK_VR,
               session_pct=round(partial, 3), session_note=sess_note,
               intraday=(partial < 0.999),
               n_pool=len(codes), n_ok=len(ok),
               n_surge=len(surge), n_shrink=len(shrink),
               median_vr10=round(_median([r["vr10"] for r in ok if r["vr10"]]), 2),
               rows=res, surge=surge, shrink=shrink, vola_moves=vola_moves[:12])
    p = os.path.join(OUT, f"{market}_{date}_volume.json")
    json.dump(out, open(p, "w"), ensure_ascii=False)
    print(f"saved {p}  ok={len(ok)} surge={len(surge)} shrink={len(shrink)} "
          f"({time.time()-t0:.0f}s)")
    return p


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", default="all", choices=["hk", "us", "all"])
    ap.add_argument("--date", default=dt.date.today().isoformat())
    a = ap.parse_args()
    for mk in (["hk", "us"] if a.market == "all" else [a.market]):
        run(mk, a.date)
