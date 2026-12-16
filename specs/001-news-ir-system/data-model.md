# 数据模型与索引存储设计：中文新闻信息检索系统

**Feature Branch**: `001-news-ir-system`  
**Date**: 2026-12-03  
**Spec**: [spec.md](./spec.md) | **Research**: [research.md](./research.md)

本文档定义系统全部持久化数据表（SQLite）、本地离线数据目录布局、自研信息检索索引文件格式以及运行时统一业务模型，确保：
- 完整支撑不少于 4 个（默认 5 个：中新网、澎湃新闻、新浪新闻、央视网、网易新闻）公开中文新闻站点、去重后严格超过 30,000 篇有效新闻与 24 小时内增量更新；
- 严禁存储或使用原站热榜排名，支持可选存储原站原始基础互动指标（缺项平滑降级）并持久化五维自主热度分项；
- 支持并发互斥锁、中断断点续建、半成品索引自动清理与离线模型随目录打包；
- 统一检索结果、扩展筛选与参考文档集合结构，确保基础版行为与契约严格一致并为后续 Metaso 多篇综合问答预留零破坏扩展边界。

---

## 一、SQLite 关系型数据存储（`data/news.db`，WAL 模式）

SQLite 作为权威元数据与正文存储库，开启 `PRAGMA journal_mode=WAL;`、`PRAGMA synchronous=NORMAL;` 与 `PRAGMA busy_timeout=5000;`，确保后台增量写入期间在线检索读取无阻塞；所有本地交互计数更新均采用非阻塞容错写策略，不因短暂写锁影响页面阅读或问答。

### 1.1 `articles`（新闻文档主表）

