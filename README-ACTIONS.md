# 港美股日报 · GitHub Actions 定时说明

## 一、为什么今天（2026-12-03）没有港股日报

排查结论：**三个问题叠加**，都不是 cron 配置写错。

| # | 问题 | 证据 | 影响 |
|---|---|---|---|
| 1 | workflow 文件太新，cron 尚未生效 | 文件 2026-12-03 00:35 UTC 才首次提交到 main；仓库 11-30 创建，12-01/12-02 时文件还不存在 | 前两天本来就不会跑 |
| 2 | `requirements.txt` 缺 `openpyxl` | 运行 47089746818 日志：`ImportError: Import openpyxl failed` | 港股采集读 Excel 直接崩，35 秒失败 |
| 3 | 发布逻辑会覆盖历史 | `build_site.py` 从 `reports/` 全量重建，runner 干净环境只见到当天一份，`push --force` 把 gh-pages 历史全清空 | 每发一次，只剩当天一个市场的数据 |

第 3 条最隐蔽：表面「成功」，实际在悄悄删数据。本次已恢复 11-30 至 12-03 共 4 个交易日的全部数据。

## 二、本次修复

1. **补依赖**：`requirements.txt` 增加 `openpyxl>=3.1.2`（`market_pipeline.py` 用 `pd.read_excel` 需要）。
2. **发布前恢复历史**：workflow 在构建前 clone 现有 `gh-pages`，把 `data/*.json` 拷进 `site/data/`。
3. **`build_site.py --merge`**：新增参数，把 `site/data` 中「已发布但本次未重新生成」的 json 纳入重建；同日期同市场以新报告优先。CI 必须带 `--merge`。
4. **补偿 cron**：GitHub schedule 是「尽力而为」，高峰期可延迟数十分钟甚至漏跑，故每个市场配两条。

## 三、定时表（北京时间）

| 市场 | 主跑 | 补偿 | UTC cron |
|---|---|---|---|
| 港股 | 工作日 18:00 | 工作日 19:30 | `0 10 * * 1-5` / `30 11 * * 1-5` |
| 美股 | 周二至周六 07:00 | 周二至周六 08:30 | `0 23 * * 0-4` / `30 0 * * 1-5` |

补偿跑安全：`daily_job.py` 检测到当日报告已存在会跳过采集，不会重复拉数据。

## 四、站点

https://kaizhu2.github.io/hk-us-top100-daily/

## 五、已知限制

- **GitHub schedule 有延迟**：不保证准点，主跑可能晚 5–60 分钟。补偿 cron 用来兜底。
- **仓库长期无提交时 cron 会被自动停用**：GitHub 对 60 天无活动的仓库会暂停 scheduled workflow。建议偶尔手动触发一次，或保持代码有提交。
- **手动触发 `market=auto` 的判断**：7–12 点跑美股，其余跑港股；未收盘会 `skip` 并以成功结束（不是失败）。
