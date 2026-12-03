#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_cron_health.py — 定时任务链路健康检查（防止「越跑越慢 / 静默不更新」回退）。

每条用例都对应一次真实故障：
  · cron 的 PATH 没有 pyenv → 用系统 python（无 pandas）
  · news_fetch 无人调用 → 归因一直吃旧缓存
  · options 排在 report 之前 → scored.csv 不存在，期权长期为空
  · 早上 07:00 的美股任务被当成「跨零点触发」→ 直接复用昨天报告，从不生成当日数据
  · cron 每分钟拉起、没有单实例锁 → 并发跑同一批采集，互相删产物

用法: python3 scripts/test_cron_health.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ok, fail = 0, []


def check(label, cond, detail=""):
    global ok
    if cond:
        ok += 1
        print(f"  ok   {label}")
    else:
        fail.append(label)
        print(f"  FAIL {label} {detail}")


def read(p):
    with open(os.path.join(HERE, p), encoding="utf-8") as f:
        return f.read()


print("== cron_tick.sh：解释器与并发保护")
tick = read("cron_tick.sh")
check("PATH 前置了 pyenv（否则 cron 用系统 python，缺 pandas）",
      "pyenv/shims" in tick)
check("运行前先确认 python3 能 import pandas",
      "import pandas" in tick)
check("用 flock 做了单实例锁（防止每分钟并发重跑）",
      "flock -n" in tick)
check("当天两市场都发布后打标记、不再重复发布",
      ".published_" in tick and "hk_ok" in tick and "us_ok" in tick)

print("== daily_job.py：采集顺序与日期判定")
job = read("daily_job.py")
i_news = job.find('"news_fetch.py"')
i_analyze = job.find("from analyzer import analyze")
i_opt = job.find('"options_pipeline.py"')
i_report = job.find('"report.py"')
check("news_fetch 被真正调用（此前只有注释提到）", i_news > 0)
check("analyze 先于 options（scored.csv 先落盘）",
      -1 < i_analyze < i_opt, f"analyze={i_analyze} options={i_opt}")
check("options 先于 report", -1 < i_opt < i_report, f"options={i_opt} report={i_report}")
check("存在跨零点复用判断（不再只看报告文件是否存在）",
      "prev_is_yesterday" in job)

print("== publish_gh.sh：发布闸门")
pub = read("publish_gh.sh")
check("发布前跑归因回归 test_movers.py", "test_movers.py" in pub)
check("发布前跑数据校验 verify_data.py", "verify_data.py" in pub)
check("只校验当天已生成报告的市场（不因另一边未开盘就失败）",
      "今日尚未生成报告" in pub)
check("校验日期优先取今天的报告", "TODAY" in pub and "Asia/Shanghai" in pub)

print("== movers.py：新闻缺失时优雅降级")
sys.path.insert(0, HERE)
import movers as M
seg, ev = M.explain("Ciena科技", "CIEN", 7.73, None, None, None, None, [], "us")
check("无新闻时不抛异常、给出兜底说明",
      bool(seg) and "无针对性新闻" in " ".join(seg), str(seg))

print(f"\n{ok} passed, {len(fail)} failed")
if fail:
    for f in fail:
        print("  -", f)
    sys.exit(1)