| 字段名 | 类型 | 约束 | 说明 |
|-------|------|------|------|
| `doc_id` | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 系统内部单调递增文档编号（同时作为倒排索引、向量矩阵与排序决胜的唯一 `doc_id`） |
| `url` | `TEXT` | `NOT NULL` | 原始新闻网页链接（详情页与结果页均新标签页打开） |
| `url_canonical` | `TEXT` | `NOT NULL UNIQUE` | 规范化 URL（去追踪 query、统一协议与尾斜杠），一级精确去重键 |
| `source_id` | `TEXT` | `NOT NULL` | 站点编码：`chinanews` \| `thepaper` \| `sina` \| `cctv` \| `netease` |
| `source_name` | `TEXT` | `NOT NULL` | 站点中文名：`中新网` \| `澎湃新闻` \| `新浪新闻` \| `央视网` \| `网易新闻` |
| `title` | `TEXT` | `NOT NULL` | 清洗后的纯文本新闻标题（非空，长度 `4–200` 字符） |
| `body` | `TEXT` | `NOT NULL` | 清洗后的纯文本新闻正文（非空，去除广告与 HTML 标签，长度 `≥ 50` 字符） |
| `category` | `TEXT` | `NOT NULL DEFAULT '综合'` | 归一化频道分类：`社会`、`国内`、`国际`、`财经`、`科技`、`文娱`、`体育`、`综合` |
| `raw_channel` | `TEXT` | `NULL` | 原站原始栏目名称（用于频道映射与分类审计） |
| `is_social` | `INTEGER` | `NOT NULL DEFAULT 0` | 是否属于社会新闻（`1` 是 / `0` 否；仅限原站社会/民生/法治/城事等社会类频道直通判定，不对综合/要闻频道做分类补充） |
| `published_at` | `TEXT` | `NOT NULL` | 标准化发布时间（`UTC+8` ISO-8601，如 `2026-12-03T14:20:00+08:00`） |
| `published_ts` | `INTEGER` | `NOT NULL` | 发布时间对应 Unix 秒级时间戳（用于时间排序、日期过滤与新鲜度衰减） |
| `published_at_estimated` | `INTEGER` | `NOT NULL DEFAULT 0` | 是否为采集时间兜底（`0` 原始网页解析成功 / `1` 采集时间兜底；`1` 时新鲜度降权 `0.3` 倍且禁止进首页热点榜） |
| `crawled_at` | `TEXT` | `NOT NULL` | 本系统采集入库时间（`UTC+8` ISO-8601） |
| `crawled_ts` | `INTEGER` | `NOT NULL` | 采集入库 Unix 秒级时间戳（用于近 30 天同站 SimHash 滚动去重窗口） |
| `content_simhash` | `INTEGER` | `NOT NULL` | 64 位有符号整数 SimHash 指纹，用于同站点近 30 天近似去重 |
| `raw_views` | `INTEGER` | `NULL` | 可选：原站公开浏览量/阅读量（无公开数据或接口失败时为 `NULL`，绝不存储原站热榜排名） |
| `raw_comments` | `INTEGER` | `NULL` | 可选：原站公开评论/跟帖数（允许为 `NULL`） |
| `raw_likes` | `INTEGER` | `NULL` | 可选：原站公开点赞/推荐数（允许为 `NULL`） |
| `raw_shares` | `INTEGER` | `NULL` | 可选：原站公开转发/分享数（允许为 `NULL`） |
| `title_len` | `INTEGER` | `NOT NULL` | 过滤停用词后标题有效词项数（供 BM25F 域长度归一化） |
| `body_len` | `INTEGER` | `NOT NULL` | 过滤停用词后正文有效词项数（供 BM25F 域长度归一化） |
| `cluster_id` | `INTEGER` | `NULL` | 所属热点事件簇编号（单遍增量聚类赋值） |
| `hotness_score` | `REAL` | `NOT NULL DEFAULT 0.0` | **五维自主综合热度得分**（`0.0–100.0`） |
| `hotness_cross_score` | `REAL` | `NOT NULL DEFAULT 0.0` | 热度分项 1：跨源事件覆盖度（`0.0–1.0`） |
| `hotness_fresh_score` | `REAL` | `NOT NULL DEFAULT 0.0` | 热度分项 2：时间新鲜度衰减得分（`0.0–1.0`，估算时间已乘 `0.3`） |
| `hotness_burst_score` | `REAL` | `NOT NULL DEFAULT 0.0` | 热度分项 3：标题核心词突发度（`0.0–1.0`） |
| `hotness_raw_score` | `REAL` | `NULL` | 热度分项 4：分站对数归一化原站基础互动分（`0.0–1.0`，无互动数据时为 `NULL` 并自动重分配权重） |
| `hotness_local_score` | `REAL` | `NOT NULL DEFAULT 0.0` | 热度分项 5：本系统本地交互热度（`0.0–1.0`） |
| `local_clicks` | `INTEGER` | `NOT NULL DEFAULT 0` | 本系统内用户点击详情次数（非阻塞容错累加，下次热度重算/增量更新生效） |
| `local_qa_count` | `INTEGER` | `NOT NULL DEFAULT 0` | 本系统内用户向该新闻发起问答次数（非阻塞容错累加） |
| `indexed_version` | `TEXT` | `NULL` | 已纳入的最新索引版本号（`NULL` 表示待增量构建或崩溃后待续建） |

**核心索引约束**：
- `UNIQUE INDEX idx_articles_url_canonical ON articles(url_canonical)`
- `INDEX idx_articles_source_ts ON articles(source_id, published_ts DESC)`
- `INDEX idx_articles_source_crawled ON articles(source_id, crawled_ts DESC)`（加速近 30 天同站 SimHash 检索）
- `INDEX idx_articles_social_hot ON articles(is_social, published_at_estimated, hotness_score DESC, published_ts DESC)`
- `INDEX idx_articles_published_ts ON articles(published_ts DESC)`
- `INDEX idx_articles_unindexed ON articles(indexed_version) WHERE indexed_version IS NULL`（加速崩溃断点续建扫描）

