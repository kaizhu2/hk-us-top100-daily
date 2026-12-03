# 港美股日报 — GitHub Actions 定时任务

## 为什么迁移

原方案依赖沙箱容器内的 cron。但容器休眠/重启后 **cron 不会自启**
（无 systemd，`@reboot` 不生效），导致「定时不再推送」。
Actions 由 GitHub 托管，与沙箱生死无关。

## 定时（北京时间 = UTC+8）

| 市场 | 北京时间 | UTC cron |
|---|---|---|
| 港股 | 工作日 18:00 | `0 10 * * 1-5` |
| 美股 | 周二至周六 07:00 | `0 23 * * 0-4` |

另有「开盘守卫」：未收盘时自动跳过，不会误报失败。

## 分支设计（重要）

| 分支 | 用途 | 谁能写 |
|---|---|---|
| `main` | 只放源码（scripts / site 模板 / workflow） | 人工推送 |
| `gh-pages` | 只放站点产物，Pages 源 | Actions 强制推送 |
| `data-cache` | 历史归档缓存（HKEX dayquot / FINRA regsho） | Actions 强制推送 |

> **不要把站点产物写回 main**。三者共用分支会互相覆盖 —
> 这是迁移过程中踩过的坑：`publish_gh.sh` 曾把 site 内容强推到 main，
> 导致 workflow 文件被删、`workflow_dispatch` 报 422。

## 数据源可达性（GitHub Runner 实测）

| 数据源 | 状态 |
|---|---|
| HKEX dayquot | 200 |
| FINRA regsho | 200 |
| Nasdaq API | 200 |
| 东方财富搜索 | 200 |
| Google News RSS | 200 |
| SEC company_tickers | 403（裸 UA） |

SEC 返回 403 是因为探测用的裸 `Mozilla/5.0`；脚本内已配置
`SEC_UA = "WorkBuddy Research contact@example.com"`，真实请求正常。

## 手动触发

```
gh workflow run daily-report.yml -f market=us   # 或 hk / auto
```

## 沙箱本地

沙箱 cron 已停用，避免与 Actions 抢着推 main。
本地脚本仍可手动跑（`scripts/daily_job.py`），作为兜底。
