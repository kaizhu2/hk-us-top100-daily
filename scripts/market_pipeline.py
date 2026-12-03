#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
market_pipeline.py — 港股 / 美股 每日「成交额 Top50 + 大市值异动 10 只」数据采集引擎
================================================================================
选股口径
  港股：港交所 ListOfSecurities(Equity + HKD + 非 Trading Only) 全市场约 2,700 只
        批量取行情 → 剔除 ETF/杠杆反向产品 → 成交额 Top50
                   + 10 只「市值≥100 亿港元、量价最异动」的标的
  美股：Nasdaq 官方 screener 全市场（NYSE + NASDAQ + AMEX，约 7,300 个代码）
        → 剔除 ETF/ETN/基金/空白支票/优先股/权证/单位/票据 → 批量取行情
        → 成交额 Top50 + 10 只「市值≥100 亿美元、量价最异动」的标的

异动分（0-100）
  量能强度 55%：换手率（成交额 / 市值）在全市场的对数刻度位置
  价格波动 45%：振幅位置 60% + 涨跌幅相对全市场偏离 40%
  补充池另设「成交额不低于 Top50 末位 5%」下限，避免选出涨得凶但无人交易的冷门票

数据维度（每只股票）
  行情   price/prev/open/high/low/vol/turnover/chg/pct/52周位置/距高点/跳空
  估值   PE(TTM)/PB/市值/股息率
  卖空   港股 SFC 每周淡仓报告        美股 Nasdaq 做空兴趣 + Days to Cover
  公告   港股 HKEXnews 披露易（分类/标题/时间/PDF）  美股 SEC EDGAR（8-K/10-Q/10-K/6-K/424B…）
  增减持 港股 大股东权益披露（DI 站点不可达，用公告标题+分类口径提取并标注）
         美股 SEC Form 4 逐笔解析（内部人姓名/职务/买卖/股数/价格/交易后持股）

用法
  python3 market_pipeline.py --market hk | us | both
输出
  {PROJECT}/data/{market}_{date}.csv / .json
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import argparse, html, json, os, re, sys, time, threading, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import subprocess
import pandas as pd
import numpy as np

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
SEC_UA = "WorkBuddy Research contact@example.com"
from paths import OUT, CACHE
os.makedirs(OUT, exist_ok=True); os.makedirs(CACHE, exist_ok=True)


# ------------------------------------------------------------------ HTTP
def get(url, timeout=30, referer=None, retries=3, ua=UA, head=None):
    last = None
    for i in range(retries):
        try:
            cmd = ["curl", "-sL", "--compressed", "--max-time", str(timeout),
                   "-H", f"User-Agent: {ua}", "-H", "Accept-Language: en-US,en;q=0.9"]
            if referer:
                cmd += ["-H", f"Referer: {referer}"]
            for h in (head or []):
                cmd += ["-H", h]
            cmd.append(url)
            r = subprocess.run(cmd, capture_output=True, timeout=timeout + 20)
            if r.returncode == 0 and r.stdout:
                return r.stdout
            last = RuntimeError(f"curl rc={r.returncode}")
        except Exception as e:
            last = e
        time.sleep(1.0 * (i + 1))
    raise last


def cache_json(name, max_age, fetcher):
    p = os.path.join(CACHE, name)
    if os.path.exists(p) and time.time() - os.path.getmtime(p) < max_age:
        try:
            return json.load(open(p))
        except Exception:
            pass
    v = fetcher()
    if v is not None:
        json.dump(v, open(p, "w"), ensure_ascii=False)
    return v


def num(x, nd=None):
    try:
        v = float(str(x).replace(",", "").replace("%", "").strip())
        if nd is not None:
            v = round(v, nd)
        return v
    except Exception:
        return None


# ------------------------------------------------------------------ 行情
def parse_qq(lines, market):
    out = []
    for ln in lines:
        m = re.match(r'v_([^=]+)="(.*)";?', ln.strip())
        if not m:
            continue
        f = m.group(2).split("~")
        try:
            if market == "hk":
                name, c = f[1], f[2].lstrip("hk")
                price, prev, open_ = float(f[3]), float(f[4]), float(f[5])
                vol = float(f[6])
                chg, pct = float(f[31]), float(f[32])
                high, low = float(f[33]), float(f[34])
                turnover = float(f[37])
                pe, pb = f[39], f[46]
                mcap, tcap = f[45], f[44]
                w52h, w52l = f[48], f[49]
                # amp=f[43]=振幅%；港股行情不给 20 日均量（f[38] / f[42] 恒为 0），
                # 改用「自由流通换手率」= 成交额 / 流通市值，作为量能强度指标
                amp = f[43]
                try:
                    tr = float(turnover) / (float(tcap) * 1e8) * 100 if float(tcap) else None
                except (TypeError, ValueError):
                    tr = None
                extra = dict(currency="HKD", pb=num(pb), amp=num(amp), tr=num(tr),
                             mcap_free=num(tcap), dy=None, beta=None,
                             quote_time=f[30] if len(f) > 30 else None)
            else:
                name, c = f[1], f[2].split(".")[0]
                price, prev, open_ = float(f[3]), float(f[4]), float(f[5])
                vol = float(f[6])
                chg, pct = float(f[31]), float(f[32])
                high, low = float(f[33]), float(f[34])
                turnover = float(f[37])
                pe, mcap = f[39], f[45]
                # 美股字段实测(73段)：46=英文名 47=贝塔 48=52周最高 49=52周最低
                #                    50=价格形态标记(-100/-200…) 51=股数标记 52=股息率%
                #                    43=振幅% 44=流通市值 45=总市值
                w52h, w52h = f[48], f[48]
                w52l = f[49]
                w52h, w52l = num(w52h), num(w52l)
                if w52l and w52l <= 0:
                    w52l = None          # 上市未满一年或无有效最低价，置空而非误用标记位
                # 换手率 = 成交额 / 总市值，与港股口径一致
                try:
                    tr = float(turnover) / (float(mcap) * 1e8) * 100 if float(mcap) else None
                except (TypeError, ValueError):
                    tr = None
                extra = dict(currency="USD", pb=None, amp=num(f[43]), mcap_free=num(f[44]),
                             dy=num(f[52]), beta=num(f[47]), tr=tr,
                             quote_time=f[30] if len(f) > 30 else None)
            if price <= 0:
                continue
            out.append(dict(code=c, name=name, price=price, prev=prev, open=open_,
                            high=high, low=low, vol=vol, turnover=turnover,
                            chg=chg, pct=pct, pe=num(pe), mcap=num(mcap),
                            w52h=num(w52h), w52l=num(w52l), **extra))
        except (IndexError, ValueError):
            continue
    return out


