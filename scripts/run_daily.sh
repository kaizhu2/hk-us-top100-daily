#!/bin/bash
# 上一交易日成交额 Top50 + 大市值异动 10 只 数据更新（手动触发版）
# 用法: ./run_daily.sh hk|us
set -e
MKT=${1:-hk}
DATE=$(date +%F)
PROJECT_ROOT="${PROJECT_ROOT:-/workspace/hk-us-daily}"
cd "$PROJECT_ROOT/scripts"
python3 market_pipeline.py --market "$MKT" 2>&1 | tail -8
python3 options_pipeline.py --market "$MKT" --date "$DATE" 2>&1 | tail -8
python3 report.py "$DATE" "$MKT" 2>&1 | tail -3
python3 build_site.py --days 30 2>&1 | tail -3
echo "DONE $MKT $DATE"
