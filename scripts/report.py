#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""report.py — 生成港/美股「成交额 Top50 + 大市值异动 10 只」每日报告（v4）

章节（港股 / 美股章节号略有差异）：
  〇、名单构成（Top50 成交额 + 10 只大市值异动）
  一、利好标的   二、利空标的
  三、成交量分析（放量/缩量 · 量比 · 波动率变化）
  四、解禁分析（仅港股；港股通标的未来 3 个月解禁，一周内高亮）
  五、重要公告速览   六、增减持
  七、投资建议   八、资金主线
  九、港股通南向资金（仅港股；美股该位置为 九、期权成交分析）
  十、期权成交分析（交易所期权链 · 异动行权价/到期日）
  十一、卖空与空头持仓分析
  十二、名单全明细

  港股：三、成交量 → 四、解禁 → 五、公告 → … → 九、南向 → 十、期权 → 十一、卖空 → 十二、明细
  美股：三、成交量 → 五、公告 → … → 九、期权 → 十、卖空 → 十一、明细
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import json, os, sys, re, html as H, datetime as dt
import pandas as pd
import numpy as np
from analyzer import analyze, reasons_row
from movers import build_block as build_movers

from paths import OUT, REPORTS as REPORT_DIR
os.makedirs(REPORT_DIR, exist_ok=True)

MKT = {
    "hk": dict(title="港股", cur="HK$", full="香港交易所 · 主板 + GEM 全体 HKD 计价普通股",
               short_name="淡仓占已发行股本", short_src="证监会 SFC 淡仓申报汇总（周频）",
               own_name="大股东权益披露",
               rules="成交额 Top50 + 10 只市值≥100 亿港元的放量 / 波动最显著个股 · 已排除 ETF / 杠杆反向产品"),
    "us": dict(title="美股", cur="US$", full="NYSE + Nasdaq + AMEX 全体普通股",
               short_name="做空占流通股", short_src="Nasdaq 做空兴趣（双周频）",
               own_name="内部人（Form 4）增减持",
               rules="成交额 Top50 + 10 只市值≥100 亿美元的放量 / 波动最显著个股 · 已排除 ETF / 基金 / 优先股 / 权证"),
}


from market_pipeline import SEC_FORM_LABEL as _SEC_LABELS
label_map = {k: v[0] for k, v in _SEC_LABELS.items()}

US_FORM_IMPACT = {
    "8-K": 0, "8-K/A": 0, "10-Q": 2, "10-K": 2, "10-Q/A": 1, "10-K/A": 1,
    "6-K": 1, "20-F": 2, "424B3": -2, "424B4": 0, "424B5": -2,
    "S-1": -1, "S-1/A": -1, "S-3": -2, "S-4": 0, "S-8": 0,
    "DEF 14A": 0, "DEFA14A": 0, "PRE 14A": 0,
    "SC 13D": 2, "SC 13D/A": 1, "SC 13G": 0, "SC 13G/A": 0,
    "4": 0, "144": 0, "15-12B": -3, "25-NSE": -2, "25": -2, "10-12B": -2,
    "NT 10-Q": -2, "NT 10-K": -2, "13F-HR": 0, "13F-HR/A": 0,
    "ARS": 0, "F-1": 0, "F-3": -1, "EFFECT": 0, "8-K12B": 0,
}


def _f(x):
    try:
        v = float(x)
        return None if v != v else v
    except Exception:
        return None


ANN_WINDOW_H = 24


def _dt_ok(s, now=None):
    """公告 / 权益披露时间戳是否落在过去 24 小时内。
    支持 '2026/12/01 16:52'、'2026-12-01 16:52'、'[12/01]'（无年份，视为当年）"""
    if not s:
        return False
    now = now or dt.datetime.now()
    s = str(s).strip().strip("[]")
    for fmt in ("%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y/%m/%d", "%Y-%m-%d"):
        try:
            t = dt.datetime.strptime(s, fmt)
            return now - dt.timedelta(hours=ANN_WINDOW_H) <= t <= now + dt.timedelta(minutes=10)
        except ValueError:
            continue
    m = re.match(r"^(\d{1,2})[-/](\d{1,2})$", s)
    if m:                                  # 只有 MM-DD / MM/DD：按当年补全
        try:
            mo, da = int(m.group(1)), int(m.group(2))
            t = dt.datetime(now.year, mo, da)
            if t > now + dt.timedelta(days=1):      # 跨年回退
                t = dt.datetime(now.year - 1, mo, da)
            return now - dt.timedelta(hours=ANN_WINDOW_H + 12) <= t <= now
        except ValueError:
            return False
    return False


def fmt_turn(v):
    v = _f(v) or 0
    return f"{v:,.0f}亿" if v >= 1 else f"{v:.2f}亿"


def esc(s):
    return H.escape(str(s or "")).replace("&#x27;", "'")


THEMES_HK = {
    "AI · 半导体": ["中芯", "华虹", "晶门", "ASM", "中兴", "长飞", "旭创", "光模块", "联想", "智谱", "寒武纪", "天数"],
    "互联网平台": ["腾讯", "阿里", "美团", "京东", "百度", "网易", "快手", "携程", "哔哩", "小米", "心动"],
    "金融": ["银行", "保险", "平安", "友邦", "汇丰", "港交所", "中信", "招商", "中国人寿", "众安", "中银"],
    "医药生物": ["药", "生物", "医疗", "康", "石药", "信达", "百济", "翰森", "晶泰", "三生"],
    "消费": ["蒙牛", "农夫", "海底捞", "安踏", "李宁", "泡泡玛特", "华润", "啤酒", "周大福", "美的", "海尔"],
    "汽车 · 新能源": ["比亚迪", "理想", "小鹏", "蔚来", "吉利", "长城", "宁德", "锂", "赣锋", "紫金"],
    "地产 · 基建": ["地产", "置业", "万科", "华润置地", "中国建筑", "中铁", "海螺", "水泥"],
}
THEMES_US = {
    "AI · 半导体": ["NVDA", "AMD", "MU", "AVGO", "TSM", "ARM", "MRVL", "INTC", "QCOM", "TXN", "AMAT", "LRCX", "KLAC", "ASML", "SNDK", "SMCI", "CRWV", "NBIS", "DELL"],
    "软件与云": ["MSFT", "ORCL", "CRM", "NOW", "SNOW", "PLTR", "CRWD", "PANW", "DDOG", "NET", "MDB", "ZS", "ADBE"],
    "互联网平台": ["GOOGL", "GOOG", "META", "AMZN", "NFLX", "SPOT", "RBLX", "DASH", "UBER", "ABNB", "PINS", "SNAP"],
    "金融": ["JPM", "BAC", "GS", "MS", "C", "WFC", "V", "MA", "AXP", "BLK", "SCHW", "COIN", "HOOD", "SOFI"],
    "医药生物": ["LLY", "JNJ", "MRK", "PFE", "ABBV", "UNH", "AMGN", "GILD", "VRTX", "MRNA", "HIMS"],
    "消费": ["WMT", "COST", "KO", "PEP", "PG", "MCD", "SBUX", "NKE", "TGT", "HD", "LOW"],
    "能源 · 电力": ["XOM", "CVX", "COP", "SLB", "OXY", "NEE", "CEG", "VST", "FSLR", "ENPH"],
    "汽车 · 出行": ["TSLA", "RIVN", "LCID", "F", "GM", "NIO", "XPEV", "LI", "LYFT"],
}


def _fmt_int(v):
    try:
        v = float(v)
    except Exception:
        return "—"
    if v >= 1e6:
        return f"{v/1e6:.2f}M"
    if v >= 1e4:
        return f"{v/1e3:.1f}K"
    return f"{v:,.0f}"


def build_sb_section(market, date):
    """港股通（南向）一周增减持板块。仅港股适用。"""
    if market != "hk":
        return ""
    p = os.path.join(OUT, f"{market}_{date}_southbound.json")
    head = '<h2>八、港股通南向资金 <small>近一周持股变化 · 仅统计榜内标的</small></h2>'
    if not os.path.exists(p):
        return head + '<div class="note">本期未获取到港股通持股数据。</div>'
    try:
        obj = json.load(open(p, encoding="utf-8"))
    except Exception:
        return head + '<div class="note">港股通数据解析失败。</div>'
    meta, rows = obj.get("meta") or {}, obj.get("data") or []
    if not rows:
        return head + f'<div class="note">港股通数据暂不可用（{esc(str(meta.get("error") or "无记录"))}）。</div>'

    # 当日涨跌幅（行情快照，用于对照南向资金方向）
    pool = {x.get("code"): x for x in json.load(
        open(os.path.join(OUT, f"{market}_{date}.json"), encoding="utf-8")).get("data", [])}

    def day_pct(code):
        return _f((pool.get(code) or {}).get("pct"))

    # 只保留当日榜内标的（南向快照文件可能残留历史标的）
    rows = [r for r in rows if r.get("code") in pool]
    have = [r for r in rows if r.get("pct_chg") is not None]
    inc = sorted([r for r in have if r["pct_chg"] > 0], key=lambda x: -x["pct_chg"])
    dec = sorted([r for r in have if r["pct_chg"] < 0], key=lambda x: x["pct_chg"])
    tot_pp = sum(r["pct_chg"] for r in have)
    added = sum(r["pct_chg"] for r in have if r["pct_chg"] > 0)
    cut = sum(r["pct_chg"] for r in have if r["pct_chg"] < 0)

    # 多周期（1w / 1m / 3m）净变动与覆盖数
    per = [("1w", "一周", "#2563eb"), ("1m", "一月", "#7c3aed"), ("3m", "三月", "#0891b2")]
    pmeta = meta.get("periods") or {}
    pstats = {}
    for k, lab, col in per:
        vals = [r.get(f"pct_{k}") for r in rows if r.get(f"pct_{k}") is not None]
        pstats[k] = dict(n=len(vals), net=sum(vals), inc=sum(1 for v in vals if v > 0),
                         dec=sum(1 for v in vals if v < 0),
                         date=(pmeta.get(k) or {}).get("date", "—"))

    # KPI
    kp = ['<div class="kpis">']
    kp.append(f'<div class="kpi"><div class="l">榜内覆盖</div><div class="v">{len(have)}<small>/{len(rows)}</small></div>'
              f'<div class="s">可对比标的数</div></div>')
    for k, lab, col in per:
        st = pstats[k]
        cls = "up" if st["net"] > 0 else ("dn" if st["net"] < 0 else "")
        kp.append(f'<div class="kpi"><div class="l">近{lab}净变动</div>'
                  f'<div class="v {cls}">{st["net"]:+.2f}<small>pp</small></div>'
                  f'<div class="s">增 {st["inc"]} / 减 {st["dec"]} 只</div></div>')
    # 最大单只（一周口径）
    if inc:
        kp.append(f'<div class="kpi"><div class="l">一周增持最多</div><div class="v up" style="font-size:17px">'
                  f'{esc(inc[0]["name"])}</div><div class="s">{inc[0]["pct_chg"]:+.2f} pp ｜ 持股 '
                  f'{inc[0]["sb_pct"]:.2f}%</div></div>')
    if dec:
        kp.append(f'<div class="kpi"><div class="l">一周减持最多</div><div class="v dn" style="font-size:17px">'
                  f'{esc(dec[0]["name"])}</div><div class="s">{dec[0]["pct_chg"]:+.2f} pp ｜ 持股 '
                  f'{dec[0]["sb_pct"]:.2f}%</div></div>')
    kp.append("</div>")
    kpis = "".join(kp)

    # 多周期趋势条：按三月变动排序，展示 1w/1m/3m 三档
    trend_pool = sorted([r for r in rows if r.get("pct_3m") is not None],
                        key=lambda x: -x["pct_3m"])[:10]
    trend_pool += sorted([r for r in rows if r.get("pct_3m") is not None],
                         key=lambda x: x["pct_3m"])[:6]
    if trend_pool:
        mx = max(abs(r["pct_3m"]) for r in trend_pool) or 1
        tb_rows = []
        for r in trend_pool:
            segs = []
            for k, lab, col in per:
                v = r.get(f"pct_{k}")
                if v is None:
                    segs.append('<span class="muted">—</span>')
                    continue
                c = "up" if v > 0 else ("dn" if v < 0 else "")
                segs.append(f'<span class="{c}" style="font-weight:600">{v:+.2f}</span>')
            w = abs(r["pct_3m"]) / mx * 100
            c = "up" if r["pct_3m"] > 0 else "dn"
            tb_rows.append(
                f'<div class="sbrow"><div class="sbn">{esc(r["name"])}</div>'
                f'<div class="sbbar"><div class="sbfill {c}" style="width:{max(w,1.5):.1f}%"></div></div>'
                f'<div class="sbv" style="display:flex;gap:10px;width:186px">'
                f'<span style="width:56px;text-align:right">{segs[0]}</span>'
                f'<span style="width:56px;text-align:right">{segs[1]}</span>'
                f'<span style="width:56px;text-align:right">{segs[2]}</span></div></div>')
        chart = ('<div class="sbchart multi">'
                 '<div class="sbrow" style="font-size:11px;color:#8a9099;border:none">'
                 '<div class="sbn"></div><div class="sbbar" style="background:none;height:auto"></div>'
                 '<div class="sbv" style="display:flex;gap:10px;width:186px">'
                 '<span style="width:56px;text-align:right">一周</span>'
                 '<span style="width:56px;text-align:right">一月</span>'
                 '<span style="width:56px;text-align:right">三月</span></div></div>'
                 + "".join(tb_rows) + "</div>")
    else:
        chart = '<p class="muted">本期榜内标的港股通持股无方向性变化。</p>'

    # 明细表（三周期并列）
    def tb(rs, sign):
        if not rs:
            return '<p class="muted" style="font-size:12.5px">无</p>'
        out = ['<table><thead><tr><th style="text-align:left">#</th><th style="text-align:left">名称</th>'
               '<th style="text-align:left">代码</th><th>今日涨跌幅</th><th>最新占比</th>'
               '<th>一周</th><th>一月</th><th>三月</th>'
               '<th>持股量变化(1w)</th></tr></thead><tbody>']
        for i, r in enumerate(rs[:12], 1):
            cells = []
            for k, _, _ in per:
                v = r.get(f"pct_{k}")
                c = "up" if (v or 0) > 0 else ("dn" if (v or 0) < 0 else "")
                cells.append(f'<td class="num {c}">{f"{v:+.2f} pp" if v is not None else "—"}</td>')
            sc = r.get("share_chg")
            scs = f'{sc:+.2f}%' if sc is not None else "—"
            c1 = "up" if r["pct_chg"] > 0 else ("dn" if r["pct_chg"] < 0 else "")
            dp = day_pct(r["code"])
            dp_txt = f"{dp:+.2f}%" if dp is not None else "—"
            dp_cls = "up" if (dp or 0) > 0 else ("dn" if (dp or 0) < 0 else "")
            out.append(
                f'<tr><td class="rk">{i}</td><td class="nm">{esc(r["name"])}</td>'
                f'<td class="cd">{esc(r["code"])}</td>'
                f'<td class="num {dp_cls}">{dp_txt}</td>'
                f'<td class="num">{r["sb_pct"]:.2f}%</td>'
                + "".join(cells) +
                f'<td class="num {c1}">{scs}</td></tr>')
        out.append("</tbody></table>")
        return "".join(out)

    news = [r for r in rows if r.get("is_new")]
    nopct = [r for r in rows if r.get("pct_missing")]
    plain = [r for r in rows if not r.get("has_data")]
    note_bits = [
        f'数据源：港交所「滬港通及深港通持股紀錄」，最新 {esc(meta.get("latest_date", ""))}，'
        f'分别对比一周前（{esc(pstats["1w"]["date"])}）、一月前（{esc(pstats["1m"]["date"])}）、'
        f'三月前（{esc(pstats["3m"]["date"])}）最近交易日的快照。',
        '「占比」= 港股通持股量 ÷ 已发行股份；三档变动均为与最新一期占比之差，单位百分点（pp）。',
        '一月 / 三月对比可看出南向资金的中长期建仓节奏，避免被单周波动误导。',
        '「今日涨跌幅」取当日行情快照，用于对照南向增减持方向与股价表现的背离 / 一致性。',
    ]
    if plain:
        note_bits.append(f'另有 {len(plain)} 只标的当期无港股通持股记录（非港股通标的或未纳入），未纳入对比。')

    sec = [head, kpis,
           '<h3 class="sub3">多周期南向趋势 <small>一周 / 一月 / 三月累计持股比例变动（pp）</small></h3>', chart,
           '<h3 class="sub3">南向增持榜（按一周）</h3>', tb(inc, 1),
           '<h3 class="sub3">南向减持榜（按一周）</h3>', tb(dec, -1)]

    # 占比缺失但有持股量变化的标的（页面未披露百分比）
    if nopct or news:
        extra = ['<h3 class="sub3">其他持股变化 <small>占比未披露 / 本期新纳入港股通</small></h3>',
                 '<table><thead><tr><th style="text-align:left">名称</th><th style="text-align:left">代码</th>'
                 '<th>今日涨跌幅</th><th>最新持股</th><th>一周前持股</th><th>持股量变化</th>'
                 '<th style="text-align:left">说明</th>'
                 '</tr></thead><tbody>']
        for r in nopct + [x for x in news if x not in nopct]:
            sc = r.get("share_chg")
            c = "up" if (sc or 0) > 0 else ("dn" if (sc or 0) < 0 else "")
            why = "本期新进港股通" if r.get("is_new") else "页面未披露占比"
            prev = _fmt_int(r["prev_shares"]) if r.get("prev_shares") else "—"
            dp = day_pct(r["code"])
            extra.append(
                f'<tr><td class="nm">{esc(r["name"])}</td><td class="cd">{esc(r["code"])}</td>'
                f'<td class="num {"up" if (dp or 0) > 0 else ("dn" if (dp or 0) < 0 else "")}">'
                f'{f"{dp:+.2f}%" if dp is not None else "—"}</td>'
                f'<td class="num">{_fmt_int(r["sb_shares"])}</td><td class="num">{prev}</td>'
                f'<td class="num {c}">{f"{sc:+.2f}%" if sc is not None else "—"}</td>'
                f'<td style="font-size:12px;color:#888">{why}</td></tr>')
        extra.append('</tbody></table>')
        sec.extend(extra)

    sec.append(f'<div class="note">{"".join(note_bits)}</div>')
    sec_code = "".join(sec)
    return "".join(sec)


