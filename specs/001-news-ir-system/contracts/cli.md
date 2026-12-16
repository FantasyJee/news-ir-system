# 命令行接口契约（CLI Contract）

**Feature Branch**: `001-news-ir-system`  
**Date**: 2026-12-03  
**Entrypoint**: `uv run ir <command> [options]`（定义于 `pyproject.toml` `[project.scripts]`）

命令行工具面向开发者自测、24 小时内增量更新、索引维护与课堂现场验收演示，全部通过 `uv run ir` 执行，原生兼容 Linux、macOS 与 Windows。所有写库/建索引/热度重算命令共享基于 `filelock` 的跨平台排他文件锁 `data/.ingestion.lock`（伴生持锁信息 `data/.ingestion.lock.meta.json`），确保同一时间仅运行一个任务。

---

## 命令总览

| 命令 | 职责 | 典型耗时（3.5 万篇规模） |
|------|------|-------------------------|
| `uv run ir crawl` | 定向抓取默认 5 个中文新闻站点并写入 SQLite（含礼貌限速、熔断与可选基础互动补全） | 视目标篇数而定（支持断点续采） |
| `uv run ir update` | 执行一次 24 小时内增量更新：互斥加锁 → 增量抓取 → 断点续建/增量合并索引与向量 → 五维热度重算 → 回环热重载 | 常规 5–20 分钟（远小于 24 小时） |
| `uv run ir build-index` | 基于当前 SQLite 语料执行 BSBI 全量倒排、轮排/2-gram/Trie、BGE 向量与五维热度构建 | 倒排约 1–2 分钟；向量编码约 6–12 分钟 |
| `uv run ir recompute-hotness` | 仅重算双时间基准事件聚类与全库五维热度，复用未变更索引文件生成独立新版本快照并原子热重载（不原地修改旧版本，不覆盖最近采集记录） | ~10–30 秒 |
| `uv run ir serve` | 启动 FastAPI Web 检索服务（含可选定时增量更新调度器） | 启动加载 ~2–3 秒 |
| `uv run ir stats` | 输出语料规模、达标状态、各站分布、发布时间有效率、热点时间基准、索引体积与压缩比及最近 ≥ 10 条历史记录 | < 1 秒 |
| `uv run ir eval` | 导出 Top-10 池化标注表或运行课程第 10 讲检索质量、P50/P95 延迟与 20 篇问答自测评估 | ~30–90 秒 |

---

## 命令详细参数与输出契约

### 1. `ir crawl`（定向采集）

```bash
uv run ir crawl [--sites chinanews,thepaper,sina,cctv,netease] \
                [--target-per-site 7000] \
                [--days 90] \
                [--concurrency 4] \
                [--min-interval 0.3] \
                [--timeout 15] \
                [--max-retries 2] \
                [--circuit-threshold 20]
```

- **行为与约束**：
  - 获取 `data/.ingestion.lock` 互斥锁，若已有采集/建索引任务运行则打印冲突提示并以退出码 `2` 退出；
  - 默认均衡配置 5 个站点（每站目标 `7000` 篇以防单站故障或倾斜，不设单站硬性最低门槛，总验收底线为 `≥ 4` 站且有效总数 `> 30,000` 篇）；
  - 遵循单请求超时 `15s`、指数退避最多重试 `2` 次、单站并发上限 `4`、请求间隔 `≥ 0.3s`；单站连续失败达 `20` 次触发该站熔断并继续完成其余站点；
  - 严禁抓取原站热榜；对公开基础互动接口尽力追加短超时请求补全，失败降级为 `NULL` 不阻塞入库；
  - 任务写入 `ingestion_runs`（`run_type='full_crawl'`）。
- **退出码**：`0` 正常或部分站点成功；`1` 全部站点失败或致命数据库异常；`2` 互斥锁冲突跳过。

---

### 2. `ir update`（24 小时内增量更新）

```bash
uv run ir update [--sites all] \
                 [--lookback-hours 24] \
                 [--notify-server http://127.0.0.1:8000]
```

- **行为**：
  1. 获取排他锁 `data/.ingestion.lock` 并自动清理历史残留的 `data/index/*.tmp/` 半成品目录；
  2. 抓取各站点最近 `--lookback-hours`（默认 `24`）小时的新增/未收录新闻并执行两级去重（全库 URL + 同站近 30 天 SimHash）入库 SQLite；
  3. 自动扫描全部 `indexed_version IS NULL` 的文章（含本次新增与上次中途崩溃未入索引的文章，实现**自动断点续建**），完成增量向量编码与主/辅索引合并至临时目录 `v_<ts>.tmp/`；
  4. 按双时间基准重算近期单遍事件聚类与五维自主热度；
  5. 校验完整性后原子重命名至 `v_<ts>/` 并更新 `CURRENT`；若指定 `--notify-server`（仅限本机回环地址），调用 `POST /api/v1/admin/reload-index` 完成在线快照零中断原子切换；
  6. 记录 `ingestion_runs`（`run_type='incremental'`）。
- **退出码**：`0` 成功或部分站点成功；`1` 更新失败（绝不破坏当前在线索引 `CURRENT`）；`2` 互斥锁冲突跳过。

---

### 3. `ir build-index`（全量索引构建 / 重建）

```bash
uv run ir build-index [--block-size 5000] [--skip-embeddings] [--batch-size 64] [--notify-server http://127.0.0.1:8000]
```

