#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lockup_hk.py — 港股解禁（禁售期届满）分析

股票池：全部港股通标的（以「港股通持股纪录」当日快照为口径，约 550 只）。
数据源：披露易 HKEXnews「配發結果公告」（最終發售價及配發結果公告 / 配售結果公告）。
        新上市公司的配售结果公告会列明控股股东、基石投资者、现有股东的
        禁售承诺（禁售期）与「受禁售承诺规限的最后日期」，即解禁日。
        PDF 用 pdftotext -layout 解析（中英双语版本均可）。

口径说明（重要）
  · 公告里的禁售承诺同时覆盖「非上市股份（内资股 / 国家股）」与「H 股」。
    只有 H 股部分在港股流通，故计入解禁股数时只累加「H股数目」列，
    并把「股份数目」列一并保留，避免把内资股当成可流通筹码。
  · 解禁日 = 表格中的「受禁售承诺规限的最后日期」；该日次日起可自由转让。
  · 分期解禁（staggered）在表格中用多行表示，每行按各自日期单独计入。
  · 与港股通重叠的部分无法从公告直接得出（公告不给港股通持股口径），
    因此解禁股数按该股总股本 / H 股口径给出，并在报告中标注港股通持股占比，
    供读者自行判断南向资金的实际暴露。

输出
  {PROJECT}/data/hk_{date}_lockup.json
  {PROJECT}/data/hk_{date}_lockup.csv

用法
  python3 lockup_hk.py --date 2026-12-01
  python3 lockup_hk.py --date 2026-12-01 --months 3 --refresh
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import argparse, csv, datetime as dt, json, os, re, subprocess, sys, time, urllib.parse

import market_pipeline as mp
from paths import OUT, CACHE

LCACHE = os.path.join(CACHE, "lockup")
os.makedirs(LCACHE, exist_ok=True)

SEARCH = "https://www1.hkexnews.hk/search/titleSearchServlet.do"
PX = "https://www1.hkexnews.hk"

# 归档窗口：新上市公司的禁售期多为 6 / 12 个月，个别基石为 9 个月、
# 控股股东分期解禁可到 24-36 个月。为保证「未来 3 个月」不漏，抓过去 36 个月。
DEFAULT_MONTHS = 36


# ------------------------------------------------------------------ 抓公告列表
def hkex_search(title, frm, to, lang="ZH", rows=1000, retries=3):
    q = (f"{SEARCH}?sortDir=0&sortByOptions=DateTime&category=0&market=SEHK&stockId=-1"
         f"&documentType=-1&fromDate={frm}&toDate={to}&title={urllib.parse.quote(title)}"
         f"&searchType=0&t1code=-2&t2Gcode=-2&t2code=-2&rowRange={rows}&lang={lang}")
    last = None
    for i in range(retries):
        try:
            raw = mp.get(q, timeout=60, retries=1,
                         head=["Accept: application/json",
                               "Referer: https://www1.hkexnews.hk/search/titlesearch.xhtml"])
            d = json.loads(raw.decode("utf-8", "ignore"))
            res = d.get("result")
            return json.loads(res) if res else []
        except Exception as e:
            last = e
            time.sleep(2 + 2 * i)
    print(f"[lockup] 检索失败 {frm}-{to} {title}: {last!r}", file=sys.stderr)
    return []


ALLOC_TITLES = ["配發結果", "配售結果", "發售價及配發結果"]


