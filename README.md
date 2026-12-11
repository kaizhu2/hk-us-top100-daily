# 港美股日报站点 · 部署与运维手册

> 站点形态：单页应用（SPA），首页自动显示最新交易日报告，顶部可切换日期与市场，滚动保留最近 **30 个交易日**。
> 技术栈：纯静态（HTML + CSS + 原生 JS），无框架、无构建依赖，GitHub Pages 直接托管。

---

## 一、访问地址

**正式地址（GitHub Pages，永久固定）**

```
https://kaizhu2.github.io/hk-us-top100-daily/
```

> 该地址由 `publish_gh.sh` 每日自动更新，不随沙箱重启变化。
> 报告数据位于 `data/` 下的 JSON 文件，日期切换由前端直接读取，历史报告可回溯 30 个交易日。

---

## 二、目录结构

```
/workspace/
├── site/                        # ← 站点根目录（发布的就是这个目录）
│   ├── index.html               # 单页应用外壳（日期切换 + 市场切换 + iframe）
│   ├── shell.html               # 外壳源码（构建时复制成 index.html，改这个）
│   ├── .nojekyll                # 关闭 Jekyll 处理，保证 data/ 目录可直接访问
│   └── data/
│       ├── index.json           # 可用日期清单（站点启动时读取）
│       ├── hk_2026-11-30.json   # 单日港股报告片段（含自带 <style>）
│       └── us_2026-11-30.json   # 单日美股报告片段
├── reports/                     # 每日生成的完整报告 HTML（构建站点时的数据源）
│   ├── hk_top100_2026-11-30.html
│   └── us_top100_2026-11-30.html
├── daily_data/                  # 原始 + 评分后的数据
└── scripts/
    ├── build_site.py            # 站点构建器
    ├── publish_gh.sh            # GitHub Pages 一键发布
    ├── daily_job.py             # 每日定时入口（采集→评分→报告→重建站点）
    └── run_daily.sh             # 手动触发全流程
```

---

## 三、选股口径（每市场 60 只）

| 席位 | 数量 | 规则 |
|---|---|---|
| 成交额榜 | 50 | 上一交易日成交额降序（港股剔除 ETF / 杠杆反向产品，美股已剔除非普通股） |
| 大市值异动 | 10 | 市值 ≥ 100 亿港元 / 100 亿美元，且成交额 ≥ Top50 末位的 5% |

**异动分（0–100）** 用于给第二席排序：

| 维度 | 权重 | 计算 |
|---|---|---|
| 量能强度 | 55% | 换手率（成交额 / 市值）在全市场的对数刻度位置 |
| 价格波动 | 45% | 振幅位置 60% + 涨跌幅相对全市场偏离 40% |

> 港股行情接口不提供 20 日均量（`f[38]` / `f[42]` 恒为 0），因此统一用「换手率」作为量能强度口径，港美股一致。

**数据源限制**：补充名单里的中小盘股未必有期权（港股 60 只中 50 只有期权标的），期权板块会如实标注覆盖数。

---

## 四、港股通南向资金（仅港股报告）

数据源：港交所「滬港通及深港通持股紀錄按日查詢」
`https://www3.hkexnews.hk/sdw/search/mutualmarket_c.aspx?t=hk`

| 项目 | 说明 |
|---|---|
| 快照 | 每交易日一份，榜内 60 只逐股对比最近两个可用交易日 |
| 最新日期 | 从目标日往前回退，跳过周末与港股假期（该日返回 0 行） |
| 一周前 | 最新日期再往前推 7 天，同样回退到最近有数据的交易日 |
| 持股比例 | 港股通持股量 ÷ 已发行股份（页面直接披露） |
| 变动单位 | 百分点（pp），= 最新占比 − 一周前占比 |
| 持股量变化 | (本期持股量 − 上期持股量) ÷ 上期持股量 × 100% |

**边界情况处理**

