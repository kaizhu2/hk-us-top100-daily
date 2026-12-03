#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_movers.py — 板块共振归因的回归测试。

这些用例都来自真实跑数时踩到的坑，改 _board_signal / _offtopic_board
之后先跑一遍，避免又把「板块普涨，本股跟着涨」识别丢，或者把不相干的
板块硬安到个股头上。

用法: python3 scripts/test_movers.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import movers as M

US = M.THEMES_EN
HK = M.THEMES

ok = 0
fail = []


def check(label, got, want_label=None, want_level=None):
    global ok
    good = True
    if got is None:
        good = want_label is None
    else:
        if want_label is not None and got[0] != want_label:
            good = False
        if want_level is not None and got[3] != want_level:
            good = False
    if good:
        ok += 1
        print(f"  ok   {label}")
    else:
        fail.append(label)
        print(f"  FAIL {label}  got={got}  want=({want_label},{want_level})")


def art(title, content=""):
    return {"title": title, "content": content}


print("== 美股：中文稿里的板块词要能识别（THEMES_EN 需含中文写法）")
cien = ["Ciena科技", "Ciena"]
check("罗列式『板块普涨…Ciena涨3.38%』归到光通信",
      M._board_signal(
          art("美股光通信股盘前普涨，Lumentum涨1.66%，康宁涨0.94%",
              "每经AI快讯，12月1日，美股光通信股盘前普涨，Lumentum涨1.66%，"
              "Ciena涨3.38%，博通涨1.30%。"),
          cien, True, "CIEN", US),
      "光通信 / 半导体", "A")

check("顿号并列『存储芯片、光通信板块普涨』不丢",
      M._board_signal(
          art("美股盘前速递：纳指期货涨0.19%；存储芯片、光通信板块普涨，SK海力士涨近2%",
              "光通信股普涨，Lumentum涨1.35%，Ciena涨0.95%。"),
          cien, True, "CIEN", US),
      "光通信 / 半导体")

check("纯存储稿不被『芯片』误吸进半导体",
      M._board_signal(
          art("美股三大指数集体上涨，存储芯片股集体大涨", "Ciena涨2%，美光科技涨6%。"),
          cien, True, "CIEN", US),
      "存储 / 硬件", "B")

check("整篇没提到本股 → 不出板块信号（只算别人的行情）",
      M._board_signal(
          art("美股三大指数集体上涨，存储芯片股集体大涨"),
          cien, True, "CIEN", US))

check("『上扬』也算板块同向词",
      M._board_signal(
          art("日韩股市开盘，涨跌不一",
              "存储芯片股集体上扬，希捷科技、西部数据涨超10%，Ciena涨1%。"),
          cien, True, "CIEN", US),
      "存储 / 硬件", "A")

print("== 方向必须与个股一致")
check("本股在跌、板块在涨 → 不出信号",
      M._board_signal(
          art("光通信股普涨", "Ciena跌超7%，Lumentum涨超3%。"),
          cien, False, "CIEN", US))

print("== 跑题保护：别的板块不能算到本股头上")
smmt = ["Summit Therapeutics Inc.", "Summit Therapeutics", "Summit"]
a = art("恒生科技指数跌2.31%，半导体、光通信板块下挫，内房股领涨，康方生物大涨31% | 港股收盘",
        "（纳斯达克股份代号：SMMT）（Summit）于2026年11月30日刊发有关依沃西联合化疗的新聞稿。")
check("生物科技股出现在『半导体下挫』的港股综述里 → 判为跑题",
      M._offtopic_board(a, smmt, 92.0, US))

print("== 但真正的板块共振稿不能误杀")
sanhuan = ["三环集团"]
b = art("头部厂商涨价声不断！MLCC概念逆市走强",
        "开源证券表示，MLCC产业链可关注国内MLCC厂商（三环集团、风华高科等）。")
check("三环集团在 MLCC 板块稿里只被列名单 → 保留",
      M._offtopic_board(b, sanhuan, 3.7, HK))

print("== 港股：原有能力不能退化")
check("内房股领涨 + 点名本股 → A 级",
      M._board_signal(
          art("内房股领涨，融创中国涨超15%，万科企业涨超12%"),
          ["万科企业"], True, "02202", HK),
      "内房 / 政策预期", "A")

check("光通信 PCB 跌幅居前 + 点名本股（下跌）→ 走弱共振",
      M._board_signal(
          art("光通信、PCB跌幅居前，芯碁微装跌超4%"),
          ["芯碁微装"], False, "09630", HK),
      "PCB / 光模块 / 算力硬件", "A")

print("== 公司披露优先于板块行情（科拓股份 02272）")
kt = ["科拓股份"]
_kt_xin = art("新时空：半导体急跌后强势反弹，恒指周涨1.27%、科技指数强势回暖",
              "新时空周报数据显示，科拓股份周四上涨67.29%创上市新高，近7个交易日累计涨幅逾220%，"
              "公司披露前三季度AI相关收入占比升至21%，停车场运营板块AI相关收入同比增长超1100%。")
_kt_ev = M._company_event(_kt_xin, kt, M.COMPANY, False)
if _kt_ev and _kt_ev[0] == "公司披露 / 经营数据":
    ok += 1; print("  ok   正文里的『公司披露…收入占比』识别为公司事件")
else:
    fail.append("科拓正文披露事件"); print(f"  FAIL 科拓正文披露事件 got={_kt_ev}")

# 「涨超1100%」「创上市新高」只是行情结果，不能当作板块走强的证据
if M._board_signal(_kt_xin, kt, True, "02272", HK) is None:
    ok += 1; print("  ok   『创上市新高/涨超1100%』不再被当成 AI 板块走强共振")
else:
    fail.append("科拓板块误判"); print(f"  FAIL 科拓板块误判 got={M._board_signal(_kt_xin, kt, True, '02272', HK)}")

# 标题写「某股涨近60%创上市新高」的是行情稿，不该算公司事件
if M._company_event(art("科拓股份涨近60% 创上市以来新高", "港股科拓股份午后涨幅扩大。"),
                    kt, M.COMPANY, False) is None:
    ok += 1; print("  ok   『某股涨近60%创上市新高』不误判为公司披露")
else:
    fail.append("科拓行情稿误判"); print("  FAIL 科拓行情稿误判")

# 行业综述里的名单罗列，不能算成名单里某只票的公司事件
if M._company_event(art("前11个月A股回购总额超1680亿元，刷新历史最高纪录",
                        "顺丰控股、贵州茅台、三环集团、紫金矿业等公司回购金额居前。"),
                    ["三环集团"], M.COMPANY, False) is None:
    ok += 1; print("  ok   行业回购综述里的名单罗列不算个股公司事件")
else:
    fail.append("三环名单误判"); print("  FAIL 三环名单误判")

print(f"\n{ok} passed, {len(fail)} failed")
if fail:
    for f in fail:
        print("  -", f)
    sys.exit(1)