**入库校验与去重规则**：
1. `title.strip()` 长度必须在 `[4, 200]` 字符范围内；
2. `body.strip()` 长度必须 `≥ 50` 字符，且汉字占比 `≥ 30%`（拦截空白页、乱码页、广告跳转页与错误页）；
3. 全库 `url_canonical` 精确去重；同站点 `source_id` 下近 **30 天**（`crawled_ts >= now - 30*86400`）存在汉明距离 `≤ 3` 的 `content_simhash` 时判为同站近似重复并跳过；**明确保留不同站点对同一事件或通稿的独立报道**；
4. 原始发布时间解析失败或超出合理区间（早于 `2015-01-01` 或晚于当前时间 + 1 天）时，以 `crawled_at` 兜底并置 `published_at_estimated = 1`；
5. 原站互动计数若为负数或解析异常则置 `NULL`，严禁因互动接口失败阻塞正文入库。

---

### 1.2 `event_clusters`（近期热点事件簇表）

记录当前有效时间窗口（默认 7 天，不足 20 条社会热点时放宽至 30 天）内通过单遍增量聚类形成的事件簇，驱动跨源覆盖度计算与首页热点事件去重展示。

| 字段名 | 类型 | 约束 | 说明 |
|-------|------|------|------|
| `cluster_id` | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 事件簇唯一编号 |
| `rep_doc_id` | `INTEGER` | `NOT NULL` | 簇内代表性新闻 `doc_id`（优先选择原始发布时间有效、标题规范、热度高且内容完整的新闻） |
| `is_social` | `INTEGER` | `NOT NULL DEFAULT 0` | 是否为社会新闻事件簇（排除 `published_at_estimated = 1` 作为首页代表） |
| `doc_count` | `INTEGER` | `NOT NULL` | 簇内有效新闻篇数 |
| `source_count` | `INTEGER` | `NOT NULL` | 簇内覆盖的不同新闻网站数量（1–5） |
| `sources_json` | `TEXT` | `NOT NULL` | 覆盖站点的中文名称 JSON 数组（如 `["中新网","澎湃新闻","新浪新闻"]`） |
| `hotness_score` | `REAL` | `NOT NULL` | 事件簇综合热度得分（`0.0–100.0`） |
| `first_published_ts` | `INTEGER` | `NOT NULL` | 簇内最早新闻发布时间戳 |
| `latest_published_ts` | `INTEGER` | `NOT NULL` | 簇内最新新闻发布时间戳 |
| `updated_at` | `TEXT` | `NOT NULL` | 聚类与热度最近计算时间 |

---

### 1.3 `system_meta`（轻量运行元状态键值表）

保存跨重启与离线演示必需的轻量系统状态，避免重复全表扫描：
- `hotness_time_baseline_mode`：`realtime`（联网实时回溯）| `corpus_latest`（距库内最新有效新闻 > 48 小时自动切换的离线保活基准）
- `hotness_time_baseline_at`：当前热点基准时间（`UTC+8` ISO-8601）
- `hotness_window_days`：当前热点统计窗口天数（`7` 或 `30`）
- `hotness_updated_at`：最近一次热度重算完成时间（供前端提示本地交互刷新时机）

| 字段名 | 类型 | 约束 | 说明 |
|-------|------|------|------|
| `meta_key` | `TEXT` | `PRIMARY KEY` | 状态键名 |
| `meta_value` | `TEXT` | `NOT NULL` | 状态值 |
| `updated_at` | `TEXT` | `NOT NULL` | 更新时间（ISO-8601） |

---

### 1.4 `news_sources`（站点配置与采集熔断状态表）