def qq_batch(codes, market, size=60, workers=4):
    chunks = [codes[i:i + size] for i in range(0, len(codes), size)]

    def one(ch):
        q = ",".join(ch)
        for _ in range(2):
            try:
                raw = get(f"https://qt.gtimg.cn/q={q}", timeout=20, retries=1)
                return parse_qq(raw.decode("gbk", "ignore").split("\n"), market)
            except Exception:
                time.sleep(0.4)
        return []

    res = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for k, part in enumerate(ex.map(one, chunks)):
            res += part
            if k and k % 10 == 0:
                print(f"    ..quotes {k*size}/{len(codes)}", flush=True)
    return res


# ------------------------------------------------------------------ 港股清单
def hk_universe():
    p = os.path.join(CACHE, "hk_list.xlsx")
    if not os.path.exists(p) or time.time() - os.path.getmtime(p) > 86400:
        raw = get("https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/"
                  "ListOfSecurities.xlsx", timeout=90)
        open(p, "wb").write(raw)
    df = pd.read_excel(p, header=2)
    df.columns = [str(c).split("\n")[0].strip() for c in df.columns]
    cat = df["Category"].astype(str).str.strip()
    eq = df[(cat == "Equity") & (df["Trading Currency"].astype(str).str.strip() == "HKD")].copy()
    eq = eq[~eq["Sub-Category"].astype(str).str.contains("Trading Only", na=False)]
    eq["code"] = eq["Stock Code"].astype(int).astype(str).str.zfill(5)
    eq = eq.drop_duplicates("code")
    return [f"hk{c}" for c in eq["code"]], dict(zip(eq["code"], eq["Name of Securities"]))


# ------------------------------------------------------------------ 港股淡仓
def sfc_short():
    p = os.path.join(CACHE, "sfc_short.csv")
    if not os.path.exists(p) or time.time() - os.path.getmtime(p) > 3600 * 12:
        try:
            raw = get("https://www.sfc.hk/en/Regulatory-functions/Market/Short-position-reporting/"
                      "Aggregated-reportable-short-positions-of-specified-shares/Latest-CSV",
                      timeout=60, retries=2)
            open(p, "wb").write(raw)
        except Exception as e:
            print(f"  ! SFC short fail: {e}", file=sys.stderr)
            return {}, None
    try:
        df = pd.read_csv(p)
        df["code"] = df["Stock Code"].astype(str).str.zfill(5)
        d = str(df["Date"].iloc[0])[:10] if len(df) else None
        mp = {r["code"]: dict(shares=float(r["Aggregated Reportable Short Positions (Shares)"]),
                              value=float(r["Aggregated Reportable Short Positions (HK$)"]))
              for _, r in df.iterrows()}
        return mp, d
    except Exception as e:
        print(f"  ! SFC parse fail: {e}", file=sys.stderr)
        return {}, None


# ------------------------------------------------------------------ 港股公告 / 权益披露
# 公告分类：只匹配"分类字段"LONG_TEXT（如 "Announcements and Notices - [Interim Results]"）
# 顺序即优先级；未命中则用标题关键词兜底
ANN_CLASS_IMPACT = [
    ("Positive Profit Alert", "正面盈利预告", 3), ("Profit Warning", "盈利警告", -3),
    ("Profit Alert", "盈利警告", -3), ("Winding Up", "清盘", -3),
    ("Suspension", "停牌", -2), ("Rights Issue", "供股", -2), ("Placing", "配售", -2),
    ("Capital Reorganisation", "资本重组", -1),
    ("Share Repurchase", "股份回购", 2), ("Share Buyback", "股份回购", 2),
    ("Final Results", "年度业绩", 2), ("Annual Results", "年度业绩", 2),
    ("Interim Results", "中期业绩", 2), ("Quarterly Results", "季度业绩", 2),
    ("3rd Quarterly Results", "季度业绩", 2), ("Quarterly Report", "季度报告", 2),
    ("Convertible", "可换股债券", -1),
    ("Dividend", "股息", 1), ("Distribution", "分派", 1),
    ("Acquisition", "收购", 1), ("Major Transaction", "重大交易", 1),
    ("Very Substantial", "非常重大交易", 1), ("Agreement", "重大协议", 1),
    ("Inside Information", "内幕消息", -1),      # 业绩类未命中时才落到这里
    ("Disclosure of Interests", "权益披露", 0), ("Shareholding", "股权变动", 0),
    ("Change in Directors", "董事变动", 0), ("Trading Update", "经营更新", 0),
    ("Disposal", "出售", 0),
    ("Monthly Return", "月报表", 0), ("Next Day Disclosure", "翌日披露", 0),
    ("Board Meeting", "董事会会议", 0), ("Pollresult", "投票结果", 0),
    ("Shareholders' Meeting", "股东大会", 0), ("Shareholder Meeting", "股东大会", 0),
    ("Extraordinary General Meeting", "股东大会", 0),
    ("Proxy", "代表委任", 0), ("Circular", "通函", 0), ("Listing Document", "上市文件", 0),
    ("Closure of Register", "暂停过户", 0), ("Memorandum", "组织章程", 0),
    ("Results", "业绩公告", 1),      # 兜底规则，必须放在最后，避免抢占 "Poll Results"
]
DI_PAT = re.compile(r"(DISCLOSURE OF INTEREST|SHAREHOLDING|INTERESTS? IN|"
                    r"DISCLOSURE UNDER RULE 22|SHARES HELD BY)", re.I)