def _bar_rows(items, fmt_v, maxabs=None, height=15):
    """通用横向条形列表：items=[(name, value, cls, label)]。
    正负值分开缩放，避免负向条被正向最大值压扁。"""
    if not items:
        return ""
    pos = [abs(x[1]) for x in items if x[1] > 0]
    neg = [abs(x[1]) for x in items if x[1] < 0]
    mx_p = max(pos) if pos else 0
    mx_n = max(neg) if neg else 0
    out = []
    for name, val, cls, lab in items:
        mx = mx_p if val > 0 else mx_n
        w = (abs(val) / mx * 100) if mx else 0
        out.append(f'<div class="sbrow"><div class="sbn">{esc(name)}</div>'
                   f'<div class="sbbar" style="height:{height}px">'
                   f'<div class="sbfill {cls}" style="width:{max(w,1.2):.1f}%"></div></div>'
                   f'<div class="sbv {cls}">{lab}</div></div>')
    return '<div class="sbchart">' + "".join(out) + "</div>"


def _kpi_block(items):
    kp = ['<div class="kpis">']
    for it in items:
        l, v, s = it[0], it[1], it[2]
        c = it[3] if len(it) > 3 else ""
        sm = it[4] if len(it) > 4 else ""
        kp.append(f'<div class="kpi"><div class="l">{l}</div>'
                  f'<div class="v {c}"{sm}>{v}</div><div class="s">{s}</div></div>')
    kp.append("</div>")
    return "".join(kp)


def _short_sparklines(have_t, pool, tm, cur, market):
    """异动标的近一月卖空占比折线：Y 轴按全体异动标的统一尺度，便于横向比较。"""
    sdays = tm.get("series_days") or []
    if len(sdays) < 5:
        return ""
    # 异动标的 = 池内「大市值异动」档，按今日占比降序
    anom = {c for c, r in pool.items() if str(r.get("tier", "")).startswith("大市值")}
    sel = [r for r in have_t if r["code"] in anom and r.get("series")]
    if not sel:
        sel = [r for r in have_t if r.get("series")][:6]
    else:
        sel = sorted(sel, key=lambda x: -x["ratio"])[:10]
    if not sel:
        return ""

    n = len(sdays)
    W, H = 340, 74                      # 单图内尺寸
    PL, PR, PT, PB = 26, 8, 8, 10        # 内边距（左侧留给刻度）
    iw, ih = W - PL - PR, H - PT - PB

    cards = []
    for r in sel:
        s = r["series"]
        valid = [v for v in s if v is not None]
        if len(valid) < 2:
            continue
        avg = sum(valid) / len(valid)
        # 每张图用自身取值范围定标（纵轴刻度在左侧标注，读数不出错）
        vmin, vmax = min(valid), max(valid)
        lo, hi = vmin, vmax
        pad = max((hi - lo) * 0.15, 1.0)
        lo, hi = max(lo - pad, 0), hi + pad
        rng = (hi - lo) or 1

        def X(i, _PL=PL, _iw=iw): return _PL + _iw * (i / max(n - 1, 1))
        def Y(v, _PT=PT, _ih=ih, _lo=lo, _rng=rng): return _PT + _ih * (1 - (v - _lo) / _rng)

        # 折线段：None 处断开，不连线（避免假期缺数据造成假趋势）
        segs, cur_seg = [], []
        for i, v in enumerate(s):
            if v is None:
                if len(cur_seg) > 1:
                    segs.append(cur_seg)
                cur_seg = []
            else:
                cur_seg.append(f"{X(i):.1f},{Y(v):.1f}")
        if len(cur_seg) > 1:
            segs.append(cur_seg)
        paths = "".join(f'<polyline points="{" ".join(g)}"></polyline>' for g in segs)

        last = valid[-1]
        rise = last >= avg
        stroke = "var(--up)" if rise else "var(--dn)"
        dlt = last - avg
        ay = Y(avg)
        area = ""
        if len(segs) == 1 and len(segs[0]) > 1:
            pts = " ".join(segs[0])
            area = (f'<polygon class="spk-area" points="{pts} '
                    f'{X(n-1):.1f},{PT+ih:.1f} {X(0):.1f},{PT+ih:.1f}"></polygon>')

        name = esc((pool.get(r["code"]) or {}).get("name") or r["code"])
        cards.append(
            f'<div class="spk">'
            f'<div class="spkh"><span class="spkn">{name}</span>'
            f'<span class="spkv {"up" if dlt > 0 else "dn"}">{last:.1f}%</span></div>'
            f'<div class="spkwrap">'
            f'<svg class="spksvg" viewBox="0 0 {W} {H}" preserveAspectRatio="none" '
            f'style="--sc:{stroke}">'
            f'<line class="spk-avg" x1="{PL}" y1="{ay:.1f}" x2="{W-PR}" y2="{ay:.1f}"></line>'
            f'{area}<g class="spk-line">{paths}</g>'
            f'<circle class="spk-dot" cx="{X(n-1):.1f}" cy="{Y(last):.1f}" r="2.4"></circle>'
            f'</svg>'
            f'<span class="spk-tick spk-tick-hi">{vmax:.0f}%</span>'
            f'<span class="spk-tick spk-tick-lo">{vmin:.0f}%</span>'
            f'</div>'
            f'<div class="spkf"><span>{esc(r["code"])}</span>'
            f'<span>均值 {avg:.1f}% · {dlt:+.1f}pp</span></div>'
            f'</div>')

    if not cards:
        return ""
    return ('<div class="spkgrid">' + "".join(cards) + '</div>'
            '<div class="note" style="margin-top:6px">'
            '每格为一只有大市值异动的标的：横轴为最近 '
            f'{n} 个交易日，纵轴为当日卖空成交占比（{cur}口径见下方说明）。'
            '每格纵轴为该标的自身的区间（左侧标注其最高 / 最低值），'
            '因此比较绝对高低请读左侧刻度与右下角数字，而非仅看线条起伏；'
            '虚线为该标的同期自身均值，实线高于虚线＝近一月做空力度强于自身常态。'
            '断点表示该日无成交或数据缺失，不做插值。</div>')


