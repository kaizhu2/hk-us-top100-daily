#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_site.py — 把每日报告打包成可公开访问的单页站点（GitHub Pages）

用法:
  python3 build_site.py                # 重建整站（扫描所有 reports/*.html）
  python3 build_site.py --days 30      # 只保留最近 30 个交易日

产物:
  site/index.html                      # 单页应用，内置日期切换
  site/data/index.json                 # 可用日期清单（站点运行时读取）
  site/data/{market}_{date}.json       # 单日单市场的报告正文片段
  site/.nojekyll                       # 关闭 GitHub Pages 的 Jekyll 处理

设计要点
  - 报告正文是自包含片段（含自己的 <style>），塞进 iframe.srcdoc 里渲染，
    天然与站点外壳样式隔离，不会互相污染。
  - 首页只拉 data/index.json；切换日期时才按需 fetch 对应 json，首屏很快。
  - 保留一个月：超过 --days 的交易日在构建时自动剔除（文件也删除）。
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from paths import ROOT, REPORTS, SITE

DATA = os.path.join(SITE, "data")

MARKETS = [("hk", "港股", "港股成交额 Top50 + 异动 10"), ("us", "美股", "美股成交额 Top50 + 异动 10")]


def extract(html):
    """从完整报告 HTML 里抽出 <style> 与 .wrap 正文，生成可独立渲染的片段。"""
    styles = re.findall(r"<style[^>]*>.*?</style>", html, re.S)
    style = styles[0] if styles else ""

    m = re.search(r'<div class="wrap">(.*?)</div>\s*</body>', html, re.S)
    if m:
        body = m.group(1)
    else:
        m2 = re.search(r"<body[^>]*>(.*?)</body>", html, re.S)
        body = m2.group(1) if m2 else html

    # 标题与副标题已在站点顶栏/meta 条展示，片段内去掉，避免重复
    body = re.sub(r"<h1[^>]*>.*?</h1>", "", body, count=1, flags=re.S)
    body = re.sub(r'<div class="sub">.*?</div>', "", body, count=1, flags=re.S)
    return style, body.strip()


def meta_of(html):
    """抓交易日期与生成时间。"""
    d = None
    m = re.search(r"交易日 <b>([\d/\-]+)</b>", html)
    if m:
        d = m.group(1).replace("/", "-")
    g = None
    m2 = re.search(r"报告生成 ([\d\-: ]+)", html)
    if m2:
        g = m2.group(1).strip()
    return d, g

def build(days=30, merge=False):
    os.makedirs(DATA, exist_ok=True)

    found = {}   # date -> {market: (style, body, gen)}
    for f in sorted(os.listdir(REPORTS)):
        m = re.match(r"(hk|us)_top100_(\d{4}-\d{2}-\d{2})\.html$", f)
        if not m:
            continue
        market, date = m.group(1), m.group(2)
        html = open(os.path.join(REPORTS, f), encoding="utf-8").read()
        style, body = extract(html)
        tday, gen = meta_of(html)
        found.setdefault(date, {})[market] = (style, body, gen, tday)

    # --merge：把 site/data 中「已发布、但本次没有重新生成」的 json 也纳入重建。
    # 用于 CI 干净环境 —— runner 里 reports/ 只含本次生成的那一份，
    # 不合并就会把历史日期的数据整体剔除、导致每日发布互相覆盖。
    kept = {}   # (date, market) -> payload
    if merge:
        for f in sorted(os.listdir(DATA)):
            m = re.match(r"(hk|us)_(\d{4}-\d{2}-\d{2})\.json$", f)
            if not m:
                continue
            market, date = m.group(1), m.group(2)
            if market in found.get(date, {}):
                continue   # 本次有新报告，优先用新的
            try:
                payload = json.load(open(os.path.join(DATA, f), encoding="utf-8"))
            except Exception as e:
                print(f"[site] 跳过无法解析的历史数据 {f}: {e}")
                continue
            if payload.get("date") and payload.get("market"):
                kept[(date, market)] = payload
        for (date, market), payload in kept.items():
            print(f"[site] 沿用已发布 {market}_{date}.json")

    if not found and not kept:
        raise SystemExit("reports/ 下没有找到任何 *_top100_*.html，且无可沿用的历史数据")

    if not found:
        found = {}

    dates = sorted(set(found) | {d for d, _ in kept}, reverse=True)[:days]
    dropped = [d for d in set(found) | {d for d, _ in kept} if d not in dates]
    # 清理过期数据文件
    for f in os.listdir(DATA):
        if f == "index.json":
            continue
        fm = re.match(r"(hk|us)_(\d{4}-\d{2}-\d{2})\.json$", f)
        if fm and fm.group(2) not in dates:
            os.remove(os.path.join(DATA, f))

    index = {"dates": [], "markets": [{"key": k, "label": lb, "title": t} for k, lb, t in MARKETS]}

    for date in dates:
        per = found.get(date, {})
        entry = {"date": date, "markets": {}}
        for key, label, title in MARKETS:
            if key in per:
                style, body, gen, tday = per[key]
                payload = {
                    "date": date,
                    "market": key,
                    "label": label,
                    "title": title,
                    "generated": gen or "",
                    "tradingDay": (tday or "").replace("-", "/"),
                    "style": style,
                    "body": body,
                }
                with open(os.path.join(DATA, f"{key}_{date}.json"), "w", encoding="utf-8") as fp:
                    json.dump(payload, fp, ensure_ascii=False, separators=(",", ":"))
                entry["markets"][key] = True
            elif (date, key) in kept:
                # 本次未重新生成，沿用已发布文件（无需重写）
                entry["markets"][key] = True
        index["dates"].append(entry)

    with open(os.path.join(DATA, "index.json"), "w", encoding="utf-8") as fp:
        json.dump(index, fp, ensure_ascii=False, indent=1)

    shutil.copyfile(os.path.join(SITE, "shell.html"), os.path.join(SITE, "index.html"))
    open(os.path.join(SITE, ".nojekyll"), "w").close()
    cname = os.path.join(SITE, "CNAME")

    print(f"[site] 纳入 {len(dates)} 个交易日: {dates[0]} → {dates[-1]}")
    if dropped:
        print(f"[site] 剔除超出 {days} 天的 {len(dropped)} 个交易日: {sorted(dropped)}")
    print(f"[site] 输出 {len(os.listdir(DATA))} 个数据文件 -> {SITE}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--merge", action="store_true",
                    help="合并 site/data 中已发布但本次未重新生成的历史数据（CI 必用）")
    a = ap.parse_args()
    build(a.days, merge=a.merge)