BUY_PAT = re.compile(r"(INCREASE|ACQUISITION OF (SHARES|INTEREST)|SUBSTANTIAL (SHAREHOLDER|SHAREHOLDING)"
                     r" S?ACQUIR|SHARES PURCHASED|INCREASED HOLDING|STAKE INCREASE)", re.I)
SELL_PAT = re.compile(r"(DECREASE|DISPOSAL OF (SHARES|INTEREST)|REDUCTION (IN|OF)|"
                      r"SHARES SOLD|STAKE REDUC)", re.I)


def _norm_cls(c):
    """分类字段归一化：Poll Results 视为已单独命中，不再触发 Results 兜底"""
    return (c.lower().replace("poll results", "pollresult")
            .replace("voting results", "pollresult"))


def stock_id_map(codes):
    p = os.path.join(CACHE, "hkexnews_ids.json")
    known = json.load(open(p)) if os.path.exists(p) else {}
    todo = [c for c in codes if c not in known]

    def one(c):
        try:
            raw = get(f"https://www1.hkexnews.hk/search/prefix.do?callback=cb&lang=EN&type=A"
                      f"&name={c}&market=SEHK", timeout=12,
                      referer="https://www1.hkexnews.hk/", retries=1)
            m = re.search(r"\{.*\}", raw.decode("utf-8", "ignore"), re.S)
            if m:
                info = json.loads(m.group(0)).get("stockInfo") or []
                if info:
                    return c, info[0]["stockId"]
        except Exception:
            pass
        return c, None

    if todo:
        print(f"  resolving hkexnews ids for {len(todo)} codes ...", flush=True)
        with ThreadPoolExecutor(max_workers=6) as ex:
            for c, sid in ex.map(one, todo):
                if sid:
                    known[c] = sid
        json.dump(known, open(p, "w"))
    return known


def hkex_announcements(codes, days=2):
    ids = stock_id_map(codes)
    end = dt.date.today(); start = end - dt.timedelta(days=days)

    def one(c):
        sid = ids.get(c)
        if not sid:
            return c, []
        url = ("https://www1.hkexnews.hk/search/titleSearchServlet.do?sortDir=0"
               "&sortByOptions=DateTime&category=0&market=SEHK"
               f"&stockId={sid}&documentType=-1&fromDate={start:%Y%m%d}&toDate={end:%Y%m%d}"
               "&title=&searchType=0&t1code=-2&t2Gcode=-2&t2code=-2&rowRange=50&lang=EN")
        try:
            raw = get(url, timeout=25, referer="https://www1.hkexnews.hk/", retries=2)
            arr = json.loads(json.loads(raw.decode("utf-8", "ignore"))["result"])
        except Exception:
            return c, []
        items = []
        for a in arr:
            cls = re.sub(r"\s*\n\s*", " ", re.sub(r"&#x2f;", "/", a.get("LONG_TEXT") or "")).strip()
            title = re.sub(r"\s*\n\s*", " ", (a.get("TITLE") or "")).strip()
            title = re.sub(r"\s{2,}", " ", title)
            label, impact = "其他", 0
            for k, lb, im in ANN_CLASS_IMPACT:
                if k.lower() in _norm_cls(cls):
                    label, impact = lb, im
                    break
            if label == "其他":           # 分类缺失时用标题兜底
                for k, lb, im in ANN_CLASS_IMPACT:
                    if k.lower() in title.lower():
                        label, impact = lb, im
                        break
            elif label == "内幕消息":
                # 港股业绩公告常被归入 [Inside Information]，用标题升级为业绩类
                if re.search(r"(FINANCIAL )?RESULTS?\b|QUARTERLY RESULTS|INTERIM RESULTS|"
                             r"ANNUAL RESULTS|UNAUDITED.*RESULTS", title, re.I):
                    label, impact = "业绩公告", 1
                elif re.search(r"PROFIT (WARNING|ALERT)|LOSS|DECLINE|IMPAIRMENT", title, re.I):
                    label, impact = "盈利警告", -3
            if label in ("其他", "权益披露", "股权变动") and DI_PAT.search(title):
                if BUY_PAT.search(title):
                    label, impact = "大股东增持", 2
                elif SELL_PAT.search(title):
                    label, impact = "大股东减持", -2
                else:
                    label, impact = "权益披露", 0
            procedural = label in ("月报表", "翌日披露", "投票结果", "股东大会",
                                   "董事会会议", "通函", "代表委任", "暂停过户", "组织章程")
            items.append(dict(dt=a.get("DATE_TIME"), d=a.get("DATE"), title=title[:160], cls=cls,
                              label=label, impact=0 if procedural else impact,
                              procedural=procedural,
                              link="https://www1.hkexnews.hk" + (a.get("FILE_LINK") or "")))
        return c, items

    out = {}
    print(f"  fetching HKEXnews announcements for {len(codes)} codes ...", flush=True)
    with ThreadPoolExecutor(max_workers=6) as ex:
        for c, items in ex.map(one, codes):
            out[c] = items
    return out


# ------------------------------------------------------------------ 美股全市场清单
US_DROP = re.compile(
    r"\b(ETF|ETN|Exchange[- ]Traded|Fund|Funds|Warrant|Warrants|Subscription Right|"
    r"Preferred|Preference|Depositary|Depositor|Notes?\b|Bond|Debenture|"
    r"Acquisition Corp|Acquisition Company|Blank Check|SPAC|Closed[- ]End|Royalty Trust|"
    r"Beneficial Interest|Stapled|Convertible|Perpetual|Subordinated|Trust Preferred|"
    r"Units?\b|Rights?\b|Trust\b)", re.I)
US_DROP_NAME = re.compile(r"(iShares|SPDR|Vanguard|Invesco|ProShares|Direxion|Global X|"
                          r"WisdomTree|Schwab|VanEck|ARK |Simplify|YieldMax|GraniteShares|"
                          r"Defiance|First Trust|Xtrackers)", re.I)


