#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""movers.py — 为「大市值异动 10 只」生成异动原因简述。

数据流：news_fetch.py 抓近 48 小时财经资讯 → 本模块把每条新闻归因为
「公司事件」或「板块共振」，只保留与个股涨跌方向一致的线索，再拼上量价事实。

判定规则（尽量防止把行业综述误当成个股消息）：
  · 新闻正文必须提到该股简称或其代码，才算「相关」；
  · 公司事件：标题里以「简称：」开头，或正文出现「简称 + 动作词」，
    并按事件类型（业绩/回购/股东权益/调研/订单产能/产品合作）归类；
  · 板块共振：新闻里出现主题词 + 板块涨跌方向词（领涨/走强/下挫/回调…），
    且方向与个股当日涨跌一致，同一主题至少 2 条才采信；
  · 纯行情罗列（收盘综述、资金流向榜）只作为佐证，不单独作为原因。

输出：报告内嵌卡片 html + 纯文本条目（供 md 摘要复用）。
"""
import os, sys, json, re, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from paths import OUT

UP_W = r"领涨|走强|逆市(大涨|走强)|大涨|飙升|爆发|拉升|涨幅居前|涨超|上涨|走高|反弹|涨停|创上市新高|资金净流入"
DN_W = r"跌幅居前|下挫|回调|走弱|大跌|跌超|跌停|回落|承压|净流出|杀跌"
BOARD = (r"板块|概念|成份股|成分股|涨停|创上市新高|领涨|领跌|涨幅居前|跌幅居前|"\
         r"股(，|,|。|；|;|\s|$)|股[A-Z]{0,3}(?=[，,。；])")

THEMES = [
    ("内房 / 政策预期", r"内房|地产|房企|楼市|住房|化债|租售同权|物业服务"),
    ("稀土永磁", r"稀土|镨钕|永磁材料"),
    ("PCB / 光模块 / 算力硬件", r"PCB|覆铜板|光模块|光通信|铜箔|覆铜"),
    ("半导体 / 存储", r"半导体|芯片|晶圆|存储|DDR|DRAM|NAND|HBM|封装"),
    ("MLCC / 被动元件", r"MLCC|被动元件|电容|电阻"),
    ("创新药 / 生物科技", r"创新药|生物药|临床试验|三期|单抗|ADC|授权|医保|重磅药物"),
    ("AI 应用 / 机器人", r"AI 停车|机器人|具身|智能体|大模型|人工智能"),
    ("银行 / 红利", r"银行股|红利|高股息"),
]
# 美股 ticker → 英文别名（资讯源使用的写法）
US_ALIAS = {
    "SMMT": ["Summit Therapeutics", "Summit Therapeut"],
    "NET": ["Cloudflare"],
    "NBIS": ["Nebius"],
    "ZS": ["Zscaler"],
    "DKS": ["Dick's Sporting Goods", "DICK'S Sporting Goods", "Dicks Sporting"],
    "BIP": ["Brookfield Infrastructure"],
    "CLS": ["Celestica"],
    "RKLB": ["Rocket Lab"],
    "CIEN": ["Ciena"],
    "UTHR": ["UnitedHealth", "UnitedHealth Group"],
}


def _aliases(name, code, market):
    """该股在资讯里可能出现的各种写法。"""
    out = [name]
    if market == "us":
        out += US_ALIAS.get(code, [])
        short = re.sub(r"\s*[,]?\s*(Inc|Corp|Corporation|Company|Co|Ltd|LLC|LP|PLC|Group|Technologies|Therapeutics)\b.*$",
                       "", name, flags=re.I).strip()
        if short and short != name:
            out.append(short)
    else:
        out.append(name.split()[0] if " " in name else name)
    return [x for x in dict.fromkeys(out) if x]


COMPANY_EN = [
    ("并购 / 收购", r"acquir|acquisition|merger|to buy|buys|takeover|tender offer|buyout"),
    ("财报 / 业绩指引", r"earnings|results|guidance|forecast|revenue|profit|margin|"
                    r"quarterly|quarter|beat|miss|selloff|plunge|surge|soar|jump|"
                    r"rallies|rally|tumble|slump|falls|drop|soars|skid|record|growth stock"),
    ("评级 / 目标价", r"upgrad|downgrad|rating|price target|analyst|top pick|"
                    r"overweight|underweight|bullish|bearish|fair value|time to sell|time to buy|"
                    r"worth paying|going nowhere|will double|slump"),
    ("监管 / 调查", r"investigat|probe|lawsuit|settlement|fine|regulat|sanction|antitrust|slams"),
    ("回购 / 分红", r"buyback|repurchas|dividend"),
    ("合同 / 订单 / 合作", r"contract|deal|agreement|partnership|awarded|order|landmark|licens|collaborat"),
    ("产品 / 发布", r"launch|unveil|announce|introduc|approval|approved|clearance|expands|expansion"),
    ("临床 / 监管里程碑", r"phase|clinical|trial|fda|pdufa|approval|topline"),
    ("资金 / 持仓变动", r"hedge fund|rendition|renowned|buyback|shareholder|13f|insider"),
]
THEMES_EN = [
    ("网络安全", r"cybersecurity|security vendor|zero trust|network security|网络安全|信息安全"),
    ("AI / 算力云", r"\bai\b|artificial intelligence|data cent|cloud computing|gpu|compute|inference|"
                  r"人工智能|大模型|算力|数据中心|云计算"),
    ("光通信 / 半导体", r"optical|photonic|semiconductor|chip|fab|foundry|wafer|"
                     r"光通信|光模块|硅光|半导体|晶圆|代工|博通|芯片(?!股)"),
    ("太空 / 卫星", r"space|satellite|launch|orbit|rocket|卫星|航天|火箭|商业航天"),
    ("创新药 / 生物科技", r"biotech|pharma|clinical|drug|oncolog|therap|fda|"
                     r"创新药|生物药|临床|单抗|新药"),
    ("零售 / 消费", r"retail|consumer|ecommerce|footwear|apparel|same store|"
                 r"零售|消费|电商|同店"),
    ("金融", r"bank|financial|lending|credit|insur|银行|保险|券商|信贷"),
    ("存储 / 硬件", r"memory|nand|dram|storage|hard drive|ssd|"
                 r"存储芯片|存储股|存储板块|内存芯片|闪存芯片|存储|内存|闪存|硬盘|服务器|芯片股"),
]
# 美股资讯常来自中文财经媒体（中新经纬、每日经济新闻…），主题匹配需中英双语。
# THEMES_EN 已含中文写法，因此匹配一律用 re.I，不做语言分支。
COMPANY = [
    # 公司主动披露的经营数据排第一档：同类稿子都是「公司披露/公告/财报显示
    # + 收入占比/销量/订单金额」，是真正说明基本面的公司事件，不该被排在
    # 「某概念走强」这类板块行情之后。
    ("公司披露 / 经营数据", r"公司披露|披露|公告称|公告显示|财报显示|年报|半年报|季报|业绩快报|"
                          r"招股书|路演|在手订单|收入占比|收入同比|同比增长超|销售额"),
    ("回购", r"回购"),
    ("股东权益变动", r"好仓|淡仓|权益披露|增持|减持|持股比例"),
    ("业绩 / 盈利", r"净利润|业绩|营收|收入同比|预增|盈利|亏损"),
    ("机构调研 / 说明会", r"调研|说明会|投资者关系"),
    ("订单 / 产能 / 合作", r"订单|定点|产能|扩产|中标|签署|框架协议|合作"),
]

# 标题里若出现自家股价涨幅 / 创新高 / 涨幅榜，说明这是「股价异动报道」，
# 不是公司披露 —— 否则「科拓股份涨近60%创上市以来新高」会被上面的
# 「公告/财报」和下面的「创新高」误判成公司披露。
PRICE_HEAD = re.compile(r"(涨|跌)超?\s*\d|(涨|跌)近|急升|急跌|累涨|累跌|涨幅榜|创上市|创新高|创52周")

# 只讲「股价涨了」的片段：涨跌表述 + 创新高 + 涨幅榜。这类片段是行情结果，
# 不是原因，不能拿来当「板块走强」的证据。
PRICE_TAIL = re.compile(r"(创上市(以来)?新高|创\d+周新高|创历史新高|为港股当日涨幅榜首位)")
PRICE_ONLY = re.compile(r"(涨|跌)幅?超?\s*\d|(涨|跌)近|累(涨|跌)|急(升|跌)|创新高|创上市|创\d+周新|涨幅榜|走势")


NOISE = re.compile(r"stock price, news, quote|stock price, quote|call \(|put \(|"
                    r"Stock Historical Prices|股票价格,?历史|股价历史|"
                    r"Yahoo! Finance|Quote &amp; History|Stock Price &amp;", re.I)


def _clean(s, n=90):
    s = re.sub(r"<[^>]+>", "", str(s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:n]


def load_news(market, date):
    p = os.path.join(OUT, "news", f"{market}_{date}.json")
    if not os.path.exists(p):
        return {}, None
    obj = json.load(open(p, encoding="utf-8"))
    return obj.get("data") or {}, obj.get("generated")


def _relevant(a, names, code):
    txt = f'{a.get("title","")} {a.get("content","")}'
    if any(n and n in txt for n in names):
        return True
    # ticker 也算命中（需带边界，避免 CLS 命中 ACLS）
    if code and re.search(r"(?<![A-Z])" + re.escape(code) + r"(?![A-Z])", txt):
        return True
    return False


def _company_event(a, names, company=None, en_flag=False):
    """返回 (标签, 标题, 摘要) 或 None。只有标题开门见山写该股简称
    （「简称：…」或「简称+动作」）才算个股事件，行业综述不计。"""
    title = _clean(a.get("title"), 120)
    body = _clean(a.get("content"), 200)
    head = None
    limit = 40 if en_flag else 6       # 英文标题前缀更长
    for n in names:
        m = re.search(r"(出\s*)?(《)?\s*" + re.escape(n), title, re.I if en_flag else 0)
        if m and (head is None or m.start() < head.start()):
            head = m
    if not head:
        title_kind = "none"            # 标题没点名 → 只能靠正文里的披露句
    elif head.start() > limit:         # 标题开头未点名，视为综述
        title_kind = "none"
    else:
        title_kind = "own"
    # 判定「这是股价异动报道」要看点名本股的那一段：
    # 「科拓股份涨近60%创上市以来新高」是行情稿；
    # 而「科拓股份…公司披露前三季度AI收入占比升至21%」「恒指周涨1.27%」是披露稿
    # （后者说的涨是标题里恒指的涨幅，与本股无关）。
    if title_kind == "own" and not en_flag:
        _m0 = re.search(r"[，,。；！!？?|丨]", title[head.start():])
        own_title = title[head.start(): head.start() + (_m0.start() if _m0 else len(title))]
        if PRICE_HEAD.search(own_title):
            title_kind = "none"
    if title_kind == "own":
        for lab, pat in (company or COMPANY):
            if re.search(pat, title, re.I) if en_flag else re.search(pat, title):
                # 摘要取正文里点名该股且含动作词的句子，没有就留空
                brief = ""
                for sent in re.split(r"[。；]", body):
                    if any(n in sent for n in names) and \
                            (re.search(pat, sent, re.I) if en_flag else re.search(pat, sent)) \
                            and len(sent) > len(title):
                        brief = sent.strip()
                        break
                return lab, title, brief
    # ---- 标题没点名、但正文里「本股 + 公司动作」同句（且该句讲的是披露而非行情）
    # 也算公司事件：如「…科拓股份周四上涨67.29%创上市新高…，公司披露前三季度
    # AI 相关收入占比升至21%」——披露在正文，标题只是栏目名。
    if en_flag:
        return None
    for sent in re.split(r"[。；]", body):
        if not any(n in sent for n in names):
            continue
        parts = [x.strip() for x in re.split(r"[，,]", sent) if x.strip()]
        npos = next((i for i, x in enumerate(parts) if any(n in x for n in names)), None)
        if npos is None:
            continue
        seg = "，".join(parts[npos:])
        # 名单罗列（「顺丰控股、贵州茅台、三环集团、紫金矿业…」）里点到本股，
        # 说的是行业整体，不是这家公司自己的事，不能算个股公司事件。
        if len(re.findall(r"[、]", parts[npos])) >= 2:
            continue
        # 先看有没有披露/公告类动作词，有才算；只剩涨跌幅、创新高就是行情稿
        hit = next(((lab, pat) for lab, pat in (company or COMPANY)
                    if re.search(pat, seg)), None)
        if not hit:
            continue
        if re.search(r"披露|公告|财报|业绩|收入|订单|产能|合作|签署|回购|调研", seg):
            return hit[0], title, seg.strip()
    return None


# 板块行情小句的「跑马灯」形态：板块起头 + 同向词，后面一串「个股+涨幅」，
# 本股常排在中间（如「存储芯片、光通信板块普涨，…，Ciena涨3.38%」）。
# 这里的同向词不含「涨/跌」这类过泛的字，避免把「涨跌不一」当成方向。
RUNW_UP = r"普涨|齐涨|集体上涨|集体大涨|集体走强|集体上扬|全线(上涨|走高|飘红)|普升|飙涨|大涨|走强|领涨|涨幅居前|爆发|拉升|上扬|走高|走俏"
RUNW_DN = r"普跌|齐跌|集体下跌|集体下挫|集体走弱|集体走低|全线(下跌|走低|飘绿)|重挫|跳水|大跌|走弱|领跌|跌幅居前|回调|走低|走软"
# 判断「这个逗号片段是不是在报板块整体」的收句标志词
VERB = r"普涨|普跌|齐涨|齐跌|齐升|走强|走弱|大涨|大跌|飙涨|暴涨|暴跌|重挫|走低|走高|上涨|下跌|上扬|"\
       r"领涨|领跌|活跃|爆发|拉升|跳水|反弹|回落|飘红|飘绿|涨幅居前|跌幅居前|创新高|普升"


def _uniq_named(parts, names):
    """返回名称在句中首次出现的片段下标（同一只股可能被重复提及）。"""
    idx = []
    for i, x in enumerate(parts):
        if any(n in x for n in names):
            idx.append(i)
    return idx


def _offtopic_board(a, names, pct=None, themes=None):
    """整篇讲的是「别的板块」，本股只是被顺带列进名单 —— 这种稿子的板块行情
    不能算本股原因。

    两个真实反例正好把门槛画清楚：
      · SMMT（+92%，生物科技）出现在「半导体、光通信板块下挫，内房股领涨」
        的港股收盘综述里，只以「纳斯达克股份代号：SMMT」露面，板块与它无关；
      · 三环集团（+3.7%，MLCC）出现在「MLCC概念逆市走强，可关注三环集团」
        里，虽也只列名单，但板块就是它自己的板块。
    所以判据取「标题里的板块，与本股当日涨跌是否自洽」：
      · 标题没点名本股、却在讲某个板块行情；
      · 正文没有「本股 + 涨跌」的动作句；
      · 该板块行情的方向与本股当日涨跌相反 → 跑题。
    方向一致或无法判断时保留（宁可留一条弱证据，也不误删真共振）。"""
    title = a.get("title") or ""
    body = a.get("content") or ""
    if any(n in title for n in names):
        return False
    if not re.search(BOARD, title):
        return False
    for n in names:
        if re.search(re.escape(n) + r"[^，。；]{0,20}?(涨|跌|升|挫|涨停|跌停)", body):
            return False
    if pct is None:
        return False
    # 标题常是「A板块下挫，B板块领涨」的混合句，方向要逐段判断：
    # 只看那些既含板块词、又含方向的片段。片段可能用空格/斜线分隔，
    # 也可能是「科技指数跌超2% 房地产及港口运输股逆势走强」这种一段两句，
    # 因此进一步按空格切成子句，避免一句里的涨跌把另一句的方向盖住。
    ups = r"涨|升|走强|上扬|领涨|反弹|爆发"
    dns = r"跌|挫|走弱|下挫|领跌|回调"
    segs = []
    for seg in re.split(r"[，,；;｜|]", title):
        segs += [x for x in re.split(r"\s+", seg) if x.strip()]
    for seg in segs:
        # 这里不用 BOARD 严格匹配：「房地产及港口运输股逆势走强」里
        # 「股」后面接的是「逆势」不是标点，严格式会漏；只要出现「板块/概念/
        # 指数/…股」这类集合词，就认为在讲某个板块
        if not re.search(r"板块|概念|指数|股(?!价)|行业|产业链|赛道", seg):
            continue
        u, d = bool(re.search(ups, seg)), bool(re.search(dns, seg))
        if u == d:          # 方向不明或同时出现，跳过
            continue
        if d and pct > 0:   # 该板块在跌，本股却在涨
            return True
        if u and pct < 0:   # 该板块在涨，本股却在跌
            return True
    return False


def _board_signal(a, names, pct_up, code="", themes=None):
    """板块共振判定，分两级：
    A. 点名级：同一小句里点了本股，且该句存在「板块整体行情」——
       板块起头的行情片段（主题词+同向词，后面跟着一长串个股涨幅），
       或与本股片段紧邻的板块片段；方向须与本股当日涨跌一致。最可靠。
    B. 板块级：小句里只有板块整体行情、未点名本股 —— 只在整条新闻同时
       提到本股时采信，避免把无关板块算成本股原因。

    这样「存储芯片、光通信板块普涨，SK海力士涨近2%，…，Ciena涨3.38%」
    这种罗列式行情也能识别为板块共振（旧版要求主题词与本股同片段，会漏）。"""
    txt = f'{a.get("title","")}。{a.get("content","")}'
    dirw = UP_W if pct_up else DN_W
    oppw = DN_W if pct_up else UP_W
    runw = RUNW_UP if pct_up else RUNW_DN
    named_doc = any(n in txt for n in names)
    th = themes or THEMES
    rx = re.I if themes is THEMES_EN else 0

    def theme_hits(s):
        """返回 [(主题标签, 命中次数, 最长命中词长度)]。
        次数用来抓「同一篇里反复提到」，最长词长用来解决并列：
        「存储芯片股大涨」同时命中「芯片」和「存储」，最长词是「存储芯片」，
        应归到存储而不是光通信/半导体。"""
        out = []
        for t, pat in th:
            ms = re.findall(pat, s, rx)
            if not ms:
                continue
            mx = 0
            for m in re.finditer(pat, s, rx):
                mx = max(mx, len(m.group(0)))
            out.append((t, len(ms), mx))
        return out

    # 并列时的优先级：列表越靠后越具体（「存储 / 硬件」比「光通信 / 半导体」更细，
    # 因为「存储芯片」这种稿子常被「芯片」一词误吸进半导体）
    _PRI = {t: i for i, (t, _p) in enumerate(th)}

    def best_theme(hits):
        # 先比命中次数，再比最长命中词长度，最后用具体度次序兜底，
        # 保证同样的输入永远得到同样的标签（不依赖 dict/list 迭代的偶然顺序）
        return max(hits, key=lambda x: (x[1], x[2], _PRI.get(x[0], 0)))[0]

    for sent in re.split(r"[。；]", txt):
        sent = sent.strip()
        if not sent:
            continue
        parts = [x.strip() for x in re.split(r"[，,]", sent) if x.strip()]
        if not parts:
            continue
        # 「存储芯片、光通信板块普涨」的主题词在前一片段、收句词在后一片段，
        # 按逗号切开后两边都不完整；把「顿号相连且后段带板块/收句词」的片段合并
        merged, k2 = [], 0
        while k2 < len(parts):
            cur = parts[k2]
            while (k2 + 1 < len(parts) and "、" in cur
                   and re.search(VERB, parts[k2 + 1]) and not re.search(VERB, cur)
                   and not any(n in parts[k2 + 1] for n in names)):
                k2 += 1
                cur = cur + "，" + parts[k2]
            merged.append(cur)
            k2 += 1
        parts = merged
        # 合并后再算本股所在片段的下标，否则下标会指到别的片段上
        nidx = _uniq_named(parts, names)

        # --- 找出「板块整体行情」片段：含主题词 + 同向词，或含成交/涨跌面词
        board_seg = []      # (片段下标, 主题标签, 是否带板块收句词)
        for i, p in enumerate(parts):
            hits = theme_hits(p)
            if not hits:
                continue
            has_dir = bool(re.search(runw, p)) or bool(re.search(dirw, p) and re.search(BOARD, p))
            if not has_dir:
                continue
            # 「涨超1100%」「创上市新高」都是行情结果，说明不了板块为何走强。
            # 片段里除这些结果词之外没有别的方向表述时，不算板块共振。
            legacy = PRICE_ONLY.sub("", p)
            if not re.search(runw, legacy) and \
                    not (re.search(dirw, legacy) and re.search(BOARD, legacy)):
                continue
            board_seg.append((i, best_theme(hits), bool(re.search(VERB, legacy))))
        if not board_seg:
            continue

        # --- 方向过滤：本股片段自身方向若明确相反，直接否掉
        if nidx:
            own = "，".join(parts[i] for i in nidx)
            if re.search(oppw, own) and not re.search(dirw, own):
                continue

        # --- 定等级
        # 注意：A 级必须「本句」就点到本股，且板块行情与它是同一件事。
        # 只看整篇有没有提到本股太松——像「港股收盘｜科技指数跌超2% 房地产及
        # 港口运输股逆势走强」正文只列了荣昌生物涨幅，会把内房算到生物医药头上。
        level = None
        pick = None
        if nidx:
            for i, lab, verb in board_seg:
                j = min(nidx, key=lambda x: abs(x - i))
                # 板块行情与本股之间可以隔着几个同行报价（罗列式稿件的常态），
                # 但不能隔着一整段「别的主题」——那样就是在讲另一件事了
                gap = parts[min(i, j) + 1: max(i, j)]
                crossed = any(best_theme(theme_hits(g)) != lab
                              for g in gap if theme_hits(g))
                if abs(i - j) <= 4 and not crossed:
                    level, pick = "A", (i, lab)
                    break
        if level is None:
            if not (named_doc and re.search(dirw, sent)):
                continue
            i, lab, _v = board_seg[0]
            level, pick = "B", (i, lab)

        i_b, lab = pick

        # --- 截取片段：板块行情 + 本股所在的那一段
        if nidx:
            j = min(nidx, key=lambda x: abs(x - i_b))
            if level == "A":
                # 板块行情到本股之间一般是同行的涨幅罗列，可以保留（读起来就是
                # 「内房股领涨，融创涨15%，万科涨12%」）；但跨得太远（>3 段）
                # 就只摘两头，避免整句搬进来
                if abs(i_b - j) <= 3:
                    clip = "，".join(parts[min(i_b, j): max(i_b, j) + 1])
                else:
                    clip = "，".join([parts[i_b], parts[j]])
            else:
                lo, hi = min(i_b, j), max(i_b, j) + 1
                clip = "，".join(parts[lo:hi]) if hi - lo <= 4 else "，".join([parts[i_b], parts[j]])
        else:
            # 本句没点名本股：只摘板块行情那一段，别把别家股票的涨跌拉进来
            clip = parts[i_b]
        # 去掉前导口语词，让片段更短更利落
        clip = re.sub(r"^(截至收盘[，,]?|据[^，,]{2,8}[，,]|此外[，,]|盘面上[，,]|具体看[，,]"
                      r"|[^，,]{0,10}?(\d{2}:\d{2})[，,]?|每经AI快讯[，,]?|[^，,]{0,8}(讯|电)[，,]?)",
                      "", clip).lstrip("，, ")
        return lab, _clean(a.get("title"), 70), _clean(clip, 72), level
    return None


def _flow_note(a, names):
    """资金流 / 龙虎榜类的个股佐证。"""
    body = _clean(a.get("content"), 300)
    title = _clean(a.get("title"), 90)
    if not any(n in body for n in names):
        return None
    for n in names:
        m = re.search(re.escape(n) + r"[^，。]{0,40}?净(流入|流出)[资金]*\s*([\d.]+)\s*亿", body)
        if m:
            return f'{title}：{n}净{m.group(1)} {m.group(2)} 亿元'
        m2 = re.search(re.escape(n) + r"[^，。]{0,30}?(涨超?|跌超?|上涨|下跌)\s*([\d.]+)%", body)
        if m2:
            return f'{title}：{n}{m2.group(1)} {m2.group(2)}%'
    return None


def _quote_consistent(clip, names, pct):
    """摘录里写了本股涨幅时，与当日收盘涨跌做个一致性检查。
    盘前/盘中稿常给出小得多的涨幅（+3.38% vs 收盘 +7.73%），
    这种引文放进正文会自相矛盾，此时返回 False 让调用方丢掉片段。"""
    for n in names:
        m = re.search(re.escape(n) + r"[^，。；]{0,12}?(涨|跌)超?\s*([\d.]+)\s*%", clip)
        if not m:
            continue
        v = float(m.group(2))
        same_dir = (m.group(1) == "涨") == (pct > 0)
        if not same_dir:
            return False
        # 允许 3 个百分点内的差异（盘中稿 vs 收盘），差太多视为不同时点
        if abs(v - abs(pct)) > 3.0:
            return False
    return True


def explain(name, code, pct, gap, amp, tr, volr, items, market="hk"):
    up = pct > 0
    en = (market == "us")
    company = COMPANY_EN if en else COMPANY
    names = _aliases(name, code, market)
    ev, used_titles = [], set()

    # ---- 1) 公司事件（最多 2 条，按事件类型去重）
    seen_lab = set()
    for a in items:
        if NOISE.search(a.get("title", "")):
            continue
        if not _relevant(a, names, code):
            continue
        e = _company_event(a, names, company, en)
        if not e:
            continue
        lab, title, body = e
        if lab in seen_lab:
            continue
        seen_lab.add(lab)
        brief = body if body and body != title else ""
        ev.append(dict(kind="company", label=lab, title=title, brief=brief, a=a))
        used_titles.add(title)
        if len(seen_lab) >= 2:
            break

    # ---- 2) 板块共振（需同向、同主题≥2 条）
    boards = {}
    themes = THEMES_EN if market == "us" else THEMES
    runw_rx = RUNW_UP if up else RUNW_DN
    for a in items:
        if NOISE.search(a.get("title", "")):
            continue
        if not _relevant(a, names, code):
            continue
        if _offtopic_board(a, names, pct, themes):
            continue
        b = _board_signal(a, names, up, code, themes)
        if b:
            boards.setdefault(b[0], []).append((b[1], b[2], a, b[3]))
    board_best = None
    if boards:
        lab, arr = max(boards.items(), key=lambda kv: (len([x for x in kv[1] if x[3] == "A"]), len(kv[1])))
        nA = len([x for x in arr if x[3] == "A"])
        if nA >= 1 or len(arr) >= 2 or not ev:
            # A 级（板块行情与点名本股同句）优先；同日多条时，先把带「普涨/领涨/
            # 集体走强」这类板块整体表述、且与收盘涨幅不打架的片段排前面，
            # 避免「某股涨3.38%」这种盘前短讯置顶
            def _rank(x):
                clip = x[1] or ""
                holistic = bool(re.search(runw_rx, clip))
                ok = _quote_consistent(clip, names, pct)
                # 片段里最好点到本股（读起来是「板块普涨，本股在列」），
                # 只列同行的片段次之，免得正文说的是别家股票
                mine = any(n in clip for n in names)
                # 「早报丨…」「经纬早班车｜…」这类栏目名/长标题堆砌的片段可读性差
                noisy = bool(re.search(r"早报|早班车|盘前速递|收盘｜|快讯|[丨|]", clip))
                # 优先讲「板块自身涨跌」的句子，其次才是资金流向/净流入这类佐证
                flowish = bool(re.search(r"净流入|净流出|主力资金|成交额|换手", clip))
                # 好片段：A 级或「板块自身涨跌」的完整句，且不是资金流向这类佐证
                good = (x[3] == "A" or holistic) and ok and not flowish
                return (good, holistic and ok and not flowish, mine, ok, not noisy, len(clip))
            arr.sort(key=_rank, reverse=True)
            board_best = (lab, arr[0], len(arr), nA)

    # ---- 3) 资金流佐证
    flow = ""
    board_titles = {ba.get("title") for ba in [board_best[1][2]]} if board_best else set()
    cands = []
    for a in items:
        if a.get("title") in used_titles or a.get("title") in board_titles:
            continue
        f = _flow_note(a, names)
        if f and _quote_consistent(f, names, pct):
            cands.append(f)
    if cands:
        # 优先「讲本股所在板块」的稿子，其次避开「早报丨…」这类堆叠标题
        def _fc(f):
            notopic = not re.search(r"光通信|存储|芯片|半导体|板块|概念|光学|通信", f)
            noisy = bool(re.search(r"早报|早班车|盘前速递|快讯|[丨|]", f))
            return (notopic, noisy, len(f))
        flow = min(cands, key=_fc)

    # ---- 拼装
    seg = []
    if ev:
        e0 = ev[0]
        # 摘要优先保留带数字的分句（「收入占比升至21%」），否则 52 字一截就只剩
        # 「公司披露前三季度AI相关收入占比」，读起来像掉字
        brief0 = ""
        if e0["brief"] and _clean(e0["brief"], 20) not in e0["title"]:
            # 只留带动作词或数字的分句：「科拓股份周四上涨67.29%创上市新高」这种
            # 纯行情尾巴直接丢掉，别让摘要又变成一次行情播报
            bp = [x for x in re.split(r"[，,]", e0["brief"]) if x.strip()]
            bp = [PRICE_TAIL.sub("", x) for x in bp]
            bp = [x for x in bp if x]
            keep, tot = [], 0
            def _w(y):
                act = bool(re.search(r"披露|公告|财报|业绩|收入|订单|产能|合作|签署|回购|调研|产能", y))
                return (not act, not re.search(r"\d", y))
            for x in sorted(bp, key=_w):
                if tot + len(x) > 52 and keep:
                    break
                keep.append(x); tot += len(x) + 1
            # 按原顺序拼回，避免读起来跳跃
            brief0 = "，".join([x for x in bp if x in keep])
        seg.append(f'<b>{e0["label"]}</b>：{_clean(e0["title"], 60)}'
                   + (f' — {brief0}' if brief0 else ""))
    if len(ev) > 1:
        e1 = ev[1]
        seg.append(f'<b>{e1["label"]}</b>：{_clean(e1["title"], 50)}')
    # 同一篇稿子既进了公司事件、又进了板块共振时，正文里会重复同一句话
    # （科拓股份就出现过：「公司披露：…新时空…AI收入占比…；AI 应用板块走强共振：
    # 新时空…」）。这种稿子只留公司事件那条，板块线让位。
    if board_best and board_best[1][2].get("title") in used_titles:
        board_best = None
    if board_best:
        lab, (bt, bc, ba, _lv), n, nA = board_best
        tagtxt = ("板块整体" + ("走强" if up else "走弱")) if nA == 0 else ("走强" if up else "走弱") + "共振"
        # 片段里若带本股的盘中/盘前涨幅，与收盘涨跌明显打架时宁可不写，
        # 免得正文说 +7.73%、引文却写「Ciena涨3.38%」
        if bc and not _quote_consistent(bc, names, pct):
            bc = ""
        seg.append(f'<b>{lab}</b>{tagtxt}（{n} 条报道）：{bc or bt}')
        if bt not in used_titles:
            ev.append(dict(kind="board", label=lab, title=bt, brief=bc, a=ba))
    if flow:
        seg.append(f'资金面：{flow}')
    tech = []
    if gap is not None and abs(gap) >= 3:
        tech.append(f'跳空 {gap:+.1f}% 开盘')
    if amp is not None and amp >= 8:
        tech.append(f'日内振幅 {amp:.1f}%')
    if volr is not None and volr >= 1.5:
        tech.append(f'量比 {volr:.2f}')
    if tr is not None and tr >= 5:
        tech.append(f'换手 {tr:.1f}%')
    if tech:
        seg.append("量价：" + "、".join(tech))
    if not seg:
        seg.append("近 48 小时无针对性新闻，异动更可能来自板块轮动与资金面波动")
    return seg, ev


def build_block(market, date, pool):
    news, gen = load_news(market, date)
    if not news:
        return "", []
    cards, lines = [], []
    for r in pool:
        n = news.get(r["code"]) or {}
        # 先剔掉行情模板页/期权报价这类非新闻条目，再截断，
        # 否则「Yahoo Finance 报价页」会挤掉真正有用的板块稿
        raw = [x for x in (n.get("recent") or []) if not NOISE.search(x.get("title", ""))]
        items = raw[:12] or (n.get("latest") or [])[:8]
        seg, ev = explain(r["name"], r["code"], r["pct"], r.get("gap"), r.get("amp"),
                          r.get("tr"), r.get("volr"), items, market)
        body = "；".join(seg)
        tcls = "up" if r["pct"] > 0 else "dn"
        src = []
        for e in ev[:3]:
            a = e["a"]
            u = a.get("url") or ""
            lab = f'[{a.get("dt","")[5:16]}] {_clean(a.get("title"), 62)}'
            if e["kind"] == "board":
                lab = "板块 · " + lab
            if u:
                lab = f'<a href="{u}" target="_blank" rel="noopener">{lab}</a>'
            src.append(f'<div class="ev">{lab}</div>')
        cards.append(
            f'<div class="mv"><div class="mvh"><b>{r["name"]}</b>'
            f'<span class="cd">{r["code"]}</span>'
            f'<span class="mvp {tcls}">{r["pct"]:+.2f}%</span></div>'
            f'<div class="mvt">{body}</div>{"".join(src)}</div>')
        lines.append(f'- {r["name"]}（{r["code"]}，{r["pct"]:+.2f}%）：{re.sub(r"<[^>]+>", "", body)}')
    head = ('<h3 class="sub3">异动原因速读 <small>近 48 小时财经资讯 + 量价特征'
            + (f' ｜ 资讯抓取于 {gen}' if gen else "") + '</small></h3>'
            '<p class="note" style="margin:0 0 10px">每条先列公司层面事件（公告、回购、股东权益、调研、订单产能），'
            '再列与当日涨跌方向一致的板块共振报道，最后附当日量价事实与资金流向。'
            '资讯按个股简称自动检索与归因，未经人工核实，仅用于解释价格波动，不构成因果结论。</p>')
    return head + '<div class="mvwrap">' + "".join(cards) + "</div>", lines


if __name__ == "__main__":
    mk = sys.argv[1] if len(sys.argv) > 1 else "hk"
    d = sys.argv[2] if len(sys.argv) > 2 else dt.date.today().isoformat()
    rows = json.load(open(os.path.join(OUT, f"{mk}_{d}.json"), encoding="utf-8"))["data"]
    pool = [dict(code=r["code"], name=r["name"], price=r["price"], pct=r["pct"],
                 gap=r.get("gap"), amp=r.get("amp"), tr=r.get("tr"),
                 volr=r.get("vol_ratio20"))
            for r in rows if str(r.get("tier") or "").startswith("大市值")]
    h, ls = build_block(mk, d, pool)
    print("\n".join(ls))
