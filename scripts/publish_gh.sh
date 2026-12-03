#!/usr/bin/env bash
# publish_gh.sh — 一键构建并发布到 GitHub Pages
#
# 用法:
#   GH_TOKEN=ghp_xxx ./publish_gh.sh                  # 首次发布（自动建仓库）
#   GH_TOKEN=ghp_xxx REPO=my-name/my-repo ./publish_gh.sh
#
# 变量:
#   GH_TOKEN   必需。GitHub Personal Access Token，权限 repo + workflow
#   REPO       可选。owner/repo，默认 hk-us-top100-daily
#   BRANCH     可选。默认 main
#   DAYS       可选。保留交易日数，默认 30
#
# 发布范围隔离：
#   只有 $PROJECT_ROOT/site 目录会被 git 跟踪并推送，
#   项目其余目录（scripts / data / reports）与项目外的任何文件都不受影响。
set -euo pipefail

PROJECT_ROOT="${PROJECT_ROOT:-/workspace/hk-us-daily}"
SCRIPTS="$PROJECT_ROOT/scripts"
SITE="$PROJECT_ROOT/site"
BRANCH="${BRANCH:-main}"
DAYS="${DAYS:-30}"

mkdir -p "$SITE"

# Token 来源：环境变量优先，其次 $SCRIPTS/.gh_token 文件
if [ -z "${GH_TOKEN:-}" ] && [ -f "$SCRIPTS/.gh_token" ]; then
  GH_TOKEN="$(tr -d ' \n\r' < "$SCRIPTS/.gh_token")"
  export GH_TOKEN
fi
if [ -z "${GH_TOKEN:-}" ]; then
  echo "错误：请设置 GH_TOKEN 环境变量，或填写 $SCRIPTS/.gh_token" >&2
  exit 1
fi

# 未指定 REPO 时，取当前 Token 所属账号作为 owner
if [ -z "${REPO:-}" ]; then
  LOGIN=$(curl -sf -H "Authorization: Bearer ${GH_TOKEN}" https://api.github.com/user \
          | python3 -c "import json,sys;print(json.load(sys.stdin).get('login') or '')" 2>/dev/null)
  if [ -z "$LOGIN" ]; then
    echo "错误：无法从 Token 解析用户名，请显式设置 REPO=owner/repo" >&2
    exit 1
  fi
  REPO="${LOGIN}/hk-us-top100-daily"
fi

# 校验 REPO 必须是 owner/repo 形式（否则 git 会报 "repository not found"，难以定位）
case "$REPO" in
  */*/*|"") echo "错误：REPO 格式无效：'$REPO'（应为 owner/repo）" >&2; exit 1 ;;
  */*) : ;;
  *) echo "错误：REPO 缺少 owner：'$REPO'（应为 owner/repo）" >&2; exit 1 ;;
esac



echo "==> 0/5 发布前检查（归因标准 + 数据准确性），不通过则中止"
# 归因口径回归：公司披露优先于板块行情、行情结果词不算板块走强等，
# 改过 movers.py 之后必须全绿才允许发布，避免线上出现错误归因。
if ! python3 "$SCRIPTS/test_movers.py"; then
  echo "错误：异动归因回归测试未通过，已中止发布" >&2
  exit 1
fi
# 定时链路健康：解释器 PATH、单实例锁、采集顺序、发布闸门本身。
# 这些坏掉时的症状不是报错，而是「日报变慢 / 悄悄不更新」，很难事后发现。
if ! python3 "$SCRIPTS/test_cron_health.py"; then
  echo "错误：定时任务链路健康检查未通过，已中止发布" >&2
  exit 1
fi
# 数据准确性：报告日期与行情报价日一致性、摘要与 csv 口径一致。
# 核对的是「最近已生成的报告日期」而非 today：美股 07:00 任务与晚间发布时，
# 报告日期与自然日会错位一天，用 today 会把昨天的报告当成今天的来校验。
if [ -z "${CHECK_DATE:-}" ]; then
  # 优先用「今天的报告日期」；今天两个市场都还没出报告时才退回最近一份。
  # 只看「最新报告」会拿到昨天，等于拿昨天的产物当今天校验，结论没意义。
  TODAY="$(TZ=Asia/Shanghai date +%F)"
  if [ -f "$PROJECT_ROOT/reports/hk_top100_${TODAY}.html" ] || \
     [ -f "$PROJECT_ROOT/reports/us_top100_${TODAY}.html" ]; then
    CHECK_DATE="$TODAY"
  else
    CHECK_DATE="$(ls "$PROJECT_ROOT"/reports/hk_top100_*.html \
                     "$PROJECT_ROOT"/reports/us_top100_*.html 2>/dev/null \
      | sed -E 's#.*_top100_([0-9-]+)\.html#\1#' \
      | sort | tail -1)"
  fi
fi
if [ -z "$CHECK_DATE" ]; then
  echo "错误：未找到任何报告日期，无法校验数据" >&2
  exit 1