def list_allocations(months=DEFAULT_MONTHS, today=None, refresh=False):
    """枚举过去 N 个月的配售结果公告。按月检索，结果按 NEWS_ID 去重。"""
    today = today or dt.date.today()
    cache = os.path.join(LCACHE, f"alloc_index_{months}_{today.isoformat()}.json")
    if not refresh and os.path.exists(cache) and time.time() - os.path.getmtime(cache) < 86400:
        return json.load(open(cache))

    seen, out = set(), []
    y0 = today.year - (months // 12), today.month - (months % 12)
    ym = []
    y, m = today.year, today.month
    for _ in range(months):
        ym.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    for (y, m) in ym:
        import calendar
        last = calendar.monthrange(y, m)[1]
        for t in ALLOC_TITLES:
            for x in hkex_search(t, f"{y}{m:02d}01", f"{y}{m:02d}{last:02d}", lang="ZH"):
                if x.get("NEWS_ID") in seen:
                    continue
                seen.add(x.get("NEWS_ID"))
                out.append(dict(code=x.get("STOCK_CODE", "").split("<")[0].strip().zfill(5),
                                name=x.get("STOCK_NAME", ""), date_time=x.get("DATE_TIME", ""),
                                title=x.get("TITLE", ""), link=x.get("FILE_LINK", ""),
                                news_id=x.get("NEWS_ID")))
            time.sleep(0.3)
    # 优先中文 PDF，其次英文
    json.dump(out, open(cache, "w"), ensure_ascii=False)
    print(f"[lockup] 公告索引 {len(out)} 份（过去 {months} 个月）", flush=True)
    return out


# ------------------------------------------------------------------ PDF 解析
def fetch_pdf_text(link):
    """下载配售结果公告 PDF 并转文本（缓存到 LCache）。"""
    name = re.sub(r"[^0-9A-Za-z]", "", os.path.basename(link))
    txt_p = os.path.join(LCACHE, name + ".txt")
    if os.path.exists(txt_p) and os.path.getsize(txt_p) > 500:
        return open(txt_p, encoding="utf-8", errors="ignore").read()
    pdf_p = os.path.join(LCACHE, name + ".pdf")
    if not os.path.exists(pdf_p) or os.path.getsize(pdf_p) < 20000:
        url = PX + link
        try:
            raw = mp.get(url, timeout=90, retries=2)
        except Exception:
            return None
        if not raw or raw[:4] != b"%PDF":
            return None
        open(pdf_p, "wb").write(raw)
    try:
        r = subprocess.run(["pdftotext", "-layout", pdf_p, txt_p],
                           capture_output=True, timeout=120)
        if r.returncode == 0 and os.path.exists(txt_p):
            return open(txt_p, encoding="utf-8", errors="ignore").read()
    except Exception:
        pass
    return None


DATE_RE = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
NUM_RE = re.compile(r"^[\d,]{4,}$")
# pdftotext -layout 常把数字与紧随的中文列名粘在一起（"61,344,000H股"），
# 因此先把「数字+中文」拆开再按列取值。
# 只在「数字 + 非括号中文」处拆开（如 "61,344,000H股" → "61,344,000 H股"），
# 保留 "192,274,636（內" 这种带括号的标注，供 _tag_shares 识别股份类别。
STICK_RE = re.compile(r"(?<=[\d,])(?=[\u4e00-\u9fff])")
OPEN_PAREN = "（("
PCT_RE = re.compile(r"^(\d{1,3}(?:\.\d+)?)%$")
CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8,
          "九": 9, "十": 10, "十一": 11, "十二": 12, "十八": 18, "二十四": 24, "三十六": 36}


def _tokens(line):
    src = str(line).replace("|", " ")
    out, buf = [], ""
    for i, ch in enumerate(src):
        if ch in OPEN_PAREN and buf and buf[-1].isdigit():
            out.append(buf); buf = ""      # 数字后紧跟括号：数字独立成 token
        buf += ch
        if ch.isspace():
            out.append(buf); buf = ""
    if buf:
        out.append(buf)
    return [t for t in " ".join(out).replace("\u3000", " ").split() if t]


def _num(s):
    return int(str(s).replace(",", "")) if str(s).replace(",", "").isdigit() else None


def _pct(s):
    m = PCT_RE.match(str(s).strip())
    return float(m.group(1)) if m else None


def _pcts_from_tokens(toks):
    """从 token 列表取出百分比。pdftotext 常把「77.51 %」拆成两个 token，
    这里先把「纯数字 + %」的相邻组合并，再解析。"""
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        if i + 1 < len(toks) and toks[i + 1] == "%" and re.fullmatch(r"\d{1,3}(?:\.\d+)?", t):
            out.append((i, float(t)))
            i += 2
            continue
        p = _pct(t)
        if p is not None:
            out.append((i, p))
        i += 1
    return out


def _columns(header_text):
    """从表头判断「股份数目 / H股数目 / 占股权%」分别落在第几个数字列。

    只含 H股 的表（基石、部分现有股东）列为 [H股数, 占H股%, 占股权%]；
    同时含 股份 与 H股 的表（控股股东、单一最大股东集团）多一列非上市股份。
    """
    h = re.sub(r"\s+", "", header_text)
    has_total = "股份數目" in h or "股份数目" in h
    return dict(has_total=has_total, h_idx=1 if has_total else 0)


SHARE_TAG_RE = re.compile(r"(\d[\d,]{3,})\s*[（(]\s*(H\s*股|H\s*Shares|內資股|内资股|非上市股份|Unlisted)\s*[）)]",
                            re.I)
# 标注被换行拆开时（"192,274,636（內" + 若干行后 "資股）"），放宽跨度再匹配。
# 跨行后中间会夹着"不適用 / 26.84% / 日期 2024 年 7 月 8 日 / 下一个股东名称"，约需 140 字符。
_SHARE_SPLIT_RE = re.compile(r"(\d[\d,]{3,})\s*[（(]\s*(H|內|内|非|U)[\s\S]{0,180}?(股|股份|Shares)\s*[）)]",
                             re.I)

# 不带括号的写法：「328,690,677 股」换行后跟「A股」或「內資股」，中间常夹空格/换行。
# 典型出现在 A+H 公司控股股东表（名称列换行、股份说明列换行），
# 这类股份不可在港股流通，必须从 shares_h 剔除、只计入 shares_total。
_SHARE_KIND_RE = re.compile(
    r"(\d[\d,]{3,})\s*股?\s*(?:[\u4e00-\u9fff（）()「」\s]{0,40}?)\s*"
    r"(A\s*股|內\s*資\s*股|内\s*资\s*股|非上市股份|非\s*上\s*市\s*股\s*份|NON-?LISTED\s+SHARES)",
    re.I)