def us_universe():
    def fetch():
        rows = []
        for exch in ("NASDAQ", "NYSE", "AMEX"):
            try:
                raw = get(f"https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=25"
                          f"&offset=0&download=true&exchange={exch}", timeout=90,
                          head=["Accept: application/json"], retries=3)
                r = ((json.loads(raw).get("data") or {}).get("rows") or [])
                print(f"  [{exch}] raw {len(r)}")
                rows += r
            except Exception as e:
                print(f"  ! {exch} fail {e}", file=sys.stderr)
        return rows

    rows = cache_json("us_screener.json", 3600 * 8, fetch) or []
    keep, seen = [], set()
    for r in rows:
        sym = (r.get("symbol") or "").strip()
        nm = (r.get("name") or "").strip()
        if not sym or not nm or re.search(r"[\^/]", sym):
            continue
        if US_DROP.search(nm) or US_DROP_NAME.search(nm):
            continue
        s = sym.replace(".", "-")
        if s in seen:
            continue
        seen.add(s)
        keep.append(dict(symbol=s, name=nm, sector=r.get("sector") or "",
                         industry=r.get("industry") or "",
                         mcap=num((r.get("marketCap") or "0").replace(",", "")),
                         country=r.get("country") or ""))
    print(f"  [US] universe {len(keep)} (raw {len(rows)}, 剔除非普通股 {len(rows)-len(keep)})")
    return keep


# ------------------------------------------------------------------ 美股卖空
def enrich_us_short(top):
    p = os.path.join(CACHE, "us_short_interest.json")
    cache = json.load(open(p)) if os.path.exists(p) else {}
    stale = (time.time() - os.path.getmtime(p) > 3600 * 12) if os.path.exists(p) else True

    def one(sym):
        if not stale and sym in cache:
            return sym, cache[sym]
        try:
            raw = get(f"https://api.nasdaq.com/api/quote/{sym}/short-interest?assetclass=stocks",
                      timeout=12, referer="https://www.nasdaq.com/", retries=1)
            rs = (((json.loads(raw).get("data") or {}).get("shortInterestTable") or {})
                  .get("rows") or [])
            if rs:
                v = rs[0]
                return sym, dict(interest=num((v.get("interest") or "").replace(",", "")),
                                 dtc=num(v.get("daysToCover")),
                                 date=v.get("settlementDate"),
                                 avg=num((v.get("avgDailyShareVolume") or "").replace(",", "")))
        except Exception:
            pass
        return sym, None

    syms = [s for s in top["code"].tolist() if stale or s not in cache]
    if syms:
        print(f"  [US] short-interest fetch {len(syms)} symbols ...", flush=True)
        with ThreadPoolExecutor(max_workers=6) as ex:
            for k, v in ex.map(one, syms):
                cache[k] = v
        json.dump(cache, open(p, "w"))
    for col in ("short_interest", "days_to_cover", "short_si_date", "short_pct_float"):
        top[col] = None
    for i, r in top.iterrows():
        c = cache.get(r["code"])
        if not c:
            continue
        top.at[i, "short_interest"] = c.get("interest")
        top.at[i, "days_to_cover"] = c.get("dtc")
        top.at[i, "short_si_date"] = c.get("date")
        if c.get("interest") and r.get("mcap") and r["price"]:
            so = r["mcap"] * 1e8 / r["price"]
            top.at[i, "short_pct_float"] = round(c["interest"] / so * 100, 2)
    print(f"  [US] short-interest ok={sum(1 for v in cache.values() if v)}/{len(cache)}")
    return top


# ------------------------------------------------------------------ 美股 FINRA 卖空成交量
def finra_short_ratio():
    """FINRA 每日卖空成交量占比（short volume / total volume）
    覆盖全部市场（Nasdaq 接口只支持纳斯达克上市股，此源可补齐 NYSE/AMEX）
    文件地址规律：https://cdn.finra.org/equity/regsho/daily/CNMSshvol{YYYYMMDD}.txt
    """
    def fetch():
        # 从今天往前找最近一个有数据的交易日
        for back in range(0, 8):
            d = dt.date.today() - dt.timedelta(days=back)
            url = f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{d:%Y%m%d}.txt"
            try:
                raw = get(url, timeout=60, retries=2)
                txt = raw.decode("utf-8", "ignore")
                if "ShortVolume" in txt and len(txt) > 1000:
                    mp, latest = {}, None
                    for ln in txt.split("\n")[1:]:
                        f = ln.split("|")
                        if len(f) < 6:
                            continue
                        try:
                            sv = float(f[2] or 0); tv = float(f[4] or 0)
                        except ValueError:
                            continue
                        if tv <= 0:
                            continue
                        mp[f[1]] = mp.get(f[1], 0.0) + sv / tv
                        latest = f[0]
                    if mp:
                        print(f"  [US] FINRA short-volume {d} ({latest}) symbols={len(mp)}")
                        return dict(date=latest, ratio={k: round(v * 100, 2) for k, v in mp.items()})
            except Exception:
                continue
        return None

    v = cache_json("finra_short_ratio.json", 3600 * 6, fetch)
    return (v or {}).get("ratio", {}), (v or {}).get("date")


# ------------------------------------------------------------------ 美股 SEC
SEC_FORM_LABEL = {
    "8-K": ("重大事项", 0), "8-K/A": ("重大事项", 0), "10-Q": ("季报", 1), "10-K": ("年报", 1),
    "6-K": ("海外公司公告", 0), "20-F": ("年报(外企)", 1), "424B3": ("增发招股书", -1),
    "424B4": ("IPO招股书", 0), "424B5": ("增发招股书", -1), "S-1": ("注册上市", -1),
    "DEF 14A": ("股东大会", 0), "SC 13D": ("大股东持股5%+", 1), "SC 13G": ("机构持股5%+", 0),
    "SC 13D/A": ("大股东持股变更", 0), "SC 13G/A": ("机构持股变更", 0),
    "4": ("内部人交易", 0), "144": ("内部人减持申报", 0), "S-3": ("增发注册", -1),
    "S-8": ("股权激励", 0), "425": ("并购沟通", 0), "15-12B": ("退市登记", -3),
    "25-NSE": ("摘牌/终止登记", -2), "NT 10-Q": ("季报延期", -2), "NT 10-K": ("年报延期", -2),
    "DEFA14A": ("股东会补充材料", 0), "DEF 14A": ("股东大会", 0), "PRE 14A": ("股东大会", 0),
    "SC 13E3": ("私有化/并购", 0), "SC TO-T": ("要约收购", 0), "S-1/A": ("注册上市", -1),
    "10-Q/A": ("季报修订", 0), "10-K/A": ("年报修订", 0), "8-K12B": ("分拆/重组", 0),
    "F-1": ("外企上市", 0), "F-3": ("外企增发", -1),
    "13F-HR": ("机构持仓季报", 0), "13F-HR/A": ("机构持仓季报", 0),
    "N-PX": ("机构投票记录", 0), "EFFECT": ("注册生效", 0),
    "UPLOAD": ("文件上传", 0), "CORRESP": ("SEC往来函件", 0),
    "ARS": ("年报(印刷版)", 0), "11-K": ("员工福利计划年报", 0),
    "SD": ("专业申报", 0), "AW": ("豁免申请", 0), "RW": ("撤回申请", 0),
    "8-K12B": ("分拆/重组", 0), "10-12B": ("终止登记", -2),
}


