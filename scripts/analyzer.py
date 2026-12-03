#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
analyzer.py — 多因子打分 + 利好/利空归因（v3）

评分维度（每项标准化到 -100..+100 后加权）
  1. price_momentum  当日涨跌                          0.28
  2. position        52 周区间位置（越高越强势）        0.15
  3. valuation       PE 正向（负向，越低越好）          0.12
  4. short_pressure  淡仓/做空占流通比（负向）          0.12
  5. announcement    公告净影响（逐条设限后取均值）     0.18
  6. ownership       大股东/内部人增减持（方向加权）     0.15
总分 >=20 → 利好 / <=-20 → 利空 / 其余 → 中性

v3 变更（修复因子饱和）
  · 公告：原来对逐条影响「求和」再 tanh(ai/3)，一次常态的 S-1/A 注册连发两张
    就能把 ai 打到 -3 → 立刻吃满 -18 分，单日 +11% 的股票被判强利空。
    改为「单条 clip ±3 → 取均值 → 条数轻度增强」，程序性申报无法靠数量堆分。
  · 美股股东：净额/成交额 旧尺度 0.8% 即满值，5 亿美元与 1.5 亿美元减持同分。
    改为 tanh(ratio/3.0)：0.8%→45 分，2.5%→82 分，5%+ 才接近满值。
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import json, os
import pandas as pd
import numpy as np

from paths import OUT

W = dict(pct=0.28, pos=0.15, val=0.12, short=0.12, ann=0.18, own=0.15)
TH = 20


def score_series(s, invert=False, clip=3.0):
    x = pd.to_numeric(s, errors="coerce").astype(float)
    med = x.median()
    mad = (x - med).abs().median()
    if not mad or np.isnan(mad):
        return pd.Series(0.0, index=s.index)
    z = ((x - med) / (1.4826 * mad)).clip(-clip, clip) / clip * 100
    return -z if invert else z


def _n(x):
    try:
        v = float(x)
        return None if v != v else v
    except Exception:
        return None