def _tag_shares(line):
    """从「12,345,600（H股）」/「192,274,636（內資股）」这类写法中取出股数与股份类别。

    A+H 公司的配售结果公告会在股数后直接标注股份类别，这比按列位置取值可靠得多：
    内资股/A股不在港股流通，不能算作解禁可售筹码。返回 (h_shares, other_shares)。
    """
    h = o = 0
    rest = line
    for m in SHARE_TAG_RE.finditer(line):
        n = _num(m.group(1))
        if not n:
            continue
        if m.group(2).upper().startswith("H"):
            h += n
        else:
            o += n
        rest = rest.replace(m.group(0), " ")
    # 处理跨行拆开（"（內" / "資股）"）：只在还没匹配到标注时兜底
    for m in _SHARE_SPLIT_RE.finditer(rest):
        n = _num(m.group(1))
        if not n:
            continue
        head = m.group(2).upper()
        if head in ("H", "U") and "UNLISTED" not in m.group(0).upper():
            h += n
        else:
            o += n
    return h, o


# 「328,690,677 股」这种股份说明列（A+H 公司），类别标注单独占一行且做右对齐到同一列，
# 例如 王馨女士  328,690,677 股 … 日期（首六 / 下一行「A股」/ 個 月 期 間）。
_CN_SHARE_LINE_RE = re.compile(r"(\d[\d,]{3,})\s*股\s*$")
_KIND_LINE_RE = re.compile(r"(?:(?<=\s)|^)(A\s*股|內\s*資\s*股|内\s*资\s*股|非上市股份|H\s*股|"
                           r"NON-?LISTED\s+SHARES|H\s+SHARES)(?![A-Za-z\u4e00-\u9fff])", re.I)


def _classify_segment(lines, start, sec_start):
    """在 [start, 段尾] 之间找「N 股」与其后的股份类别标注行，判定该股东记录的类别。

    段尾 = 下一处出现日期或空行边界。返回 (n_shares, kind) ；kind ∈ {'A','H',None}。

    第三个返回值 note_a 表示「该股东记录的附注里明确说这些是 A 股」——
    A+H 公司常把「2,731,537,636 股」写在表内、把「A股」写进脚注，
    此时靠列位置或紧邻标注都识别不出来。
    """
    n = None
    for j in range(start, min(len(lines), start + 6)):
        s = lines[j]
        if j > start and not s.strip():
            break
        is_date_row = DATE_RE.search(s) is not None
        # 连续的「第二個六個月期間」行只带日期，没有类别标注 → 段结束
        if j > start and is_date_row and not _KIND_LINE_RE.search(s):
            break
        if n is None:
            m = _CN_SHARE_LINE_RE.search(s) or re.search(r"(\d[\d,]{3,})\s*股", s)
            if m:
                v = _num(m.group(1))
                if v and v > 999:
                    n = v
        km = _KIND_LINE_RE.search(s) if s.strip() else None
        if km:
            k = km.group(1).upper().replace(" ", "")
            if k.startswith("A") or k.startswith("內") or k.startswith("内") or k.startswith("非") \
                    or k.startswith("NON"):
                return n, "A"
            return n, "H"
    return n, None


_NOTE_HEAD_RE = re.compile(r"^\s*[（(]?\s*(\d{1,2})\s*[）)]?[\.．、]?\s+", re.M)


def _note_body(text, no, after=0):
    """取出编号为 no 的脚注正文（从「N.」到下一个脚注编号之间）。

    公告里会有多组同编号的脚注（每张表一套），因此调用方应传入 `after`
    （当前表格所在位置），只在该位置之后的第一个附注块里找。
    """
    pat = re.compile(r"^\s*[（(]?\s*" + re.escape(str(no)) + r"\s*[）)]?\s*[\.．、]\s+", re.M)
    nxt = re.compile(r"^\s*[（(]?\s*\d{1,2}\s*[）)]?\s*[\.．、]\s+", re.M)
    ms = list(pat.finditer(text, after))
    if not ms:
        return ""
    start = ms[0].end()
    m2 = nxt.search(text, start + 1)
    end = m2.start() if m2 else min(len(text), start + 600)
    return text[start:min(end, start + 800)]


_A_SHARE_AMT_CACHE = {}


def _is_a_share_amount(text, n):
    """判断全文里是否存在「{n:,} 股 A股」这类明确表述（A+H 公司控股股东常见）。

    判据放宽为：数字出现处 ±120 字符内出现「A股 / 內資股 / 非上市股份」，
    因为同一批股份常被多个主体（夫妻、控股实体）分别列示，只有一方带标注。
    """
    key = (id(text), n)
    if key in _A_SHARE_AMT_CACHE:
        return _A_SHARE_AMT_CACHE[key]
    ok = False
    for p in (f"{n:,}", str(n)):
        for m in re.finditer(re.escape(p), text):
            seg = text[max(0, m.start() - 40):m.start() + len(p) + 120]
            # 紧邻「股」之后，或整个切片内出现 A股/内资股 字样
            if re.search(r"股\s*(?:A\s*股|為\s*[^。]{0,12}?(?:A\s*股|內資股|非上市))", seg) \
                    or re.search(r"A\s*股|內\s*資\s*股|非上市股份", seg):
                ok = True
                break
        if ok:
            break
    _A_SHARE_AMT_CACHE[key] = ok
    return ok


