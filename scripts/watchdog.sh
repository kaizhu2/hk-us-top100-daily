#!/usr/bin/env bash
# watchdog.sh — 调度链路自愈守护
#
# 背景（真实故障）：
#   沙箱是 Docker 容器，休眠/重启后 cron 守护进程不会自动启动，
#   虽然 crontab 条目还在，但没有任何进程去消费它 —— 表现为
#   「日志停在某天某点、之后再无记录、日报再也不推送」。
#
# 本脚本做三件事，全部幂等：
#   1. cron 不在跑就拉起（保证 crontab 每分钟的 tick 真的被消费）
#   2. crontab 条目丢失就重装
#   3. 心跳落盘，便于事后判断守护是否活过
#
# 用法：
#   bash scripts/watchdog.sh            # 单次检查（由 cron @reboot / bashrc 调用）
#   bash scripts/watchdog.sh --daemon   # 常驻守护，每 60s 自检一次
set -uo pipefail

PROJECT_ROOT="${PROJECT_ROOT:-/workspace/hk-us-daily}"
REPORTS="$PROJECT_ROOT/reports"
TICK="$PROJECT_ROOT/scripts/cron_tick.sh"
LOG="$REPORTS/_watchdog.log"
HEARTBEAT="$REPORTS/_watchdog_heartbeat"
CRON_LINE="* * * * * /bin/bash $TICK"

mkdir -p "$REPORTS"

ensure_cron() {
  # 1) 守护进程
  if ! pgrep -x cron >/dev/null 2>&1; then
    echo "$(date '+%F %T') [watchdog] cron 未运行，启动" >> "$LOG"
    service cron start >/dev/null 2>&1 || /usr/sbin/cron
    sleep 1
  fi
  if ! pgrep -x cron >/dev/null 2>&1; then
    echo "$(date '+%F %T') [watchdog] [fatal] cron 启动失败" >> "$LOG"
    return 1
  fi

  # 2) crontab 条目（容器重建 / 用户切换可能丢失）
  if ! crontab -l 2>/dev/null | grep -qF "$CRON_LINE"; then
    echo "$(date '+%F %T') [watchdog] crontab 条目缺失，重装" >> "$LOG"
    ( crontab -l 2>/dev/null | grep -vF "$TICK"; echo "$CRON_LINE" ) | crontab -
  fi

  # 3) 补跑：容器重启会错过触发时间窗（如美股 07:00 时沙箱还在休眠），
  #    重启后到点时主动补一次。daily_job 自身有幂等保护，补跑安全。
  catch_up

  # 4) 自举：把 supervisor 配置装回容器（容器重建后 /usr/local 会丢失）。
  #    这样下次重启时 supervisord 能自动拉起本守护，形成闭环。
  self_install

  echo "$(date '+%F %T') ok cron=$(pgrep -x cron | head -1)" > "$HEARTBEAT"
  return 0
}

# 保证 supervisord 的 include 目录里有我们的 program 配置。
# 该沙箱无 systemd，@reboot 不会被触发，supervisord 是唯一可靠的开机自启入口。
self_install() {
  local src="$PROJECT_ROOT/deploy/supervisor-hk-us-daily.conf"
  local dst="/usr/local/share/supervisor/hk-us-daily.conf"
  [ -f "$src" ] || return 0
  if [ ! -f "$dst" ] || ! cmp -s "$src" "$dst"; then
    mkdir -p "$(dirname "$dst")" 2>/dev/null
    cp -f "$src" "$dst" 2>/dev/null && \
      echo "$(date '+%F %T') [watchdog] supervisor 配置已重装 -> $dst" >> "$LOG"
  fi
  return 0
}

# 若今天某市场的报告缺失且已过触发时间，则立即补跑（仅交易日）。
# 通过标记文件避免同一天反复尝试失败时死循环。
catch_up() {
  local today h m mkt stamp
  today=$(date +%F)
  h=$(date +%H); m=$(date +%M)
  [ "$(date +%u)" -ge 6 ] && return 0      # 周末不补

  for mkt in us hk; do
    if [ "$mkt" = "us" ]; then [ "$h" -lt 7 ] && continue; else [ "$h" -lt 18 ] && continue; fi
    [ -f "$PROJECT_ROOT/reports/${mkt}_top100_${today}.html" ] && continue
    stamp="$PROJECT_ROOT/reports/.catchup_${mkt}_${today}"
    [ -f "$stamp" ] && continue
    # 已有 tick 在跑就不插手，避免并发
    pgrep -f "daily_job.py $mkt" >/dev/null 2>&1 && continue
    echo "$(date '+%F %T') [watchdog] $mkt 今日报告缺失且已过触发时间，补跑" >> "$LOG"
    : > "$stamp"
    ( cd "$PROJECT_ROOT/scripts" && python3 daily_job.py "$mkt" --no-publish \
        >> "$REPORTS/_cron.log" 2>&1 ) &
  done
}

if [ "${1:-}" = "--daemon" ]; then
  echo "$(date '+%F %T') [watchdog] 常驻模式启动 pid=$$" >> "$LOG"
  # 单实例保护：cron 每 5 分钟也会跑一次（不带 --daemon），
  # 这里用锁确保常驻进程只有一个。
  exec 8>"$REPORTS/.watchdog_daemon.lock"
  if ! flock -n 8; then
    echo "$(date '+%F %T') [watchdog] 已有常驻实例，退出 pid=$$" >> "$LOG"
    exit 0
  fi
  while true; do
    ensure_cron || true
    sleep 60
  done
fi

ensure_cron