def sec_cik_map():
    def f():
        raw = get("https://www.sec.gov/files/company_tickers.json", timeout=60, ua=SEC_UA)
        d = json.loads(raw)
        return {v["ticker"].upper(): dict(cik=str(v["cik_str"]).zfill(10), title=v["title"])
                for v in d.values()}
    return cache_json("sec_cik.json", 86400 * 7, f) or {}


_client = None


def sec_client():
    global _client
    if _client is None:
        try:
            from curl_cffi import requests as creq
            _client = creq.Session(impersonate="chrome")
        except Exception:
            _client = False
    return _client


_sec_lock = threading.Lock()
_sec_last = [0.0]


def _sec_throttle():
    """SEC 限速：全局 ≤8 req/s"""
    with _sec_lock:
        gap = 0.125 - (time.time() - _sec_last[0])
        if gap > 0:
            time.sleep(gap)
        _sec_last[0] = time.time()


_LIMIT_PAT = b"You\xe2\x80\x99ve Exceeded the SEC"  # You’ve Exceeded the SEC


def sec_get(url, timeout=20):
    for attempt in range(5):
        _sec_throttle()
        body = None
        s = sec_client()
        if s:
            try:
                r = s.get(url, timeout=timeout,
                          headers={"User-Agent": SEC_UA, "Accept-Encoding": "gzip, deflate"})
                if r.status_code == 200:
                    body = r.content
            except Exception:
                body = None
        if body is None:
            try:
                body = get(url, timeout=timeout, ua=SEC_UA, retries=1)
            except Exception:
                body = None
        if body and b"Exceeded the SEC" not in body and b"<title>SEC.gov | Request Rate" not in body:
            return body
        time.sleep(8 * (attempt + 1))
    raise RuntimeError(f"SEC throttled: {url}")


def _v(block, tag):
    m = re.search(rf"<{tag}>(.*?)</{tag}>", block, re.S)
    if not m:
        return None
    m2 = re.search(r"<value>(.*?)</value>", m.group(1), re.S)
    return (m2.group(1) if m2 else m.group(1)).strip()


def parse_form4(xml):
    owner = html.unescape(_tag_text(xml, "rptOwnerName") or "")
    is_dir = _tag_text(xml, "isDirector") == "true"
    is_off = _tag_text(xml, "isOfficer") == "true"
    title = html.unescape(_tag_text(xml, "officerTitle") or ("董事" if is_dir else ""))
    txs = []
    for m in re.finditer(r"<nonDerivativeTransaction>(.*?)</nonDerivativeTransaction>", xml, re.S):
        b = m.group(1)
        code = _v(b, "transactionCode")
        if code not in ("P", "S", "M", "A", "F", "G", "D", "C", "X"):
            continue
        txs.append(dict(code=code, shares=num(_v(b, "transactionShares")),
                        price=num(_v(b, "transactionPricePerShare")),
                        ad=_v(b, "transactionAcquiredDisposedCode"),
                        after=num(_v(b, "sharesOwnedFollowingTransaction"))))
    txs = [t for t in txs if (t["shares"] or 0) > 0]
    buy = sum(t["shares"] or 0 for t in txs if t["code"] == "P")
    sell = sum(t["shares"] or 0 for t in txs if t["code"] == "S")
    amt = sum((t["shares"] or 0) * (t["price"] or 0) for t in txs if t["code"] in ("P", "S"))
    px = [(t["price"] or 0) for t in txs if t["code"] in ("P", "S") and t["price"]]
    return dict(owner=owner, title=title, is_dir=is_dir, is_off=is_off,
                buy=buy, sell=sell, amount=round(amt), n=len(txs),
                vwap=round(sum(px) / len(px), 2) if px else None,
                date=_tag_text(xml, "periodOfReport"))


def _tag_text(x, t):
    m = re.search(rf"<{t}[^>]*>(.*?)</{t}>", x, re.S)
    return re.sub(r"<[^>]+>", "", m.group(1)).strip() if m else None


