#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
paths.py — 项目路径集中管理

所有脚本共用同一套路径，避免各自硬编码 /workspace/... 导致
「发布时误伤其它项目文件」的问题。

目录结构（全部收拢在一个项目文件夹内，互不干扰）：
  /workspace/hk-us-daily/
    ├── scripts/    采集与报告脚本、配置（.gh_token 等）
    ├── data/       每日中间产物（csv / json）
    ├── reports/    每日报告 HTML + 摘要 md + 日志
    └── site/       GitHub Pages 站点（唯一会被 git 跟踪并发布的目录）

可用环境变量 PROJECT_ROOT 覆盖根目录（默认 /workspace/hk-us-daily）。
"""
import os

ROOT = os.environ.get("PROJECT_ROOT", "/workspace/hk-us-daily")

SCRIPTS = os.path.join(ROOT, "scripts")
OUT = os.path.join(ROOT, "data")
REPORTS = os.path.join(ROOT, "reports")
SITE = os.path.join(ROOT, "site")
CACHE = os.path.join(ROOT, ".cache")

# 站点地址（GitHub Pages 固定域名）
SITE_URL = os.environ.get("SITE_URL", "https://kaizhu2.github.io/hk-us-top100-daily/")

for _d in (SCRIPTS, OUT, REPORTS, SITE, CACHE):
    os.makedirs(_d, exist_ok=True)