| 字段名 | 类型 | 约束 | 说明 |
|-------|------|------|------|
| `source_id` | `TEXT` | `PRIMARY KEY` | 站点编码（`chinanews` / `thepaper` / `sina` / `cctv` / `netease`） |
| `source_name` | `TEXT` | `NOT NULL` | 站点中文名 |
| `base_url` | `TEXT` | `NOT NULL` | 站点主域名 |
| `enabled` | `INTEGER` | `NOT NULL DEFAULT 1` | 是否启用采集 |
| `article_count` | `INTEGER` | `NOT NULL DEFAULT 0` | 当前累计有效收录篇数 |
| `last_crawled_at` | `TEXT` | `NULL` | 最近一次采集时间 |
| `last_published_ts` | `INTEGER` | `NULL` | 最近收录的最新有效新闻发布时间戳（增量水位参考） |
| `last_status` | `TEXT` | `NOT NULL DEFAULT 'idle'` | 最近一次运行状态：`idle` \| `ok` \| `partial` \| `circuit_open` \| `failed` |
| `consecutive_failures` | `INTEGER` | `NOT NULL DEFAULT 0` | 最近一轮连续失败计数（达 20 触发单站熔断） |
| `last_error` | `TEXT` | `NULL` | 最近一次错误或熔断摘要 |

---

### 1.5 `ingestion_runs`（全量/增量采集与索引更新历史表）

对应 FR-027 与 SC-002，持久化历史任务记录（状态页展示最近不少于 10 条），清晰区分三类任务，防止仅重建索引覆盖最近一次采集统计。

| 字段名 | 类型 | 约束 | 说明 |
|-------|------|------|------|
| `run_id` | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 任务运行编号 |
| `run_type` | `TEXT` | `NOT NULL` | 任务类型：`full_crawl`（全量采集）\| `incremental`（日内增量更新）\| `reindex`（仅索引重建或独立热度重算快照刷新，均不覆盖最近采集记录） |
| `status` | `TEXT` | `NOT NULL` | 状态：`running` \| `completed` \| `partial` \| `failed` \| `skipped_locked` |
| `started_at` | `TEXT` | `NOT NULL` | 开始时间（ISO-8601） |
| `finished_at` | `TEXT` | `NULL` | 结束时间（ISO-8601） |
| `duration_sec` | `REAL` | `NULL` | 总耗时（秒） |
| `fetched_count` | `INTEGER` | `NOT NULL DEFAULT 0` | 抓取尝试总网页数 |
| `inserted_count` | `INTEGER` | `NOT NULL DEFAULT 0` | 净新增有效新闻篇数 |
| `duplicate_count` | `INTEGER` | `NOT NULL DEFAULT 0` | 两级去重跳过篇数 |
| `failed_count` | `INTEGER` | `NOT NULL DEFAULT 0` | 请求/解析失败篇数 |
| `site_breakdown_json` | `TEXT` | `NOT NULL DEFAULT '{}'` | 各站点新增/去重/失败/熔断明细 JSON |
| `index_version` | `TEXT` | `NULL` | 本次任务产出的索引版本号 |
| `notes` | `TEXT` | `NULL` | 补充说明（如熔断站点列表、续建篇数或错误摘要） |

---

### 1.6 `query_logs`（有效检索热词统计表）

仅收录命中结果数 `> 0` 的规范化查询文本，随索引刷新并入自动补齐前缀树（Trie），并辅以进程内轻量内存热词表实时加权。

| 字段名 | 类型 | 约束 | 说明 |
|-------|------|------|------|
| `query_norm` | `TEXT` | `PRIMARY KEY` | 归一化后的查询文本 |
| `hit_count` | `INTEGER` | `NOT NULL DEFAULT 1` | 累计有效检索次数 |
| `last_result_count` | `INTEGER` | `NOT NULL DEFAULT 0` | 最近一次命中新闻数（严格 `> 0` 才写入） |
| `last_queried_at` | `TEXT` | `NOT NULL` | 最近检索时间（ISO-8601） |

---

### 1.7 `qa_sessions` 与 `qa_messages`（大模型问答会话表，面向多篇扩展）