- 页面未披露占比的标的（如信达生物 01801）：归入「其他持股变化」表，只显示持股量变化率
- 本期新纳入港股通的标的（如东山精密 02384）：标记「新进港股通」
- 非港股通标的（如携程 09961）：不参与对比

---

## 五、架构说明

### 为什么用 iframe
每日报告本身是自包含 HTML（自带一套 `<style>`），直接内联进外壳会与外壳样式互相污染。
把报告正文放进 `iframe.srcdoc`，两边样式天然隔离，零冲突。

### 数据流
```
reports/*.html  ──build_site.py──>  site/data/{market}_{date}.json
                                        ↓
                             浏览器 fetch → iframe.srcdoc 渲染
```

- 首页只拉 `data/index.json`（几 KB），**首屏很快**
- 切换日期时才按需拉对应 JSON（~86KB），并缓存到内存
- 报告正文通过 `srcdoc` 注入，`fetch` 走同源，无跨域问题

### 30 天滚动保留
`build_site.py --days 30` 在构建时：
1. 扫描 `reports/` 下所有 `*_top100_*.html`
2. 按日期倒序取前 30 个交易日
3. **同时删除**超出范围的 `data/*.json` 文件（防止仓库无限膨胀）

实测：造 40 个交易日 → 保留 30 个、剔除 11 个，数据文件数同步收敛。

---

## 六、发布到 GitHub Pages

### 6.1 生成 Token（只需一次）

1. 打开 GitHub → 头像 → **Settings** → 左侧最下 **Developer settings**
2. 进入 **Personal access tokens** → **Tokens (classic)** → **Generate new token (classic)**
3. 填写：
   - Note：`hk-us-top100-daily`
   - Expiration：建议 90 天或更长
   - 勾选权限：**`repo`**（读写仓库）、**`workflow`**（若用 Actions 自动发布）
4. 生成后**立刻复制**，页面关闭后不再显示

> 用 Fine-grained token 也行：权限选 **All repositories** → Repository permissions → **Contents: Read and write**。

### 6.2 一键发布

```bash
cd /workspace/scripts
GH_TOKEN=ghp_你的token ./publish_gh.sh
```

脚本会自动完成：构建站点 → 建仓库（不存在时）→ 强制推送 → 开启 Pages → 打印网址。

指定已有仓库：
```bash
GH_TOKEN=ghp_xxx REPO=你的用户名/你的仓库名 ./publish_gh.sh
```

### 6.3 如果 Pages 没自动开启

仓库 → **Settings** → 左侧 **Pages** → Source 选 **Deploy from a branch** → Branch 选 `main`、目录选 `/ (root)` → Save。

首次部署需 1–2 分钟生效。

---

## 七、每日自动更新与推送

### 7.1 三层调度

| 层 | 机制 | 作用 |
|---|---|---|
| 平台层 | Automation（港股 18:00 / 美股 07:00，北京时间，工作日） | 主调度，完成后在本对话推送摘要 |
| 系统层 | cron 每分钟调用 `cron_tick.sh` | 兜底：即使平台调度异常也会补跑 |
| 自愈层 | `.bashrc` 钩子 | 沙箱唤醒后自动恢复 cron 进程与站点服务 |

`daily_job.py` 内置三道幂等保护，重复触发安全：
非交易日跳过、未到触发时间跳过、当日报告已存在则只刷新摘要与站点。

### 7.2 推送渠道

| 渠道 | 配置方式 | 状态 |
|---|---|---|
| 会话摘要 | 无需配置，Automation 运行后自动推送 | 已启用 |
| 邮件 | 编辑 `/workspace/scripts/.mail.json`（host / user / password / to） | 待填凭据 |
| GitHub Pages | 编辑 `/workspace/scripts/.gh_token`（repo 权限 Token） | 待填凭据 |

两个凭据文件权限均为 `600`，且已在 `.gitignore` 之外（不在站点目录，不会被提交）。

### 7.3 故障排查