def _dual_col_shares(left_text):
    """双列表（股份數目 | H股數目）按「列位置」取数，处理 H 股列为「—」的情形。

    -layout 输出会保持列对齐，因此「—」仍占一个位置；按 token 顺序取第 1、2 个数字
    会把百分比列误当 H 股。这里按出现顺序扫描：第一个数字 = 股份數目，
    若其后紧邻的 token 是「—」则 H 股数 = 0，否则取下一个数字。
    """
    toks = _tokens(left_text)
    num_idx = [(i, _num(t)) for i, t in enumerate(toks) if NUM_RE.match(t)]
    num_idx = [(i, n) for i, n in num_idx if n and n > 999 and not (2020 <= n <= 2100)]
    if not num_idx:
        return 0, 0
    i0, total = num_idx[0]
    # 股份數目之后、下一个数字之前若出现「—」，说明 H 股數目为 0
    for j in range(i0 + 1, len(toks)):
        t = toks[j]
        if _num(t):
            if NUM_RE.match(t):
                return total, _num(t)
            break
        if t in ("—", "-", "–", "--"):
            return total, 0
        if _pct(t) is not None:
            break
    return total, 0


def parse_lockups(text):
    """从配售结果公告中抽出「禁售承诺最后日期」与该日解禁的 H 股股数。

    两种排版都要吃下：
      A) 单列表（多为 H 股公司 / 基石）：
            名稱    H股數目   佔H股%   佔股權%   最後日期
      B) 双列表（A+H 公司，会把内资股与 H 股分列并标注）：
            名稱   192,274,636（內資股）  不適用  26.84%  2024年7月8日
                   68,402,300（H股）     27.74%   9.55%  2024年7月8日

    策略：
      1) 只在「禁售承諾」章节内扫描，避免把招股时间表的日期当成解禁日；
      2) 以日期行为锚点；该行（或向上回溯至多 5 行的同一条股东记录）里
         若出现「数字+（H股/內資股）」标注，以标注为准；
      3) 没有标注时，按当前表头判断列序（含「股份數目」则第 2 个数字为 H 股）；
      4) 逐条记录，然后按日期合并 —— 解禁股数只累加 H 股。
    """
    lines = text.split("\n")
    offs, acc = [], 0
    for _l in lines:
        offs.append(acc)
        acc += len(_l) + 1
    hits = []

    sec_start = None
    for i, l in enumerate(lines):
        if re.search(r"禁售承諾|禁售承诺|LOCK.?UP", l):
            sec_start = i
            break
    if sec_start is None:
        return []

    h_idx = 0
    for i in range(sec_start, len(lines)):
        l = lines[i]

        # 表头行 → 更新列结构。表头常跨 3-8 行（列名竖排换行），
        # 因此用「本行 + 前 8 行」一起判断，看是否同时存在「股份數目」与「H股數目」两列。
        flat = re.sub(r"\s+", "", l)
        if re.search(r"最後\s*日期|最后\s*日期|最後日期|最后日期|最後一天|最后一天", l):
            hdr = re.sub(r"\s+", "", "".join(lines[max(0, i - 8):i + 1]))
            has_total = ("股份數目" in hdr or "股份数目" in hdr or "股票數目" in hdr
                         or "股份總數" in hdr or "股份总数" in hdr)
            # 必须是并列的「H股數目」这一数据列；「H股總數的百分比」只是百分比列名，不算
            has_h = ("H股數目" in hdr or "H股数目" in hdr
                     or "持本公司H股數目" in hdr or "本公司H股數目" in hdr)
            h_idx = 1 if (has_total and has_h) else 0
            continue

        m = DATE_RE.search(l)
        if not m:
            continue
        try:
            date = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        if date.year < 2020 or date.year > 2100:
            continue

        # 取「本股东记录」的多行文本：本行 + 前后各 2 行
        # （标注可能被折行拆到下一行，如 "192,274,636（內" / "資股）"）
        # 上下文不宜过宽：相邻股东记录里的「A股」标注会被误当成本行的类别。
        ctx = [l]
        for d in (-1, -2, 1, 2):
            j = i + d
            if not (sec_start <= j < len(lines)):
                continue
            if DATE_RE.search(lines[j]) or not lines[j].strip():
                continue
            ctx.append(lines[j])
        block = " ".join(ctx)

        h_tag, o_tag = _tag_shares(block)

        # 股份说明列写法（「328,690,677 股」+ 下一行「A股」）：按股东记录分段判定类别。
        # 该行日期属于「首六个月期间」那一行，段起点取本行。
        seg_n, seg_kind = _classify_segment(lines, i, sec_start)
        if seg_kind == "A" and seg_n:
            h_tag, o_tag = 0, seg_n
        elif seg_kind == "H" and seg_n and not h_tag and not o_tag:
            h_tag, o_tag = seg_n, 0

        # 本行日期左侧的数字 / 百分比（用于无标注的情况）
        toks = _tokens(l[:m.start()])
        nums = [n for n in (_num(t) for t in toks if NUM_RE.match(t)) if n]
        pcts = _pcts_from_tokens(toks)
        if not nums:
            for k in (1, 2, 3):
                j = i - k
                if j < sec_start:
                    break
                pl = lines[j]
                if DATE_RE.search(pl):
                    break
                t2 = _tokens(pl)
                c2 = [n for n in (_num(t) for t in t2 if NUM_RE.match(t)) if n]
                if c2:
                    nums, pcts = c2, _pcts_from_tokens(t2)
                    break
        nums = [n for n in nums if n > 9999 and not (2020 <= n <= 2100)]

        # 脚注判定：A+H 公司把股份类别写进脚注（如「立訊有限實益擁有的 2,731,537,636 股 A股」），
        # 表内只有「X 股」+「附註 5」。最可靠的判据是全文里是否存在「X股A股 / X股為…股份」。
        if not h_tag and not o_tag:
            for cand in nums[:3]:
                if _is_a_share_amount(text, cand):
                    h_tag, o_tag = 0, cand
                    break
        # 同一批股份的多个主体（夫妻、控股实体）常只有一方被标注为 A 股，
        # 其余主体的股数与之相差 < 3% → 一并判为 A 股。
        if not h_tag and not o_tag and nums:
            for prev in hits:
                if prev.get("is_a") and abs(prev["shares_total"] - nums[0]) <= max(1, prev["shares_total"] * 0.03):
                    h_tag, o_tag = 0, nums[0]
                    break

        pv = [v for _, v in pcts]          # 百分比数值（按出现顺序）
        # 列序一般是 […] 股份數目 | 佔H股% | 佔股本% | 最後日期，
        # 因此最后一个是「占股本%」，倒数第二个是「占H股%」（无此列时为空）。
        pct_vs_h = pv[-2] if len(pv) >= 2 else None
        if h_tag or o_tag:
            shares_h = h_tag
            shares_total = h_tag + o_tag
            # 「佔受禁售承諾限制的本公司持股百分比」是最后一列，优先取最后一个
            pct_cap = pv[-1] if pv else None
        elif nums:
            if h_idx == 1:
                # 双列（股份數目 | H股數目）：必须按「列占位」取，不能按「第几个数字」取。
                # 因为 H 股列常是「—」，数字个数会少一个，直接 nums[1] 会错位到百分比列。
                shares_total, shares_h = _dual_col_shares(l[:m.start()])
                if not shares_total and not shares_h:
                    shares_total = nums[0]
                    shares_h = nums[1] if len(nums) > 1 else 0
            else:
                shares_total = shares_h = nums[-1]
            pct_cap = pv[-1] if pv else None
        else:
            continue

        if shares_total and shares_total > 1e11:
            continue

        hits.append(dict(unlock_date=date.isoformat(), shares_total=shares_total or 0,
                         shares_h=shares_h or 0, pct_cap=pct_cap, pct_vs_h=pct_vs_h,
                         is_a=(shares_h == 0 and (shares_total or 0) > 0),
                         raw=re.sub(r"\s+", " ", l[:160]).strip()))

    # 一致行动人 / 同一批股份的权益重叠：
    # 控股股东、其配偶子女、其控制实体持有的往往是同一批股份（视同权益），
    # 公告会分别列示但占比几乎相同（如 35.47% / 35.47% / 35.73%）。
    # 判别：同一解禁日的合计股数远超「最大占比对应的股数」→ 存在重叠，
    # 此时以「最大占比 × 总股本」为上界，按原始股数等比缩放。
    by_day = {}
    for h in hits:
        by_day.setdefault(h["unlock_date"], []).append(h)
    # 两条约束：
    #   a) 若同一日各主体占比之和 > 100%，等比缩放到 100%（不能解禁超过全部股本）；
    #   b) 若同一日出现「占比几乎相同（差异 < 1 个百分点）且股数也相同」的多条，
    #      判定为同一批股份在不同主体下的视同权益，只保留一条。
    hits2 = []
    for d, hs in by_day.items():
        kept = []
        for x in hs:
            dup = None
            # 只对「有 H 股筹码的大额条目」做视同权益去重：控股股东及其一致行动人
            # 的占比通常 ≥5%；基石投资者各自独立，即使同股同比例也不能合并；
            # A 股/内资股条目（shares_h = 0）不参与 H 股去重。
            if (x["pct_cap"] or 0) >= 5.0 and (x["shares_h"] or 0) > 0:
                for y in kept:
                    if (y["pct_cap"] or 0) < 5.0 or not (y["shares_h"] or 0):
                        continue
                    if (x["shares_h"] and abs(x["shares_h"] - y["shares_h"]) <= max(1, y["shares_h"] * 0.01)
                            and abs((x["pct_cap"] or 0) - (y["pct_cap"] or 0)) <= 1.0):
                        dup = y
                        break
            if dup is None:
                kept.append(x)
            elif (x["pct_cap"] or 0) > (dup["pct_cap"] or 0):
                kept[kept.index(dup)] = x
        sp = sum((x["pct_cap"] or 0) for x in kept)
        # 合计占比 > 100% 只可能因为权益重叠（同一批股份多次列示）或多套表格口径不同。
        # 此时保留「最大占比」那条作为该日的解禁规模上限，其余按比例压缩到剩余空间。
        if sp > 100.5 and kept:
            top = max(kept, key=lambda y: (y["pct_cap"] or 0))
            rest = [y for y in kept if y is not top]
            room = max(0.0, 100.0 - (top["pct_cap"] or 0))
            rp = sum((y["pct_cap"] or 0) for y in rest)
            k2 = (room / rp) if (rp > 0 and room < rp) else 1.0
            kept = [top] + [dict(y, shares_h=int(y["shares_h"] * k2),
                                 shares_total=int(y["shares_total"] * k2),
                                 pct_cap=(y["pct_cap"] or 0) * k2) if k2 < 1.0 else y for y in rest]
        for x in kept:
            hits2.append(x)
    hits = hits2

    agg = {}
    for h in hits:
        k = h["unlock_date"]
        a = agg.setdefault(k, dict(unlock_date=k, shares_total=0, shares_h=0,
                                   pct_cap=0.0, pct_vs_h=None, n_rows=0))
        a["shares_total"] += h["shares_total"] or 0
        a["shares_h"] += h["shares_h"] or 0
        # 分节表格（关键人士 / 其他股东 / 基石）会覆盖不同主体，但也有交叉，
        # 直接累加会出现 >100% 的荒谬值。这里取最大值作为「占总股本 %」的保守估计，
        # 股数仍按行累加（那是真实筹码量，最终还会用总市值做上限校验）。
        if h["shares_h"] or not h["shares_total"]:
            a["pct_cap"] = max(a["pct_cap"], h["pct_cap"] or 0)
        if h.get("pct_vs_h"):
            a["pct_vs_h"] = max(a["pct_vs_h"] or 0, h["pct_vs_h"])
        a["n_rows"] += 1
    out = []
    for k, a in agg.items():
        a["pct_cap"] = round(a["pct_cap"], 2)
        out.append(a)
    return sorted(out, key=lambda x: x["unlock_date"])