遵循 FR-021 与 FR-025，会话统一绑定 `reference_doc_ids_json`（参考文档 ID 列表）：当前单篇问答存 `[doc_id]`、`mode='single'`；未来 Metaso 综合搜索存 `[doc_id1, doc_id2, ...]`、`mode='multi_rag'`。单会话上下文查询与发送统一保留最近 **8 轮有效对话**（16 条消息），并严格遵循以下两条持久化与权威性约束：
1. **权威历史优先级**：请求提供已有 `session_id` 时，服务端必须以 `qa_messages` 持久化历史作为唯一权威上下文（忽略客户端传入的 `history` 字段，并校验 `reference_doc_ids` 与 `mode` 一致）；仅当未提供 `session_id` 时，创建新会话并回退采用客户端传入的 `history`（自动截取最近 8 轮）；
2. **未完成轮次不入库**：仅当模型完整生成并正常结束当前轮次后，才以单事务将 `(user, assistant)` 两条记录写入 `qa_messages`；用户点击“停止生成”、中途断连或上游模型报错/超时的未完成轮次绝不写入，不纳入后续 8 轮上下文。

| 表名 | 核心字段 | 说明 |
|-----|---------|------|
| `qa_sessions` | `session_id (TEXT PK)`, `mode (TEXT: 'single' \| 'multi_rag')`, `reference_doc_ids_json (TEXT)`, `created_at (TEXT)`, `updated_at (TEXT)` | 绑定参考新闻集合的问答会话 |
| `qa_messages` | `msg_id (INTEGER PK)`, `session_id (TEXT FK)`, `role ('user' \| 'assistant')`, `content (TEXT)`, `citations_json (TEXT NULL)`, `created_at (TEXT)` | 记录每轮问答内容与引用来源序号（单篇为 `[1]` 或空，多篇为 `[1, 2, ...]`） |

---

## 二、本地数据目录与自研索引文件结构（`data/`）

整个 `data/` 目录纳入 `.gitignore`（不提交到 Git 仓库），同时作为课程“能够支持运行的全部语料”与离线开箱演示包整体打包交付：

```text
data/
├── news.db                      # SQLite 主数据库（WAL 模式）
├── .ingestion.lock              # 跨平台排他文件锁（filelock，原生支持 Linux/macOS/Windows）
├── .ingestion.lock.meta.json    # 当前持锁任务元数据（PID/任务类型/启动时间，供 Windows 安全读取冲突信息）
├── models/
│   └── fastembed/               # 本地开源模型 BAAI/bge-small-zh-v1.5 离线缓存（断网开箱即用）
├── index/
│   ├── CURRENT                  # 纯文本活跃版本号指针文件（经 CURRENT.tmp + os.replace 原子切换，免符号链接）
│   └── v_<timestamp>/           # 不可变版本化索引目录（构建期使用 v_<ts>.tmp/ 关闭句柄后原子改名）
└── eval/
    ├── queries.json             # 30+ 组评测查询（关键词/通配符/语义各 >= 10 组）
    ├── qrels.json               # Top-10 池化人工标注基准（可复现评测）
    ├── qa_samples.json          # 20 篇单篇大模型问答抽样评测与人工核对表
    └── report.md                # 自动生成的量化自测报告
```

### 2.1 自研索引版本目录清单（`data/index/v_<timestamp>/`）