def analyze(market, date):
    p = os.path.join(OUT, f"{market}_{date}.json")
    d = json.load(open(p))
    df = pd.DataFrame(d["data"])
    for c in ["pct", "pe", "turnover", "mcap", "w52h", "w52l", "price", "pos52",
              "from_high", "short_pct_cap", "short_pct_float", "days_to_cover",
              "ann_impact", "di_net", "insider_buy", "insider_sell", "insider_amt",
              "ann_count", "di_count", "dy", "beta", "tr", "pb", "amp"]:
        if c in df:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    for c in ["ann_list", "di_list", "insider_txt", "ann_key", "ann_key_label", "sec_list"]:
        if c not in df:
            df[c] = ""
        df[c] = df[c].fillna("").astype(str)

    # ---- 1 动量
    # 纯 MAD z-score 在「全榜都在涨」的单边日会被压缩：60 只里 55 只上涨时，
    # 一只 +92% 的股票也只能拿到 +28 分，结果利好名单只剩 1 只、单日翻倍的票反而不显眼。
    # 改为「日内相对 z 值」与「绝对涨跌幅」各取一半：
    #   0% → 0 分，+5% → 33 分，+10% → 67 分，+15% 以上 → 满 100；
    #   相对 z 值保留「同一天谁比谁更强」的信息。
    f_pct_z = score_series(df["pct"])
    f_pct_abs = np.tanh(df["pct"].fillna(0) / 10.0) * 100
    f_pct = (f_pct_z * 0.5 + f_pct_abs * 0.5) * W["pct"]
    # ---- 2 位置
    pos = df["pos52"] if "pos52" in df else pd.Series(np.nan, index=df.index)
    f_pos = score_series(pos.fillna(pos.median() if pos.notna().any() else 50)) * W["pos"]
    # ---- 3 估值
    pe = df["pe"]
    ok = pe.where((pe > 0) & (pe < 150))
    med_pe = ok.median() if ok.notna().any() else 20
    f_val = score_series(ok.fillna(med_pe), invert=True) * W["val"]
    f_val = f_val.where(pe.notna(), 0)
    # ---- 4 空头压力
    # 港股：SFC 淡仓占已发行股本%
    # 美股：Nasdaq 做空占流通股%（仅纳斯达克上市股）+ FINRA 每日卖空成交量占比（全市场）
    f_short = pd.Series(0.0, index=df.index)
    if market == "hk":
        sp = df.get("short_pct_cap")
        if sp is not None and pd.to_numeric(sp, errors="coerce").notna().any():
            s = pd.to_numeric(sp, errors="coerce")
            f_short = score_series(s.fillna(s.median()), invert=True) * W["short"]
    else:
        parts = []
        a = pd.to_numeric(df.get("short_pct_float"), errors="coerce")
        if a is not None and a.notna().any():
            parts.append(score_series(a.fillna(a.median()), invert=True))
        b = pd.to_numeric(df.get("short_vol_ratio"), errors="coerce")
        if b is not None and b.notna().any():
            parts.append(score_series(b.fillna(b.median()), invert=True))
        if parts:
            f_short = pd.concat(parts, axis=1).mean(axis=1) * W["short"]
    # ---- 5 公告
    # ann_impact 是「逐条影响之和」，直接喂 tanh 会被条数绑架：
    # 一次常态的 S-1/A 注册(-1) 连发两三张就能把 ai 打到 -3，tanh(-3/3)=-0.76
    # 立刻吃满 -76 分 —— 一只单日 +11% 的股票会被判成「强利空」。
    # 改为「强度取均值 + 条数只做轻度确认」，量级与条数解绑：
    #   1) per = 单条平均影响，clip 到 ±3（一条重大公告足以主导方向）
    #   2) boost = 1 + 0.5·log1p(条数)  → 1 条 1.35x，4 条 1.80x，12 条 2.28x
    #      只奖励「同向多发」，不再因程序性文件堆叠而放大。
    ai = df["ann_impact"].fillna(0)
    cnt = df["ann_count"].fillna(0).clip(lower=0)
    per = (ai / cnt.where(cnt > 0)).clip(-3, 3)          # 单条平均影响
    boost = (1 + 0.5 * np.log1p(cnt))                    # 条数轻度确认
    ann_raw = np.tanh(per / 3.0) * 100 * boost
    ann_raw = pd.Series(ann_raw, index=df.index).where(cnt > 0, 0)
    f_ann = ann_raw.clip(-100, 100) * W["ann"]
    # ---- 6 股东行为
    own = pd.Series(0.0, index=df.index)
    if market == "us":
        b = df["insider_buy"].fillna(0).astype(float)
        s = df["insider_sell"].fillna(0).astype(float)
        amt = df["insider_amt"].fillna(0).astype(float)
        tot = b + s
        # 以"净买卖金额"相对总成交额衡量冲击度：单只股票当日内部人净额 / 当日成交额
        # 尺度（全市场经验值，见 US 名单 own_pct 分布：p75≈0.4%，p90≈1%，max≈7%）：
        #   1% → 32 分，3% → 76 分，7% → 满值。
        # 旧尺度(0.8% 即满)会让 5 亿美元和 1.5 亿美元的减持都被打满 -15 分，
        # 「董事清仓」与「常规小额减持」失去区分度。
        to = df["turnover"].replace(0, np.nan)
        net = amt * np.where(tot > 0, (b - s) / np.maximum(tot, 1), 0)
        ratio = (net / to * 100).fillna(0)          # 百分比
        own = pd.Series(np.tanh(ratio / 3.0) * 100, index=df.index)
    else:
        dn = df["di_net"].fillna(0)
        own = pd.Series(np.tanh(dn / 2.0) * 100, index=df.index)
    f_own = own.clip(-100, 100) * W["own"]

    df["score"] = (f_pct + f_pos + f_val + f_short + f_ann + f_own).round(1)
    df["signal"] = np.where(df["score"] >= TH, "利好",
                            np.where(df["score"] <= -TH, "利空", "中性"))
    df["f_pct"] = f_pct.round(1); df["f_pos"] = f_pos.round(1); df["f_val"] = f_val.round(1)
    df["f_short"] = f_short.round(1); df["f_ann"] = f_ann.round(1); df["f_own"] = f_own.round(1)
    df["to_share"] = (df["turnover"] / df["turnover"].sum() * 100).round(2)
    df["turnover_yi"] = (df["turnover"] / 1e8).round(1)

    # ---- 饱和自检：某一因子若在多数标的上撞到 ±满值，说明尺度失真、失去区分度
    for name, col, cap in (("公告", f_ann, 100 * W["ann"]), ("股东", f_own, 100 * W["own"])):
        hit = int((col.abs() >= cap - 0.05).sum())
        if hit >= max(3, len(df) * 0.15):
            print(f"  ! [score] {name}因子 {hit}/{len(df)} 只撞满 ±{cap:.0f}，尺度可能过紧",
                  file=sys.stderr)

    df.to_csv(os.path.join(OUT, f"{market}_{date}_scored.csv"), index=False, encoding="utf-8-sig")
    return df


