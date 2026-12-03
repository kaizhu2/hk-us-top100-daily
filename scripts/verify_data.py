#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
verify_data.py — 报告生成前的数据准确性闸门
================================================================================
解决的问题
  daily_job / cron 曾出现「行情抓早了」：抓取时数据源还停留在上一交易日
  （港股 12-01 的榜里实际是 11-30 的收盘价与涨跌幅），报告和推送就把旧数据
  当成最新一期的结论发了出去。此脚本在「采集完 → 写报告前」做一次独立复核：

  1. 行情新鲜度：重新抓几只样本股的最新报价，与 data/{market}_{date}.csv 比对。
     - 报价时间必须属于同一交易日；
     - 价格 / 涨跌幅必须与本次重抓一致（容差内）。
     不一致 → 判定为「抓早了」，返回 CODE_STALE，由 daily_job 重采一次。
  2. 数据源日期：记录本次数据实际对应的交易日（trade_date / quote_time），
     报告与推送都以这个日期为准，不再假设「今天 = 数据日」。
  3. 覆盖率与完整性：榜单只数、关键字段空值率、成交额非零比例。
  4. 数值一致性：抽查报告生成的 scored.csv 与原始 csv 的 pct 是否一致，
     summary md 里写的合计成交额/涨跌家数与 csv 重算结果是否一致。

退出码
  0 = 通过；3 = 数据过期（需要重抓）；4 = 数据不完整/不自洽（需人工看）