- **行为**：
  - 获取排他锁并清理遗留 `*.tmp/` 目录；
  - 按 BSBI 块大小（默认 `5000` 篇/块）构建跳表倒排表、位置表、Gap+VB 压缩文件、胜者表、轮排索引、2-gram 索引、Trie 自动补齐词表与高频短语向量表；
  - 加载/下载本地 `BAAI/bge-small-zh-v1.5` 模型至 `data/models/fastembed/`，为全部缺失向量的文档批量编码 512 维归一化向量；
  - 执行双时间基准事件聚类与五维热度计算；
  - 落盘至新版本目录、原子切换 `CURRENT`、更新全部文档 `indexed_version`，并写入 `ingestion_runs`（`run_type='reindex'`，**不覆盖最近采集记录**）。

---

### 4. `ir recompute-hotness`（热度与事件簇刷新及新快照原子切换）

```bash
uv run ir recompute-hotness [--notify-server http://127.0.0.1:8000]
```

- **行为**：
  1. 获取跨平台排他锁 `data/.ingestion.lock` 并清理遗留 `data/index/*.tmp/` 目录；
  2. 基于库内最新有效发布时间判定双时间基准（`realtime` 或 `corpus_latest`，7 天或 30 天窗口），刷新近期事件聚类与全库五维热度（含本系统最新累积的 `local_clicks` 与 `local_qa_count`）写入 SQLite 及 `system_meta`；
  3. **严禁原地修改旧版本索引目录**：创建独立临时目录 `data/index/v_<ts>.tmp/`，通过 `os.link()` 硬链接（文件系统不支持时自动降级为 `shutil.copy2()` 拷贝）复用当前活跃版本未变更的倒排、位置、通配、自动补齐与句向量文件，仅全新生成包含最新热度分值的 `doc_stats.bin` 与更新版本号/热度基准的 `manifest.json`；
  4. 关闭全部文件句柄并校验完整后，原子重命名为 `v_<ts>/` 并经 `os.replace()` 原子替换 `CURRENT`；记录 `ingestion_runs`（`run_type='reindex'`，`notes` 注明热度重算快照刷新，**不覆盖最近采集记录**）；
  5. 若指定 `--notify-server`（仅限本机回环地址），调用 `POST /api/v1/admin/reload-index` 触发在线服务原子热重载至新快照。
- **退出码**：`0` 成功；`1` 执行失败（不破坏当前在线索引 `CURRENT`）；`2` 互斥锁冲突跳过。

---

### 5. `ir serve`（启动 Web 服务）

```bash
uv run ir serve [--host 127.0.0.1] [--port 8000] [--enable-scheduler] [--update-interval-hours 6]
```

- **行为**：
  - 启动时自动清理遗留 `data/index/*.tmp/`，加载 `data/index/CURRENT` 只读索引快照与 `data/models/fastembed/` 本地离线模型；
  - 启动 FastAPI + Uvicorn 托管百度风格前端静态页与 `/api/v1/*` 接口；
  - 可选开启 `--enable-scheduler`，周期性触发 `incremental` 增量更新（通过同一排他文件锁防并发撞车）并在完成后原子切换内存快照。

---

### 6. `ir stats`（语料、索引与运行历史统计）

```bash
uv run ir stats [--json] [--recent-runs 10]
```

- **标准输出字段（`--json` 模式）**：
  - `total_articles`、`social_articles`、`active_site_count`、`site_counts`（各站篇数与熔断/运行状态）
  - `acceptance`（`meets_min_sites`、`meets_min_articles`、`meets_time_valid_rate`、`all_passed`）
  - `completeness`（标题/正文/来源/链接完整率、原始发布时间有效率）
  - `hotness_baseline`（`mode`、`baseline_at`、`window_days`、`updated_at`）
  - `index`（`active_version`、`vocab_size`、`disk_bytes`、`compression_ratio`）
  - `last_crawl_run`、`recent_runs`（最近不少于 10 条历史记录，清晰区分 `full_crawl` / `incremental` / `reindex`）

---

### 7. `ir eval`（课程第 10 讲量化自测与问答评测）

```bash
# 步骤 1：在 >30,000 篇真实语料上导出 30+ 组查询的 Top-10 池化人工标注模板
uv run ir eval --export-pool data/eval/pool_to_label.json [--queries data/eval/queries.json]

# 步骤 2：基于人工标注固化的 qrels.json 运行完整检索质量与 P50/P95 延迟压测
uv run ir eval --queries data/eval/queries.json --qrels data/eval/qrels.json --output data/eval/report.md [--include-qa --qa-samples 20]

# 步骤 3：完成 qa_samples.json 人工核验后，不重跑评测直接重生报告（保留核验结论）
uv run ir eval --regenerate-report [--output data/eval/report.md]
```

- **行为**：
  - 校验评测集覆盖关键词、通配符、语义三类各不少于 10 组（总计 `≥ 30` 组）；
  - 按服务端完整处理耗时口径（含动态摘要与相关搜索）压测关键词（对比 BM25F 与 VSM）、通配符、语义、三维度排序切换、相似新闻与自动补齐的 `P50 / P95` 延迟；
  - 计算 `Precision@5`（目标 `≥ 80%`）、`MAP`、`NDCG@10`、`MRR`；
  - 当开启 `--include-qa` 时，抽样 20 篇真实新闻均衡生成事实查询、要点归纳与未提及拒答三类问题，记录流式首字耗时（TTFT `≤ 3s`）与总耗时（`≤ 10s`），输出供人工核对的评测表与 Markdown 总结报告；
  - 当开启 `--regenerate-report` 时，读取已留存的 `benchmark_result.json` 与含人工核验结论的 `qa_samples.json` 重新生成报告，并在报告中汇总事实性问题准确率与未提及问题拒答率（目标均 `≥ 90%`）。