def cornerstones(text):
    """基石投资者禁售期长短（用于交叉校验，不参与股数计算）。"""
    m = re.search(r"基石投資者[^。]{0,80}?(?:上市日期後|上市日期起)\s*([一二三四五六七八九十\d]+)\s*個?月", text)
    if m:
        cn = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8,
              "九": 9, "十": 10, "十二": 12, "二十四": 24, "三十六": 36}
        t = m.group(1)
        return cn.get(t, int(t) if t.isdigit() else None)
    return None


# ------------------------------------------------------------------ 主流程
def load_sb_universe(date, refresh=False):
    """港股通标的池（全体，约 1000 只）。

    优先取当日港股通持股纪录快照（披露易 mutualmarket 页面，覆盖全部港股通标的）；
    快照不可用时退回 southbound.json 的榜单口径（仅 60 只，会在报告里标注）。
    返回 (rows, source_label)
    """
    cache = os.path.join(LCACHE, f"sb_pool_{date}.json")
    if not refresh and os.path.exists(cache) and time.time() - os.path.getmtime(cache) < 6 * 3600:
        d = json.load(open(cache, encoding="utf-8"))
        return d["rows"], d["source"]

    rows, source = [], "unknown"
    try:
        import southbound as SB
        base = dt.date.fromisoformat(date)
        snap, ds = {}, None
        for k in range(8):
            d = base - dt.timedelta(days=k)
            if d.weekday() >= 5:
                continue
            s = SB.fetch_day(d.strftime("%Y/%m/%d"))
            if s:
                snap, ds = s, d.isoformat()
                break
        if snap:
            rows = [dict(code=c, name=v.get("name") or "", sb_pct=v.get("pct"),
                         sb_shares=v.get("shares")) for c, v in snap.items()]
            source = f"港股通持股纪录快照（{ds}，{len(rows)} 只）"
            print(f"[lockup] 港股通标的池 {len(rows)} 只（快照日 {ds}）", flush=True)
    except Exception as e:
        print(f"[lockup] 港股通快照不可用：{e!r}", file=sys.stderr)

    if not rows:
        p = os.path.join(OUT, f"hk_{date}_southbound.json")
        if os.path.exists(p):
            d = json.load(open(p, encoding="utf-8"))
            for r in (d.get("data") or []):
                c = str(r.get("code") or "").zfill(5)
                if len(c) == 5:
                    rows.append(dict(code=c, name=r.get("name") or "",
                                     sb_pct=r.get("sb_pct"), sb_shares=r.get("sb_shares")))
            source = f"southbound.json 榜单口径（{len(rows)} 只，非全量港股通）"

    json.dump(dict(rows=rows, source=source), open(cache, "w"), ensure_ascii=False)
    return rows, source