| 文件名 | 对应课程讲义 | 存储结构与格式说明 | 3.5 万篇预估体积 |
|-------|------------|-------------------|-----------------|
| `manifest.json` | 第 4、5、9 讲 | 版本号、文档总数 $N$、最大 `doc_id`、`avgdl_title`、`avgdl_body`、词典大小 $V$、压缩前/后倒排字节数、压缩比、索引目录总磁盘体积、语义相似度阈值、热点时间基准 | ~3 KB |
| `doc_stats.bin` | 第 6、9 讲 | 定长紧凑二进制表：存储 `(doc_id, source_idx, category_idx, is_social, published_at_estimated, title_len, body_len, vsm_norm, published_ts, hotness_score)`，支持 $O(1)$ 内存读取、二级决胜排序与轻量预留筛选 | ~2 MB |
| `lexicon.bin` + `lexicon_terms.txt` | 第 2、3、4 讲 | 排序词项词典：每个词项记录 `(term_id, df, posting_offset, posting_byte_len, pos_offset, pos_byte_len, champion_offset, champion_len)` | ~6 MB |
| `postings.vb` | 第 2、4、5 讲 | **Gap + VB 压缩倒排记录表**：按 `doc_id` 升序存储 `(doc_id_gap, title_tf, body_tf)`，每 $\lfloor\sqrt{L}\rfloor$ 条写入跳表检查点 `(target_doc_id, byte_offset)` | ~25 MB |
| `positions.vb` | 第 2、5 讲 | **位置倒排表（按需 `seek` 读取）**：VB 压缩存储 `(doc_id_gap, pos_count, pos_gap_1, ...)`，支撑双引号短语位置检查与高亮定位 | ~40 MB |
| `champions.bin` | 第 9 讲 | **胜者表（Champion Lists）**：高频词（`df > 500`）预存按单项 BM25F 权降序排列的 Top-500 `doc_id` | ~3.5 MB |
| `permuterm.bin` | 第 3 讲 | **轮排索引（Permuterm Index）**：字典序排列的 `(rotated_str, term_id)` 列表，单 `*` 通配符 $O(\log M)$ 二分查找 | ~28 MB |
| `bigram_index.bin` | 第 3 讲 | **2-gram 词典倒排索引**：每个 2-gram（含边界 `$`）映射到有序 `term_id` 列表，支撑 `?`/多 `*` 通配符与拼写建议 | ~14 MB |
| `suggest_trie.bin` | 第 3 讲 | **自动补齐前缀词表/Trie**：由语料高频词、高频标题短语与有效历史查询构建，冷启动即可 `< 20 ms` 返回 Top-10 | ~3.5 MB |
| `phrase_vectors.npy` + `phrase_terms.json` | 第 7、10 讲 | 语料高频核心短语及其 512 维归一化句向量（约 3,000–5,000 条），用于相关搜索“语义近邻词”一级兜底 | ~8 MB |
| `embeddings.npy` + `embed_doc_ids.npy` | 第 7 讲 | 全库文档归一化 `float32` 句向量矩阵 `(N, 512)`（`BAAI/bge-small-zh-v1.5`）与 `doc_id` 映射，统一支撑语义检索、相似新闻与单遍事件聚类 | ~71 MB |

> **磁盘与内存预算（35,000 篇规模）**：`data/` 全目录（含 SQLite、自研索引与 90 MB 本地 BGE 模型）总计约 `380–480 MB`，极易完整打包提交；Web 服务常驻内存约 `400–550 MB`。

---

## 三、统一运行时业务模型（Pydantic Schemas）

为满足 FR-010、FR-015、FR-016、FR-023 ~ FR-027，前后端与核心服务统一复用以下模型：

1. **`SearchFilters`（四维组合筛选条件，后端轻量真实生效）**：
   - `sources: list[str] | None = None`（来源站点编码列表）
   - `date_from: str | None = None` / `date_to: str | None = None`（发布日期区间 `YYYY-MM-DD`，按**东八区 `UTC+8` 包含起止当日全天的闭区间** `[date_from 00:00:00+08:00, date_to 23:59:59+08:00]` 过滤；格式非法或 `date_from > date_to` 时返回 `400` 明确参数错误）
   - `category: str | None = None`（归一化频道名）
   - `social_only: bool = False`（仅看社会新闻，`is_social == True`）
2. **`SearchResultItem`（全模式与相似新闻统一新闻条目）**：
   - `doc_id: int`
   - `title: str`（纯文本标题）
   - `title_highlight: str`（经严格 HTML 转义后注入 `<mark>` 的安全高亮标题）
   - `snippet: str`（120–180 字、经严格 HTML 转义后注入 `<mark>` 的安全动态摘要）
   - `source_id: str`、`source_name: str`
   - `category: str`、`is_social: bool`
   - `published_at: str`、`published_at_estimated: bool`（为 `true` 时前端标注“采集时间”）
   - `hotness_score: float`（0–100 五维自主热度）
   - `relevance_score: float`（相关度或语义/综合相似度得分）
   - `url: str`
   - `cluster_source_count: int`（所属事件簇覆盖站点数，1–5）
   - `matched_terms: list[str]`（命中的具体词项或跨分词边界匹配子串）