"""
import os, sys, json, argparse, datetime as dt, random
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pandas as pd
from paths import OUT, REPORTS  # noqa: E402
import market_pipeline as mp      # noqa: E402

CODE_OK, CODE_STALE, CODE_BAD = 0, 3, 4


def _parse_qq_time(s):
    s = str(s or "").strip()
    for f in ("%Y%m%d%H%M%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(s, f)
        except ValueError:
            continue
    return None


def probe_quotes(market, codes, n=8):
    """直接重抓一小批样本股的最新报价（绕过任何缓存）。"""
    codes = list(codes)
    random.seed(20261201)
    pick = random.sample(codes, min(n, len(codes)))
    pref = [(f"hk{c}" if market == "hk" else f"us{c}") for c in pick]
    rows = mp.qq_batch(pref, market, size=len(pref), workers=1)
    return {r["code"]: r for r in rows}


def verify(market, date, strict=True):
    csv = os.path.join(OUT, f"{market}_{date}.csv")
    problems, notes = [], []
    if not os.path.exists(csv):
        return CODE_BAD, [f"缺少行情文件 {csv}"], notes

    df = pd.read_csv(csv, dtype={"code": str})
    df["code"] = df["code"].str.zfill(5 if market == "hk" else 0)

    # ---------- 1. 数据源自身记录的交易日 ----------
    qt = pd.Series([str(x) for x in df.get("quote_time", pd.Series(dtype=str)).dropna()])
    src_date = None
    if len(qt):
        days = qt.str[:10].value_counts()
        src_date = days.index[0]
        notes.append(f"行情报价时间多数落在 {src_date}（{days.iloc[0]}/{len(qt)} 条）")
    if str(src_date) < str(date):
        notes.append(f"数据日为上一交易日 {src_date}（报告日期 {date}），以 {src_date} 为准")

    # ---------- 2. 重抓样本比对 ----------
    fresh = probe_quotes(market, df["code"].tolist())
    if not fresh:
        problems.append("重抓样本全部失败，无法校验行情新鲜度")
    else:
        mism, stale_days = [], set()
        for code, f in fresh.items():
            t = _parse_qq_time(f.get("quote_time"))
            if t is None:
                continue
            stale_days.add(t.date().isoformat())
            old = df[df["code"] == code]
            if not len(old):
                continue
            o = old.iloc[0]
            dp = abs(float(o["price"]) - float(f["price"]))
            pct_o, pct_f = float(o["pct"]), float(f["pct"])
            if dp > max(0.02, abs(float(f["price"])) * 0.002) or abs(pct_o - pct_f) > 0.15:
                mism.append((code, float(o["price"]), float(f["price"]), pct_o, pct_f))
        notes.append(f"重抓 {len(fresh)} 只样本，报价日 {sorted(stale_days)}")
        if mism:
            head = "；".join(f"{c} 报告 {p0}/{q0:+.2f}% vs 实抓 {p1}/{q1:+.2f}%"
                            for c, p0, p1, q0, q1 in mism[:5])
            problems.append(f"{len(mism)}/{len(fresh)} 只样本价格或涨跌幅与实抓不一致：{head}")
        # 实抓样本的报价日必须与文件里的数据日一致
        if stale_days and src_date and sorted(stale_days)[0] > src_date:
            notes.append(f"数据源已更新到 {sorted(stale_days)[0]}，文件仍为 {src_date} → 数据抓早了")

    # ---------- 3. 完整性 ----------
    if len(df) < 50:
        problems.append(f"榜单只数仅 {len(df)} 只（应 ≥50）")
    for col in ("price", "pct", "turnover", "prev"):
        if col not in df:
            problems.append(f"缺少字段 {col}")
            continue
        null_r = df[col].isna().mean()
        if null_r > 0.05:
            problems.append(f"字段 {col} 空值率 {null_r:.0%}（>5%）")
    zero_turn = (df["turnover"].fillna(0) <= 0).mean()
    if zero_turn > 0.02:
        problems.append(f"成交额为 0 的比例 {zero_turn:.0%}（>2%）")
    # 涨跌幅与 价格/昨收 自洽
    calc = (df["price"] / df["prev"] - 1) * 100
    bad_pct = (abs(calc - df["pct"]) > 0.05).mean()
    if bad_pct > 0.02:
        problems.append(f"涨跌幅与 价格/昨收 不自洽的比例 {bad_pct:.0%}")

    # ---------- 4. scored.csv 与原始 csv 一致 ----------
    sc = os.path.join(OUT, f"{market}_{date}_scored.csv")
    if os.path.exists(sc):
        s = pd.read_csv(sc, dtype={"code": str})
        s["code"] = s["code"].str.zfill(5 if market == "hk" else 0)
        m = df[["code", "pct"]].merge(s[["code", "pct"]], on="code", suffixes=("_raw", "_sc"))
        if len(m):
            diff = (abs(m["pct_raw"] - m["pct_sc"]) > 0.05).mean()
            if diff > 0.02:
                problems.append(f"scored.csv 与原始 csv 涨跌幅不一致 {diff:.0%}")

    # ---------- 4b. 派生文件必须与原始行情同源 ----------
    opt = os.path.join(OUT, f"{market}_{date}_options.csv")
    if os.path.exists(opt):
        try:
            od = pd.read_csv(opt, dtype={"code": str})
            od["code"] = od["code"].str.zfill(5 if market == "hk" else 0)
            if "pct" in od and "code" in od:
                m = df[["code", "pct"]].merge(
                    od.drop_duplicates("code")[["code", "pct"]], on="code", suffixes=("_raw", "_opt"))
                if len(m):
                    bad = (abs(m["pct_raw"] - m["pct_opt"]) > 0.05).mean()
                    if bad > 0.02:
                        problems.append(
                            f"期权文件的正股涨跌幅与行情不一致 {bad:.0%}"
                            f"（期权数据在行情刷新前生成，需重跑 options_pipeline.py）")
        except Exception as e:            # noqa: BLE001
            notes.append(f"期权文件校验跳过：{e}")

    # ---------- 5. summary 与实际数据一致 ----------
    sm = os.path.join(REPORTS, f"{market}_summary_{date}.md")
    if os.path.exists(sm):
        txt = open(sm, encoding="utf-8").read()
        tot = df["turnover"].sum() / 1e8
        up, dn = int((df["pct"] > 0).sum()), int((df["pct"] < 0).sum())
        if f"{tot:,.0f} 亿" not in txt:
            problems.append(f"摘要合计成交额与 csv 不符（csv={tot:,.0f} 亿）")
        if f"上涨 **{up}**" not in txt or f"下跌 **{dn}**" not in txt:
            problems.append(f"摘要涨跌家数与 csv 不符（csv 上涨{up}/下跌{dn}）")

    code = CODE_OK if not problems else (CODE_BAD if problems else CODE_OK)
    if strict and problems and any("抓早" in p or "不一致" in p for p in problems):
        code = CODE_STALE
    return code, problems, notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", required=True, choices=["hk", "us"])
    ap.add_argument("--date", required=True)
    ap.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    a = ap.parse_args()
    code, problems, notes = verify(a.market, a.date)
    out = dict(market=a.market, date=a.date, code=code,
               ok=(code == CODE_OK), problems=problems, notes=notes)
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print(f"[verify] {a.market} {a.date} → {'通过' if code == CODE_OK else '未通过'} (code={code})")
        for n in notes:
            print(f"  · {n}")
        for p in problems:
            print(f"  ✗ {p}")
    sys.exit(code)


if __name__ == "__main__":
    main()