def run(date, months=3, refresh=False):
    today = dt.date.fromisoformat(date)
    horizon = today + dt.timedelta(days=months * 31)
    sb, sb_source = load_sb_universe(date, refresh=refresh)
    sb_pool = {r["code"]: r for r in sb}
    print(f"[lockup] 港股通标的 {len(sb_pool)} 只；解禁窗口 {today} → {horizon}", flush=True)

    idx = list_allocations(months=DEFAULT_MONTHS, today=today, refresh=refresh)
    # 只保留港股通标的，且上市日期在窗口可覆盖的范围内
    cand = [x for x in idx if x["code"] in sb_pool]
    print(f"[lockup] 港股通标的近三年新上市/配售公告 {len(cand)} 份", flush=True)

    rows, n_pdf, n_fail = [], 0, 0
    for k, x in enumerate(cand):
        txt = fetch_pdf_text(x["link"])
        n_pdf += 1
        if not txt:
            n_fail += 1
            continue
        ev = parse_lockups(txt)
        if not ev:
            continue
        # 上市日期：公告日期即为「公布配发结果」日，上市日一般为其后 1-2 个交易日
        try:
            dd, tt = x["date_time"].split(" ")
            d0, m0, y0 = dd.split("/")
            ann_date = dt.date(int(y0), int(m0), int(d0))
        except Exception:
            ann_date = today
        base = sb_pool[x["code"]]
        for e in ev:
            ud = dt.date.fromisoformat(e["unlock_date"])
            if not (today <= ud <= horizon):
                continue
            rows.append(dict(code=x["code"], name=base["name"] or x["name"],
                             list_date_est=ann_date.isoformat(),
                             unlock_date=e["unlock_date"],
                             shares_h=e["shares_h"], shares_total=e["shares_total"],
                             pct_cap=e["pct_cap"], pct_vs_h=e.get("pct_vs_h"),
                             n_rows=e["n_rows"],
                             sb_pct=base.get("sb_pct"), sb_shares=base.get("sb_shares"),
                             source=f"{x['title']}（{x['date_time']}）", link=x["link"]))
        if (k + 1) % 10 == 0:
            print(f"    ..pdf {k+1}/{len(cand)}", flush=True)
        time.sleep(0.2)

    # 行情补全：股价、总市值、H 股市值
    if rows:
        codes = sorted({r["code"] for r in rows})
        quotes = mp.qq_batch([f"hk{c}" for c in codes], "hk", workers=4)
        px = {str(q.get("code", "")).zfill(5): q for q in quotes}
        for r in rows:
            q = px.get(r["code"]) or {}
            price = q.get("price") or None
            mcap = q.get("mcap") or None            # 亿港元（总市值）
            r["price"] = price
            r["mcap_yi"] = mcap
            r["unlock_value_yi"] = round((r["shares_h"] or 0) * price / 1e8, 2) if (price and r["shares_h"]) else None
            # H 股占总股本比例 = 当日公告的「占 H 股 %」→ 「占股权 %」的比值
            if r.get("shares_h") and r.get("shares_total"):
                r["h_share_ratio"] = round(r["shares_h"] / r["shares_total"] * 100, 1)
    # --- 同股合并：同日同股只留一条
    merged = {}
    for r in rows:
        k = (r["code"], r["unlock_date"])
        if k in merged:
            m = merged[k]
            m["shares_h"] += r["shares_h"] or 0
            m["shares_total"] += r["shares_total"] or 0
            m["pct_cap"] = round((m["pct_cap"] or 0) + (r["pct_cap"] or 0), 2)
        else:
            merged[k] = r
    rows = sorted(merged.values(), key=lambda r: (r["unlock_date"], -(r["shares_h"] or 0)))
    for r in rows:
        if r.get("price") and r.get("shares_h"):
            r["unlock_value_yi"] = round(r["shares_h"] * r["price"] / 1e8, 2)

    # --- 一致行动人 / 同一批股份去重 ---------------------------------
    # 配售结果公告常把同一批股份在多个主体名下重复列示（一致行动人、控股股东
    # 及其控制实体），它们的「占已发行 H 股 %」完全相同。逐行累加会成倍放大解禁量。
    # 处理：把「同股同日、pct_vs_h 完全相同」的行合并为一行（股数取一份）。
    dedup, seen = [], {}
    for r in rows:
        key = (r["code"], r["unlock_date"], round(r.get("pct_vs_h") or -1, 2))
        if r.get("pct_vs_h") and key in seen:
            seen[key]["n_rows"] += r.get("n_rows") or 0
            continue
        seen[key] = r
        dedup.append(r)
    rows = dedup

    # --- 合理性校验 ---------------------------------------------------
    # 解禁市值不可能超过总市值：超过说明把不可流通股份（A股/内资股）当成了 H 股，
    # 或 H 股股本口径取错。先用「占总股本 %」反推可信股数，推不出来再标记存疑。
    for r in rows:
        r["flag"] = None
        price, mc = r.get("price"), r.get("mcap_yi")
        if not (price and mc):
            continue
        total_shares = mc * 1e8 / price            # 由总市值/股价反推的总股本
        r["pct_cap_doc"] = r.get("pct_cap")        # 公告口径（各表分母不一，仅供对照）
        # 唯一的硬约束：解禁 H 股不可能超过总股本。只有超过才说明权益重复计算，
        # 此时用公告「占股份总数%」反推。公告占比的分母常是 H 股而非总股本，
        # 因此不能用它做常规校验（否则会把正常数据错误地压缩）。
        if r["shares_h"] > total_shares * 1.001:
            cap = (r.get("pct_cap") or 0) / 100 * total_shares if r.get("pct_cap") else None
            if cap and 0 < cap < total_shares:
                print(f"[lockup] {r['code']} {r['name']} 股数 {r['shares_h']:,} 超总股本 "
                      f"{total_shares:,.0f}，按 {r['pct_cap']:.2f}% 反推为 {cap:,.0f}", file=sys.stderr)
                r["shares_h"] = int(cap)
                r["shares_h_est"] = True
            else:
                r["flag"] = f"解禁股数 {r['shares_h']:,} 超过总股本 {total_shares:,.0f}"
        r["unlock_value_yi"] = round(r["shares_h"] * price / 1e8, 2) if r["shares_h"] else None
        # 占总股本 %：由「解禁股数 / 总股本」计算。总股本优先用「总市值 / 股价」反推，
        # 反推不到时用公告的「占股份总数%」倒算的股本。
        #   - 港股市值一般按 H 股市值给出，所以反推的股本≈H 股股本，
        #     对全流通公司（H 股=总股本）成立，对 A+H 公司则偏小 → 会给偏高的占比，
        #     故再与公告占比交叉验证，取较小值作为保守口径。
        r["total_shares"] = int(round(total_shares))
        est = r["shares_h"] / total_shares * 100
        doc = r.get("pct_cap_doc") or 0
        if doc and 0 < doc < est * 0.6:
            # 公告占比明显小于估算（说明总股本被低估，常见于 A+H），以公告为准
            r["pct_cap"], r["pct_src"] = round(doc, 2), "公告"
        else:
            r["pct_cap"], r["pct_src"] = round(min(est, 100.0), 2), "估算"
        r["h_share_ratio"] = round(r["shares_h"] / r["shares_total"] * 100, 1) if r.get("shares_total") else None
        uv = r.get("unlock_value_yi")
        if uv and uv > mc * 1.02:
            r["flag"] = f"解禁市值 {uv:.0f} 亿 > 总市值 {mc:.0f} 亿，股数口径存疑"
    bad = [r for r in rows if r["flag"]]
    for r in bad:
        print(f"[lockup] 口径存疑 {r['code']} {r['name']} {r['unlock_date']}：{r['flag']}", file=sys.stderr)
        # 股数不可信时把解禁市值置空，避免污染合计；行本身保留在明细里供人工核对
        r["unlock_value_yi"] = None
    # 解禁 H 股为 0（全是 A 股/内资股，或该股东无 H 股）→ 无实际筹码释放，不进明细
    rows = [r for r in rows if (r["shares_h"] or 0) > 0]
    rows_ok = [r for r in rows if not r["flag"]]
    rows = sorted(rows, key=lambda r: (r["unlock_date"], -(r.get("unlock_value_yi") or 0)))

    wk = today + dt.timedelta(days=7)
    soon = [r for r in rows if not r["flag"] and dt.date.fromisoformat(r["unlock_date"]) <= wk]
    big = sorted(rows_ok, key=lambda r: -(r.get("unlock_value_yi") or 0))[:10]

    out = dict(market="hk", date=date, generated=dt.datetime.now().isoformat(timespec="seconds"),
               pool=sb_source, n_pool=len(sb_pool), months=months,
               window=(today.isoformat(), horizon.isoformat()),
               n_ann=len(cand), n_pdf=n_pdf, n_pdf_fail=n_fail,
               n_rows=len(rows), n_ok=len(rows_ok), n_codes=len({r["code"] for r in rows}),
               n_dropped=len(bad),
               dropped=[dict(code=r["code"], name=r["name"], unlock_date=r["unlock_date"],
                             reason=r["flag"]) for r in bad],
               n_week=len(soon), week_value_yi=round(sum(r.get("unlock_value_yi") or 0 for r in soon), 2),
               total_value_yi=round(sum(r.get("unlock_value_yi") or 0 for r in rows), 2),
               rows=rows, week=soon, top_value=big)
    p = os.path.join(OUT, f"hk_{date}_lockup.json")
    json.dump(out, open(p, "w"), ensure_ascii=False)
    pc = os.path.join(OUT, f"hk_{date}_lockup.csv")
    cols = ["code", "name", "unlock_date", "list_date_est", "shares_h", "shares_total",
            "pct_cap", "h_share_ratio", "unlock_value_yi", "mcap_yi", "price",
            "sb_pct", "sb_shares", "n_rows", "source", "link"]
    if rows:
        with open(pc, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader(); w.writerows(rows)
    print(f"saved {p}  rows={len(rows)} codes={out['n_codes']} week={len(soon)} "
          f"({n_pdf - n_fail}/{n_pdf} PDF 解析成功)")
    return p


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=dt.date.today().isoformat())
    ap.add_argument("--months", type=int, default=3, help="解禁窗口（自然月）")
    ap.add_argument("--refresh", action="store_true", help="忽略公告索引缓存")
    a = ap.parse_args()
    run(a.date, a.months, a.refresh)