def sec_company_events(cik, days=2, max_form4=4):
    sub_cache = os.path.join(CACHE, "sec_sub", f"{cik}.json")
    os.makedirs(os.path.dirname(sub_cache), exist_ok=True)
    fresh = os.path.exists(sub_cache) and time.time() - os.path.getmtime(sub_cache) < 3600 * 6
    data = None
    if fresh:
        try:
            data = json.load(open(sub_cache))
        except Exception:
            data = None
    if data is None:
        try:
            data = json.loads(sec_get(f"https://data.sec.gov/submissions/CIK{cik}.json", timeout=25))
            json.dump(data, open(sub_cache, "w"))
        except Exception:
            return dict(filings=[], form4=[], n=0)
    rec = data.get("filings", {}).get("recent") or {}
    forms = rec.get("form", []); dates = rec.get("filingDate", [])
    acc = rec.get("accessionNumber", []); doc = rec.get("primaryDocument", [])
    desc = rec.get("primaryDocDescription", [])
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    out, f4links = [], []
    for i, fm in enumerate(forms):
        if i >= len(dates):
            break
        if dates[i] < since:
            break
        if fm not in SEC_FORM_LABEL:
            continue
        lab, imp = SEC_FORM_LABEL[fm]
        a = acc[i].replace("-", "")
        link = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{a}/{doc[i]}"
        d0 = (desc[i] or "")[:120]
        # 25 / 25-NSE / 15-12B 多为债券、优先股等非普通股类的终止登记，与股票脱钩
        if fm in ("25", "25-NSE", "15-12B") and not re.search(
                r"(common stock|ordinary shares|class a|class b|class c|notes due|"
                r"depositary|warrant|unit|preferred)", d0, re.I):
            continue
        out.append(dict(form=fm, label=lab, dt=dates[i], impact=imp,
                        desc=d0[:80], link=link))
        if fm == "4" and len(f4links) < max_form4:
            f4links.append(link)
    trades = []
    for lk in f4links:
        base = lk.rsplit("/", 1)[0]
        fname = lk.rsplit("/", 1)[1]
        for cand in (f"{base}/{fname.replace('xslF345X06/', '')}",
                     lk.replace("xslF345X06/", "")):
            try:
                xml = sec_get(cand, timeout=15).decode("utf-8", "ignore")
                if "<ownershipDocument" in xml:
                    trades.append(parse_form4(xml))
                    break
            except Exception:
                continue
    return dict(filings=out, form4=trades, n=len(out))


