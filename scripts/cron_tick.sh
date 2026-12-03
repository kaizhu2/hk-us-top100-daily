#!/usr/bin/env bash
# cron_tick.sh — 由 cron 每分钟调用一次
#
# daily_job.py 内部已有三道保护，重复调用安全：
#   1. 非交易日（周末）直接退出
#   2. 未到触发时间（港股 18:00 / 美股 07:00 北京时间）直接退出
#   3. 当日报告已存在则跳过采集，只刷新摘要与站点
#
# 另外负责：
#   - 站点静态服务 / 对外隧道失活时自动拉起
#   - 失败/产物缺失时写入 $PROJECT/reports/_job_alerts.log
#
# 所有路径都基于项目根目录 PROJECT_ROOT（默认 /workspace/hk-us-daily），
# 不会读写项目文件夹之外的任何文件。
set -uo pipefail

# cron 默认 PATH 只有 /usr/bin:/bin，找不到 pyenv 的 python3，于是会退回系统
# python（没有 pandas），采集脚本批量失败；失败后产物残缺，下一分钟又重跑，
# 表现为「越跑越慢、时好时坏」。这里把 pyenv 前置，确保 cron 与我手动执行
# 用的是同一个解释器。
export PATH="/root/.pyenv/shims:/root/.pyenv/bin:/usr/local/bin:/usr/bin:/bin:${PATH:-}"
export PYTHONIOENCODING=utf-8

PROJECT_ROOT="${PROJECT_ROOT:-/workspace/hk-us-daily}"
SCRIPTS="$PROJECT_ROOT/scripts"
SITE="$PROJECT_ROOT/site"
REPORTS="$PROJECT_ROOT/reports"

LOG="$REPORTS/_cron.log"
PY3="$(command -v python3)"
if ! "$PY3" -c "import pandas" >/dev/null 2>&1; then
  echo "$(date '+%F %T') [fatal] python3 无 pandas（$PY3），PATH=$PATH" >> "$LOG"
  exit 1
fi
mkdir -p "$REPORTS" "$SITE"

# ---------- 1. 确保站点服务与隧道存活 ----------
if ! pgrep -f "http.server 8900" >/dev/null 2>&1; then
  echo "$(date '+%F %T') [watch] 站点服务未运行，重新拉起" >> "$LOG"
  cd "$SITE" && nohup python3 -m http.server 8900 --bind 127.0.0.1 \
    >> "$REPORTS/_site.log" 2>&1 &
  sleep 2
fi

# 隧道是临时地址，沙箱重启后必然变化，这里只做存活拉起，
# 最新地址写入 $REPORTS/_tunnel_url.txt
if ! pgrep -f "cloudflared tunnel" >/dev/null 2>&1; then
  if [ -x /tmp/cloudflared ]; then
    echo "$(date '+%F %T') [watch] 隧道未运行，重新拉起" >> "$LOG"
    nohup /tmp/cloudflared tunnel --url http://127.0.0.1:8900 --no-autoupdate \
      > /tmp/cf.log 2>&1 &
    sleep 8
    URL=$(grep -o "https://[a-z0-9-]*\.trycloudflare\.com" /tmp/cf.log | head -1)
    if [ -n "$URL" ]; then
      echo "$URL" > "$REPORTS/_tunnel_url.txt"
      echo "$(date '+%F %T') [watch] 新隧道地址 $URL" >> "$LOG"
    fi
  fi
fi

# ---------- 2. 按时间窗跑采集（暂不发布，避免两个市场并发 push 撞 ref 锁）----------
# 单实例锁：cron 每分钟拉起一次，而一次采集要跑好几分钟（行情/卖空/量能/新闻）。
# 没有锁时，上一个进程还没结束，下一分钟的进程就并发进入，
# 互相抢文件、重复抓外部接口，叠起来就是「推送越来越慢」。
LOCK="$REPORTS/.cron_tick.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
  exit 0                     # 上一轮还在跑，本轮直接让过
fi

# 当日已完成标记：报告齐全且今天已成功发布过，就不再重复跑采集与发布。
# 关键在 publish_gh.sh 要 4~6 分钟（归因回归 + 两市场校验），
# 若每分钟都跑一遍，光这一项一天就要重复上百次。
STAMP="$REPORTS/.published_$(date +%F)"
if [ -f "$STAMP" ]; then
  exit 0
fi

for MKT in hk us; do
  python3 "$SCRIPTS/daily_job.py" "$MKT" --no-publish >> "$LOG" 2>&1
done

# 归档缓存清理：dayquot / FINRA 历史文件是增量缓存，只保留最近 120 天，
# 防止 data/cache 无上限增长（每天约 0.5MB，120 天约 60MB 上限）。
for d in "$PROJECT_ROOT/data/cache/hk_dayquot" "$PROJECT_ROOT/data/cache/finra_regsho"; do
  [ -d "$d" ] && find "$d" -type f -mtime +120 -delete 2>/dev/null
done
find "$PROJECT_ROOT/data/cache" -name "us_interest_*.json" -mtime +7 -delete 2>/dev/null

# ---------- 3. 统一发布一次 GitHub Pages ----------
if [ -f "$SCRIPTS/.gh_token" ] && ! grep -q "在这里填入" "$SCRIPTS/.gh_token" 2>/dev/null; then
  echo "$(date '+%F %T') [publish] 开始发布" >> "$LOG"
  if bash "$SCRIPTS/publish_gh.sh" >> "$LOG" 2>&1; then
    # 只有今天两份报告都在、才打「已发布」标记；只有一边时不打，
    # 让下一分钟继续补齐另一个市场。
    hk_ok=$(ls "$REPORTS"/hk_top100_"$(date +%F)".html 2>/dev/null | wc -l)
    us_ok=$(ls "$REPORTS"/us_top100_"$(date +%F)".html 2>/dev/null | wc -l)
    # 两份当日报告都在才收工。只有一边（如港股 18:00 出、美股次日 07:00 出）时
    # 不打标记，让后续每分钟的调度继续把另一个市场补齐。
    if [ "$hk_ok" = "1" ] && [ "$us_ok" = "1" ]; then
      : > "$STAMP"
      echo "$(date '+%F %T') [publish] 两市场均已发布，今日不再重复" >> "$LOG"
    fi
  else
    echo "$(date '+%F %T') [publish] 发布失败，见上方日志" >> "$LOG"
  fi
fi

# 日志滚动：保留最近 5000 行
tail -n 5000 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"