def reasons_row(r):
    """生成该股的关键归因短句（最多 4 条）"""
    rs = []
    pct = _n(r.get("pct"))
    if pct is not None:
        if pct >= 5: rs.append(f"单日大涨 {pct:+.1f}%")
        elif pct >= 2: rs.append(f"上涨 {pct:+.1f}%")
        elif pct <= -5: rs.append(f"单日重挫 {pct:+.1f}%")
        elif pct <= -2: rs.append(f"下跌 {pct:+.1f}%")
    lab = str(r.get("ann_key_label") or "")
    ai = _n(r.get("ann_impact")) or 0
    if lab:
        rs.append(f"公告：{lab}" + ("（偏多）" if ai >= 2 else "（偏空）" if ai <= -2 else ""))
    ib, isell = _n(r.get("insider_buy")) or 0, _n(r.get("insider_sell")) or 0
    if ib or isell:
        if ib >= isell and ib > 0:
            rs.append(f"内部人净买入 {int(ib):,} 股")
        elif isell > 0:
            rs.append(f"内部人净卖出 {int(isell):,} 股")
    dn = _n(r.get("di_net")) or 0
    if dn >= 2:
        rs.append("大股东披露增持")
    elif dn <= -2:
        rs.append("大股东披露减持")
    pos = _n(r.get("pos52"))
    if pos is not None:
        if pos >= 85: rs.append(f"处 52 周高位({pos:.0f}%)")
        elif pos <= 15: rs.append(f"贴 52 周低位({pos:.0f}%)")
    pe = _n(r.get("pe"))
    if pe is not None:
        if 0 < pe < 10: rs.append(f"PE {pe:.1f} 倍偏低")
        elif pe > 100: rs.append(f"PE {pe:.0f} 倍偏高")
        elif pe < 0: rs.append("仍处亏损")
    sp = _n(r.get("short_pct_cap")) if market_is_hk(r) else _n(r.get("short_pct_float"))
    if sp is not None:
        if sp >= 6: rs.append(f"淡仓占比 {sp:.1f}% 偏高")
        elif sp <= 0.5: rs.append(f"淡仓仅 {sp:.1f}%")
    dtc = _n(r.get("days_to_cover"))
    if dtc is not None and dtc >= 5:
        rs.append(f"回补需 {dtc:.0f} 天")
    svr = _n(r.get("short_vol_ratio"))
    if svr is not None:
        if svr >= 55: rs.append(f"卖空成交占比 {svr:.0f}% 偏高")
        elif svr <= 30: rs.append(f"卖空成交占比 {svr:.0f}% 偏低")
    return "；".join(rs[:4]) if rs else "成交活跃，无显著方向信号"


def market_is_hk(r):
    return str(r.get("currency") or "") == "HKD"