3. **`HotnessBreakdown`（五维自主热度解释）**：
   - `cross_source: float`（0–1）
   - `freshness: float`（0–1，兜底时间已含 `0.3x` 降权）
   - `burstiness: float`（0–1）
   - `raw_interaction: float | None`（0–1，缺失时为 `null`）
   - `local_interaction: float`（0–1）
   - `raw_interaction_applied: bool`（指示原站基础互动是否参与计分，否则已按比例重分配权重）
   - `local_refresh_note: str`（说明本地点击与问答计分在下次热度重算或增量更新时刷新生效）
4. **`ReferenceDocument`（统一大模型问答参考文档）**：
   - `ref_index: int`（引用序号，从 1 开始）
   - `doc_id: int`、`title: str`、`source_name: str`、`published_at: str`、`url: str`、`body: str`

---

## 四、核心状态转换与容错流程

### 4.1 新闻文档生命周期与崩溃断点续建

```text
[定向抓取] -> [抽取与清洗 (+ 可选异步互动补全，失败降级为空)]
           -> (标题/正文/汉字占比不合格) -> [丢弃并计数 failed]
           -> (全库 URL 重复 或 同站近 30 天 SimHash 汉明距离 <= 3) -> [跳过并计数 duplicate]
           -> (通过校验) -> [写入 SQLite articles (indexed_version = NULL)]
                        -> [若后续建索引崩溃，重启后自动扫描 indexed_version IS NULL 续建]
                        -> [增量向量编码 + BSBI/主辅倒排合并 -> data/index/v_<ts>.tmp/]
                        -> [单遍事件聚类 + 五维热度重算 (双时间基准)]
                        -> [原子重命名 v_<ts>/ + 切换 CURRENT + 标记 indexed_version = v_<ts>]
                        -> [通知本机回环热重载 -> 在线可检索]
```

### 4.2 跨平台并发互斥锁、不可变版本切换与独立热度重算同步

```text
[触发 crawl / update / build-index / recompute-hotness]
  --> [尝试获取跨平台排他锁 data/.ingestion.lock (filelock, timeout=0)]
      -- 已被占用 --> [读取 .ingestion.lock.meta.json，记录 skipped_locked 并提示当前运行任务，退出码 2]
      -- 获取成功 --> [写入 .ingestion.lock.meta.json；自动清理遗留的 data/index/*.tmp/ 半成品目录]
                  --> [在线 Web 服务持续只读使用 Snapshot V_k (100% 可用，严禁原地修改 V_k)]
                  --> [分支 A (update / build-index): 采集入库 SQLite (WAL) -> 在 v_{k+1}.tmp/ 构建完整索引与向量]
                  --> [分支 B (recompute-hotness): 重算聚类与五维热度写入 SQLite -> 在 v_{k+1}.tmp/ 经 os.link 硬链接
                       (不支持时降级 shutil.copy2) 复用 V_k 未变更的索引与向量文件，仅全新生成 doc_stats.bin 与 manifest.json]
                  --> [校验 manifest 与向量维度，关闭 v_{k+1}.tmp/ 内全部文件句柄]
                  --> [原子重命名 v_{k+1}.tmp/ -> v_{k+1}/，经 CURRENT.tmp + os.replace() 原子替换 CURRENT]
                  --> [仅通过本机回环 127.0.0.1 调用 POST /api/v1/admin/reload-index]
                  --> [Web 进程加载校验 V_{k+1} 后单次引用替换 app.state.engine = V_{k+1}]
                  --> [最佳努力清理超过保留份数的陈旧历史版本目录（忽略 Windows 占用异常）]
                  --> [删除 .ingestion.lock.meta.json 并释放排他锁；旧请求安全完成 V_k 读取后自然回收]
```