def enrich_us_sec(top, uni_map):
    print(f"  [US] SEC EDGAR for {len(top)} companies ...", flush=True)

    def one(row):
        sym = row["code"]
        cik = uni_map.get(sym, {}).get("cik")
        if not cik:
            return sym, dict(filings=[], form4=[], n=0)
        try:
            return sym, sec_company_events(cik)
        except Exception as e:
            print(f"    ! sec {sym} {e}", file=sys.stderr)
            return sym, dict(filings=[], form4=[], n=0)

    res = {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        for sym, v in ex.map(one, [r for _, r in top.iterrows()]):
            res[sym] = v
    top["sec_count"] = 0; top["sec_list"] = ""
    top["insider_buy"] = 0.0; top["insider_sell"] = 0.0
    top["insider_amt"] = 0.0; top["insider_n"] = 0
    top["insider_txt"] = ""; top["ann_impact"] = 0; top["ann_key"] = ""
    top["ann_key_label"] = ""; top["ann_links"] = ""
    for i, r in top.iterrows():
        v = res.get(r["code"], {})
        fil = v.get("filings", []); f4 = v.get("form4", [])
        ev = [f for f in fil if f["form"] != "4"]
        top.at[i, "sec_count"] = len(ev)
        top.at[i, "sec_list"] = "|".join(
            f"[{f['dt'][5:]}] {f['form']} {f['label']}" + (f" {f['desc']}" if f["desc"] else "")
            for f in ev[:8])
        top.at[i, "ann_count"] = len(ev)
        top.at[i, "ann_impact"] = sum(f["impact"] for f in ev)
        key = [f for f in ev if f["impact"] != 0]
        if key:
            top.at[i, "ann_key"] = f"{key[0]['form']} {key[0]['label']}" + (
                f"：{key[0]['desc']}" if key[0]["desc"] else "")
            top.at[i, "ann_key_label"] = key[0]["label"]
        elif ev:
            top.at[i, "ann_key"] = f"{ev[0]['form']} {ev[0]['label']}"
            top.at[i, "ann_key_label"] = ev[0]["label"]
        top.at[i, "ann_links"] = "|".join(f["link"] for f in ev[:3])
        top.at[i, "insider_buy"] = sum(t["buy"] for t in f4)
        top.at[i, "insider_sell"] = sum(t["sell"] for t in f4)
        top.at[i, "insider_amt"] = sum(t["amount"] for t in f4)
        top.at[i, "insider_n"] = sum(t["n"] for t in f4)
        top.at[i, "insider_txt"] = "；".join(
            f"{t['owner']}{'(' + t['title'] + ')' if t['title'] else ''}"
            f"{'增持' if t['buy'] >= t['sell'] else '减持'}"
            f"{int(max(t['buy'], t['sell'])):,}股"
            f"{'@$%.2f' % t['vwap'] if t.get('vwap') else ''}"
            for t in f4 if (t['buy'] or t['sell']))
    return top


# ------------------------------------------------------------------ 选股：50 + 10
TOP_N = 50          # 成交额前 50
EXTRA_N = 10        # 大市值异动补充 10
EXTRA_MCAP = 100.0  # 市值门槛：100 亿（港股 HKD 亿 / 美股 USD 亿）

NAME_ETF = re.compile(r"ETF|ETF-R|-R$|^X\d|基金|基金单位")


def _turnover_score(df):
    """成交额的稳健位置分（相对全市场），映射到 0-100。"""
    x = np.log1p(df["turnover"].clip(lower=1))
    med, mad = x.median(), (x - x.median()).abs().median() * 1.4826
    z = ((x - med) / (mad if mad and mad > 0 else x.std() or 1)).clip(-3, 3)
    return (z + 3) / 6 * 100


def _gauss_pos(df):
    """涨跌幅的稳健位置分：0=全市场最跌，100=最涨。"""
    p = df["pct"].clip(-30, 30)
    med, mad = p.median(), (p - p.median()).abs().median() * 1.4826
    z = ((p - med) / (mad if mad and mad > 0 else p.std() or 1)).clip(-3, 3)
    return (z + 3) / 6 * 100


def _pos(df, col, ref, fallback=None):
    """把右偏指标（换手率、振幅）按对数刻度映射到 0-100。

    ref 是全市场的参考上限（约 99 分位），跨日稳定，不受当日入榜样本影响。
    用 log1p 压缩长尾，避免单只异动股把刻度拉爆。
    """
    x = pd.to_numeric(df.get(col), errors="coerce")
    if fallback is not None:
        x = x.where(x > 0, np.nan).fillna(fallback)
    x = x.clip(lower=0).fillna(0)
    ref = max(float(ref or 0), 1e-6)
    return (np.log1p(x) / np.log1p(ref)).clip(0, 1).mul(100).round(1)


def _market_ref(df):
    """全市场刻度参考值：换手率取 99.5 分位（避免个别妖股拉爆刻度），振幅取 99 分位。"""
    out = {}
    for c, q in (("tr", 0.995), ("amp", 0.99)):
        x = pd.to_numeric(df.get(c), errors="coerce").clip(lower=0)
        out[c] = float(x.quantile(q)) if x.notna().sum() >= 20 else None
    return out


def pick_top(df, extra_mcap=EXTRA_MCAP, top_n=TOP_N, extra_n=EXTRA_N, min_to_yi=None):
    """筛选口径：成交额 Top50 + 10 只「市值≥门槛 · 放量最显著 / 股价波动最大」。

    异动分（0-100）= 0.55 × 量能强度 + 0.45 × 价格波动
      量能强度：换手率（成交额 / 流通市值）在全市场中的稳健位置
                —— 港股行情不提供 20 日均量，换手率是可得的最接近「相对放量」的口径
      价格波动：振幅位置 60% + 涨跌幅相对全市场偏离 40%
    补充池为「市值达标 + 成交额有下限」的标的，避免选出涨得凶但无人交易的冷门票。
    返回 (最终名单, 统计 dict)。
    """
    df = df.copy()
    _ref = _market_ref(df)
    df["_to_pos"] = _turnover_score(df)

    tr = pd.to_numeric(df.get("tr"), errors="coerce")
    df["_turn"] = tr
    df["_liq"] = _pos(df, "tr", _ref.get("tr"))                    # 量能强度（换手率）
    df["_amp_pos"] = _pos(df, "amp", _ref.get("amp"), fallback=df["pct"].abs() * 2)  # 波动强度
    mv = _gauss_pos(df)
    df["_mv_pos"] = ((mv - 50).abs() * 2).clip(0, 100)  # 涨跌越极端越高，方向不限

    df["_vola"] = (df["_amp_pos"] * 0.65 + df["_mv_pos"] * 0.35).round(1)
    # 两个维度各占一半，但取「较强的一维」加权，避免单靠振幅就冲到顶
    df["_abn"] = (df[["_liq", "_vola"]].max(axis=1) * 0.55
                  + df[["_liq", "_vola"]].mean(axis=1) * 0.45).round(1)

    base = df.sort_values("turnover", ascending=False).head(top_n).copy()
    base["tier"] = f"成交额 Top{top_n}"

    top_last = float(base["turnover"].min())
    floor = (min_to_yi * 1e8) if min_to_yi else top_last * 0.15
    floor = max(floor, top_last * 0.05)
    pool = df[(df["mcap"] >= extra_mcap) & (df["turnover"] >= floor)
              & (~df["code"].isin(base["code"]))].copy()

    # 只剔除「确实冷清」的标的：异动分过低说明量能与波动都不突出。
    # 旧口径卡的是 _liq(换手率)——那是量能单维，会把「市值大、换手不高但暴涨放量」
    # 的真异动股(如小市值生物科技单日翻倍)挡在门外；改用综合 _abn 后不再漏。
    if len(pool) > extra_n * 2:
        pool = pool[pool["_abn"] >= 35]

    mc = np.log1p(pool["mcap"].clip(lower=1)) if len(pool) else pd.Series(dtype=float)
    if len(pool):
        mc_pos = ((mc - mc.median()) / (mc.std() or 1)).clip(-3, 3)
        mc_pos = (mc_pos + 3) / 6 * 100
        pool["_pick"] = (pool["_abn"] * 0.70 + pool["_to_pos"] * 0.15 + mc_pos * 0.15).round(1)
        extra = pool.sort_values(["_pick", "turnover"], ascending=False).head(extra_n).copy()
    else:
        extra = pool
    extra["tier"] = f"大市值异动（市值≥{extra_mcap:.0f}亿）"

    # 名次：成交额 Top50 保持成交额顺序，补充名单按异动分排在后面
    out = pd.concat([
        base.assign(_ord=range(len(base))),
        extra.assign(_ord=range(len(base), len(base) + len(extra)))
    ], ignore_index=True)
    out["vol_ratio20"] = pd.to_numeric(out["tr"], errors="coerce").round(2)

    def _why(r):
        bits = []
        if r["_liq"] >= 70:
            bits.append("换手显著放大")
        if r["_amp_pos"] >= 70:
            bits.append("振幅居前")
        if r["_mv_pos"] >= 70:
            bits.append("涨跌幅极端")
        if not bits:
            bits.append("量价均高于常态")
        return "、".join(bits[:2])

    out["_why"] = out.apply(_why, axis=1)

    stat = dict(top_n=len(base), extra_n=len(extra), total=len(out), extra_mcap=extra_mcap,
                floor_yi=round(float(floor) / 1e8, 2),
                pool_n=int(len(pool)),
                extra_names=[f"{r['name']}({r['code']})" for _, r in out.iloc[len(base):].iterrows()],
                extra_why=[r["_why"] for _, r in out.iloc[len(base):].iterrows()],
                # 候选池里「差一点入榜」的前 8 只：日报里可核查为什么落选
                pool_watch=[f"{r['name']}({r['code']}) 异动{r['_abn']:.0f}"
                            for _, r in pool[~pool["code"].isin(extra["code"])]
                            .nlargest(8, "_pick").iterrows()] if len(pool) else [])
    return out.reset_index(drop=True), stat


# ------------------------------------------------------------------ main
def main(market):
    today = dt.date.today().isoformat()
    meta = {"market": market.upper(),
            "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "rule": (f"成交额 Top{TOP_N} + {EXTRA_N} 只市值≥{EXTRA_MCAP:.0f}亿（"
                     f"{'HK$' if market == 'hk' else 'US$'}）的放量/波动最显著个股"
                     f"（排除 ETF/基金/优先股/权证等非普通股）")}

    if market == "hk":
        codes, _ = hk_universe()
        print(f"[HK] universe {len(codes)}")
        rows = qq_batch(codes, "hk")
        print(f"[HK] quotes {len(rows)}")
        df = pd.DataFrame(rows)
        top = df[(df["turnover"] > 0) & (df["price"] > 0)].copy()
        # ETF / 杠杆反向产品先剔除，再在全市场（含未入榜标的）上算异动分
        top = top[~top["name"].astype(str).str.contains(NAME_ETF, regex=True, na=False)]
        top, stat = pick_top(top, extra_mcap=EXTRA_MCAP)
        meta["pick_stat"] = stat
        print(f"[HK] pick {stat['total']} = top{stat['top_n']} + {stat['extra_n']} 异动")

        shorts, sdate = sfc_short()
        meta["short_data_date"] = sdate
        ann = hkex_announcements(top["code"].tolist(), days=2)
        meta["ann_total"] = sum(len(v) for v in ann.values())
        print(f"[HK] SFC short {len(shorts)} @ {sdate}; announcements {meta['ann_total']}")

        for i, r in top.iterrows():
            s = shorts.get(r["code"])
            top.at[i, "short_shares"] = s["shares"] if s else None
            top.at[i, "short_value"] = s["value"] if s else None
            so = (r["mcap"] * 1e8 / r["price"]) if r["mcap"] and r["price"] else None
            top.at[i, "short_pct_cap"] = round(s["shares"] / so * 100, 2) if s and so else None
            items = ann.get(r["code"], [])
            key_items = [a for a in items if not a.get("procedural")]
            top.at[i, "ann_count"] = len(key_items)
            top.at[i, "ann_all_count"] = len(items)
            top.at[i, "ann_list"] = "|".join(f"[{a['dt'][:5]}] {a['label']}：{a['title'][:110]}"
                                             for a in key_items[:12])
            top.at[i, "ann_proc"] = len(items) - len(key_items)
            top.at[i, "ann_impact"] = sum(a["impact"] for a in key_items)
            key = [a for a in key_items if a["impact"] != 0]
            top.at[i, "ann_key"] = (key[0]["title"][:70] if key else
                                    (key_items[0]["title"][:70] if key_items else ""))
            top.at[i, "ann_key_label"] = (key[0]["label"] if key else
                                          (key_items[0]["label"] if key_items else ""))
            di = [a for a in items if a["label"] in ("大股东增持", "大股东减持", "权益披露")]
            top.at[i, "di_count"] = len(di)
            top.at[i, "di_list"] = "|".join(f"{a['dt'][:5]} {a['label']}: {a['title'][:50]}"
                                            for a in di[:3])
            top.at[i, "di_net"] = sum(a["impact"] for a in di)
            top.at[i, "ann_links"] = "|".join(a["link"] for a in key_items[:12])
            top.at[i, "ann_links_all"] = "|".join(a["link"] for a in items[:12])
        top["insider_buy"] = 0; top["insider_sell"] = 0; top["insider_amt"] = 0
        top["insider_n"] = 0; top["insider_txt"] = ""
        meta["universe_size"] = len(codes)
    else:
        uni = us_universe()
        uni_map = {k["symbol"]: k for k in uni}
        cik = sec_cik_map()
        hit = 0
        for k in uni:
            c = cik.get(k["symbol"]) or cik.get(k["symbol"].replace("-", "."))
            if c:
                k["cik"] = c["cik"]; hit += 1
        print(f"  [US] CIK matched {hit}/{len(uni)}")
        print(f"[US] quoting {len(uni)} symbols ...")
        rows = qq_batch([f"us{k['symbol']}" for k in uni], "us", workers=6)
        print(f"[US] quotes {len(rows)}")
        df = pd.DataFrame(rows)
        df = df[(df["turnover"] > 0) & (df["price"] > 0)]
        # 美股 screener 已剔除 ETF 等非普通股，此处直接在全市场上算异动分
        top, stat = pick_top(df.copy(), extra_mcap=EXTRA_MCAP)
        meta["pick_stat"] = stat
        print(f"[US] pick {stat['total']} = top{stat['top_n']} + {stat['extra_n']} 异动")
        top["sector"] = top["code"].map(lambda s: uni_map.get(s, {}).get("sector", ""))
        top["industry"] = top["code"].map(lambda s: uni_map.get(s, {}).get("industry", ""))
        top = enrich_us_short(top)
        ratio, fdate = finra_short_ratio()
        meta["finra_short_date"] = fdate
        top["short_vol_ratio"] = top["code"].map(lambda s: ratio.get(s))
        top = enrich_us_sec(top, uni_map)
        top["di_count"] = top["insider_n"]
        top["di_list"] = top["insider_txt"]
        top["di_net"] = 0
        meta["universe_size"] = len(uni)

    top["rank"] = top.index + 1
    top["turnover_yi"] = (top["turnover"] / 1e8).round(2)
    rng = (top["w52h"] - top["w52l"]).replace(0, pd.NA)
    top["pos52"] = ((top["price"] - top["w52l"]) / rng * 100).clip(0, 100).round(1)
    top["from_high"] = ((top["price"] / top["w52h"] - 1) * 100).round(1)
    top["gap"] = ((top["open"] / top["prev"] - 1) * 100).round(2)

    csv_p = os.path.join(OUT, f"{market}_{today}.csv")
    top.to_csv(csv_p, index=False, encoding="utf-8-sig")
    meta["rows"] = len(top)
    meta["total_turnover_bn"] = round(top["turnover"].sum() / 1e8, 1)
    try:
        qt = pd.Series([str(x) for x in top["quote_time"].dropna()])
        meta["trade_date"] = qt.str[:10].mode().iloc[0] if len(qt) else None
    except Exception:
        meta["trade_date"] = None
    json.dump({"meta": meta, "data": top.astype(object).where(pd.notna(top), None).to_dict("records")},
              open(os.path.join(OUT, f"{market}_{today}.json"), "w"), ensure_ascii=False, default=str)
    print(f"[{market.upper()}] saved {csv_p} rows={len(top)} "
          f"total_turnover={meta['total_turnover_bn']}亿")
    return top


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--market", default="both")
    a = ap.parse_args()
    for m in (["hk", "us"] if a.market == "both" else [a.market]):
        main(m)
