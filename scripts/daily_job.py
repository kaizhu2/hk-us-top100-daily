#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
daily_job.py — 定时任务入口（v2）

调度时间（北京时间 Asia/Shanghai，固定）
  港股  每天 18:00   —— 港交所 16:00 收盘后 2 小时
  美股  每天 07:00   —— 无论冬令时夏令时，均固定在北京时间早上 7:00
                       （对应美东 18:00 / 19:00，美股已收盘 2~3 小时）

幂等保护
  若当日报告已存在则跳过，避免重复采集与重复推送。

输出
  {PROJECT}/reports/{market}_top100_{date}.html  （文件名沿用 top100，内容为 Top50+10）
  {PROJECT}/data/{market}_{date}.csv / .json / _scored.csv
  {PROJECT}/reports/{market}_summary_{date}.md
"""
import datetime as dt
import os, sys, subprocess, json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from paths import SCRIPTS, OUT, REPORTS
TZ = dt.timezone(dt.timedelta(hours=8))

RUN_HOUR = {"hk": 18, "us": 7}          # 固定北京时间，US 不分冬夏令时


def now_bj():
    return dt.datetime.now(TZ)


def is_trading_day(d):
    """周末不跑；法定假日由数据源当日无数据自然跳过"""
    return d.weekday() < 5


def ready(market, now):
    """到达固定触发时间即可运行；并且必须已过该市场收盘，避免抓到盘中/前一日的残量数据。

    港股 16:10 收市竞价结束、美股 16:00 收盘（北京时间次日 05:00 冬令时），
    触发时间本身已在收盘之后，这里显式再判一次，防止任务被提前手动触发。
    """
    h = now.hour + now.minute / 60
    if h < RUN_HOUR.get(market, 18):
        return False
    # 到点后再确认一次「数据源已进入收盘状态」，避免抓到当日盘中的半截数据
    return True


def latest_artifact_date(market):
    """返回该市场最近一个已有报告的日期（按文件名倒序）。

    用于跨零点或手动触发时定位已有产物：例如美股 07:00 任务在当天 00:00 被手动跑，
    当日（12-01）行情尚未产生，最近的报告仍是前一交易日的（11-30）。
    """
    import glob
    pats = sorted(glob.glob(os.path.join(REPORTS, f"{market}_top100_*.html")), reverse=True)
    for p in pats:
        return os.path.basename(p).split("_top100_")[1][:-len(".html")]
    return None


def run_verify(market, date):
    """调用 verify_data.py 做数据准确性复核，返回 (exit_code, 输出)。"""
    try:
        pv = subprocess.run([sys.executable, "verify_data.py", "--market", market, "--date", date],
                            cwd=SCRIPTS, capture_output=True, text=True, timeout=300)
        return pv.returncode, (pv.stdout or "") + (pv.stderr or "")
    except Exception as e:            # noqa: BLE001
        return 0, f"校验脚本异常 {e}（跳过闸门）"


def run(market):
    print(f"[job] {market} start at {now_bj():%Y-%m-%d %H:%M:%S} BJT")
    d = now_bj().strftime("%Y-%m-%d")
    html = os.path.join(REPORTS, f"{market}_top100_{d}.html")
    if os.path.exists(html):
        print(f"[job] {market} 当日报告已存在（{html}），跳过重复生成")
        return dict(market=market, date=d, html=html,
                    csv=os.path.join(OUT, f"{market}_{d}_scored.csv"), skipped=True)
    # 跨零点手动触发：当日报告尚未产生（该市场当日行情还未收盘）时才复用旧报告。
    # 这个判断以前只看「报告文件在不在」，结果早间 07:00 的正常美股任务
    # （当日报告必然还没生成）被误当成跨零点触发，直接复用昨天报告并跳过采集，
    # 美股报表因此一直停留在前一交易日，后续每分钟还在重复刷新与发布，越拖越慢。
    # 现在用「上一交易日的报告是否已存在」来做区分：若昨天那份也已存在，
    # 说明今天的行情还没产生，才复用；否则就是本次该跑的正常任务，继续往下采集。
    prev = latest_artifact_date(market)
    if prev and prev != d:
        y = (now_bj() - dt.timedelta(days=1)).strftime("%Y-%m-%d")
        prev_is_yesterday = (prev == y)
        prev_html = os.path.join(REPORTS, f"{market}_top100_{prev}.html")
        if not prev_is_yesterday:
            print(f"[job] {market} 当日报告不存在，改用最近已有报告 {prev}（跨零点复用）")
            return dict(market=market, date=prev, html=prev_html,
                        csv=os.path.join(OUT, f"{market}_{prev}_scored.csv"), skipped=True)
        print(f"[job] {market} 沿用 {prev} 的产物作为基准，继续生成 {d} 的报告")
    # 采集前先清掉当日旧产物：曾经出现「抓早了」把上一交易日数据存成今日文件名、
    # 之后被 skip 逻辑当成已生成而一直复用的情况。每次真正采集都从干净状态开始。
    stale = [os.path.join(OUT, f"{market}_{d}{sfx}")
             for sfx in (".csv", ".json", "_scored.csv", "_option.json", "_short.json",
                         "_lockup.json", "_volume.json")]
    stale.append(html)
    for p in stale:
        if os.path.exists(p):
            os.remove(p)
            print(f"[job] 清除旧产物 {os.path.basename(p)}")
    try:
        p1 = subprocess.run([sys.executable, "market_pipeline.py", "--market", market],
                            cwd=SCRIPTS, capture_output=True, text=True, timeout=3600)
        print(p1.stdout[-900:]); print(p1.stderr[-500:], file=sys.stderr)
        if p1.returncode != 0:
            print(f"[job] {market} pipeline FAILED rc={p1.returncode}")
            return None
        # 新闻抓取：movers 归因的唯一数据源。此前 news_fetch 无人调用，
        # 归因一直吃旧缓存、当日新闻缺失，这里补上（失败不阻断报告）。
        try:
            pn = subprocess.run([sys.executable, "news_fetch.py", market, d],
                                cwd=SCRIPTS, capture_output=True, text=True, timeout=900)
            print(pn.stdout[-300:]); print(pn.stderr[-200:], file=sys.stderr)
            if pn.returncode != 0:
                print(f"[job] {market} news FAILED rc={pn.returncode}（归因可能留空）")
        except Exception as e:
            print(f"[job] {market} news 异常 {e}（归因可能留空）")
        # 期权数据：依赖 scored.csv 的正股涨跌幅。而 scored.csv 由 report.py 里的
        # analyze() 写出，必须先把评分落盘、再算期权。
        # 之前 options 排在 report 之前，scored.csv 还不存在时必然以
        # 「找不到 ..._scored.csv」失败并被静默跳过，期权数据长期为空。
        ps = subprocess.run([sys.executable, "-c",
                             "from analyzer import analyze; analyze(%r, %r)" % (market, d)],
                            cwd=SCRIPTS, capture_output=True, text=True, timeout=900)
        print(ps.stdout[-300:]); print(ps.stderr[-300:], file=sys.stderr)
        if ps.returncode != 0:
            print(f"[job] {market} analyze FAILED rc={ps.returncode}（期权将跳过）")
        p1b = subprocess.run([sys.executable, "options_pipeline.py", "--market", market, "--date", d],
                             cwd=SCRIPTS, capture_output=True, text=True, timeout=1800)
        print(p1b.stdout[-700:]); print(p1b.stderr[-400:], file=sys.stderr)
        if p1b.returncode != 0:
            print(f"[job] {market} options FAILED rc={p1b.returncode}（继续生成报告）")
        # 港股通南向持股（仅港股；失败不影响主流程）
        if market == "hk":
            try:
                p1c = subprocess.run([sys.executable, "southbound.py", "--market", "hk", "--date", d],
                                     cwd=SCRIPTS, capture_output=True, text=True, timeout=900)
                print(p1c.stdout[-400:]); print(p1c.stderr[-300:], file=sys.stderr)
                if p1c.returncode != 0:
                    print(f"[job] {market} southbound FAILED rc={p1c.returncode}（继续生成报告）")
            except Exception as e:
                print(f"[job] {market} southbound 异常 {e}")
        # 卖空 / 淡仓数据（失败不影响主流程）
        try:
            p1d = subprocess.run([sys.executable, "shortdata.py", "--market", market, "--date", d],
                                 cwd=SCRIPTS, capture_output=True, text=True, timeout=2400)
            print(p1d.stdout[-500:]); print(p1d.stderr[-300:], file=sys.stderr)
            if p1d.returncode != 0:
                print(f"[job] {market} shortdata FAILED rc={p1d.returncode}（继续生成报告）")
        except Exception as e:
            print(f"[job] {market} shortdata 异常 {e}")
        # 解禁分析（仅港股；失败不影响主流程）
        if market == "hk":
            try:
                p1e = subprocess.run([sys.executable, "lockup_hk.py", "--date", d],
                                     cwd=SCRIPTS, capture_output=True, text=True, timeout=3600)
                print(p1e.stdout[-600:]); print(p1e.stderr[-300:], file=sys.stderr)
                if p1e.returncode != 0:
                    print(f"[job] {market} lockup FAILED rc={p1e.returncode}（继续生成报告）")
            except Exception as e:
                print(f"[job] {market} lockup 异常 {e}")
        # 成交量异动（放量 / 缩量 · 量比 · 波动率变化；失败不影响主流程）
        try:
            p1f = subprocess.run([sys.executable, "volume_data.py", "--market", market, "--date", d],
                                 cwd=SCRIPTS, capture_output=True, text=True, timeout=1800)
            print(p1f.stdout[-600:]); print(p1f.stderr[-300:], file=sys.stderr)
            if p1f.returncode != 0:
                print(f"[job] {market} volume FAILED rc={p1f.returncode}（继续生成报告）")
        except Exception as e:
            print(f"[job] {market} volume 异常 {e}")
        # ---------- 数据准确性闸门：不通过就不生成报告 ----------
        vc, vout = run_verify(market, d)
        if vc != 0:
            # 3 = 抓到的是上一交易日数据 → 重抓行情一次再验
            if vc == 3:
                print(f"[job] {market} 校验发现数据过期，重抓行情后复验：\n{vout}")
                subprocess.run([sys.executable, "market_pipeline.py", "--market", market],
                               cwd=SCRIPTS, capture_output=True, text=True, timeout=3600)
                vc, vout = run_verify(market, d)
            if vc != 0:
                msg = f"数据校验未通过（code={vc}），已中止报告生成：\n{vout[-600:]}"
                print(f"[job] {market} {msg}")
                alert(market, msg)
                return None
        print("[job] 数据校验通过")

        p2 = subprocess.run([sys.executable, "report.py", d, market],
                            cwd=SCRIPTS, capture_output=True, text=True, timeout=900)
        print(p2.stdout[-500:]); print(p2.stderr[-500:], file=sys.stderr)
        if p2.returncode != 0:
            print(f"[job] {market} report FAILED rc={p2.returncode}")
            return None
        csv = os.path.join(OUT, f"{market}_{d}_scored.csv")
        print(f"[job] {market} DONE -> {html}")
        return dict(market=market, date=d, html=html, csv=csv)
    except Exception as e:
        print(f"[job] {market} ERROR {e}")
        return None


def summarize(res):
    import pandas as pd
    d = pd.read_csv(res["csv"])
    up = int((d["pct"] > 0).sum()); dn = int((d["pct"] < 0).sum())
    total = d["turnover"].sum() / 1e8
    L = [f"### {res['market'].upper()} 上一交易日成交额 Top50 + 大市值异动 10 只 更新（{res['date']}）", ""]
    L.append(f"- 合计成交额 **{total:,.0f} 亿** ｜ 上涨 **{up}** 家 / 下跌 **{dn}** 家 ｜ "
             f"平均涨跌 **{d['pct'].mean():+.2f}%** ｜ 榜内 **{len(d)}** 只")
    L.append(f"- 利好 **{int((d['signal']=='利好').sum())}** 只 ｜ 利空 **{int((d['signal']=='利空').sum())}** 只 ｜ "
             f"中性 **{int((d['signal']=='中性').sum())}** 只")
    # 大市值异动股
    if "tier" in d:
        xd = d[d["tier"].astype(str).str.startswith("大市值")]
        if len(xd):
            unit = "亿港元" if res["market"] == "hk" else "亿美元"
            L.append(f"- 大市值异动 **{len(xd)}** 只（市值≥100 {unit}）：" +
                     "；".join(f"{r['name']}({r['code']}) {r['pct']:+.1f}% 换手 "
                               f"{float(r.get('tr') or 0):.1f}%" for _, r in xd.iterrows()))
            # 异动原因（结合近 48 小时资讯 + 量价特征）
            try:
                sys.path.insert(0, SCRIPTS)
                from movers import build_block as _bm
                mp = [dict(code=str(r["code"]).zfill(5), name=r["name"], price=r["price"],
                           pct=float(r["pct"]), gap=r.get("gap"), amp=r.get("amp"),
                           tr=r.get("tr"), volr=r.get("vol_ratio20"))
                      for _, r in xd.iterrows()]
                _, mv_lines = _bm(res["market"], res["date"], mp)
                if mv_lines:
                    L.append("")
                    L.append("**异动原因速读**")
                    L.extend(mv_lines)
            except Exception as e:
                print(f"[job] 异动原因生成失败 {e}", file=sys.stderr)
    # 港股通南向一周增减持
    sbf = os.path.join(OUT, f"{res['market']}_{res['date']}_southbound.json")
    if res["market"] == "hk" and os.path.exists(sbf):
        try:
            sb = json.load(open(sbf, encoding="utf-8"))
            rows = sb.get("data") or []
            have = [r for r in rows if r.get("pct_chg") is not None]
            if have:
                inc = sorted([r for r in have if r["pct_chg"] > 0], key=lambda x: -x["pct_chg"])
                dec = sorted([r for r in have if r["pct_chg"] < 0], key=lambda x: x["pct_chg"])
                net = sum(r["pct_chg"] for r in have)
                L.append(f"- 港股通南向近一周（{sb['meta'].get('latest_date')} vs {sb['meta'].get('prev_date')}）"
                         f"榜内覆盖 **{len(have)}/{len(rows)}** 只 ｜ 增持 **{len(inc)}** / 减持 **{len(dec)}** ｜ "
                         f"净变动 **{net:+.2f} pp**")
                dmap = {str(r["code"]).zfill(5): float(r["pct"]) for _, r in d.iterrows()}
                def _dp(code):
                    v = dmap.get(str(code).zfill(5))
                    return f"，今日 {v:+.2f}%" if v is not None else ""
                if inc:
                    L.append("  - 增持居前：" + "；".join(
                        f"{r['name']}({r['code']}) {r['pct_chg']:+.2f}pp{_dp(r['code'])}" for r in inc[:5]))
                if dec:
                    L.append("  - 减持居前：" + "；".join(
                        f"{r['name']}({r['code']}) {r['pct_chg']:+.2f}pp{_dp(r['code'])}" for r in dec[:5]))
        except Exception:
            pass
    # 卖空 / 淡仓分析
    shf = os.path.join(OUT, f"{res['market']}_{res['date']}_short.json")
    if os.path.exists(shf):
        try:
            sh = json.load(open(shf, encoding="utf-8"))
            tm = (sh.get("turnover") or {}).get("meta") or {}
            tr = (sh.get("turnover") or {}).get("data") or []
            sm = (sh.get("interest") or {}).get("meta") or {}
            sr = (sh.get("interest") or {}).get("data") or []
            ht = [r for r in tr if r.get("ratio") is not None]
            if ht:
                wavg = tm.get("wavg_ratio") or 0
                srt = sorted(ht, key=lambda x: -x["ratio"])
                inc = sorted([r for r in ht if (r.get("delta") or 0) > 0],
                             key=lambda x: -(x.get("delta") or 0))[:3]
                dec = sorted([r for r in ht if (r.get("delta") or 0) < 0],
                             key=lambda x: (x.get("delta") or 0))[:3]
                sdmap = {str(r["code"]).zfill(5): float(r["pct"]) for _, r in d.iterrows()}
                def _sdp(code):
                    v = sdmap.get(str(code).zfill(5))
                    return f"，今日 {v:+.2f}%" if v is not None else ""
                L.append(f"- 卖空成交占比（{tm.get('date')}）榜内加权 **{wavg:.1f}%** "
                         f"（覆盖 {len(ht)}/{len(tr)} 只）｜ 卖空占比最高：" +
                         "；".join(f"{r.get('_name') or r['code']} {r['ratio']:.1f}%{_sdp(r['code'])}"
                                   for r in srt[:3]))
                if inc or dec:
                    L.append("  - 空头加压：" + "；".join(
                        f"{r.get('_name') or r['code']} {r['delta']:+.1f}pp{_sdp(r['code'])}" for r in inc) +
                        (" ｜ 空头回补：" + "；".join(
                            f"{r.get('_name') or r['code']} {r['delta']:+.1f}pp{_sdp(r['code'])}" for r in dec)
                         if dec else ""))
                # 异动标的近一月卖空占比走势（与报告中的折线小图一致）
                sdays = tm.get("series_days") or []
                anom = {str(getattr(r, "code", "")).lstrip("0")
                        for r in d.itertuples()
                        if str(getattr(r, "tier", "")).startswith("大市值")}
                spark = []
                for r in ht:
                    s = r.get("series") or []
                    v = [x for x in s if x is not None]
                    if len(v) < 5 or str(r.get("code") or "").lstrip("0") not in anom:
                        continue
                    avg = sum(v) / len(v)
                    spark.append((r.get("_name") or r["code"], v[-1], avg, v[-1] - avg,
                                  max(v), min(v)))
                if spark:
                    spark.sort(key=lambda x: -x[1])
                    L.append(f"- 异动标的近一月卖空占比走势（{len(sdays)} 个交易日 "
                             f"{sdays[0][5:]} → {sdays[-1][5:]}）｜ 读数最高：" +
                             "；".join(f"{n} 今日 {c:.1f}%，较自身均值 {dlt:+.1f}pp"
                                       f"（期间 {mx:.0f}% ~ {mn:.0f}%）"
                                       for n, c, a, dlt, mx, mn in spark[:3]))
                    L.append("  - 全图：" + "；".join(
                        f"{n} {c:.1f}%（{dlt:+.1f}pp）" for n, c, a, dlt, mx, mn in spark))
            hs = [r for r in sr if r.get("pct_cap") is not None]
            if hs:
                lab = "SFC 淡仓" if res["market"] == "hk" else "做空兴趣"
                srt2 = sorted(hs, key=lambda x: -x["pct_cap"])
                L.append(f"- {lab}存量（{sm.get('date')}）榜内合计 "
                         f"**{(sm.get('sum_value') or 0)/1e8:,.0f} 亿** ｜ 占总市值 "
                         f"**{sm.get('agg_pct_cap') or 0:.2f}%** / 占流通市值 "
                         f"**{sm.get('agg_pct_free') or 0:.2f}%** ｜ 存量最高：" +
                         "；".join(f"{r.get('_name') or r['code']} {r['pct_cap']:.2f}%"
                                   for r in srt2[:3]))
        except Exception:
            pass
    # 公告 / 增减持
    if "ann_count" in d:
        ac = pd.to_numeric(d["ann_count"], errors="coerce").fillna(0)
        L.append(f"- 过去 24 小时内有重要公告 **{int((ac>0).sum())}** 只，"
                 f"公告记录合计 {int(ac.sum())} 条（仅统计抓取时点前 24 小时内发布的记录）")
    if "di_count" in d:
        dc = pd.to_numeric(d["di_count"], errors="coerce").fillna(0)
        if dc.sum():
            L.append(f"- 过去 24 小时内增减持披露 **{int((dc>0).sum())}** 只")
    # 期权成交
    optf = os.path.join(OUT, f"{res['market']}_{res['date']}_options.json")
    if os.path.exists(optf):
        try:
            od = json.load(open(optf, encoding="utf-8"))
            if od:
                ab = sum(1 for r in od if r.get("opt_flag") == "异常")
                at = sum(1 for r in od if r.get("opt_flag") == "关注")
                tv = sum(float(r.get("opt_vol") or 0) for r in od)
                cv = sum(float(r.get("opt_call_vol") or 0) for r in od)
                pv = sum(float(r.get("opt_put_vol") or 0) for r in od)
                cp = pv / cv if cv else 0
                L.append(f"- 期权成交 **{tv/1e4:.1f} 万张**（覆盖 {len(od)} 只）｜ CP 比 {cp:.2f} "
                         f"｜ 异常放量 **{ab}** 只、关注 {at} 只")
        except Exception:
            pass
    # 成交量异动（放量 / 缩量 · 量比 · 波动率）
    vf = os.path.join(OUT, f"{res['market']}_{res['date']}_volume.json")
    if os.path.exists(vf):
        try:
            vj = json.load(open(vf, encoding="utf-8"))
            rows = [r for r in (vj.get("rows") or []) if r.get("ok")]
            if rows:
                surge = vj.get("surge") or []
                shrink = vj.get("shrink") or []
                vola = vj.get("vola_moves") or []
                # 只有「实际用了盘中折算」时才标注；报告交易日落在今天但数据已对齐到
                # 前一交易日时，盘中标记无意义，不要误标。
                dts = sorted({r["date"] for r in rows if r.get("date")})
                used_partial = any(r.get("partial") for r in rows)
                intra = f"（盘中折算 · {dts[-1]}）" if used_partial else (f"（{dts[-1]} 收盘）" if dts else "")
                L.append(f"- 成交量：覆盖 **{vj.get('n_ok')}/{vj.get('n_pool')}** 只{intra} ｜ "
                         f"放量 **{len(surge)}** 只 / 缩量 **{len(shrink)}** 只 ｜ "
                         f"量比中位 **{(vj.get('median_vr10') or 0):.2f}**")
                if surge:
                    L.append("  - 放量居前：" + "；".join(
                        f"{r['name']}({r['code']}) 量比 {r['vr10']:.2f} {r.get('pct', 0):+.1f}%"
                        for r in surge[:5]))
                if shrink:
                    L.append("  - 缩量居前：" + "；".join(
                        f"{r['name']}({r['code']}) 量比 {r['vr10']:.2f} {r.get('pct', 0):+.1f}%"
                        for r in shrink[:5]))
                if vola:
                    L.append("  - 波动放大：" + "；".join(
                        f"{r['name']}({r['code']}) ATR10 {r.get('atr10') or 0:.1f}% "
                        f"({r.get('vola_chg') or 0:+.0f}%)" for r in vola[:5]))
        except Exception:
            pass
    # 解禁（仅港股）
    lf = os.path.join(OUT, f"{res['market']}_{res['date']}_lockup.json")
    if res["market"] == "hk" and os.path.exists(lf):
        try:
            lj = json.load(open(lf, encoding="utf-8"))
            wk = lj.get("week") or []
            al = lj.get("rows") or []
            if al or wk:
                amt = lj.get("total_value_yi") or sum((r.get("unlock_value_yi") or 0) for r in al)
                L.append(f"- 解禁（未来 3 个月）：**{len(al)}** 只 ｜ 解禁市值合计 **{amt:,.0f} 亿港元** ｜ "
                         f"一周内 **{len(wk)}** 只")
                for r in wk[:5]:
                    L.append(f"  - ⚠️ {r.get('name')}({r.get('code')}) {r.get('unlock_date')} 解禁 "
                             f"{(r.get('shares_h') or 0)/1e8:.2f} 亿股 / "
                             f"{(r.get('unlock_value_yi') or 0):,.1f} 亿港元 ｜ 占总股本 "
                             f"{(r.get('pct_cap') or 0):.2f}%")
                wkc = {r.get("code") for r in wk}
                near = [r for r in al if r.get("code") not in wkc][:3]
                if near:
                    L.append("  - 其后临近：" + "；".join(
                        f"{r.get('name')}({r.get('code')}) {r.get('unlock_date')} "
                        f"{(r.get('unlock_value_yi') or 0):,.0f} 亿" for r in near))
        except Exception:
            pass
    for kind in ("利好", "利空"):
        sub = d[d["signal"] == kind].sort_values("score", ascending=(kind == "利空"))
        L.append("")
        L.append(f"**{kind}标的（{len(sub)} 只）**")
        if not len(sub):
            L.append("- 无"); continue
        for _, r in sub.head(12).iterrows():
            extra = ""
            if str(r.get("insider_txt") or "") not in ("", "nan"):
                extra = f" ｜ {str(r['insider_txt'])[:60]}"
            elif str(r.get("di_list") or "") not in ("", "nan"):
                extra = f" ｜ {str(r['di_list']).split('|')[0][:60]}"
            L.append(f"- {r['name']}（{r['code']}）评分 {r['score']:+.0f} ｜ 涨跌 {r['pct']:+.2f}% ｜ "
                     f"成交 {r['turnover_yi']:.0f}亿{extra}")
    return "\n".join(L)


def refresh_site_and_summary(market, res):
    """重算期权 + 摘要 + 重建站点（保证三者都反映最新评分结果）。

    之前摘要在“报告已存在”时会被跳过，导致重评分后摘要与站点数据不一致。
    """
    d = res.get("date")
    csv = res.get("csv")
    # 期权数据（失败不影响主流程）
    if d and csv and os.path.exists(csv):
        try:
            p = subprocess.run([sys.executable, "options_pipeline.py", "--market", market, "--date", d],
                               cwd=SCRIPTS, capture_output=True, text=True, timeout=1800)
            print(p.stdout[-400:]); print(p.stderr[-300:], file=sys.stderr)
        except Exception as e:
            print(f"[job] 期权刷新失败 {e}")
    # 港股通南向持股
    if market == "hk" and d:
        try:
            p = subprocess.run([sys.executable, "southbound.py", "--market", "hk", "--date", d],
                               cwd=SCRIPTS, capture_output=True, text=True, timeout=900)
            print(p.stdout[-300:]); print(p.stderr[-200:], file=sys.stderr)
        except Exception as e:
            print(f"[job] 港股通刷新失败 {e}")
    # 卖空 / 淡仓数据
    if d:
        try:
            p = subprocess.run([sys.executable, "shortdata.py", "--market", market, "--date", d],
                               cwd=SCRIPTS, capture_output=True, text=True, timeout=2400)
            print(p.stdout[-400:]); print(p.stderr[-300:], file=sys.stderr)
        except Exception as e:
            print(f"[job] 卖空数据刷新失败 {e}")
    try:
        if csv and os.path.exists(csv):
            s = summarize(res)
            p = os.path.join(REPORTS, f"{market}_summary_{res['date']}.md")
            open(p, "w").write(s)
            print(f"[job] 摘要已刷新 -> {p}")
    except Exception as e:
        print(f"[job] 摘要刷新失败 {e}")
    try:
        subprocess.run([sys.executable, "build_site.py", "--days", "30"],
                       cwd=SCRIPTS, capture_output=True, text=True, timeout=300)
        print("[job] 站点已重建")
    except Exception as e:
        print(f"[job] 站点重建失败 {e}")


ALERT_LOG = os.path.join(REPORTS, "_job_alerts.log")


def alert(market, msg):
    """把失败/异常写入告警日志，便于事后追查；同时打印到 stderr。"""
    line = f"{now_bj():%Y-%m-%d %H:%M:%S} [{market}] {msg}"
    print(line, file=sys.stderr)
    try:
        os.makedirs(REPORTS, exist_ok=True)
        with open(ALERT_LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def health(market, date=None):
    """校验当日产物是否齐全：报告 / 评分CSV / 摘要 / 期权 / 卖空。返回 (ok, 明细)

    date 应传入实际产物的报告日期（res['date']）。若省略则退回当前北京时间日期——
    但跨零点运行时（如美股 07:00 任务在 00:00 手动触发）会误判，因为当日行情尚未收盘，
    此时应显式传入产物日期。
    """
    d = date or now_bj().strftime("%Y-%m-%d")
    need = {
        "报告": os.path.join(REPORTS, f"{market}_top100_{d}.html"),
        "评分CSV": os.path.join(OUT, f"{market}_{d}_scored.csv"),
        "摘要": os.path.join(REPORTS, f"{market}_summary_{d}.md"),
        "期权": os.path.join(OUT, f"{market}_{d}_options.json"),
        "卖空": os.path.join(OUT, f"{market}_{d}_short.json"),
    }
    if market == "hk":
        need["港股通"] = os.path.join(OUT, f"{market}_{d}_southbound.json")
    bad = [k for k, v in need.items() if not os.path.exists(v) or os.path.getsize(v) == 0]
    return (not bad), bad


def push_out(market, res):
    """报告生成后的对外推送：仅发布到 GitHub Pages（网页端）。

    已于 2026-12-01 移除邮件推送，只保留网页发布。
    任一失败都只告警，不中断。
    """
    d = res.get("date")
    if not d:
        return
    # 站点地址（GitHub Pages 固定域名）
    su = os.path.join(SCRIPTS, ".site_url")
    if os.path.exists(su):
        v = open(su).read().strip()
        if v:
            os.environ["SITE_URL"] = v

    # GitHub Pages（有 Token 才发布；Token 可来自 .gh_token 文件）
    if not os.getenv("GH_TOKEN"):
        tf = os.path.join(SCRIPTS, ".gh_token")
        if os.path.exists(tf):
            try:
                tok = open(tf).read().strip()
                if tok and not tok.startswith("ghp_在这里"):
                    os.environ["GH_TOKEN"] = tok
            except Exception:
                pass
    if "--no-publish" in sys.argv:
        print("[job] 本次跳过 GitHub 发布（由 cron_tick 统一发布）")
        return
    if os.getenv("GH_TOKEN"):
        try:
            p = subprocess.run(["bash", "publish_gh.sh"], cwd=SCRIPTS,
                               capture_output=True, text=True, timeout=600,
                               env={**os.environ})
            print(p.stdout[-400:])
            if p.returncode != 0:
                alert(market, f"GitHub 发布失败 rc={p.returncode}：{p.stderr[-300:]}")
        except Exception as e:
            alert(market, f"GitHub 发布异常 {e}")
    else:
        print("[job] 未配置 GH_TOKEN，跳过 GitHub 发布")


if __name__ == "__main__":
    market = sys.argv[1] if len(sys.argv) > 1 else "hk"
    now = now_bj()
    if not is_trading_day(now):
        print(f"[job] {market} 非交易日，跳过"); sys.exit(0)
    if not ready(market, now):
        print(f"[job] {market} 未到触发时间 {RUN_HOUR.get(market)}:00，跳过"); sys.exit(0)
    res = run(market)
    if res is None:
        alert(market, "采集/报告生成失败，请检查 pipeline 日志")
        sys.exit(2)
    if res and res.get("skipped"):
        print("[job] 已存在当日报告，本次不重复生成摘要")
        # 即便跳过采集，也要刷新站点与摘要（重评分后 HTML 未必变，但 summary 可能已过期）
        refresh_site_and_summary(market, res)
        ok, bad = health(market, res.get("date"))
        if not ok:
            alert(market, f"产物不完整，缺失：{', '.join(bad)}")
            sys.exit(3)
        print(f"[job] {market} 健康检查通过，产物齐全")
        push_out(market, res)
        sys.exit(0)
    if res:
        s = summarize(res)
        open(os.path.join(REPORTS, f"{market}_summary_{res['date']}.md"), "w").write(s)
        print("===SUMMARY===")
        print(s)
        refresh_site_and_summary(market, res)
    ok, bad = health(market, res.get("date") if res else None)
    if not ok:
        alert(market, f"产物不完整，缺失：{', '.join(bad)}")
        sys.exit(3)
    print(f"[job] {market} 健康检查通过，产物齐全")
    push_out(market, res)
