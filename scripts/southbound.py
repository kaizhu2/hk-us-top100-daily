#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
southbound.py — 港股通（南向）持股变化分析

数据源
  https://www3.hkexnews.hk/sdw/search/mutualmarket_c.aspx?t=hk
  港交所「滬港通及深港通持股紀錄按日查詢」，可回溯 12 个月。
  表格字段：股份代號 / 名稱 / 於中央結算系統的持股量 / 佔已發行股份百分比
  注意：这是南向通道（港股通）在 CCASS 的合计持股，不是全部 CCASS 持仓。

计算口径
  持股比例 = 港股通持股量 / 已发行股份
  已发行股份由「持股量 ÷ 页面给出的占比」反算，这样两年内股本变动也不会算错。
  一周增减持比例 = 最新持股比例 − 一周前持股比例（单位：百分点 pp）
  相对变动     = (最新持股量 − 一周前持股量) / 一周前持股量 × 100%

「一周前」的取法
  从目标日往前回退，跳过周末，并跳过返回 0 行的日期（港股公众假期），
  取最近一个有记录的交易日，保证跨假期也能对齐。

输出
  {PROJECT}/data/{market}_{date}_southbound.json
  {PROJECT}/data/{market}_{date}_southbound.csv（仅榜内 60 只）

用法
  python3 southbound.py --market hk --date 2026-11-30
  python3 southbound.py --market hk --date 2026-11-30 --debug   # 打印日期探测过程
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
import time

import requests

PAGE = "https://www3.hkexnews.hk/sdw/search/mutualmarket_c.aspx?t=hk"
from paths import OUT

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
    "Referer": PAGE,
    "Accept-Language": "zh-HK,zh;q=0.9,en;q=0.8",
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def _hidden(html, name):
    m = re.search(rf'name="{name}"[^>]*value="([^"]*)"', html)
    return m.group(1) if m else ""


def fetch_day(date_str, retries=3):
    """抓取某个日期（YYYY/MM/DD）的港股通持股快照。

    返回 {code: {"name":..., "shares":int, "pct":float, "issued":int}}，
    日期无数据时返回空 dict。
    """
    last = None
    for attempt in range(retries):
        try:
            r = SESSION.get(PAGE, timeout=45)
            r.raise_for_status()
            html = r.text
            payload = {
                "__EVENTTARGET": "btnSearch",
                "__EVENTARGUMENT": "",
                "__VIEWSTATE": _hidden(html, "__VIEWSTATE"),
                "__VIEWSTATEGENERATOR": _hidden(html, "__VIEWSTATEGENERATOR"),
                "today": _hidden(html, "today"),
                "sortBy": "stockcode",
                "sortDirection": "asc",
                "originalShareholdingDate": _hidden(html, "originalShareholdingDate"),
                "txtShareholdingDate": date_str,
                "alertMsg": "",
            }
            r2 = SESSION.post(PAGE, data=payload, timeout=90)
            r2.raise_for_status()
            return parse_table(r2.text)
        except Exception as e:  # 网络抖动重试
            last = e
            time.sleep(2 + attempt * 3)
    print(f"[sb] {date_str} 抓取失败：{last}", file=sys.stderr)
    return {}


def parse_table(html):
    """解析结果表格为 dict。"""
    body = html
    rows = re.findall(r'<tr>(.*?)</tr>', body, re.S)
    out = {}
    for tr in rows:
        if 'col-stock-code' not in tr:
            continue
        code = re.search(r'col-stock-code.*?mobile-list-body">\s*([^<]+?)\s*<', tr, re.S)
        name = re.search(r'col-stock-name.*?mobile-list-body">\s*([^<]+?)\s*<', tr, re.S)
        shares = re.search(r'col-shareholding"[^>]*>.*?mobile-list-body">\s*([\d,]+)\s*<', tr, re.S)
        pct = re.search(r'col-shareholding-percent"[^>]*>.*?mobile-list-body">\s*([\d.]+)%', tr, re.S)
        if not (code and shares):
            continue
        c = code.group(1).strip().zfill(5)
        sh = int(shares.group(1).replace(",", ""))
        p = float(pct.group(1)) if pct else None
        if sh <= 0:
            continue
        out[c] = {
            "name": (name.group(1).strip() if name else ""),
            "shares": sh,
            "pct": p,
            "issued": int(round(sh / (p / 100))) if p else None,
        }
    return out