def build_short_section(market, date):
    """卖空 / 淡仓分析板块：① 当日卖空成交占成交额比例 + 10 日均值对比
                            ② 做空存量（short interest）占市值 / 流通市值。"""
    NO = "十" if market == "hk" else "八"
    p = os.path.join(OUT, f"{market}_{date}_short.json")
    head = (f'<h2>{NO}、卖空与空头持仓分析 '
            f'<small>{"当日卖空成交占比 + SFC 淡仓存量" if market=="hk" else "当日卖空成交占比 + 做空兴趣存量"}</small></h2>')
    if not os.path.exists(p):
        return head + '<div class="note">本期未获取到卖空数据（数据源未返回或尚未生成）。</div>'
    try:
        obj = json.load(open(p, encoding="utf-8"))
    except Exception:
        return head + '<div class="note">卖空数据解析失败。</div>'

    cur = "HK$" if market == "hk" else "US$"
    t = obj.get("turnover") or {}
    si = obj.get("interest") or {}
    tm, tr = t.get("meta") or {}, t.get("data") or []
    sm, sr = si.get("meta") or {}, si.get("data") or []
    pool = {x.get("code"): x for x in json.load(
        open(os.path.join(OUT, f"{market}_{date}.json"), encoding="utf-8")).get("data", [])}

    def nm(code):
        r = pool.get(code) or {}
        return r.get("name") or code

    def px_scale(v):
        return v / 1e8 if market == "hk" else v / 1e8   # 港元亿 / 美元亿

    def dp_cell(code):
        dp = _f((pool.get(code) or {}).get("pct"))
        cls = "up" if (dp or 0) > 0 else ("dn" if (dp or 0) < 0 else "")
        return f'<td class="num {cls}">{f"{dp:+.2f}%" if dp is not None else "—"}</td>'

    body = []

    # ---------- 第一部分：当日卖空成交比例
    body.append('<h3 class="sub3">① 当日卖空成交占成交额比例 <small>今日 vs 过去 '
                f'{tm.get("hist_n", 0)} 个交易日均值</small></h3>')
    have_t = [r for r in tr if r.get("ratio") is not None]
    if not have_t:
        body.append('<div class="note">当日卖空成交数据不可用。</div>')
    else:
        vals = [r["ratio"] for r in have_t]
        avg_all = sum(vals) / len(vals)
        wavg = tm.get("wavg_ratio") or 0
        dlist = [r["delta"] for r in have_t if r.get("delta") is not None]
        med_d = sorted(dlist)[len(dlist) // 2] if dlist else 0
        hot = max(have_t, key=lambda x: x["ratio"])
        up_n = len([x for x in dlist if x > 0])
        body.append(_kpi_block([
            ("榜内加权卖空占比", f"{wavg:.1f}<small>%</small>", "卖空额 ÷ 成交额，同港交所口径",
             "up" if wavg >= 20 else ""),
            ("简单平均", f"{avg_all:.1f}<small>%</small>", f"{len(have_t)} 只有卖空记录"),
            ("较 10 日均值", f"{med_d:+.1f}<small>pp</small>", f"中位数变动 · {up_n} 只上升",
             "up" if med_d > 0 else ("dn" if med_d < 0 else "")),
            ("卖空最集中", esc(nm(hot["code"])), f'{hot["ratio"]:.1f}% · 较均值 '
             f'{hot["delta"]:+.1f}pp' if hot.get("delta") is not None else f'{hot["ratio"]:.1f}%',
             "", ' style="font-size:17px"'),
            ("覆盖标的", f"{len(have_t)}<small>/{len(tr)}</small>",
             "无卖空记录视为 0"),
        ]))

        # 今日 vs 均值 双条形图（前 12）
        srt = sorted(have_t, key=lambda x: -x["ratio"])[:12]
        mx = max([r["ratio"] for r in srt] + [r.get("avg10") or 0 for r in srt] + [1])
        rows_html = []
        for r in srt:
            w1 = r["ratio"] / mx * 100
            w2 = (r.get("avg10") or 0) / mx * 100
            c = "up" if (r.get("delta") or 0) > 0 else ("dn" if (r.get("delta") or 0) < 0 else "")
            dl = f'{r["delta"]:+.1f}pp' if r.get("delta") is not None else "—"
            rows_html.append(
                f'<div class="dtrow"><div class="dtn">{esc(nm(r["code"]))}</div>'
                f'<div class="dtbars">'
                f'<div class="sbbar" title="今日 {r["ratio"]:.1f}%">'
                f'<div class="sbfill cur" style="width:{w1:.1f}%"></div></div>'
                f'<div class="sbbar" title="10日均值 {r.get("avg10") or 0:.1f}%">'
                f'<div class="sbfill avg" style="width:{w2:.1f}%"></div></div>'
                f'</div><div class="sbv {c}">{r["ratio"]:.1f}% <span class="dl">{dl}</span></div></div>')
        body.append(
            '<h4 class="sub4">卖空占比最高的 12 只 <span class="lgd">'
            '<i class="lg cur"></i>今日 <i class="lg avg"></i>10 日均值</span></h4>'
            '<div class="dtchart">' + "".join(rows_html) + "</div>")

        # 变动幅度排行（正负分列，避免方向混淆）
        dd = [r for r in have_t if r.get("delta") is not None]
        inc = sorted([r for r in dd if r["delta"] > 0], key=lambda x: -x["delta"])[:6]
        dec = sorted([r for r in dd if r["delta"] < 0], key=lambda x: x["delta"])[:6]
        body.append('<h4 class="sub4">做空力度变化排行 <span class="sub4s">'
                    '今日卖空占比 − 过去 10 日均值，正值＝空头加压</span></h4>')
        col = []
        for title, lst, cls in (("空头加压 Top", inc, "up"), ("空头回补 Top", dec, "dn")):
            items = [(nm(r["code"]), r["delta"], cls, f'{r["delta"]:+.1f}pp') for r in lst]
            inner = (_bar_rows(items, None).replace('class="sbchart"', 'class="sbchart sub"')
                     if items else '<p class="muted" style="font-size:12.5px">无</p>')
            col.append(f'<div class="scol"><div class="scolh {cls}">{title}</div>{inner}</div>')
        body.append('<div class="scols">' + "".join(col) + "</div>")

        # --- 异动标的近一月卖空占比折线
        spark_html = _short_sparklines(have_t, pool, tm, cur, market)
        if spark_html:
            sdays = tm.get("series_days") or []
            body.append('<h4 class="sub4">异动标的近一月卖空占比走势 '
                        f'<span class="sub4s">{len(sdays)} 个交易日 '
                        f'（{sdays[0][5:]} → {sdays[-1][5:]}）· 虚线为自身一月均值</span></h4>')
            body.append(spark_html)

        # 明细表
        is_shares = market == "us"     # FINRA 为股数口径
        tbl = ['<table><thead><tr><th style="text-align:left">#</th><th style="text-align:left">名称</th>'
               '<th style="text-align:left">代码</th><th>今日涨跌幅</th>'
               + ('<th>今日卖空量</th><th>今日成交量</th>' if is_shares
                  else '<th>今日卖空额</th><th>今日成交额</th>')
               + '<th>卖空占比</th><th>10 日均值</th><th>变动</th>'
               '<th style="text-align:left">读法</th></tr></thead><tbody>']
        for i, r in enumerate(sorted(have_t, key=lambda x: -x["ratio"]), 1):
            d = r.get("delta")
            c = "up" if (d or 0) > 0 else ("dn" if (d or 0) < 0 else "")
            ds = f"{d:+.1f} pp" if d is not None else "—"
            a = r.get("avg10")
            as_ = f"{a:.1f}%" if a is not None else "—"
            if d is None:
                read = "无历史对比"
            elif d >= 8:
                read = "空头显著加码，注意下行压力"
            elif d >= 3:
                read = "空头小幅加压"
            elif d <= -8:
                read = "空头大幅回补，留意反弹"
            elif d <= -3:
                read = "空头减仓"
            else:
                read = "与常态接近"
            if is_shares:
                sv_c, tv_c = f'{_fmt_int(r["sv_val"])} 股', f'{_fmt_int(r["tv_val"])} 股'
            else:
                sv_c, tv_c = f'{r["sv_val"]/1e8:,.2f} 亿', f'{r["tv_val"]/1e8:,.2f} 亿'
            tbl.append(
                f'<tr><td class="rk">{i}</td><td class="nm">{esc(nm(r["code"]))}</td>'
                f'<td class="cd">{esc(r["code"])}</td>'
                + dp_cell(r["code"]) +
                f'<td class="num">{sv_c}</td>'
                f'<td class="num">{tv_c}</td>'
                f'<td class="num" style="font-weight:600">{r["ratio"]:.1f}%</td>'
                f'<td class="num">{as_}</td>'
                f'<td class="num {c}" style="font-weight:600">{ds}</td>'
                f'<td style="font-size:12px;color:#6b7280">{read}</td></tr>')
        tbl.append("</tbody></table>")
        body.append('<h4 class="sub4">全榜卖空成交占比明细 <span class="sub4s">按今日占比降序</span></h4>')
        body.append("".join(tbl))
        body.append(f'<div class="note">数据源：{esc(tm.get("source",""))}；交易日 {esc(str(tm.get("date","")))}。'
                    '「卖空占比」＝当日卖空成交 ÷ 当日成交总额（'
                    + ('港交所同一张日报给出卖空额与总成交额两个金额，与全市场 19% 左右的常态水平可直接对比'
                       if market == "hk" else
                       'FINRA 仅公布股数，故以股数口径计算；美股当日卖空成交占比长期高于港股，'
                       '主要因做市商高频对冲与期权做市需求所致')
                    + '）。日均值取同一标的过去 ' + str(tm.get("hist_n", 0)) + ' 个交易日的卖空占比简单平均，'
                    '个别标的停牌 / 无成交日会被剔除。卖空成交含做市商对冲与套利盘，比例高不等于单边看空。</div>')

    # ---------- 第二部分：做空存量
    lab = "淡仓" if market == "hk" else "做空兴趣"
    body.append(f'<h3 class="sub3">② {lab}存量占比（short interest） '
                f'<small>最新一期 {esc(str(sm.get("date","—")))}，仅存量口径</small></h3>')
    have_s = [r for r in sr if r.get("pct_cap") is not None]
    if not have_s:
        body.append('<div class="note">做空存量数据不可用。</div>')
    else:
        pc = sorted([r["pct_cap"] for r in have_s])
        med = pc[len(pc) // 2]
        mxv = max(have_s, key=lambda x: x["pct_cap"])
        agg_c, agg_f = sm.get("agg_pct_cap"), sm.get("agg_pct_free")
        body.append(_kpi_block([
            ("榜内总做空金额", f'{(sm.get("sum_value") or 0)/1e8:,.0f}<small>亿 {cur}</small>', "按最新一期存量计"),
            ("占总市值", f"{agg_c:.2f}<small>%</small>" if agg_c else "—", "加权（合计金额 ÷ 合计市值）"),
            ("占流通市值", f"{agg_f:.2f}<small>%</small>" if agg_f else "—", "加权（合计金额 ÷ 合计流通市值）"),
            ("单只中位数", f"{med:.2f}<small>%</small>", f"{len(have_s)} 只可对比"),
            ("存量最高", esc(nm(mxv["code"])), f'{mxv["pct_cap"]:.2f}% 总市值 / '
             f'{(mxv.get("pct_free") or 0):.2f}% 流通', "", ' style="font-size:17px"'),
        ]))

        # 总市值 vs 流通市值 双条形（前 12）
        srt = sorted(have_s, key=lambda x: -x["pct_cap"])[:12]
        mx = max([r["pct_cap"] for r in srt] + [r.get("pct_free") or 0 for r in srt] + [1])
        rows_html = []
        for r in srt:
            w1 = r["pct_cap"] / mx * 100
            w2 = (r.get("pct_free") or 0) / mx * 100
            rows_html.append(
                f'<div class="dtrow"><div class="dtn">{esc(nm(r["code"]))}</div>'
                f'<div class="dtbars">'
                f'<div class="sbbar" title="占总市值 {r["pct_cap"]:.2f}%">'
                f'<div class="sbfill si1" style="width:{w1:.1f}%"></div></div>'
                f'<div class="sbbar" title="占流通 {r.get("pct_free") or 0:.2f}%">'
                f'<div class="sbfill si2" style="width:{w2:.1f}%"></div></div>'
                f'</div><div class="sbv">{r["pct_cap"]:.2f}% '
                f'<span class="dl">/ {r.get("pct_free") or 0:.2f}%</span></div></div>')
        body.append('<h4 class="sub4">做空存量占市值 / 流通市值最高的 12 只 '
                    '<span class="lgd"><i class="lg si1"></i>占总市值 <i class="lg si2"></i>占流通市值</span></h4>'
                    '<div class="dtchart">' + "".join(rows_html) + "</div>")

        # 变动（美股有前一期股数）
        chg = [r for r in have_s if r.get("chg_sh") is not None]
        if chg:
            inc = sorted([r for r in chg if r["chg_sh"] > 0], key=lambda x: -x["chg_sh"])[:6]
            dec = sorted([r for r in chg if r["chg_sh"] < 0], key=lambda x: x["chg_sh"])[:6]
            body.append('<h4 class="sub4">存量环比变化 <span class="sub4s">最新一期 vs 前一期做空股数</span></h4>')
            col = []
            for title, lst, cls in (("加仓做空 Top", inc, "up"), ("回补平仓 Top", dec, "dn")):
                items = [(nm(r["code"]), r["chg_sh"], cls, f'{r["chg_sh"]:+.1f}%') for r in lst]
                inner = (_bar_rows(items, None).replace('class="sbchart"', 'class="sbchart sub"')
                         if items else '<p class="muted" style="font-size:12.5px">无</p>')
                col.append(f'<div class="scol"><div class="scolh {cls}">{title}</div>{inner}</div>')
            body.append('<div class="scols">' + "".join(col) + "</div>")

        tbl = ['<table><thead><tr><th style="text-align:left">#</th><th style="text-align:left">名称</th>'
               '<th style="text-align:left">代码</th><th>今日涨跌幅</th><th>做空股数</th><th>做空金额</th>'
               '<th>总市值</th><th>占总市值</th><th>占流通市值</th>'
               + ('<th>回补天数</th><th>环比</th>' if market == "us" else '<th>说明</th>')
               + '</tr></thead><tbody>']
        for i, r in enumerate(sorted(have_s, key=lambda x: -x["pct_cap"]), 1):
            base = (f'<tr><td class="rk">{i}</td><td class="nm">{esc(nm(r["code"]))}</td>'
                    f'<td class="cd">{esc(r["code"])}</td>'
                    + dp_cell(r["code"]) +
                    f'<td class="num">{_fmt_int(r["si_sh"])}</td>'
                    f'<td class="num">{r["si_val"]/1e8:,.2f} 亿</td>'
                    f'<td class="num">{(r.get("mcap") or 0):,.0f} 亿</td>'
                    f'<td class="num" style="font-weight:600">{r["pct_cap"]:.2f}%</td>'
                    f'<td class="num">{r.get("pct_free") or 0:.2f}%</td>')
            if market == "us":
                cs = r.get("chg_sh")
                c = "up" if (cs or 0) > 0 else ("dn" if (cs or 0) < 0 else "")
                base += (f'<td class="num">{r.get("dtc") or "—"}</td>'
                         f'<td class="num {c}">{f"{cs:+.1f}%" if cs is not None else "—"}</td>')
            else:
                same = abs((r.get("pct_free") or 0) - r["pct_cap"]) < 0.02
                base += (f'<td style="font-size:12px;color:#6b7280">'
                         f'{"全流通，两口径相同" if same else "含非流通股"}</td>')
            tbl.append(base + "</tr>")
        tbl.append("</tbody></table>")
        body.append(f'<h4 class="sub4">{lab}明细 <span class="sub4s">按占总市值降序</span></h4>')
        body.append("".join(tbl))
        note2 = (f'数据源：{esc(sm.get("source",""))}，最新一期 {esc(str(sm.get("date","")))}'
                 + ('（SFC 每周五公布，滞后约一周）' if market == "hk" else '（双周披露，滞后约两周）')
                 + '。「占总市值」＝做空金额 ÷ 总市值，「占流通市值」＝做空金额 ÷ 流通市值。')
        if market == "hk":
            note2 += ('港股大量标的为全流通，两口径相同；有非流通股的标的流通市值取自行情接口，'
                      '与「已发行股份 − 非流通股」的交易所口径可能存在小差异。')
        else:
            note2 += ('做空股数 × 最新收盘价折算为金额，「环比」为该股数相对前一期结算日的变动。'
                      '回补天数（days to cover）＝做空股数 ÷ 日均成交股数，越大代表平仓耗时越长。')
        note2 += ('存量口径反映空头仓位积累，与当日成交口径（①）互为补充：①高②低＝短线做空主导，'
                  '①低②高＝空头持仓沉淀、随时可能回补。')
        body.append(f'<div class="note">{note2}</div>')

    return head + "".join(body)


def build_chain_section(market, date):
    """期权链明细：到期日分布 + 异动的行权价（活跃行权价 / Call-Put 持仓墙）。"""
    p = os.path.join(OUT, f"{market}_{date}_chain.json")
    if not os.path.exists(p):
        return ""
    try:
        obj = json.load(open(p, encoding="utf-8"))
    except Exception:
        return ""
    chains = obj.get("chains") or {}
    if not chains:
        return ""

    cur = "HK$" if market == "hk" else "US$"
    asof = obj.get("asof", "")

    # 汇总
    n_exp = sum(c.get("n_expiries", 0) for c in chains.values())
    n_stk = sum(c.get("n_strikes", 0) for c in chains.values())
    tot_vol = sum(c.get("chain_vol", 0) for c in chains.values())
    tot_oi = sum(c.get("chain_oi", 0) for c in chains.values())
    cv = sum(c.get("chain_vol", 0) * (1 if c.get("pcr", 0) and c.get("pcr") < 99 else 0)
             for c in chains.values())

    # 活跃行权价：取链内成交最大的若干合约（跨标的汇总）
    all_rows = []
    for c in chains.values():
        for t in c.get("top_volume", []):
            if t.get("volume", 0) <= 0:
                continue
            all_rows.append({
                "name": c.get("name", ""), "code": c.get("code", ""),
                "underlying": c.get("underlying", 0),
                "stock_pct": c.get("stock_pct", 0),
                "flag": c.get("opt_flag", ""), "score": c.get("opt_score", 0),
                **{k: t.get(k) for k in ("expiry", "exp_label", "dte", "strike", "type",
                                         "volume", "oi", "iv", "moneyness", "label")},
            })
    act = sorted(all_rows, key=lambda x: -x["volume"])[:40]

    # 持仓墙（阻力 / 支撑）——按持仓量排序取前若干
    walls = []
    for c in chains.values():
        for kind, key, tag in (("call", "call_wall", "阻力"), ("put", "put_wall", "支撑")):
            w = c.get(key)
            if not w or not w.get("oi"):
                continue
            walls.append({"name": c.get("name", ""), "code": c.get("code", ""),
                          "kind": kind, "tag": tag, "strike": w.get("strike"),
                          "oi": w.get("oi", 0), "moneyness": w.get("moneyness", ""),
                          "underlying": c.get("underlying", 0),
                          "stock_pct": c.get("stock_pct", 0)})
    wall_top = sorted(walls, key=lambda x: -x["oi"])[:12]

    # 最近到期日（按剩余天数最小）——用于 KPI，替代原全市场到期日聚合
    near = min((e for c in chains.values() for e in c.get("expiry_dist", [])),
               key=lambda x: x["dte"], default=None)

    # --- 异动行权价表
    act_html = ""
    if act:
        tr = ['<table><thead><tr><th style="text-align:left">#</th><th style="text-align:left">标的</th>'
              '<th style="text-align:left">到期日</th><th>剩余天数</th><th>行权价</th>'
              '<th>类型</th><th>虚实值</th><th>成交量</th><th>未平仓</th>'
              '<th>IV</th><th>正股涨跌</th></tr></thead><tbody>']
        for i, r in enumerate(act, 1):
            cls = "up" if r["stock_pct"] > 0 else ("dn" if r["stock_pct"] < 0 else "")
            tcls = "up" if r["type"] == "C" else "dn"
            # 虚实值用配色区分：虚值 call 偏空、虚值 put 偏多
            mcls = ""
            if r["moneyness"] == "虚值":
                mcls = "dn" if r["type"] == "C" else "up"
            elif r["moneyness"] == "实值":
                mcls = "up" if r["type"] == "C" else "dn"
            ivs = f'{r["iv"]:.0f}%' if r.get("iv") else "—"
            dte = r.get("dte", 0)
            dtetxt = f'{dte} 天' if dte >= 0 else "已到期"
            tr.append(
                f'<tr><td class="rk">{i}</td>'
                f'<td class="nm">{esc(r["name"])}<span class="cd">{esc(r["code"])}</span></td>'
                f'<td class="num">{esc(r.get("exp_label") or r.get("expiry", ""))}</td>'
                f'<td class="num">{dtetxt}</td>'
                f'<td class="num" style="font-weight:600">{r["strike"]:g}</td>'
                f'<td class="num {tcls}">{"Call" if r["type"]=="C" else "Put"}</td>'
                f'<td class="num {mcls}">{r.get("moneyness") or "—"}</td>'
                f'<td class="num" style="font-weight:600">{r["volume"]:,}</td>'
                f'<td class="num">{r["oi"]:,}</td>'
                f'<td class="num">{ivs}</td>'
                f'<td class="num {cls}">{r["stock_pct"]:+.2f}%</td></tr>')
        tr.append('</tbody></table>')
        act_html = "".join(tr)

    # --- ③ 持仓墙
    wall_html = ""
    if wall_top:
        mx = max(w["oi"] for w in wall_top) or 1
        rows = []
        for w in wall_top:
            # Call 侧为上方阻力（压力 → 红）；Put 侧为下方支撑（支撑 → 绿）
            # CSS: .sbfill.up = 红色渐变，.sbfill.dn = 绿色渐变
            c = "up" if w["kind"] == "call" else "dn"
            sign = "阻力" if w["kind"] == "call" else "支撑"
            rows.append(
                f'<div class="sbrow"><div class="sbn">{esc(w["name"])} '
                f'<span class="muted" style="font-weight:400">{sign}</span></div>'
                f'<div class="sbbar"><div class="sbfill {c}" style="width:{w["oi"]/mx*100:.1f}%"></div></div>'
                f'<div class="sbv {c}">{w["strike"]:g} · {w["oi"]:,}</div></div>')
        wall_html = '<div class="sbchart">' + "".join(rows) + '</div>'

    # --- KPI
    def kpi(l, v, d="", cls=""):
        c = f" {cls}" if cls else ""
        return f'<div class="kpi"><div class="l">{l}</div><div class="v{c}">{v}</div><div class="d">{d}</div></div>'

    kpis = '<div class="kpis">'
    kpis += kpi("链覆盖标的", f"{len(chains)} 只", f"{asof} 期权链")
    kpis += kpi("到期日合计", f"{n_exp}", f"平均 {n_exp/max(len(chains),1):.1f} 个 / 标的")
    kpis += kpi("行权价合计", f"{n_stk:,}", f"平均 {n_stk/max(len(chains),1):.0f} 个 / 标的")
    kpis += kpi("链内成交", f"{tot_vol:,}", "张（Call+Put）")
    kpis += kpi("链内持仓", f"{tot_oi:,}", "张 Open Interest")
    kpis += kpi("最近到期日", esc(near["label"]) if near else "—",
                f"剩余 {near['dte']} 天" if near else "", "up" if near else "")
    kpis += '</div>'

    sec = ['<h3 class="sub3">期权链明细 <small>逐行权价 / 到期日 · 异动合约定位</small></h3>',
           kpis]

    sec.append('<h4 class="sub4">异动行权价 Top 40 <small>按合约成交量排序 · 含到期日、剩余天数、虚实值</small></h4>')
    sec.append(act_html or '<p class="muted">无行权价明细。</p>')

    sec.append('<h4 class="sub4">持仓墙：最大 Call 阻力 / Put 支撑 <small>按未平仓量排序</small></h4>')
    sec.append(wall_html or '<p class="muted">无持仓墙数据。</p>')

    note = ('<div class="note"><b>口径：</b>期权链为逐合约明细（行权价 × 到期日 × Call/Put）。'
            '「虚值 Call」相当于看跌，「虚值 Put」相当于看涨；持仓墙是同一行权价上未平仓量最大的合约，'
            'Call 侧为上方阻力、Put 侧为下方支撑。'
            + ('港交所日报仅对非当月到期的系列公布隐含波动率（IV），最近月合约 IV 显示为「—」。'
               if market == "hk" else
               'Nasdaq 期权链接口不提供 IV，故 IV 列显示为「—」。')
            + '链内成交/持仓为榜内标的合计，与上方「按标的汇总」口径一致。</div>')
    sec.append(note)
    return "".join(sec)


def build_volume_section(market, date):
    """成交量分析板块：放量 / 缩量榜 + 量比 vs 10 日均量 + 波动率趋势 + 价格位置。

    数据来自 volume_data.py 的 {market}_{date}_volume.json：
      vr10       当日成交量 / 前 10 日均量（不含当日）
      vr_rvol    当日成交量 / 20 日均量
      z          对数成交量的稳健 z 分数（MAD 口径）
      pct_rank   60 日成交量的分位数
      atr10/60   10 日 / 60 日平均真实波幅（%）
      vola_chg   波动率变化幅度 = (atr10/atr60 − 1) × 100
      amp/amp20  当日振幅 / 20 日平均振幅；amp_vs20 = amp − amp20
      range_exp  振幅扩张倍数 = amp / amp20
      price_at_high  收盘价在 60 日区间中的位置（0=最低，100=最高）
    """
    VOL_NO = "三"
    p = os.path.join(OUT, f"{market}_{date}_volume.json")
    if not os.path.exists(p):
        return (f'<h2>{VOL_NO}、成交量分析 <small>放量 / 缩量与波动率变化</small></h2>'
                '<div class="note">本期未获取到成交量数据。</div>')
    try:
        d = json.load(open(p, encoding="utf-8"))
    except Exception:
        return (f'<h2>{VOL_NO}、成交量分析 <small>放量 / 缩量与波动率变化</small></h2>'
                '<div class="note">成交量数据解析失败。</div>')

    rows = [r for r in (d.get("rows") or []) if r.get("ok")]
    if not rows:
        return (f'<h2>{VOL_NO}、成交量分析 <small>放量 / 缩量与波动率变化</small></h2>'
                '<div class="note">本期无有效成交量数据。</div>')

    cur = MKT[market]["cur"]
    surge_vr = d.get("surge_vr") or 1.5
    shrink_vr = d.get("shrink_vr") or 0.6
    n_ok, n_pool = d.get("n_ok") or len(rows), d.get("n_pool") or len(rows)
    med = d.get("median_vr10")

    surge = sorted([r for r in rows if (r.get("vr10") or 0) >= surge_vr],
                   key=lambda x: -(x.get("vr10") or 0))
    shrink = sorted([r for r in rows if (r.get("vr10") or 0) <= shrink_vr],
                    key=lambda x: (x.get("vr10") or 0))
    vola_up = sorted([r for r in rows if (r.get("vola_chg") or 0) >= 30],
                     key=lambda x: -(x.get("vola_chg") or 0))
    vola_dn = sorted([r for r in rows if (r.get("vola_chg") or 0) <= -30],
                     key=lambda x: (x.get("vola_chg") or 0))

    def _vol_fmt(v):
        if v is None:
            return "—"
        v = float(v)
        if market == "hk":
            return f"{v/1e6:.2f}M" if v < 1e8 else f"{v/1e8:.2f}亿"
        return f"{v/1e6:.1f}M" if v < 1e9 else f"{v/1e9:.2f}B"

    def _vr_cls(v):
        v = v or 0
        return "up" if v >= surge_vr else ("dn" if v <= shrink_vr else "")

    # ---- 概览 KPI
    up_n = len([r for r in rows if (r.get("vr10") or 0) >= 1.2])
    dn_n = len([r for r in rows if (r.get("vr10") or 0) <= 0.8])
    kpi = _kpi_block([
        ("放量个股（量比≥%.1f）" % surge_vr, f'<span class="up">{len(surge)}</span>', f"{n_ok} 只样本内"),
        ("缩量个股（量比≤%.1f）" % shrink_vr, f'<span class="dn">{len(shrink)}</span>',
         "低于 10 日均量 40%+" if shrink else "本期无"),
        ("量比中位数", f"{med:.2f}" if med is not None else "—",
         "1.0 = 与 10 日均量持平"),
        ("波动率抬升（ATR10/60≥+30%）", f'<span class="up">{len(vola_up)}</span>', "短线波动加剧"),
    ])

    # ---- 放量榜
    def _surge_rows(items):
        out = []
        for r in items[:10]:
            vr = r.get("vr10") or 0
            pct = r.get("pct") or 0
            pcls = "up" if pct > 0 else ("dn" if pct < 0 else "")
            pos = r.get("price_at_high")
            pos_txt = "—" if pos is None else f"{pos:.0f}%"
            pos_cls = "up" if (pos or 0) >= 80 else ("dn" if (pos or 0) <= 20 else "")
            streak = r.get("surge_streak") or 0
            st = f'<span class="tag buy">连 {streak} 日</span>' if streak >= 2 else ""
            out.append(
                f'<tr><td class="nm">{esc(r.get("name") or r.get("code"))}<span class="cd">'
                f' {esc(str(r.get("code")))}</span></td>'
                f'<td class="num {pcls}">{pct:+.2f}%</td>'
                f'<td class="num"><b class="{_vr_cls(vr)}">{vr:.2f}×</b></td>'
                f'<td class="num">{r.get("vr_rvol") or 0:.2f}×</td>'
                f'<td class="num">{_vol_fmt(r.get("vol"))}</td>'
                f'<td class="num">{_vol_fmt(r.get("avg10"))}</td>'
                f'<td class="num">{r.get("pct_rank") or 0:.0f}</td>'
                f'<td class="num {pos_cls}">{pos_txt}</td>'
                f'<td class="num">{r.get("amp") or 0:.2f}%</td>'
                f'<td class="num">{(r.get("amp_vs20") or 0):+.2f}pp</td>'
                f'<td>{st}</td></tr>')
        return "".join(out)

    surge_hdr = ('<thead><tr><th style="text-align:left">名称</th><th>涨跌幅</th>'
                 '<th>量比<br><small>vs 10日均量</small></th><th>量比<br><small>vs 20日均量</small></th>'
                 '<th>当日成交量</th><th>10日均量</th><th>60日<br><small>分位</small></th>'
                 '<th>60日<br><small>价格位置</small></th><th>振幅</th><th>vs 20日<br><small>振幅</small></th>'
                 '<th>放量持续</th></tr></thead>')

    if surge:
        surge_html = (f'<div class="scroll"><table>{surge_hdr}<tbody>{_surge_rows(surge)}</tbody></table></div>')
    else:
        surge_html = '<p class="muted">本期无个股达到放量阈值（量比 ≥ %.1f）。</p>' % surge_vr

    # ---- 缩量榜
    def _shrink_rows(items):
        out = []
        for r in items[:10]:
            vr = r.get("vr10") or 0
            pct = r.get("pct") or 0
            pcls = "up" if pct > 0 else ("dn" if pct < 0 else "")
            pos = r.get("price_at_high")
            pos_txt = "—" if pos is None else f"{pos:.0f}%"
            streak = r.get("shrink_streak") or 0
            st = f'<span class="tag sell">连 {streak} 日</span>' if streak >= 2 else ""
            out.append(
                f'<tr><td class="nm">{esc(r.get("name") or r.get("code"))}<span class="cd">'
                f' {esc(str(r.get("code")))}</span></td>'
                f'<td class="num {pcls}">{pct:+.2f}%</td>'
                f'<td class="num"><b class="dn">{vr:.2f}×</b></td>'
                f'<td class="num">{_vol_fmt(r.get("vol"))}</td>'
                f'<td class="num">{_vol_fmt(r.get("avg10"))}</td>'
                f'<td class="num">{r.get("ret5") or 0:+.2f}%</td>'
                f'<td class="num">{r.get("ret20") or 0:+.2f}%</td>'
                f'<td class="num">{pos_txt}</td>'
                f'<td>{st}</td></tr>')
        return "".join(out)

    shrink_hdr = ('<thead><tr><th style="text-align:left">名称</th><th>涨跌幅</th>'
                  '<th>量比<br><small>vs 10日均量</small></th><th>当日成交量</th><th>10日均量</th>'
                  '<th>近5日</th><th>近20日</th><th>60日<br><small>价格位置</small></th>'
                  '<th>缩量持续</th></tr></thead>')
    if shrink:
        shrink_html = (f'<div class="scroll"><table>{shrink_hdr}<tbody>{_shrink_rows(shrink)}</tbody></table></div>')
    else:
        shrink_html = ('<p class="muted">本期无个股达到缩量阈值（量比 ≤ %.1f）——'
                       '榜单整体成交活跃，缩量个股集中在榜尾小市值标的。</p>' % shrink_vr)

    # ---- 波动率变化
    def _vola_rows(items, direction):
        out = []
        for r in items[:8]:
            a10, a60 = r.get("atr10") or 0, r.get("atr60") or 0
            chg = r.get("vola_chg") or 0
            cls = "up" if chg > 0 else "dn"
            pct = r.get("pct") or 0
            pcls = "up" if pct > 0 else ("dn" if pct < 0 else "")
            out.append(
                f'<tr><td class="nm">{esc(r.get("name") or r.get("code"))}<span class="cd">'
                f' {esc(str(r.get("code")))}</span></td>'
                f'<td class="num {pcls}">{pct:+.2f}%</td>'
                f'<td class="num">{a10:.2f}%</td>'
                f'<td class="num">{a60:.2f}%</td>'
                f'<td class="num"><b class="{cls}">{chg:+.0f}%</b></td>'
                f'<td class="num">{r.get("range_exp") or 0:.2f}×</td>'
                f'<td class="num">{r.get("vr10") or 0:.2f}×</td>'
                f'<td class="num">{r.get("ret5") or 0:+.2f}%</td></tr>')
        return "".join(out)

    vola_hdr = ('<thead><tr><th style="text-align:left">名称</th><th>涨跌幅</th>'
                '<th>ATR10</th><th>ATR60</th><th>波动率<br><small>变化</small></th>'
                '<th>振幅<br><small>扩张倍数</small></th><th>量比</th><th>近5日</th></tr></thead>')

    vola_html = ""
    if vola_up:
        vola_html += ('<h4>波动率显著抬升（ATR10 较 ATR60 升 30% 以上）</h4>'
                      f'<div class="scroll"><table>{vola_hdr}<tbody>{_vola_rows(vola_up, 1)}</tbody></table></div>')
    if vola_dn:
        vola_html += ('<h4>波动率明显收敛（ATR10 较 ATR60 降 30% 以上）</h4>'
                      f'<div class="scroll"><table>{vola_hdr}<tbody>{_vola_rows(vola_dn, -1)}</tbody></table></div>')
    if not vola_html:
        vola_html = '<p class="muted">本期无明显波动率异动（ATR10 与 ATR60 差异均在 ±30% 内）。</p>'

    # ---- 量价配合结论
    tp = []
    if surge:
        hot_pos = len([r for r in surge if (r.get("price_at_high") or 0) >= 80])
        hot_neg = len([r for r in surge if (r.get("price_at_high") or 0) <= 20])
        tp.append(f'放量 <b>{len(surge)}</b> 只中，<b class="up">{hot_pos}</b> 只处于 60 日区间 80% 以上的高位，'
                  f'<b class="dn">{hot_neg}</b> 只在 20% 以下的低位——'
                  + ('放量集中在高位，属追涨资金推动，需防冲高回落。' if hot_pos > hot_neg * 1.5
                     else '放量集中在低位，更多是超跌反弹与抄底资金介入。' if hot_neg > hot_pos * 1.5
                     else '高位放量与低位放量并存，资金分歧较大。'))
    if med is not None:
        tp.append(f'名单量比中位数 <b>{med:.2f}</b>，'
                  + ('整体成交明显高于近期常态，属普涨放量日。' if med >= 1.2
                     else '整体成交低于近期常态，属缩量整理日。' if med <= 0.85
                     else '整体成交与近期常态接近，未出现全面放量。'))
    if vola_up:
        tp.append(f'<b>{len(vola_up)}</b> 只个股 ATR10 较 ATR60 抬升 30% 以上，'
                  f'最高为 {esc(vola_up[0].get("name") or "")}（{(vola_up[0].get("vola_chg") or 0):+.0f}%），'
                  '短线波动风险显著上升，仓位与止损需相应调整。')
    tp_html = "".join(f"<p>{t}</p>" for t in tp)

    missing = [r for r in (d.get("rows") or []) if not r.get("ok")]
    miss_html = ""
    if missing:
        names = "、".join(esc(f"{r.get('code')} {r.get('name') or ''}".strip()) for r in missing[:6])
        miss_html = (f'<div class="note">未纳入统计：{names}'
                     + (f' 等 {len(missing)} 只' if len(missing) > 6 else '')
                     + '（日线历史不足 25 根或接口无数据）。</div>')

    return f"""<h2>{VOL_NO}、成交量分析 <small>放量 / 缩量 · 量比与波动率变化趋势</small></h2>
<div class="note">以当日成交量为基准，对比前 10 日 / 20 日均量衡量放量程度；用 ATR10 与 ATR60 的比值刻画
<b>波动率变化趋势与幅度</b>；「60 日价格位置」= 收盘价在近 60 个交易日最高最低区间中的百分位，
用于判断放量发生在高位还是低位。样本为本次榜单 {n_ok} 只（有效日线 {n_pool} 只请求）。</div>
{kpi}
<h3>放量榜 <small>量比（当日 / 前 10 日均量）降序，取前 10</small></h3>
{surge_html}
<h3>缩量榜 <small>量比升序，取前 10</small></h3>
{shrink_html}
<h3>波动率变化 <small>ATR10 与 ATR60 对比，衡量短线波动相对中期的抬升 / 收敛</small></h3>
{vola_html}
<div class="advice">{tp_html}</div>
{miss_html}"""


def build_lockup_section(market, date):
    """解禁分析板块（仅港股）：未来一段时间港股通标的的解禁明细。

    数据来自 lockup_hk.py 的 hk_{date}_lockup.json：
      股票池 = 全部港股通标的（约 1000 只）
      解禁日 = 配售结果公告「禁售承诺」表中的最后日期
      股数   = 该日解禁的 H 股数（A 股 / 内资股不计入可流通筹码）
    """
    if market != "hk":
        return ""
    LK_NO = "四"
    p = os.path.join(OUT, f"hk_{date}_lockup.json")
    if not os.path.exists(p):
        return (f'<h2>{LK_NO}、解禁分析 <small>港股通标的未来解禁明细</small></h2>'
                '<div class="note">本期未获取到解禁数据。</div>')
    try:
        d = json.load(open(p, encoding="utf-8"))
    except Exception:
        return (f'<h2>{LK_NO}、解禁分析 <small>港股通标的未来解禁明细</small></h2>'
                '<div class="note">解禁数据解析失败。</div>')

    rows = d.get("rows") or []
    week = d.get("week") or []
    if not rows:
        return (f'<h2>{LK_NO}、解禁分析 <small>港股通标的未来解禁明细</small></h2>'
                f'<div class="note">未来 {d.get("months", 3)} 个月内，港股通标的（{d.get("n_pool", "—")} 只）'
                '无待解禁记录。</div>')

    win0, win1 = (d.get("window") or ["—", "—"])
    n_pool = d.get("n_pool") or 0
    n_codes = d.get("n_codes") or len({r["code"] for r in rows})
    n_week = d.get("n_week") or len(week)
    wv = d.get("week_value_yi") or 0
    tv = d.get("total_value_yi") or 0

    # 解禁日期与当前日期的天数差（用于「一周内」高亮判断）
    try:
        base = dt.date.fromisoformat(date)
    except Exception:
        base = dt.date.today()

    def _days(u):
        try:
            return (dt.date.fromisoformat(u) - base).days
        except Exception:
            return 9999

    kpi = _kpi_block([
        ("股票池", f"{n_pool:,}", "全部港股通标的"),
        ("未来 3 个月解禁个股", f"{n_codes}", f"窗口 {win0} → {win1}"),
        ("<b style='color:#c0392b'>一周内解禁</b>", f'<span class="dn">{n_week}</span>',
         f"合计 {wv:,.0f} 亿港元"),
        ("3 个月解禁市值合计", f"{tv:,.0f} 亿", "按解禁 H 股数 × 现价"),
    ])

    def _row(r, hot=False):
        days = _days(r.get("unlock_date"))
        cls = ' class="hotrow"' if hot else ""
        sb = r.get("sb_pct")
        sb_txt = f"{sb:.2f}%" if sb is not None else "—"
        sb_cls = "up" if (sb or 0) >= 10 else ""
        pct = r.get("pct_cap") or 0
        pct_cls = "dn" if pct >= 20 else ("up" if pct < 5 else "")
        uv = r.get("unlock_value_yi") or 0
        flag = ('<span class="tag sell">一周内</span>' if hot else "")
        est = '<span class="tag">估</span>' if r.get("shares_h_est") else ""
        return (f'<tr{cls}><td class="nm">{esc(r.get("name") or "")}{flag}</td>'
                f'<td class="cd">{esc(str(r.get("code")))}</td>'
                f'<td>{esc(r.get("unlock_date") or "")}<br><small class="muted">T+{days}</small></td>'
                f'<td class="num">{_fmt_int(r.get("shares_h"))}{est}</td>'
                f'<td class="num"><b>{uv:,.1f}</b></td>'
                f'<td class="num"><b class="{pct_cls}">{pct:.2f}%</b></td>'
                f'<td class="num">{_fmt_int(r.get("mcap_yi") and r["mcap_yi"] * 1e8 / (r.get("price") or 1)) if r.get("price") else "—"}</td>'
                f'<td class="num">{r.get("mcap_yi") or 0:,.0f}</td>'
                f'<td class="num {sb_cls}">{sb_txt}</td></tr>')

    hdr = ('<thead><tr><th style="text-align:left">名称</th><th style="text-align:left">代码</th>'
           '<th>解禁日</th><th>解禁股数<br><small>(H 股)</small></th>'
           '<th>解禁市值<br><small>(亿港元)</small></th><th>占总股本</th>'
           '<th>总股本</th><th>总市值<br><small>(亿港元)</small></th>'
           '<th>港股通<br><small>持股占比</small></th></tr></thead>')

    # 一周内解禁：高亮置顶
    week_html = ""
    if week:
        week_html = ('<h3 style="color:#c0392b">⚠ 一周内解禁（需重点回避）</h3>'
                     '<div class="scroll"><table>' + hdr + '<tbody>'
                     + "".join(_row(r, hot=True) for r in sorted(week, key=lambda x: x["unlock_date"]))
                     + '</tbody></table></div>')

    rest = sorted(rows, key=lambda r: (r["unlock_date"], -(r.get("unlock_value_yi") or 0)))
    month_html = ('<h3>未来 3 个月解禁明细 <small>按解禁日排序；「估」= 股数由公告占比反推</small></h3>'
                  '<div class="scroll"><table>' + hdr + '<tbody>'
                  + "".join(_row(r) for r in rest) + '</tbody></table></div>')

    # 结论
    tp = []
    if week:
        names = "、".join(f'{esc(r.get("name"))}（{esc(r.get("unlock_date"))[:10]}，'
                          f'{(r.get("unlock_value_yi") or 0):,.0f} 亿）' for r in week[:4])
        tp.append(f'<b class="dn">一周内解禁：</b>{names}。'
                  + ('其中解禁市值占当前总市值比例超过 50%，属实质性筹码冲击，'
                     '短期应避免追高，已有持仓建议提前降低仓位。'
                     if any((r.get("unlock_value_yi") or 0) / (r.get("mcap_yi") or 1e9) > 0.5 for r in week)
                     else '解禁占比整体不高，冲击以情绪面为主，可等待解禁日前后观察承接力度。'))
    heavy = sorted([r for r in rows if (r.get("pct_cap") or 0) >= 20],
                   key=lambda r: -(r.get("pct_cap") or 0))
    if heavy:
        names = "、".join(f'{esc(r.get("name"))}（{r["pct_cap"]:.0f}%）' for r in heavy[:5])
        tp.append(f'<b>解禁比例较高</b>（占总股本 ≥20%）：{names}。'
                  '占比越高、原股东成本价与新股价的价差越大，抛压越明确。')
    big = sorted(rows, key=lambda r: -(r.get("unlock_value_yi") or 0))[:3]
    if big:
        tot = sum((r.get("unlock_value_yi") or 0) for r in big)
        tp.append(f'<b>解禁市值最大</b>：'
                  + "、".join(f'{esc(r.get("name"))}（{(r.get("unlock_value_yi") or 0):,.0f} 亿）' for r in big)
                  + f'，三者合计 {tot:,.0f} 亿港元，占窗口内解禁总市值 {tv:,.0f} 亿的 '
                  + f'{tot/tv*100 if tv else 0:.0f}%。')
    sb_hi = [r for r in rows if (r.get("sb_pct") or 0) >= 10]
    if sb_hi:
        tp.append(f'<b>港股通持股占比高</b>（≥10%）且未来解禁：'
                  + "、".join(f'{esc(r.get("name"))}（{(r.get("sb_pct") or 0):.1f}%）' for r in sb_hi[:5])
                  + '。这类标的解禁前后南向资金动向是重要观察指标，若南向同步减仓会放大跌幅。')
    tp_html = "".join(f"<p>{t}</p>" for t in tp)

    dropped = d.get("dropped") or []
    drop_html = ""
    if dropped:
        drop_html = ('<div class="note"><b>口径说明：</b>'
                     + "；".join(f'{esc(x["code"])} {esc(x["name"])}（{esc(x["reason"])}）' for x in dropped[:5])
                     + ' 未纳入合计。</div>')

    return f"""<h2>{LK_NO}、解禁分析 <small>港股通标的一周内 / 未来 3 个月解禁明细</small></h2>
<div class="note"><b>股票池</b>：{esc(d.get("pool") or "")}；<b>数据来源</b>：披露易「配售結果 / 最終發售價及
配發結果公告」的禁售承诺表（近 {d.get("months", 3)} 个月共索引 {d.get("n_ann", 0)} 份公告，成功解析
{(d.get("n_pdf") or 0) - (d.get("n_pdf_fail") or 0)}/{(d.get("n_pdf") or 0)} 份）。
<b>解禁股数</b>只计可流通的 H 股，A 股 / 内资股不构成港股抛压；<b>解禁市值</b> = 解禁 H 股数 × 最新收盘价；
<b>占总股本</b>为解禁 H 股数占公司已发行总股本的比例。</div>
{kpi}
{week_html}
{month_html}
<div class="advice">{tp_html}</div>
{drop_html}"""


def build_opt_section(market, date):
    """期权成交分析板块（最近一天 + 近一周对比 + 异常个股重点标注）。"""
    OPT_NO = "九" if market == "hk" else "七"
    p = os.path.join(OUT, f"{market}_{date}_options.json")
    if not os.path.exists(p):
        return (f'<h2>{OPT_NO}、期权成交分析 <small>最近一天 / 近一周</small></h2>'
                '<div class="note">本期未获取到期权数据。</div>')
    try:
        rows = json.load(open(p, encoding="utf-8"))
    except Exception:
        return (f'<h2>{OPT_NO}、期权成交分析 <small>最近一天 / 近一周</small></h2>'
                '<div class="note">期权数据解析失败。</div>')
    if not rows:
        return (f'<h2>{OPT_NO}、期权成交分析 <small>最近一天 / 近一周</small></h2>'
                '<div class="note">本榜标的中暂无可对应的期权标的。</div>')

    cur = "HK$" if market == "hk" else "US$"
    asof = ""
    for r in rows:
        if r.get("opt_asof"):
            asof = r["opt_asof"]
            break

    # 汇总
    tot_vol = sum(float(r.get("opt_vol") or 0) for r in rows)
    tot_cv = sum(float(r.get("opt_call_vol") or 0) for r in rows)
    tot_pv = sum(float(r.get("opt_put_vol") or 0) for r in rows)
    tot_oi = sum(float(r.get("opt_oi") or 0) for r in rows)
    cp_all = tot_pv / tot_cv if tot_cv else 0
    n_ab = sum(1 for r in rows if r.get("opt_flag") == "异常")
    n_at = sum(1 for r in rows if r.get("opt_flag") == "关注")
    n_hist = sum(1 for r in rows if (r.get("opt_days") or 0) >= 3)

    # 近一周均量（跨境）：可算均量的标的合计
    wk_vol = sum(float(r.get("opt_avg5") or 0) for r in rows if (r.get("opt_days") or 0) >= 3)
    wk_lbl = f"近一周日均 {_fmt_int(wk_vol)} 张（{n_hist} 只有历史口径）" if n_hist else "近一周均量待累积"

    # 放量榜（有历史的按量比，无历史的按换手/持仓）
    with_hist = [r for r in rows if (r.get("opt_days") or 0) >= 3]
    no_hist = [r for r in rows if (r.get("opt_days") or 0) < 3]
    surge = sorted(with_hist, key=lambda r: -float(r.get("opt_ratio") or 0))[:10]
    high_turn = sorted(no_hist, key=lambda r: -float(r.get("opt_turnover_oi") or 0))[:10]

    def kpi(l, v, d="", cls=""):
        c = f" {cls}" if cls else ""
        return f'<div class="kpi"><div class="l">{l}</div><div class="v{c}">{v}</div><div class="d">{d}</div></div>'

    kpis = '<div class="kpis">'
    kpis += kpi("期权总成交（张）", _fmt_int(tot_vol), f"{cur} · {asof or '最近交易日'}")
    kpis += kpi("Call / Put 成交", f"{_fmt_int(tot_cv)} / {_fmt_int(tot_pv)}",
                f"CP 比 {cp_all:.2f} · " + ("偏看跌" if cp_all > 1.2 else ("偏看涨" if cp_all < 0.8 else "多空均衡")))
    kpis += kpi("期权总持仓（张）", _fmt_int(tot_oi), "Open Interest")
    kpis += kpi("成交 / 持仓", f"{(tot_vol/tot_oi*100 if tot_oi else 0):.1f}%", "换手率，越高越活跃")
    kpis += kpi("异常放量", str(n_ab), f"另有 {n_at} 只关注", "up" if n_ab else "")
    kpis += kpi("覆盖标的", f"{len(rows)} 只", wk_lbl)
    kpis += '</div>'

    # 异常卡片
    flagged = [r for r in rows if r.get("opt_flag")]
    flagged = sorted(flagged, key=lambda r: -float(r.get("opt_score") or 0))[:12]

    def opt_card(r):
        kind = "bear" if r["opt_flag"] == "异常" else ""
        sc = float(r.get("opt_score") or 0)
        vol = float(r.get("opt_vol") or 0)
        cv = float(r.get("opt_call_vol") or 0)
        pv = float(r.get("opt_put_vol") or 0)
        oi = float(r.get("opt_oi") or 0)
        ratio = float(r.get("opt_ratio") or 0)
        cp = float(r.get("opt_cp") or 0)
        to = float(r.get("opt_turnover_oi") or 0)
        iv = float(r.get("opt_iv") or 0)
        ivc = float(r.get("opt_iv_chg") or 0)
        tags = [t for t in str(r.get("opt_tags") or "").split("|") if t]
        tag_html = "".join(
            f'<span class="otag{" hot" if t in ("显著放量", "放量", "IV急升", "看跌偏重", "看涨偏重") else ""}">{t}</span>'
            for t in tags)
        bits = [f"成交 {_fmt_int(vol)} 张", f"C/P {_fmt_int(cv)}/{_fmt_int(pv)}",
                f"CP比 {cp:.2f}", f"持仓 {_fmt_int(oi)}"]
        if ratio > 0:
            bits.insert(1, f"量比 {ratio:.2f}×")
        else:
            bits.insert(1, f"换手/持仓 {to*100:.1f}%")
        if iv > 0:
            bits.append(f"IV {iv:.0f}%" + (f"（{ivc:+.1f}）" if abs(ivc) > 0.05 else ""))
        return (f'<div class="card {kind}">'
                f'<div class="ch"><b>{esc(r["name"])}</b><span class="cd">{esc(r["code"])}</span>'
                f'<span class="sc">{sc:.0f}</span></div>'
                f'<div class="cn">{" ｜ ".join(bits)}</div>'
                f'<p class="ex">{tag_html}</p></div>')

    cards_html = ('<div class="cards">' + "".join(opt_card(r) for r in flagged) + '</div>'
                  if flagged else '<p class="muted">本期无期权异常标的。</p>')

    # 放量榜表格
    def surge_rows(lst, mode):
        if not lst:
            return '<tr><td colspan="7" class="muted" style="text-align:center">暂无数据</td></tr>'
        out = []
        for i, r in enumerate(lst, 1):
            vol = float(r.get("opt_vol") or 0)
            cv = float(r.get("opt_call_vol") or 0)
            pv = float(r.get("opt_put_vol") or 0)
            cp = float(r.get("opt_cp") or 0)
            if mode == "ratio":
                m2 = f'<td class="num" style="color:var(--up);font-weight:650">{float(r.get("opt_ratio") or 0):.2f}×</td>'
            else:
                m2 = f'<td class="num">{float(r.get("opt_turnover_oi") or 0)*100:.1f}%</td>'
            pct = float(r.get("pct") or 0)
            cls = "up" if pct > 0 else ("dn" if pct < 0 else "")
            out.append(f'<tr><td class="rk">{i}</td><td class="nm">{esc(r["name"])}</td>'
                       f'<td class="cd">{esc(r["code"])}</td>'
                       f'<td class="num">{_fmt_int(vol)}</td>{m2}'
                       f'<td class="num">{cp:.2f}</td>'
                       f'<td class="num {cls}">{pct:+.2f}%</td></tr>')
        return "".join(out)

    hdr_metric = "<th>量比</th>" if surge else "<th>换手/持仓</th>"

    sec = [f'<h2>{OPT_NO}、期权成交分析 <small>最近一天成交 / 近一周对比 · 异常放量重点标注</small></h2>']
    sec.append(kpis)
    sec.append('<h3 class="sub3">重点标注 · 期权成交异常个股</h3>')
    sec.append(cards_html)

    sec.append('<h3 class="sub3">放量榜 · 近一周对比</h3>')
    if surge:
        sec.append('<table><thead><tr><th style="text-align:left">#</th><th style="text-align:left">名称</th>'
                   '<th style="text-align:left">代码</th><th>期权成交</th><th>量比 vs 周均</th>'
                   '<th>CP 比</th><th>正股涨跌</th></tr></thead><tbody>'
                   + surge_rows(surge, "ratio") + '</tbody></table>')
    if high_turn:
        sec.append('<p class="muted" style="margin:16px 0 8px;font-size:12.5px">'
                   '以下标的近一周历史尚在累积，改用「当日换手 / 未平仓」衡量活跃度（&gt;50% 说明大量新开仓）：</p>')
        sec.append('<table><thead><tr><th style="text-align:left">#</th><th style="text-align:left">名称</th>'
                   '<th style="text-align:left">代码</th><th>期权成交</th><th>换手/持仓</th>'
                   '<th>CP 比</th><th>正股涨跌</th></tr></thead><tbody>'
                   + surge_rows(high_turn, "turn") + '</tbody></table>')

    src = ("港交所《股票期权每日市场报告》" if market == "hk"
           else "Nasdaq 期权链（自建每日快照累积）")
    sec.append(f'<div class="note"><b>口径：</b>期权成交量单位为「张」，1 张 = 1 份合约。'
               f'量比 = 当日成交 ÷ 近 5 个交易日日均成交，≥2 视为放量、≥3 视为显著放量。'
               f'CP 比 = Put 成交 ÷ Call 成交，&gt;1.5 偏看跌、&lt;0.6 偏看涨。'
               f'数据来源：{src}。'
               + ("美股期权接口不提供历史，量比在快照累积满 3 个交易日后自动启用。"
                  if market == "us" else "")
               + '期权数据反映的是衍生品市场的预期与对冲行为，与正股走势可能背离，需结合正股判断。</div>')

    # 期权链明细（逐行权价 / 到期日）
    chain_html = build_chain_section(market, date)
    if chain_html:
        sec.append(chain_html)
    return "\n".join(sec)


def build(market, date):
    df = analyze(market, date)
    meta = json.load(open(os.path.join(OUT, f"{market}_{date}.json")))["meta"]
    m = MKT[market]
    total = df["turnover"].sum() / 1e8
    up = int((df["pct"] > 0).sum()); dn = int((df["pct"] < 0).sum())
    flat = len(df) - up - dn
    avg_pct = df["pct"].mean(); med_pct = df["pct"].median()
    bull = df[df.signal == "利好"].sort_values("score", ascending=False)
    bear = df[df.signal == "利空"].sort_values("score")
    neu = df[df.signal == "中性"]
    trade_date = meta.get("trade_date") or date

    # ---------------- 名单构成（Top50 + 大市值异动 10 只）
    xdf = df[df["tier"].astype(str).str.startswith("大市值")] if "tier" in df else df.iloc[0:0]
    bdf = df.drop(xdf.index) if len(xdf) else df
    cur_sym = "HK$" if market == "hk" else "US$"
    mcap_unit = "亿港元" if market == "hk" else "亿美元"
    def _pk(r):
        tr = _f(r.get("tr"))
        amp = _f(r.get("amp"))
        cls = "up" if r.pct > 0 else ("dn" if r.pct < 0 else "")
        bits = [f'涨跌 <b class="{cls}">{r.pct:+.2f}%</b>']
        if tr is not None:
            bits.append(f"换手 {tr:.2f}%")
        if amp is not None:
            bits.append(f"振幅 {amp:.1f}%")
        return (f'<div class="pk"><div class="t">{esc(r["name"])} '
                f'<span class="cd">{esc(r["code"])}</span></div>'
                f'<div class="c">{esc(str(r.get("_why") or "量价异动"))} · '
                f'市值 {(_f(r.get("mcap")) or 0):,.0f} {mcap_unit} · 成交 {fmt_turn(r.turnover_yi)}</div>'
                f'<div class="m">{" ｜ ".join(bits)}</div></div>')

    pick_cards = [_pk(r) for _, r in xdf.iterrows()]
    # 候选池说明：把「差一点落选」的标的一并列出，避免读者以为漏选
    ps = meta.get("pick_stat") or {}
    watch = ps.get("pool_watch") or []
    watch_html = ""
    if watch:
        watch_html = (f'<p class="note">候选池共 {ps.get("pool_n", "—")} 只达标；入榜末尾之外的靠前标的：'
                      + "、".join(esc(w) for w in watch[:6])
                      + "。若你关注的股票未出现，多半是不在候选池（市值/成交额未达线）。</p>")
    pick_block = (
        f'<h2>名单构成 <small>成交额 Top{len(bdf)} + 市值≥100 {mcap_unit}的放量 / 波动最显著 {len(xdf)} 只</small></h2>'
        f'<p class="note" style="margin-bottom:10px">前 {len(bdf)} 只按当日成交额降序（{cur_sym} 合计 '
        f'{bdf["turnover"].sum()/1e8:,.0f} 亿）；后 {len(xdf)} 只从「市值≥100 {mcap_unit}、成交额不低于 Top50 末位 5%、'
        f'异动分≥35」的标的中按异动分（换手率强度 55% + 振幅/涨跌幅偏离 45%）选出，用于捕捉大市值股里刚启动或剧震的品种。</p>'
        + watch_html
        + (f'<div class="pick">{"".join(pick_cards)}</div>' if pick_cards else
           '<p class="muted">本日无满足条件的大市值异动标的。</p>'))

    # ---------------- 异动原因速读（10 只大市值异动）
    movers_html, movers_lines = "", []
    if len(xdf):
        try:
            mp = [dict(code=r["code"], name=r["name"], price=r["price"], pct=r["pct"],
                       gap=_f(r.get("gap")), amp=_f(r.get("amp")), tr=_f(r.get("tr")),
                       volr=_f(r.get("vol_ratio20"))) for _, r in xdf.iterrows()]
            movers_html, movers_lines = build_movers(market, date, mp)
        except Exception as e:
            print(f"  ! movers fail {e}", file=sys.stderr)

    # ---------------- 主题聚集
    themes = THEMES_HK if market == "hk" else THEMES_US
    th = {}
    for k, kws in themes.items():
        if market == "hk":
            mask = df["name"].astype(str).apply(lambda x: any(w in x for w in kws))
        else:
            mask = df["code"].isin(kws)
        sub = df[mask]
        if len(sub):
            th[k] = dict(n=len(sub), to=sub["turnover"].sum() / 1e8, pct=sub["pct"].mean(),
                         names="、".join(sub.nlargest(3, "turnover")["name"].tolist()))
    th_pct = {k: v["to"] / total * 100 for k, v in th.items()}

    # ---------------- 公告汇总
    ann_rows = []
    for _, r in df.iterrows():
        raw = str(r.get("ann_list") or "")
        rlinks = [x for x in str(r.get("ann_links") or "").split("|") if x]
        ridx = 0
        if market == "hk" and raw:
            for seg in raw.split("|"):
                seg = seg.strip()
                if not seg or "：" not in seg:
                    continue
                tag, title = seg.split("：", 1)
                stamp = re.match(r"^\[([^\]]+)\]", tag)
                stamp = stamp.group(1).strip() if stamp else ""
                if not _dt_ok(stamp):
                    continue
                # 去掉 "[MM/DD] " 日期前缀
                tag = re.sub(r"^\[[^\]]*\]\s*", "", tag).strip()
                title = re.sub(r"\s{2,}", " ", title).strip()
                imp = {"正面盈利预告": 3, "盈利警告": -3, "股份回购": 2, "年度业绩": 2, "中期业绩": 2,
                       "季度业绩": 2, "股息": 1, "业绩公告": 1, "配售": -2, "供股": -2,
                       "大股东增持": 2, "大股东减持": -2, "内幕消息": -2, "清盘": -3,
                       "收购": 1, "重大协议": 1, "重大交易": 1, "非常重大交易": 1}.get(tag, 0)
                link = rlinks[ridx] if ridx < len(rlinks) else ""
                ridx += 1
                ann_rows.append(dict(code=r["code"], name=r["name"], tag=tag.strip("[] "),
                                     title=title, imp=imp, pct=r.pct, turnover=r.turnover_yi,
                                     link=link, stamp=stamp))
        elif market == "us":
            sec = str(r.get("sec_list") or "")
            links = [x for x in str(r.get("ann_links") or "").split("|") if x]
            li = 0
            for seg in sec.split("|"):
                seg = seg.strip()
                if not seg:
                    continue
                sd = re.match(r"^\[([^\]]+)\]", seg)
                sd = sd.group(1).strip() if sd else ""
                # 形如 "[11-23] 8-K 重大事项"
                form, label, desc = "", "", ""
                parts = seg.split(" ", 2)
                if len(parts) >= 3:
                    form = parts[1]
                    rest = parts[2]
                    if rest.startswith(label_map.get(form, "\x00")):
                        label = label_map.get(form, "")
                        desc = rest[len(label):].strip()
                    else:
                        label, desc = rest, ""
                elif len(parts) == 2:
                    form = parts[1]
                imp = US_FORM_IMPACT.get(form, 0)
                link = links[li] if li < len(links) else ""
                li += 1
                ttl = f"{form} {label}".strip()
                if desc and desc.upper() != form.upper() and not desc.upper().startswith("FORM " + form.upper()):
                    ttl += " — " + desc[:90]
                if not _dt_ok(sd):
                    continue
                ann_rows.append(dict(code=r["code"], name=r["name"],
                                     tag=f"{form} {label}".strip(), title=ttl,
                                     imp=imp, pct=r.pct, turnover=r.turnover_yi, link=link,
                                     stamp=sd))
    adf = pd.DataFrame(ann_rows)
    if len(adf):
        adf = adf.drop_duplicates(subset=["code", "title"])
    # 只展示"重要"公告：影响非零，或业绩/股息/回购/权益类
    KEY_TAGS = {"正面盈利预告", "盈利警告", "股份回购", "年度业绩", "中期业绩", "季度业绩",
                "业绩公告", "股息", "配售", "供股", "大股东增持", "大股东减持", "内幕消息",
                "清盘", "停牌", "重大交易", "非常重大交易", "收购", "重大协议"}
    US_KEY_FORMS = {"8-K", "8-K/A", "10-Q", "10-K", "10-Q/A", "10-K/A", "6-K", "20-F",
                    "424B3", "424B5", "S-1", "S-1/A", "S-3", "SC 13D", "SC 13D/A",
                    "15-12B", "25-NSE", "NT 10-Q", "NT 10-K", "8-K12B"}
    if len(adf):
        if market == "us":
            mask = adf["tag"].str.split().str[0].isin(US_KEY_FORMS)
        else:
            mask = adf["tag"].isin(KEY_TAGS) | adf["tag"].isin(
                ["其他", "权益披露", "股权变动", "经营更新", "董事变动", "出售", "组织章程"])
        key_adf = adf[mask].copy()
        key_adf["absimp"] = key_adf["imp"].abs()
        key_adf = key_adf.sort_values(["absimp", "turnover"], ascending=False)
    else:
        key_adf = adf

    # ---------------- 增减持汇总
    own_rows = []
    if market == "hk":
        for _, r in df.iterrows():
            raw = str(r.get("di_list") or "")
            if not raw:
                continue
            for seg in raw.split("|"):
                seg = seg.strip()
                if not seg or ":" not in seg:
                    continue
                d, rest = seg.split(":", 1)
                if not _dt_ok(d):
                    continue
                own_rows.append(dict(code=r["code"], name=r["name"], date=d.strip(),
                                     txt=rest.strip(), pct=r.pct, turnover=r.turnover_yi))
    else:
        for _, r in df.iterrows():
            txt = str(r.get("insider_txt") or "")
            if not txt or txt == "nan":
                continue
            for seg in txt.split("；"):
                seg = seg.strip()
                if not seg:
                    continue
                own_rows.append(dict(code=r["code"], name=r["name"], date="",
                                     txt=seg, pct=r.pct, turnover=r.turnover_yi))
    odf = pd.DataFrame(own_rows)

    # ---------------- 表格行
    def row_html(r):
        cls = "up" if r.pct > 0 else ("dn" if r.pct < 0 else "")
        sig = {"利好": "sig-bull", "利空": "sig-bear", "中性": "sig-neu"}[r.signal]
        pe = f"{r.pe:.1f}" if pd.notna(r.pe) else "—"
        ac0 = _f(r.get("ann_count")) or 0
        if market == "hk":
            # 港股：第 11 列 = 淡仓占已发行股本；第 12 列 = 公告数
            spv = _f(r.get("short_pct_cap"))
            sp = f"{spv:.1f}%" if spv is not None else "—"
            sp2 = str(int(ac0))
        else:
            # 美股：第 11 列 = 卖空成交占比(FINRA)；第 12 列 = 公告数
            spv = _f(r.get("short_vol_ratio"))
            sp = f"{spv:.0f}%" if spv is not None else "—"
            sp2 = str(int(ac0))
        pos = _f(r.get("pos52"))
        ps = f"{pos:.0f}%" if pos is not None else "—"
        ac = _f(r.get("ann_count")) or 0
        ac0 = ac
        lab = esc(r.get("ann_key_label") or "")
        tier = str(r.get("tier") or "")
        tmark = ('<span class="tbt">异动</span>' if tier.startswith("大市值") else "")
        why = ""
        if tier.startswith("大市值") and str(r.get("_why") or "") not in ("", "nan"):
            why = f'<div class="why">{esc(str(r["_why"]))} · 换手 {_f(r.get("tr")) if _f(r.get("tr")) is not None else 0:.2f}% · 振幅 {_f(r.get("amp")) or 0:.1f}%</div>'
        trcls = "rowx" if tmark else ""
        return (f'<tr class="{trcls}"><td class="rk">{int(r["rank"])}</td>'
                f'<td class="nm">{tmark}{esc(r["name"])}{why}</td><td class="cd">{esc(r["code"])}</td>'
                f'<td class="num">{r.price:,.2f}</td>'
                f'<td class="num {cls}">{r.pct:+.2f}%</td>'
                f'<td class="num">{fmt_turn(r.turnover_yi)}</td>'
                f'<td class="num">{r.to_share:.1f}%</td><td class="num">{pe}</td>'
                f'<td class="num">{ps}</td><td class="num">{sp}</td>'
                f'<td class="num">{sp2}</td>'
                f'<td class="num">{r.score:+.0f}</td>'
                f'<td><span class="tag {sig}">{r.signal}</span></td>'
                f'<td class="rs">{esc(reasons_row(r))}</td></tr>')

    table = "".join(row_html(r) for _, r in df.iterrows())

    # ---------------- 成交量分析（港美共用，插在「重要公告」之前）
    volume_section = build_volume_section(market, date)

    # ---------------- 解禁分析（仅港股，紧接成交量之后）
    lockup_section = build_lockup_section(market, date)

    # ---------------- 期权成交分析
    opt_section = build_opt_section(market, date)

    # ---------------- 港股通南向资金（仅港股）
    sb_section = build_sb_section(market, date)

    # ---------------- 卖空与空头持仓
    short_section = build_short_section(market, date)

    # ---------------- 卡片
    def cards(sub, kind):
        if not len(sub):
            return '<p class="muted">本次筛选无符合标准的标的。</p>'
        h = []
        for _, r in sub.iterrows():
            extra = []
            if market == "us":
                if (_f(r.get("insider_buy")) or 0) or (_f(r.get("insider_sell")) or 0):
                    extra.append(f"内部人：{esc(r.get('insider_txt',''))}")
            else:
                if _f(r.get("di_count")):
                    extra.append(f"权益披露：{esc(str(r.get('di_list','')).split('|')[0])}")
            if r.get("ann_key"):
                extra.append(f"公告：{esc(r.get('ann_key_label',''))} · {esc(str(r.get('ann_key'))[:70])}")
            h.append(f'''<div class="card {kind}">
              <div class="ch"><b>{esc(r['name'])}</b><span class="cd">{esc(r['code'])}</span>
              <span class="sc">{r.score:+.0f}</span></div>
              <div class="cn">{r.pct:+.2f}% · 成交 {fmt_turn(r.turnover_yi)} · 榜内占比 {r.to_share:.1f}% ·
              评分构成 动量{r.f_pct:+.0f} / 位置{r.f_pos:+.0f} / 估值{r.f_val:+.0f} / 空头{r.f_short:+.0f} / 公告{r.f_ann:+.0f} / 股东{r.f_own:+.0f}</div>
              <p>{esc(reasons_row(r))}</p>
              {''.join(f'<p class="ex">{e}</p>' for e in extra[:3])}</div>''')
        return "".join(h)

    # ---------------- 公告表
    def ann_table(d):
        if not len(d):
            return '<p class="muted">过去 24 小时无重要公告记录。</p>'
        rows = []
        for _, a in d.head(40).iterrows():
            im = a["imp"]
            cls = "up" if im > 0 else ("dn" if im < 0 else "")
            mark = "偏多" if im >= 2 else ("偏空" if im <= -2 else ("中性偏多" if im > 0 else ("中性偏空" if im < 0 else "中性")))
            ttl = esc(str(a["title"])[:110])
            if a.get("link"):
                ttl = f'<a href="{esc(a["link"])}" target="_blank" rel="noopener">{ttl}</a>'
            st = esc(str(a.get("stamp") or "—"))
            rows.append(f'<tr><td class="nm">{esc(a["name"])}</td><td class="cd">{esc(a["code"])}</td>'
                        f'<td class="cd">{st}</td>'
                        f'<td class="tg">{esc(str(a["tag"]))}</td><td class="rs">{ttl}</td>'
                        f'<td class="num {cls}">{mark}</td>'
                        f'<td class="num">{a["pct"]:+.2f}%</td><td class="num">{fmt_turn(a["turnover"])}</td></tr>')
        return ('<table><thead><tr><th style="text-align:left">名称</th><th style="text-align:left">代码</th>'
                '<th style="text-align:left">披露时间</th>'
                '<th style="text-align:left">类型</th><th style="text-align:left">公告标题</th>'
                '<th>影响</th><th>当日涨跌</th><th>成交额</th></tr></thead><tbody>'
                + "".join(rows) + "</tbody></table>")

    def own_table(d):
        if not len(d):
            return ('<p class="muted">过去 24 小时无大股东权益披露或内部人买卖记录。</p>')
        rows = []
        for _, a in d.head(40).iterrows():
            t = esc(str(a["txt"])[:130])
            cls = ""
            if any(w in a["txt"] for w in ("增持", "买入", "INCREASE")):
                cls = "up"
            elif any(w in a["txt"] for w in ("减持", "卖出", "DECREASE")):
                cls = "dn"
            rows.append(f'<tr><td class="nm">{esc(a["name"])}</td><td class="cd">{esc(a["code"])}</td>'
                        f'<td class="cd">{esc(a["date"])}</td><td class="rs {cls}">{t}</td>'
                        f'<td class="num">{a["pct"]:+.2f}%</td><td class="num">{fmt_turn(a["turnover"])}</td></tr>')
        return ('<table><thead><tr><th style="text-align:left">名称</th><th style="text-align:left">代码</th>'
                '<th style="text-align:left">日期</th><th style="text-align:left">披露内容</th>'
                '<th>当日涨跌</th><th>成交额</th></tr></thead><tbody>'
                + "".join(rows) + "</tbody></table>")

    # ---------------- 数据说明
    if market == "hk":
        src_note = (f"行情与估值 — 腾讯财经行情接口（qt.gtimg.cn，港股快照，盘后为收盘价）；"
                    f"证券范围 — 港交所 ListOfSecurities（共 {meta.get('universe_size','—')} 只 HKD 计价普通股，"
                    f"ETF / 杠杆反向产品不属于 Equity 范畴已被排除）；"
                    f"<b>公告 — 港交所披露易 HKEXnews（仅取发布后 24 小时内的记录，本次抓取窗口 {meta.get('ann_total','—')} 条）</b>；"
                    f"<b>权益披露 — 港交所披露权益（DI）站点当期维护不可达，改由披露易公告标题与分类口径提取"
                    f"（含 \"Shareholding\" / \"Disclosure of Interests\" / \"Increase in Shareholding\" 等），"
                    f"与 DI 逐笔权益记录存在口径差异</b>；淡仓 — 证监会 SFC 淡仓申报汇总（周频，最新 {meta.get('short_data_date','—')}）；"
                    f"<b>卖空成交 — 港交所每日市场行情 dayquot 的 SHORT SELLING TURNOVER 段"
                    f"（卖空额 / 总成交额，可回溯历史交易日）；做空存量 — SFC 淡仓申报汇总（最新一期）。</b>")
    else:
        src_note = (f"行情与估值 — 腾讯财经行情接口（qt.gtimg.cn，美股快照，盘后为收盘价）；"
                    f"证券范围 — Nasdaq 官方 screener 全市场（NYSE + Nasdaq + AMEX 共 {meta.get('universe_size','—')} 只普通股，"
                    f"已剔除 ETF/ETN/基金/信托/优先股/权证/空白支票公司等约 2,400 个非普通股代码）；"
                    f"<b>公告 — SEC EDGAR submissions 接口（8-K / 10-Q / 10-K / 6-K / 424B / DEF 14A / SC 13D 等，仅取 24 小时内申报）</b>；"
                    f"<b>增减持 — SEC Form 4 逐笔解析（内部人姓名、职务、P 买入 / S 卖出、股数、成交价、交易后持股）</b>；"
                    f"做空 — Nasdaq short interest（双周频）；"
                    f"<b>卖空成交 — FINRA Reg SHO 每日合并卖空成交文件 CNMSshvol（股数口径，可回溯历史交易日）；"
                    f"做空存量 — FINRA 合并做空兴趣 consolidated short interest（双周披露，覆盖 NYSE/Nasdaq/AMEX）。</b>")

    gen = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    # 章节号：港股有解禁（四）与南向（九），美股两者皆无，故解禁之后全部顺延一位。
    if market == "hk":
        ANN_NO, OWN_NO, MC_NO = "五", "六", "七"
        DETAIL_NO = "十一"
    else:
        ANN_NO, OWN_NO, MC_NO = "四", "五", "六"
        DETAIL_NO = "九"
    pct_row = "".join(
        f'<tr><td class="nm">{k}</td><td class="num">{v["n"]}</td><td class="num">{v["to"]:.0f} 亿</td>'
        f'<td class="num">{th_pct[k]:.1f}%</td>'
        f'<td class="num {"up" if v["pct"]>0 else "dn"}">{v["pct"]:+.2f}%</td>'
        f'<td class="rs">{esc(v["names"])}</td></tr>'
        for k, v in sorted(th.items(), key=lambda x: -x[1]["to"]))

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{m['title']}成交额 Top50+10 · 每日数据更新总结 {date}</title>
<style>
:root{{--bg:#f6f7f9;--card:#fff;--line:#e6e8ec;--txt:#1a1d21;--muted:#8a9099;
--up:#d92b2b;--dn:#0f9d58;--blue:#2563eb}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--txt);font:14px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}}
.wrap{{max-width:1440px;margin:0 auto;padding:28px 22px 60px}}
h1{{font-size:24px;margin:0 0 6px;letter-spacing:-.3px}}
.sub{{color:var(--muted);font-size:13px;margin-bottom:8px}}
.rule{{display:inline-block;background:#eef4ff;color:#2563eb;border:1px solid #d6e4ff;border-radius:6px;
padding:3px 10px;font-size:12px;margin-bottom:20px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(168px,1fr));gap:12px;margin-bottom:8px}}
.kpi{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}}
.kpi .l{{color:var(--muted);font-size:12px;margin-bottom:6px}}
.kpi .v{{font-size:22px;font-weight:650;letter-spacing:-.5px}}
.kpi .d{{font-size:12px;color:var(--muted);margin-top:2px}}
h2{{font-size:16px;margin:32px 0 12px;padding-left:10px;border-left:3px solid var(--blue)}}
h2 small{{font-weight:400;color:var(--muted);font-size:12px;margin-left:8px}}
table{{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);
border-radius:10px;overflow:hidden;font-size:12.5px}}
th{{background:#f0f2f5;text-align:right;padding:9px 8px;font-weight:600;color:#4a5158;
border-bottom:1px solid var(--line);white-space:nowrap}}
td{{padding:8px;border-bottom:1px solid #f0f2f4;text-align:right;vertical-align:top}}
td.nm{{text-align:left;font-weight:600;max-width:130px}}
td.cd{{text-align:left;color:var(--muted);font-family:ui-monospace,monospace;font-size:11.5px;white-space:nowrap}}
td.nm .cd{{display:block;font-weight:400;color:var(--muted);font-family:ui-monospace,monospace;
font-size:11px;margin-top:1px}}
td.tg{{text-align:left;font-size:11.5px;color:#2563eb;white-space:nowrap}}
td.rs{{text-align:left;color:#5a6169;font-size:11.5px;max-width:380px;line-height:1.5}}
td.rk{{text-align:left;color:var(--muted);font-weight:600}}
td a{{color:#2563eb;text-decoration:none}} td a:hover{{text-decoration:underline}}
.num{{font-variant-numeric:tabular-nums}}
.up{{color:var(--up);font-weight:600}} .dn{{color:var(--dn);font-weight:600}}
.tag{{display:inline-block;padding:1px 8px;border-radius:20px;font-size:11px;font-weight:600;white-space:nowrap}}
.sig-bull{{background:#fdecec;color:var(--up)}} .sig-bear{{background:#e8f6ef;color:var(--dn)}}
.sig-neu{{background:#eef0f3;color:#6b7280}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;border-left:3px solid}}
.card.bull{{border-left-color:var(--up)}} .card.bear{{border-left-color:var(--dn)}}
.card .ch{{display:flex;align-items:center;gap:8px;font-size:14px;margin-bottom:4px}}
.card .sc{{margin-left:auto;font-weight:700;font-variant-numeric:tabular-nums}}
.card .cn{{color:var(--muted);font-size:11.5px;margin-bottom:6px;line-height:1.5}}
.card p{{margin:0 0 4px;font-size:12.5px;color:#4a5158}}
.card p.ex{{font-size:11.5px;color:#6b7280;background:#fafbfc;border-radius:6px;padding:4px 8px}}
.advice{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 20px}}
.advice p{{margin:0 0 12px}} .advice p:last-child{{margin:0}}
.note{{background:#fffbf0;border:1px solid #f0e0b8;border-radius:8px;padding:12px 14px;font-size:12.5px;margin-top:10px}}
.sub3{{font-size:14px;margin:22px 0 10px;color:#3c4553;font-weight:600}}
.sub4{{font-size:13px;margin:18px 0 8px;color:#5a6472;font-weight:600}}
.sub4 small{{font-weight:400;color:var(--muted);font-size:11.5px;margin-left:6px}}
.otag{{display:inline-block;background:#eef2f7;color:#4b5563;border-radius:5px;padding:2px 8px;
font-size:11.5px;margin:2px 5px 2px 0}}
.otag.hot{{background:#fdecec;color:var(--up);border:1px solid #f7d4d4}}
.tbt{{display:inline-block;font-size:10px;line-height:1.5;padding:0 5px;margin-right:5px;border-radius:4px;
background:#fff3e0;color:#c2680a;border:1px solid #ffd9a8;vertical-align:1px}}
tr.rowx td{{background:#fffdf7}}
.why{{font-size:10.5px;color:var(--muted);margin-top:2px;line-height:1.5}}
.sbchart{{margin:6px 0 4px;display:flex;flex-direction:column;gap:5px}}
.sbrow{{display:grid;grid-template-columns:120px 1fr 78px;gap:10px;align-items:center}}
.sbchart.multi .sbrow{{grid-template-columns:110px 1fr 186px}}
.sbn{{font-size:12px;color:var(--fg);text-align:right;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.sbbar{{height:15px;background:#f2f3f7;border-radius:4px;overflow:hidden}}
.sbfill{{height:100%;border-radius:4px}}
.sbfill.up{{background:linear-gradient(90deg,#f5b8b8,#e04a4a)}}
.sbfill.dn{{background:linear-gradient(90deg,#a8dcc0,#1f9d5b)}}
.sbv{{font-size:12px;font-variant-numeric:tabular-nums;font-weight:600}}
.sbv.up{{color:var(--up)}} .sbv.dn{{color:var(--dn)}}
.sbv .dl{{font-weight:400;color:var(--muted);font-size:11px}}
.sub4{{font-size:13px;margin:20px 0 8px;color:#4a5462;font-weight:600}}
.sub4s{{font-size:11.5px;color:var(--muted);font-weight:400;margin-left:6px}}
.lgd{{font-size:11px;color:var(--muted);font-weight:400;margin-left:10px}}
.lgd .lg{{display:inline-block;width:14px;height:8px;border-radius:2px;margin:0 4px 0 8px;vertical-align:0}}
.lg.cur{{background:linear-gradient(90deg,#f5b8b8,#e04a4a)}}
.lg.avg{{background:#c9ced8}}
.lg.si1{{background:linear-gradient(90deg,#c9d8f5,#4a72e0)}}
.lg.si2{{background:#c9ced8}}
.dtchart{{display:flex;flex-direction:column;gap:7px;margin:4px 0 2px}}
.dtrow{{display:grid;grid-template-columns:108px 1fr 104px;gap:10px;align-items:center}}
.dtn{{font-size:12px;text-align:right;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.dtbars{{display:flex;flex-direction:column;gap:2px}}
.dtbars .sbbar{{height:7px}}
.sbfill.cur{{background:linear-gradient(90deg,#f5b8b8,#e04a4a)}}
.sbfill.avg{{background:#c9ced8}}
.sbfill.si1{{background:linear-gradient(90deg,#c9d8f5,#4a72e0)}}
.sbfill.si2{{background:#c9ced8}}
.scols{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:16px;margin:6px 0 2px}}
.scol{{border:1px solid var(--line);border-radius:10px;padding:12px 14px;background:var(--card)}}
.scolh{{font-size:12.5px;font-weight:600;margin-bottom:8px;color:#4a5462}}
.scolh.up{{color:var(--up)}} .scolh.dn{{color:var(--dn)}}
.spkgrid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(215px,1fr));gap:10px;margin:6px 0 2px}}
.spk{{border:1px solid var(--line);border-radius:9px;padding:9px 11px 8px;background:var(--card)}}
.spkh{{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:4px}}
.spkn{{font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.spkv{{font-size:13px;font-weight:650;letter-spacing:-.3px;flex-shrink:0}}
.spksvg{{display:block;width:100%;height:62px}}
.spkwrap{{position:relative;padding-left:26px}}
.spkwrap .spksvg{{width:100%}}
.spk-tick{{position:absolute;left:0;font-size:9.5px;color:var(--muted);line-height:1;
transform:translateY(-50%);font-family:ui-monospace,monospace}}
.spk-tick-hi{{top:5px}} .spk-tick-lo{{top:auto;bottom:7px}}
.spk-line polyline{{fill:none;stroke:var(--sc);stroke-width:1.6;stroke-linejoin:round;stroke-linecap:round}}
.spk-avg{{stroke:#b9bfc9;stroke-width:1;stroke-dasharray:3 3}}
.spk-area{{fill:var(--sc);opacity:.09;stroke:none}}
.spk-dot{{fill:var(--sc);stroke:#fff;stroke-width:1}}
.spkf{{display:flex;justify-content:space-between;gap:6px;font-size:10.5px;
color:var(--muted);margin-top:3px;white-space:nowrap}}
.sbchart.sub .sbrow{{grid-template-columns:100px 1fr 68px;gap:8px}}
.sbchart.sub .sbbar{{height:12px}}
.mvwrap{{display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));gap:10px}}
.mv{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:11px 13px}}
.mvh{{display:flex;align-items:baseline;gap:7px;font-size:13.5px;margin-bottom:5px}}
.mvh .cd{{color:var(--muted);font-family:ui-monospace,monospace;font-size:11px}}
.mvp{{margin-left:auto;font-weight:700;font-variant-numeric:tabular-nums;font-size:14px}}
.mvt{{font-size:12.5px;color:#3f4650;line-height:1.65}}
.mvt b{{color:#1a1d21}}
.ev{{font-size:11px;color:var(--muted);margin-top:4px;padding-left:8px;border-left:2px solid #e6e8ec}}
.ev a{{color:#5a6169;text-decoration:none}} .ev a:hover{{color:var(--blue);text-decoration:underline}}
.mt{{font-weight:700}}
.pick{{display:grid;grid-template-columns:repeat(auto-fit,minmax(232px,1fr));gap:10px;margin:4px 0 6px}}
.pk{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:11px 13px}}
.pk .t{{font-size:13px;font-weight:700;margin-bottom:3px}}
.pk .c{{font-size:11px;color:var(--muted);line-height:1.6}}
.pk .m{{font-size:11px;margin-top:5px}}
.pk .m b{{font-size:14px}}
.scroll{{max-height:none;overflow:visible;border-radius:10px}}
.muted{{color:var(--muted)}}
.foot{{margin-top:36px;padding-top:16px;border-top:1px solid var(--line);color:var(--muted);font-size:11.5px;line-height:1.75}}
</style></head><body><div class="wrap">
<h1>{m['title']}成交额 Top50 + 大市值异动 10 只 · 每日数据更新总结</h1>
<div class="sub">{m['full']} ｜ 交易日 <b>{trade_date}</b> ｜ 报告生成 {gen}</div>
<div class="rule">{m['rules']}</div>

<div class="kpis">
<div class="kpi"><div class="l">榜内合计成交额</div><div class="v">{total:,.0f} 亿</div><div class="d">{m['cur']} · 行情快照</div></div>
<div class="kpi"><div class="l">上涨 / 下跌 / 平盘</div><div class="v"><span class="up">{up}</span> / <span class="dn">{dn}</span> / {flat}</div><div class="d">平均 {avg_pct:+.2f}% · 中位 {med_pct:+.2f}%</div></div>
<div class="kpi"><div class="l">利好标的</div><div class="v up">{len(bull)}</div><div class="d">评分 ≥ +20</div></div>
<div class="kpi"><div class="l">利空标的</div><div class="v dn">{len(bear)}</div><div class="d">评分 ≤ −20</div></div>
<div class="kpi"><div class="l">中性</div><div class="v">{len(neu)}</div><div class="d">−20 ＜ 评分 ＜ +20</div></div>
<div class="kpi"><div class="l">24h 内公告 / 权益披露</div><div class="v">{min(0 if not len(adf) else len(adf), 40)} / {0 if not len(odf) else len(odf)}</div><div class="d">抓取时点前 24 小时</div></div>
</div>

{pick_block}

{movers_html}

<h2>一、利好标的 <small>评分 ≥ +20，按评分降序</small></h2>
<div class="cards">{cards(bull, 'bull')}</div>

<h2>二、利空标的 <small>评分 ≤ −20，按评分升序</small></h2>
<div class="cards">{cards(bear, 'bear')}</div>

{volume_section}

{lockup_section}

<h2>{ANN_NO}、重要公告速览 <small>{'披露易分类口径，按影响强度排序' if market=='hk' else 'SEC EDGAR 申报，按重要性与成交额排序'}</small></h2>
{ann_table(key_adf)}

<h2>{OWN_NO}、{m['own_name']} <small>{'公告标题口径提取' if market=='hk' else 'Form 4 逐笔解析'}</small></h2>
{own_table(odf)}

<h2>{MC_NO}、资金主线分布</h2>
<table><thead><tr><th style="text-align:left">主题</th><th>股数</th><th>合计成交</th><th>榜内占比</th>
<th>平均涨跌</th><th style="text-align:left">代表股</th></tr></thead><tbody>{pct_row}</tbody></table>

{sb_section}

{opt_section}

{short_section}

<h2>{DETAIL_NO}、名单全明细 <small>成交额 Top50 + 10 只大市值异动 · 共 {len(df)} 只</small></h2>
<div class="scroll"><table><thead><tr><th style="text-align:left">#</th><th style="text-align:left">名称</th>
<th style="text-align:left">代码</th><th>收盘价</th><th>涨跌幅</th><th>成交额</th><th>榜内占比</th>
<th>PE</th><th>52周位置</th><th>{m['short_name']}</th>
<th>{"卖空成交占比" if market=="us" else "公告数"}</th><th>评分</th><th>信号</th>
<th style="text-align:left">关键依据</th></tr></thead><tbody>{table}</tbody></table></div>

<div class="note"><b>口径说明：</b>「上一交易日」由行情接口返回的成交时间戳校验；成交额单位为 {m['cur']} 亿元。
{m['short_src']}为滞后指标（SFC 周频 / Nasdaq 双周频），仅用于衡量空头存量的相对水平，不代表当日交易行为。
<b>卖空成交占比</b>（当日 / 日频）与<b>做空存量占比</b>（最新一期 / 周频或双周频）是两个独立口径：
前者反映当日交易行为，后者反映仓位积累，二者需结合判断。
公告与权益披露<b>仅展示抓取时点前 24 小时内发布的记录</b>（按公告披露时间戳 / EDGAR 申报日期判定），超出窗口的不再列出；公告数统计包含月报表、翌日披露等程序性文件，已按影响强度排序。</div>

<div class="foot">
<b>数据来源：</b>{src_note}
<br><b>评分方法：</b>动量 28% + 52 周位置 15% + 估值 12% + 空头压力 12% + 公告影响 18% + 股东行为 15%，
各因子经稳健 z-score（中位数 / MAD）标准化后合成 −100~+100 分；≥+20 判为利好，≤−20 判为利空。
<br><b>免责声明：</b>本报告由自动化程序基于公开数据生成，仅作研究参考，不构成任何投资建议。
数据可能存在延迟、缺失或口径差异，请以交易所与监管机构官方披露为准。投资有风险，决策需谨慎。
</div>
</div></body></html>"""
    out = os.path.join(REPORT_DIR, f"{market}_top100_{date}.html")
    open(out, "w", encoding="utf-8").write(html)
    print(f"saved {out}  bull={len(bull)} bear={len(bear)} ann={len(adf) if len(adf) else 0} own={len(odf) if len(odf) else 0}")
    return out


if __name__ == "__main__":
    date = sys.argv[1] if len(sys.argv) > 1 else dt.date.today().isoformat()
    for mk in (sys.argv[2:] or ["hk", "us"]):
        build(mk, date)