fi
echo "    校验基准日期：$CHECK_DATE"
VERIFY_FAIL=0
for MK in hk us; do
  # 只校验「当天确实出过报告」的市场：港股 18:00 出、美股次日 07:00 出，
  # 另一边此刻还没有行情文件是正常的，不该把它算成校验失败，
  # 否则每天早上的发布会一整天卡在「港股缺文件」上反复重试。
  if [ ! -f "$SCRIPTS/../reports/${MK}_top100_${CHECK_DATE}.html" ]; then
    echo "    - $MK 今日尚未生成报告（$CHECK_DATE），跳过校验"
    continue
  fi
  if ! python3 "$SCRIPTS/verify_data.py" --market "$MK" --date "$CHECK_DATE"; then
    echo "    ! $MK 数据校验未通过（$CHECK_DATE）"
    VERIFY_FAIL=1
  fi
done
if [ "$VERIFY_FAIL" = "1" ] && [ "${ALLOW_VERIFY_FAIL:-0}" != "1" ]; then
  echo "错误：数据校验未通过，已中止发布。确认无误后可用 ALLOW_VERIFY_FAIL=1 强制发布" >&2
  exit 1
fi

echo "==> 1/5 构建站点（保留 ${DAYS} 个交易日）"
python3 "$SCRIPTS/build_site.py" --days "$DAYS"

echo "==> 2/5 准备 git 仓库"
# 安全检查：只允许删除项目根目录内的 .git，绝不碰项目外的路径
case "$SITE" in
  "$PROJECT_ROOT"/*) : ;;
  *) echo "错误：站点目录不在项目根目录内，拒绝发布：$SITE" >&2; exit 1 ;;
esac
rm -rf "$SITE/.git"
cd "$SITE"
git init -q -b "$BRANCH"
git config user.name  "workbuddy-publisher"
git config user.email "publisher@workbuddy.local"

cat > .gitignore <<'EOF'
.DS_Store
EOF

# 只跟踪站点目录内的文件（cwd 已是 $SITE，-A 仅作用于此目录）
git add -A
git commit -q -m "chore: 更新港美股日报站点 ($(date '+%Y-%m-%d %H:%M'))" || echo "(无变更，跳过提交)"

echo "    本次推送包含文件数：$(git ls-files | wc -l)（仅 $SITE）"

echo "==> 3/5 推送代码到 GitHub（$REPO）"
OWNER="${REPO%%/*}"
NAME="${REPO##*/}"

# 确保仓库存在（直接走 REST API，不依赖 gh CLI 登录态）
API="https://api.github.com"
AUTH=(-H "Authorization: Bearer ${GH_TOKEN}" -H "Accept: application/vnd.github+json")

if ! curl -sf "${AUTH[@]}" "${API}/repos/${REPO}" -o /dev/null; then
  echo "    仓库不存在，创建 $REPO"
  curl -sf -X POST "${AUTH[@]}" "${API}/user/repos" \
    -d "{\"name\":\"${NAME}\",\"description\":\"港股 / 美股成交额 Top50 + 大市值异动每日更新报告\",\"private\":false,\"auto_init\":true}" \
    >/dev/null || echo "    ! 创建仓库失败，请检查 Token 权限"
  sleep 2
fi

# 推送（失败重试 3 次，应对网络抖动 / ref 锁短暂冲突）
for attempt in 1 2 3; do
  if git push -q --force "https://x-access-token:${GH_TOKEN}@github.com/${OWNER}/${NAME}.git" "$BRANCH" 2>&1; then
    echo "    推送成功"
    break
  fi
  if [ "$attempt" = "3" ]; then
    echo "    ! 推送失败（已重试 3 次）" >&2
    exit 1
  fi
  echo "    第 $attempt 次推送失败，3 秒后重试"
  git fetch -q "https://x-access-token:${GH_TOKEN}@github.com/${OWNER}/${NAME}.git" "$BRANCH" 2>/dev/null || true
  sleep 3
done

echo "==> 4/5 开启 GitHub Pages"
# 尝试 Pages API
if curl -sf -X POST "${AUTH[@]}" "${API}/repos/${OWNER}/${NAME}/pages" \
     -d "{\"source\":{\"branch\":\"${BRANCH}\",\"path\":\"/\"}}" >/dev/null 2>&1; then
  echo "    Pages 已开启（API）"
elif curl -sf -X PUT "${AUTH[@]}" "${API}/repos/${OWNER}/${NAME}/pages" \
     -d "{\"source\":{\"branch\":\"${BRANCH}\",\"path\":\"/\"}}" >/dev/null 2>&1; then
  echo "    Pages 已开启（PUT API）"
else
  echo "    ! 自动开启 Pages 失败，请手动在仓库 Settings → Pages 选择"
  echo "      Source: Deploy from a branch → $BRANCH / (root)"
fi

echo "==> 5/5 完成"
echo ""
echo "站点地址： https://${OWNER}.github.io/${NAME}/"
echo "（GitHub Pages 首次部署需 1-2 分钟生效）"
echo ""
echo "后续每日更新只需："
echo "  cd $SCRIPTS && python3 daily_job.py hk && python3 daily_job.py us"
echo "  $0"
