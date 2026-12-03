#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""news_fetch.py — 为异动个股抓取近 48 小时财经新闻，用于解释异动原因。

数据源：东方财富资讯搜索（search-api-web.eastmoney.com，按时间倒序）
输出：data/news/{market}_{date}.json  {code: [{dt, title, content, media, url}]}
"""
import os, sys, json, time, re, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from urllib.parse import quote
import urllib.request

from paths import OUT

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
API = "https://search-api-web.eastmoney.com/search/jsonp"

# 全局节流：并发抓取时所有线程共用同一节流器，保证对外总 QPS 受控，
# 不会因为线程数提高而对数据源形成突发压力（避免被限流/封 IP）。
import threading
_PACE_LOCK = threading.Lock()
_PACE_MIN_GAP = 0.06          # 任意两次外部请求的最小间隔（秒）≈ 16 QPS 上限
_PACE_LAST = [0.0]


def _pace():
    with _PACE_LOCK:
        now = time.monotonic()
        wait = _PACE_MIN_GAP - (now - _PACE_LAST[0])
        if wait > 0:
            time.sleep(wait)
            now = time.monotonic()
        _PACE_LAST[0] = now


def _get(url, timeout=20):
    _pace()
    rq = urllib.request.Request(url, headers={"User-Agent": UA,
                                              "Referer": "https://so.eastmoney.com/"})
    return urllib.request.urlopen(rq, timeout=timeout).read().decode("utf-8", "ignore")


def search(keyword, size=20, sort="time"):
    p = {"uid": "", "keyword": keyword, "type": ["cmsArticleWebOld"], "client": "web",
         "clientType": "web", "clientVersion": "curr",
         "param": {"cmsArticleWebOld": {"searchScope": "default", "sort": sort,
                                        "pageIndex": 1, "pageSize": size,
                                        "preTag": "", "postTag": ""}}}
    url = API + "?cb=x&param=" + quote(json.dumps(p, ensure_ascii=False))
    raw = _get(url)
    raw = raw[raw.index("(") + 1: raw.rindex(")")]
    try:
        obj = json.loads(raw)
    except Exception:
        return []
    arr = ((obj.get("result") or {}).get("cmsArticleWebOld") or [])
    out = []
    for a in arr:
        out.append(dict(dt=(a.get("date") or "")[:16],
                        title=re.sub(r"\s+", " ", a.get("title") or "").strip(),
                        content=re.sub(r"\s+", " ", a.get("content") or "").strip(),
                        media=a.get("mediaName") or "", url=a.get("url") or ""))
    return out


def gnews(keyword, size=15):
    """Google News RSS 补充源（英文财经覆盖更好，尤其美股）。"""
    url = ("https://news.google.com/rss/search?q=" + quote(keyword) +
           "&hl=en-US&gl=US&ceid=US:en")
    try:
        raw = _get(url, timeout=25)
    except Exception:
        return []
    out = []
    for m in re.finditer(r"<item>(.*?)</item>", raw, flags=re.S):
        blk = m.group(1)
        t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", blk, flags=re.S)
        l = re.search(r"<link>(.*?)</link>", blk, flags=re.S)
        d = re.search(r"<pubDate>(.*?)</pubDate>", blk, flags=re.S)
        src = re.search(r"<source[^>]*>(.*?)</source>", blk, flags=re.S)
        if not t:
            continue
        try:
            ts = dt.datetime.strptime(re.sub(r"\s*(GMT|UTC)$", "", (d.group(1) if d else "")).strip(),
                                      "%a, %d %b %Y %H:%M:%S")
            stamp = ts.strftime("%Y-%m-%d %H:%M")
        except Exception:
            stamp = ""
        title = re.sub(r"\s+", " ", t.group(1)).strip()
        out.append(dict(dt=stamp, title=title, content="", media=(src.group(1) if src else ""),
                        url=(l.group(1).strip() if l else "")))
        if len(out) >= size:
            break
    return out


def _target_keywords(market, code, name):
    """为一只股票生成检索关键词（按优先级，命中足够新闻就提前停）。"""
    kws = ([code] if market == "us" else []) + [name]
    # 去掉公司后缀（Inc./Corp./Holdings 等），保留核心词便于召回
    short = re.sub(r"\s*[,]?\s*(Inc|Corp|Corporation|Company|Co|Ltd|LLC|LP|PLC|Holdings|Group|Technologies|Therapeutics)\b.*$",
                   "", name, flags=re.I).strip()
    if short and short != name:
        kws.append(short)
    if market == "us":
        kws.append(code)
    # 去重且保序，避免同名后缀重复请求
    seen, uniq = set(), []
    for k in kws:
        if k and k not in seen:
            seen.add(k)
            uniq.append(k)
    return uniq


def _fetch_one(market, code, name, now):
    """抓取单只股票的新闻。纯网络 IO，可安全并发。"""
    got, kw = [], name
    for kw in _target_keywords(market, code, name):
        try:
            got = search(kw, size=30)
        except Exception as e:
            print(f"  ! {code} {kw}: {e}", file=sys.stderr)
            try:
                got = gnews(f"{kw} stock", size=12)
            except Exception:
                got = []
            if got:
                break
            continue
        if len(got) >= 5:
            break

    # 美股：中文源覆盖有限，用 Google News 英文源补齐
    if market == "us":
        try:
            en = gnews(f"{code} stock", size=15)
        except Exception:
            en = []
        seen_t = {x["title"] for x in got}
        got = got + [x for x in en if x["title"] not in seen_t]

    # 近 48 小时优先，不足时保留最新 12 条供参考
    recent = []
    for g in got:
        if not g["dt"]:
            continue
        try:
            if (now - dt.datetime.strptime(g["dt"], "%Y-%m-%d %H:%M")).days <= 2:
                recent.append(g)
        except ValueError:
            continue
    print(f"  {code} {name}: recent={len(recent)} total={len(got)}", flush=True)
    return code, dict(name=name, keyword=kw, recent=recent[:12], latest=got[:12])


def fetch(market, date):
    src = os.path.join(OUT, f"{market}_{date}.json")
    data = json.load(open(src, encoding="utf-8"))["data"]
    targets = [(r["code"], r["name"]) for r in data
               if str(r.get("tier") or "").startswith("大市值")]
    now = dt.datetime.now()

    # 并发抓取：原实现是「每只股票 × 每个关键词」串行发 HTTP，
    # 60 只要 45~70 秒，且几乎全是等待。这里改为线程池并发，
    # 用 _PACER 做全局限速（所有线程共用），保证对数据源仍是温和的请求速率。
    from concurrent.futures import ThreadPoolExecutor, as_completed
    res = {}
    workers = min(8, max(1, len(targets)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_fetch_one, market, c, n, now): (c, n) for c, n in targets}
        for fu in as_completed(futs):
            c, n = futs[fu]
            try:
                code, rec = fu.result()
                res[code] = rec
            except Exception as e:
                print(f"  ! {c} {n} 抓取失败: {e}", file=sys.stderr)
                res[c] = dict(name=n, keyword=n, recent=[], latest=[])

    dst = os.path.join(OUT, "news", f"{market}_{date}.json")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    json.dump(dict(generated=now.strftime("%Y-%m-%d %H:%M:%S"), data=res),
              open(dst, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"saved {dst}")
    return dst


if __name__ == "__main__":
    mk = sys.argv[1] if len(sys.argv) > 1 else "hk"
    d = sys.argv[2] if len(sys.argv) > 2 else dt.date.today().isoformat()
    fetch(mk, d)