| 文件 | 用途 |
|---|---|
| `/workspace/reports/_cron.log` | cron 每次触发的完整输出（滚动保留 5000 行） |
| `/workspace/reports/_job_alerts.log` | 失败告警：采集失败、邮件失败、产物缺失 |
| `/workspace/reports/_site.log` | 站点静态服务日志 |

健康检查会校验当日四个产物是否齐全（报告 HTML / 评分 CSV / 摘要 MD / 期权 JSON），
缺任一项即写入告警日志并以非零码退出。

### 7.4 手动触发

```bash
bash /workspace/scripts/cron_tick.sh                      # 完整链路（含推送）
cd /workspace/scripts && python3 daily_job.py hk           # 只跑港股
cd /workspace/scripts && python3 mailer.py hk 2026-11-30 --dry   # 预览邮件不发送
```

---

## 八、本地预览

### 方式 A：沙箱内定时任务（推荐）

已配置好 `daily_job.py` 的幂等保护与站点重建。每天：

```bash
cd /workspace/scripts
python3 daily_job.py hk    # 北京时间 18:00 后触发
python3 daily_job.py us    # 北京时间 07:00 后触发
```

`daily_job.py` 现在会自动：
1. 采集 → 评分 → 生成报告 HTML
2. **刷新摘要 markdown**（修复了「报告已存在时摘要不更新」的历史 bug）
3. **重建站点**（把当天并入 30 天窗口）

### 方式 B：GitHub Actions（推到仓库后由云端跑）

仓库加 `.github/workflows/daily.yml`：

```yaml
name: daily-update
on:
  schedule:
    - cron: "10 18 * * 1-5"   # UTC 18:10 = 北京 02:10
    - cron: "10 23 * * 1-5"   # UTC 23:10 = 北京 07:10
  workflow_dispatch:
jobs:
  update:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: {python-version: "3.11"}
      - run: pip install pandas openpyxl requests beautifulsoup4
      - run: python scripts/market_pipeline.py --market hk
      - run: python scripts/report.py $(date +%F) hk
      - run: python scripts/market_pipeline.py --market us
      - run: python scripts/report.py $(date +%F) us
      - run: python scripts/build_site.py --days 30
      - uses: actions/checkout@v4
        with: {path: site}
      - run: |
          cd site && git config user.name  bot && git config user.email bot@users.noreply.github.com
          git add -A && git commit -m "update $(date +%F)" || true
          git push
```
## 九、URL 参数（可直接分享某一天）

```
index.html?date=2026-11-30&mkt=us
```

- `date`：报告日期
- `mkt`：`hk`（港股）或 `us`（美股）

参数非法或缺失时自动回落到最新交易日 + 港股。

---

## 十、已知限制与注意事项

| 项 | 说明 |
|---|---|
| 隧道地址 | `trycloudflare.com` 临时地址，随沙箱会话结束失效 |
| 历史数据 | 目前只有 2026-11-30 一天，从今天起每天累积，30 天后自然填满 |
| US 交易日 | 美股报告的交易日比报告日期早一天（美股收盘在北京时间次日），meta 条会分别标注「报告日期」与「美股交易日」 |
| 单次 JSON 体积 | 约 86KB/市场/日，30 天约 5MB，仓库体积完全可接受 |
| 首次加载 | 首页约 13KB + 目标日 JSON，无第三方请求，弱网友好 |

---

## 十一、故障排查

| 现象 | 原因 / 处理 |
|---|---|
| 打开是空白页 | 未用 HTTP 服务打开；或 `data/index.json` 未部署。用 `curl .../data/index.json` 确认 200 |
| 日期下拉为空 | `index.json` 的 `dates` 数组为空，等首份日报生成 |
| 报告区高度为 0 | iframe 的 `srcdoc` 未加载，检查 `data/{market}_{date}.json` 是否存在且 JSON 合法 |
| 发布后 404 | Pages 未开启，或 Source 分支/目录选错 |
| 摘要与报告数据不符 | 已修复：`daily_job.py` 现在无条件刷新摘要 |