def find_prev_trading_day(base, days_back=7, debug=False, max_extra=7):
    """从 base 往前找，跳过周末与返回 0 行的日期，取「距今 >= days_back」的最近有数据交易日。

    返回 (date_str, snapshot)。找不到时返回 (None, {})。
    """
    d = base - dt.timedelta(days=days_back)
    for _ in range(max_extra + 1):
        if d.weekday() >= 5:  # 周六日跳过
            d -= dt.timedelta(days=1)
            continue
        ds = d.strftime("%Y/%m/%d")
        snap = fetch_day(ds)
        if debug:
            print(f"[sb] 探测 {ds} -> {len(snap)} 只")
        if snap:
            return ds, snap
        d -= dt.timedelta(days=1)
    return None, {}


# 多周期对比：一周 / 一月 / 三月（自然日回退）
PERIODS = [("1w", 7, "一周前"), ("1m", 30, "一月前"), ("3m", 90, "三月前")]


def prev_weekday(d):
    """最近一个工作日（周六日回退到周五）。"""
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def build(market, date, debug=False):
    """生成港股通增减持数据，返回 (逐股列表, 元信息)。"""
    if market != "hk":
        return [], {"skipped": "仅港股适用"}

    scored = os.path.join(OUT, f"{market}_{date}_scored.csv")
    if not os.path.exists(scored):
        scored = os.path.join(OUT, f"{market}_{date}.csv")
    if not os.path.exists(scored):
        print(f"[sb] 找不到榜单文件 {scored}", file=sys.stderr)
        return [], {"error": "榜单文件缺失"}

    with open(scored, encoding="utf-8-sig") as f:
        board = list(csv.DictReader(f))
    codes = [r["code"].zfill(5) for r in board]
    name_map = {r["code"].zfill(5): r.get("name", "") for r in board}

    # 兜底用股本：页面占比缺失时，用榜单里的流通股/总股本反算
    share_map = {}
    for r in board:
        c = r["code"].zfill(5)
        for k in ("mcap_free", "mcap"):
            try:
                v = float(r.get(k) or 0)
                if v > 0:
                    share_map[c] = v
                    break
            except (TypeError, ValueError):
                continue

    # 1) 最新快照：以目标日为准，无数据则往前提
    base = dt.date.fromisoformat(date)
    target = prev_weekday(base)
    latest, latest_ds = {}, None
    for k in range(6):
        d = target - dt.timedelta(days=k)
        if d.weekday() >= 5:
            continue
        ds = d.strftime("%Y/%m/%d")
        snap = fetch_day(ds)
        if debug:
            print(f"[sb] 最新快照 {ds} -> {len(snap)} 只")
        if snap:
            latest, latest_ds = snap, ds
            break
    if not latest:
        return [], {"error": "最新日期无数据"}

    # 2) 多周期快照：一周 / 一月 / 三月
    base_date = dt.date.fromisoformat(latest_ds.replace("/", "-"))
    periods = {}
    for key, days, label in PERIODS:
        pds, snap = find_prev_trading_day(base_date, days_back=days, debug=debug,
                                          max_extra=10 if days >= 30 else 7)
        periods[key] = {"label": label, "date": pds, "snap": snap}
        if debug:
            print(f"[sb] {label} -> {pds} ({len(snap)} 只)")

    # 3) 逐股计算（每期各自算 pp 变动；1w 为主口径，字段名保持向后兼容）
    rows = []
    for c in codes:
        cur = latest.get(c)
        nm = name_map.get(c, "") or (cur or {}).get("name", "")
        if not cur:
            r = dict(code=c, name=nm, sb_shares=None, sb_pct=None,
                     prev_shares=None, prev_pct=None, pct_chg=None, share_chg=None,
                     has_data=False)
            for key, _, _ in PERIODS:
                r[f"pct_{key}"] = None
                r[f"chg_{key}"] = None
                r[f"shares_{key}"] = None
            rows.append(r)
            continue

        issued = cur.get("issued")
        cur_pct = cur.get("pct")
        cur_sh = cur["shares"]
        # 占比缺失时用已发行股本反算，保证各期同口径
        if cur_pct is None and issued:
            cur_pct = cur_sh / issued * 100

        rec = dict(code=c, name=nm, sb_shares=cur_sh,
                   sb_pct=round(cur_pct, 3) if cur_pct is not None else None,
                   has_data=True)

        first = True
        for key, _, _ in PERIODS:
            old = periods[key]["snap"].get(c)
            if not old:
                rec[f"pct_{key}"] = None
                rec[f"chg_{key}"] = None
                rec[f"shares_{key}"] = None
                if key == "1w":
                    rec.update(prev_shares=None, prev_pct=None, pct_chg=None, share_chg=None,
                               is_new=True, pct_missing=False)
                continue
            old_pct = old.get("pct")
            # 用「最新已发行股本」反算，避免期间股本变动导致的跨期口径漂移
            if old_pct is None and issued:
                old_pct = old["shares"] / issued * 100
            pct_chg = (cur_pct - old_pct) if (cur_pct is not None and old_pct is not None) else None
            share_chg = ((cur_sh - old["shares"]) / old["shares"] * 100) if old.get("shares") else None
            rec[f"pct_{key}"] = round(pct_chg, 3) if pct_chg is not None else None
            rec[f"chg_{key}"] = round(share_chg, 2) if share_chg is not None else None
            rec[f"shares_{key}"] = old["shares"]
            if key == "1w":
                rec.update(
                    prev_shares=old["shares"],
                    prev_pct=round(old_pct, 3) if old_pct is not None else None,
                    pct_chg=rec["pct_1w"],
                    share_chg=rec["chg_1w"],
                    is_new=False,
                    pct_missing=(pct_chg is None and share_chg is not None),
                )
            first = False

        rows.append(rec)

    meta = dict(market="hk", date=date, latest_date=latest_ds,
                prev_date=periods["1w"]["date"],
                latest_total=len(latest), prev_total=len(periods["1w"]["snap"]),
                board_total=len(codes),
                covered=sum(1 for r in rows if r["has_data"]),
                periods={k: {"label": v["label"], "date": v["date"], "total": len(v["snap"])}
                         for k, v in periods.items()},
                generated=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    return rows, meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", default="hk")
    ap.add_argument("--date", required=True)
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()

    rows, meta = build(a.market, a.date, debug=a.debug)
    if not rows:
        print(f"[sb] 无数据：{meta}")
        # 仍写一个带 error 的 JSON，便于报告层判断
        p = os.path.join(OUT, f"{a.market}_{a.date}_southbound.json")
        json.dump({"meta": meta, "data": []}, open(p, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        sys.exit(0)

    p = os.path.join(OUT, f"{a.market}_{a.date}_southbound.json")
    json.dump({"meta": meta, "data": rows}, open(p, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    pc = os.path.join(OUT, f"{a.market}_{a.date}_southbound.csv")
    with open(pc, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    inc = [r for r in rows if r["pct_chg"] is not None and r["pct_chg"] > 0]
    dec = [r for r in rows if r["pct_chg"] is not None and r["pct_chg"] < 0]
    print(f"[sb] {a.market} 最新 {meta['latest_date']} | 榜内覆盖 {meta['covered']}/{meta['board_total']}")
    for key, days, label in PERIODS:
        n = sum(1 for r in rows if r.get(f"pct_{key}") is not None)
        net = sum(r[f"pct_{key}"] for r in rows if r.get(f"pct_{key}") is not None)
        print(f"     {label}({meta['periods'][key]['date']}) 可对比 {n} 只 | 净变动 {net:+.2f} pp")
    for r in sorted(rows, key=lambda x: -(x["pct_chg"] or -999))[:3]:
        print(f"     增 {r['name']}({r['code']}) 1w {r['pct_chg']:+.3f}pp")
    for r in sorted(rows, key=lambda x: (x["pct_chg"] if x["pct_chg"] is not None else 999))[:3]:
        print(f"     减 {r['name']}({r['code']}) 1w {r['pct_chg']:+.3f}pp")


if __name__ == "__main__":
    main()
