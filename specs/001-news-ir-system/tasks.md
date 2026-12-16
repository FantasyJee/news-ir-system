---

description: "中文新闻信息检索系统实施任务清单"
---

# 任务清单（Tasks）：中文新闻信息检索系统

**Input**: 设计文档来自 `/specs/001-news-ir-system/`  
**Prerequisites**: [plan.md](./plan.md)（架构与目录规划）、[spec.md](./spec.md)（用户故事与功能需求）、[research.md](./research.md)（技术调研与公式决策）、[data-model.md](./data-model.md)（SQLite 表结构、自研索引格式与统一业务模型）、[contracts/http-api.yaml](./contracts/http-api.yaml)（HTTP/SSE 接口契约）、[contracts/cli.md](./contracts/cli.md)（CLI 命令契约）、[quickstart.md](./quickstart.md)（端到端验收指南）

**Tests**: 依据项目宪章原则 V（务实测试）与 [plan.md](./plan.md)，各用户故事均包含覆盖核心信息检索逻辑与接口契约的单元测试及集成测试任务，并在最终阶段包含覆盖 8 项必选功能的端到端冒烟测试。

**Organization**: 任务按用户故事（US1–US6）组织，确保每个故事可独立实现、独立验证并按 MVP 增量交付。

## Format: `[ID] [P?] [Story] Description`

- **[P]**: 可与同阶段无依赖任务并行执行（修改不同文件，无未完成前置依赖）
- **[Story]**: 任务所属用户故事编号（`[US1]`–`[US6]`；Setup、Foundational 与 Polish 阶段不加故事标签）
- 每项任务均包含明确的文件路径，并与 `data-model.md` 的实体字段定义保持显式对应

## Path Conventions

- 单仓库单进程 Python 项目：`pyproject.toml`、`src/ir/`、`tests/`、本地运行数据目录 `data/`（已忽略不入 Git）
- 轻量原生前端静态资源由 FastAPI 直接托管于 `src/ir/web/static/`

---

## Phase 1: Setup（共享基础与项目初始化）

**Purpose**: 初始化 Python 3.14 / `uv` 项目依赖、忽略规则、环境配置模板、包结构与基础词表

- [X] T001 配置 `Python >= 3.14` 依赖（`httpx`、`beautifulsoup4`、`lxml`、`trafilatura`、`jieba3`、`numpy`、`fastembed`、`fastapi`、`uvicorn`、`pydantic`、`pydantic-settings`、`python-dotenv`、`typer`、`filelock`、`openai` 及开发依赖 `pytest`、`pytest-asyncio`）与 CLI 入口 `ir = "ir.cli:app"` 并执行 `uv sync` 更新锁文件，修改 `pyproject.toml` 与 `uv.lock`
- [X] T002 [P] 更新版本控制忽略规则（忽略 `data/`、`.env`、`.venv`、临时文件与测试缓存），修改 `.gitignore`
- [X] T003 [P] 创建环境变量配置模板（包含 `IR_DATA_DIR`、`HF_ENDPOINT`、`EMBEDDING_MODEL`、`SEMANTIC_MIN_SCORE`、`SIMILAR_MIN_SCORE`、`LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL`、`ENABLE_MULTI_DOC_QA`），新建 `.env.example`
- [X] T004 [P] 创建项目子包目录与初始化文件（`storage`、`crawler`、`crawler/sites`、`text`、`index`、`semantic`、`hotness`、`search`、`qa`、`web`、`eval` 及 `tests/unit`、`tests/integration`），更新 `src/ir/__init__.py`
- [X] T005 [P] 创建精简中文新闻停用词表（去除高频无实义虚词，供建索引与常规关键词检索共用），新建 `src/ir/text/stopwords.txt`

---

## Phase 2: Foundational（阻塞性核心基础设施）

**Purpose**: 所有用户故事依赖的共享配置、统一数据模型、SQLite 存储与跨平台互斥锁、中文文本预处理与频道直通规则、Web/CLI 基础骨架

**⚠️ CRITICAL**: 必须完成本阶段全部任务后，方可开始任何用户故事阶段的实现

- [X] T006 实现基于 `pydantic-settings` 的集中配置管理（支持 `.env` 加载、`pathlib.Path` 跨平台路径、离线模型目录 `data/models/fastembed/`、索引版本目录、爬取限速与熔断默认值、语义/相似阈值、大模型超时与 `ENABLE_MULTI_DOC_QA` 开关），新建 `src/ir/config.py`
- [X] T007 [P] 实现统一运行时业务与接口 Schema 模型，遵循 `data-model.md` 定义 `SearchFilters`（`SearchFilters.sources`、`SearchFilters.date_from`、`SearchFilters.date_to`、`SearchFilters.category`、`SearchFilters.social_only`）、`SearchResultItem`（`SearchResultItem.doc_id`、`SearchResultItem.title`、`SearchResultItem.title_highlight`、`SearchResultItem.snippet`、`SearchResultItem.source_id`、`SearchResultItem.source_name`、`SearchResultItem.category`、`SearchResultItem.is_social`、`SearchResultItem.published_at`、`SearchResultItem.published_at_estimated`、`SearchResultItem.hotness_score`、`SearchResultItem.relevance_score`、`SearchResultItem.url`、`SearchResultItem.cluster_source_count`、`SearchResultItem.matched_terms`）、`HotnessBreakdown`（`HotnessBreakdown.cross_source`、`HotnessBreakdown.freshness`、`HotnessBreakdown.burstiness`、`HotnessBreakdown.raw_interaction`、`HotnessBreakdown.local_interaction`、`HotnessBreakdown.raw_interaction_applied`、`HotnessBreakdown.local_refresh_note`）、`ReferenceDocument`（`ReferenceDocument.ref_index`、`ReferenceDocument.doc_id`、`ReferenceDocument.title`、`ReferenceDocument.source_name`、`ReferenceDocument.published_at`、`ReferenceDocument.url`、`ReferenceDocument.body`）及 `contracts/http-api.yaml` 中的其余请求与响应模型，新建 `src/ir/models.py`
- [X] T008 [P] 实现 SQLite（WAL 模式）连接管理、建表初始化、核心索引创建与非阻塞容错写封装，遵循 `data-model.md` 声明全部表字段与约束：`articles`（`articles.doc_id`、`articles.url`、`articles.url_canonical`、`articles.source_id`、`articles.source_name`、`articles.title`、`articles.body`、`articles.category`、`articles.raw_channel`、`articles.is_social`、`articles.published_at`、`articles.published_ts`、`articles.published_at_estimated`、`articles.crawled_at`、`articles.crawled_ts`、`articles.content_simhash`、`articles.raw_views`、`articles.raw_comments`、`articles.raw_likes`、`articles.raw_shares`、`articles.title_len`、`articles.body_len`、`articles.cluster_id`、`articles.hotness_score`、`articles.hotness_cross_score`、`articles.hotness_fresh_score`、`articles.hotness_burst_score`、`articles.hotness_raw_score`、`articles.hotness_local_score`、`articles.local_clicks`、`articles.local_qa_count`、`articles.indexed_version`）、`event_clusters`（`event_clusters.cluster_id`、`event_clusters.rep_doc_id`、`event_clusters.is_social`、`event_clusters.doc_count`、`event_clusters.source_count`、`event_clusters.sources_json`、`event_clusters.hotness_score`、`event_clusters.first_published_ts`、`event_clusters.latest_published_ts`、`event_clusters.updated_at`）、`system_meta`（`system_meta.meta_key`、`system_meta.meta_value`、`system_meta.updated_at`）、`news_sources`（`news_sources.source_id`、`news_sources.source_name`、`news_sources.base_url`、`news_sources.enabled`、`news_sources.article_count`、`news_sources.last_crawled_at`、`news_sources.last_published_ts`、`news_sources.last_status`、`news_sources.consecutive_failures`、`news_sources.last_error`）、`ingestion_runs`（`ingestion_runs.run_id`、`ingestion_runs.run_type`、`ingestion_runs.status`、`ingestion_runs.started_at`、`ingestion_runs.finished_at`、`ingestion_runs.duration_sec`、`ingestion_runs.fetched_count`、`ingestion_runs.inserted_count`、`ingestion_runs.duplicate_count`、`ingestion_runs.failed_count`、`ingestion_runs.site_breakdown_json`、`ingestion_runs.index_version`、`ingestion_runs.notes`）、`query_logs`（`query_logs.query_norm`、`query_logs.hit_count`、`query_logs.last_result_count`、`query_logs.last_queried_at`）、`qa_sessions`（`qa_sessions.session_id`、`qa_sessions.mode`、`qa_sessions.reference_doc_ids_json`、`qa_sessions.created_at`、`qa_sessions.updated_at`）与 `qa_messages`（`qa_messages.msg_id`、`qa_messages.session_id`、`qa_messages.role`、`qa_messages.content`、`qa_messages.citations_json`、`qa_messages.created_at`），新建 `src/ir/storage/db.py`
- [X] T009 [P] 实现基于 `filelock` 的跨平台（Linux/macOS/Windows）排他文件锁（`data/.ingestion.lock`）与伴生持锁元数据文件（`data/.ingestion.lock.meta.json`），支持非阻塞抢锁、冲突进程安全读取持锁详情与释放时自动清理，新建 `src/ir/storage/lock.py`
- [X] T010 实现统一数据仓储层：封装文章写入与两级去重查询、未入索引文章断点续建扫描（遵循 `data-model.md` 中 `articles.indexed_version`）、事件簇与 `system_meta` 读写、默认 5 站种子初始化与状态更新（`news_sources`）、运行历史记录增查（按 `data-model.md` 中 `ingestion_runs.run_type` 区分最近采集与索引重建）、有效查询日志持久化（遵循 `data-model.md` 中 `query_logs.query_norm`、`query_logs.hit_count`、`query_logs.last_result_count`、`query_logs.last_queried_at`）、非阻塞容错本地点击/问答计数累加（遵循 `data-model.md` 中 `articles.local_clicks` 与 `articles.local_qa_count`）以及问答会话单事务持久化（遵循 `data-model.md` 中 `qa_sessions` 与 `qa_messages`），新建 `src/ir/storage/repository.py`
- [X] T011 [P] 实现中文文本预处理与分词分析器（NFKC 归一化、英文转小写、HTML 与控制字符清洗、`jieba3` 精确分词、停用词过滤以及标题/正文域词项位置提取，产出符合 `data-model.md` 定义的 `articles.title_len` 与 `articles.body_len`），新建 `src/ir/text/analyzer.py`
- [X] T012 [P] 实现原站频道归一化与社会新闻直通判定模块（遵循 `data-model.md` 中 `articles.raw_channel`、`articles.category` 与 `articles.is_social` 规则，仅限原站社会/民生/法治/城事等社会类频道直通标记社会新闻，不对综合/要闻频道做分类补充），新建 `src/ir/text/channel.py`
- [X] T013 [P] 实现 FastAPI 应用骨架、静态资源挂载、统一 `ErrorResponse` 异常处理器及 `/api/v1` 路由基础装配，新建 `src/ir/web/app.py` 与 `src/ir/web/routes.py`
- [X] T014 [P] 实现百度资讯搜索风格基础样式表（适配 `>= 1280×720` 无横向滚动、吸顶搜索栏、高亮与投影高可读样式）及前端统一 REST/SSE 请求封装（支持 `AbortController` 中止与错误码解析），新建 `src/ir/web/static/css/style.css` 与 `src/ir/web/static/js/api.js`
- [X] T015 实现 `uv run ir` Typer CLI 主入口骨架及 `serve` 子命令基础装配（遵循 `contracts/cli.md`），新建 `src/ir/cli.py`

**Checkpoint**: 基础设施就绪，可正式进入各用户故事实现阶段

---

## Phase 3: User Story 1 - 定向多站点新闻采集、抽取与一日内增量更新 (Priority: P1) 🎯 MVP

**Goal**: 实现 5 个公开中文新闻站点的礼貌限速定向采集、两级去重、课程自研倒排/位置/通配/前缀树与离线句向量索引构建、跨平台互斥与断点续建、不可变版本化增量更新、回环热重载及运行状态概览页。

**Independent Test**: 运行 `uv run ir crawl`、`uv run ir build-index`、`uv run ir update` 与 `uv run ir stats`，并在服务运行中访问 `http://127.0.0.1:8000/status.html`：验证覆盖 `≥ 4` 站（默认 5 站均衡）、去重有效总数 `> 30,000` 篇、字段完整率 `100%` 且原始发布时间有效率 `≥ 95%`，增量更新 24 小时内完成且在线检索 100% 不中断，并发任务触发排他锁退出码 `2`，非回环调用热重载返回 `403`。

### Implementation for User Story 1

- [X] T016 [P] [US1] 实现通用异步站点抓取基类与解析工具（基于 `httpx` 的礼貌限速：15s 超时、最多 2 次指数退避重试、单站并发 4、请求间隔 `>= 0.3s`、连续失败 20 次单站熔断；`beautifulsoup4`/`lxml` 解析与 `trafilatura` 正文兜底；独立 5s 短超时可选基础互动数补全且失败降级为空，严禁抓取原站热榜；遵循 `data-model.md` 中 `articles.url`、`articles.url_canonical`、`articles.title`、`articles.body`、`articles.published_at`、`articles.published_ts`、`articles.published_at_estimated`、`articles.crawled_at`、`articles.crawled_ts`、`articles.raw_views`、`articles.raw_comments`、`articles.raw_likes`、`articles.raw_shares` 的字段校验与兜底规则），新建 `src/ir/crawler/base.py`
- [X] T017 [P] [US1] 实现两级去重器（URL 规范化精确去重与 64 位 SimHash 同站滚动窗口近似去重，遵循 `data-model.md` 中 `articles.url_canonical`、`articles.source_id`、`articles.crawled_ts` 与 `articles.content_simhash` 的去重与跨站保留规则），新建 `src/ir/crawler/dedup.py`
- [X] T018 [P] [US1] 实现中新网（`chinanews`）定向采集与解析适配器（依赖 T016；按日期归档滚动列表与公开频道抓取，映射 `data-model.md` 中 `articles.source_id`、`articles.source_name` 与 `articles.raw_channel`），新建 `src/ir/crawler/sites/chinanews.py`
- [X] T019 [P] [US1] 实现澎湃新闻（`thepaper`）定向采集与解析适配器（依赖 T016；解析公开频道列表与 `__NEXT_DATA__`，尽力提取公开基础互动数，失败降级为空），新建 `src/ir/crawler/sites/thepaper.py`
- [X] T020 [P] [US1] 实现新浪新闻（`sina`）定向采集与解析适配器（依赖 T016；抓取公开滚动 JSON Feed 并追加独立短超时公开评论计数补全，失败降级为空），新建 `src/ir/crawler/sites/sina.py`
- [X] T021 [P] [US1] 实现央视网（`cctv`）定向采集与解析适配器（依赖 T016；抓取公开频道 JSON/JSONP 滚动列表并精准解析发布时间与正文），新建 `src/ir/crawler/sites/cctv.py`
- [X] T022 [P] [US1] 实现网易新闻（`netease`）定向采集与解析适配器（依赖 T016；抓取公开频道分页 JSON/JSONP 列表并尽力提取公开跟帖数，失败降级为空），新建 `src/ir/crawler/sites/netease.py`
- [X] T023 [US1] 实现 5 站并发全量/增量采集调度器（协调 T017–T022 执行均衡抓取、两级去重、单站熔断隔离与统计汇总，按 `data-model.md` 更新 `news_sources.article_count`、`news_sources.last_crawled_at`、`news_sources.last_published_ts`、`news_sources.last_status`、`news_sources.consecutive_failures`、`news_sources.last_error` 及 `ingestion_runs.run_type`、`ingestion_runs.status`、`ingestion_runs.started_at`、`ingestion_runs.finished_at`、`ingestion_runs.duration_sec`、`ingestion_runs.fetched_count`、`ingestion_runs.inserted_count`、`ingestion_runs.duplicate_count`、`ingestion_runs.failed_count`、`ingestion_runs.site_breakdown_json`、`ingestion_runs.index_version`、`ingestion_runs.notes`），新建 `src/ir/crawler/runner.py`
- [X] T024 [P] [US1] 实现 Gap 差值编码与 Variable-Byte（VB）变长字节编解码器（支持倒排 docID 与词项位置无损压缩及压缩前后字节数计量，对应课程第 5 讲），新建 `src/ir/index/compression.py`
- [X] T025 [US1] 实现带步长 $\lfloor\sqrt{L}\rfloor$ 跳表指针的倒排记录表与位置倒排表序列化、按需 `seek` 解码及跳表交/并/差集与位置相邻合并算法（依赖 T024，对应课程第 2 讲），新建 `src/ir/index/postings.py`
- [X] T026 [US1] 实现内存只读倒排索引视图、定长紧凑二进制 `doc_stats.bin` 读写器与胜者表（Champion Lists，`df > 500` Top-500）访问器（依赖 T025，严格对齐 `data-model.md` 第 2.1 节二进制格式），新建 `src/ir/index/inverted.py`
- [X] T027 [P] [US1] 实现轮排索引（Permuterm Index）与 2-gram 词典倒排索引的构建、二进制落盘与检索查询基础结构（对应课程第 3 讲，对齐 `data-model.md` 第 2.1 节），新建 `src/ir/index/wildcard.py`
- [X] T028 [P] [US1] 实现自动补齐内存前缀树（Trie）的索引构建与序列化（冷启动整合语料高频词、高频标题短语及 `query_logs` 有效历史查询，对齐 `data-model.md` 第 2.1 节），新建 `src/ir/index/trie.py`
- [X] T029 [P] [US1] 实现基于 `fastembed`（ONNX Runtime 纯 CPU）与 `BAAI/bge-small-zh-v1.5` 的本地离线句向量编码器（缓存目录固定绑定 `data/models/fastembed/`，输出 L2 归一化 512 维 `float32` 向量，支持批量编码与断网离线加载），新建 `src/ir/semantic/embedder.py`
- [X] T030 [P] [US1] 实现基于 NumPy 归一化矩阵的本地向量存储（支持 `embeddings.npy`、`embed_doc_ids.npy` 及高频短语向量 `phrase_vectors.npy`/`phrase_terms.json` 的落盘、增量 `vstack` 追加与精确余弦 Top-K 检索），新建 `src/ir/semantic/vector_store.py`
- [X] T031 [US1] 实现统一只读检索引擎快照 `SearchEngineSnapshot` 与线程安全内存原子切换管理器（依赖 T026–T030；读取并校验 `data/index/CURRENT` 指向的版本目录，通过单次引用替换实现在线检索零中断热重载），新建 `src/ir/index/snapshot.py`
- [X] T032 [US1] 实现 BSBI 分块索引构建与增量更新管理器（依赖 T026–T031；5,000 篇分块归并、任务前自动清理 `data/index/*.tmp/` 半成品目录、扫描 `data-model.md` 中 `articles.indexed_version` 为空的文章实现崩溃断点续建、增量向量追加、关闭句柄后原子重命名 `v_<ts>.tmp/` → `v_<ts>/` 并经 `CURRENT.tmp` + `os.replace()` 原子切换纯文本 `CURRENT`、输出 `manifest.json` 体积与压缩比、保留最近 2–3 份历史版本并跨平台最佳努力清理旧目录，预留热度刷新扩展点），新建 `src/ir/index/builder.py`
- [X] T033 [US1] 实现本机回环限定热重载接口 `POST /api/v1/admin/reload-index`（仅允许 `127.0.0.1` / `::1`，其余来源返回 `403`）与系统状态概览接口 `GET /api/v1/status`（按 `contracts/http-api.yaml` 返回语料达标红线、各站分布与熔断状态、发布时间有效率、热点时间基准、索引体积/压缩比及最近 `>= 10` 条区分 `full_crawl`/`incremental`/`reindex` 的任务记录），并在应用启动时集成 `.tmp` 清理、快照加载与可选定时增量调度器，更新 `src/ir/web/routes.py` 与 `src/ir/web/app.py`
- [X] T034 [P] [US1] 实现运行状态概览页前端视图与脚本（展示验收红线达标状态、5 站数量与熔断状态分布、发布时间有效率、热点时间基准、索引体积与 Gap+VB 压缩比、最近 `>= 10` 条历史任务记录表），新建 `src/ir/web/static/status.html` 与 `src/ir/web/static/js/status.js`
- [X] T035 [US1] 在 CLI 中实现 `crawl`、`update`、`build-index`、`stats` 子命令（完整实现 `contracts/cli.md` 参数与退出码 `0/1/2`、跨平台 `filelock` 冲突提示、`--notify-server` 回环热重载调用及 `stats --json` 输出），更新 `src/ir/cli.py`

### Tests for User Story 1

- [X] T036 [P] [US1] 编写 US1 单元测试：覆盖两级去重（URL 规范化、同站近 30 天 SimHash 去重与跨站保留）、字段与兜底发布时间校验、频道直通规则、Gap+VB 无损编解码、跳表与位置倒排合并及跨平台 `filelock` 并发互斥与 `.tmp` 清理，新建 `tests/unit/test_crawler_dedup.py`、`tests/unit/test_index_compression.py` 与 `tests/unit/test_lock_and_snapshot.py`
- [X] T037 [P] [US1] 编写 US1 集成测试：覆盖 `POST /api/v1/admin/reload-index` 回环鉴权（放行回环/拒绝非回环 `403`）与快照原子切换、`GET /api/v1/status` 响应契约及 `reindex` 不覆盖 `last_crawl_run` 验证，新建 `tests/integration/test_reload_and_status.py`

**Checkpoint**: User Story 1 完整可运行且可独立验证（采集、去重、自研索引、离线向量、增量更新、状态监控闭环达成）

---

## Phase 4: User Story 2 - 首页热点社会新闻与百度风格搜索入口 (Priority: P1)

**Goal**: 实现五维自主新闻热度模型、双时间基准单遍事件聚类、独立热度重算不可变新版本快照热重载机制，以及百度风格首页搜索主入口与“当前最热社会新闻”推荐榜单。

**Independent Test**: 运行 `uv run ir recompute-hotness` 并访问 `http://127.0.0.1:8000/`：验证首页清晰展示百度风格搜索入口与按五维自主热度排序的“当前最热社会新闻”榜单（Top-15 有效社会新闻占比 `≥ 90%`、仅原站社会类频道直通、无“采集时间”兜底文章、按事件簇去重），模拟距最新文章超 48 小时验证自动切换 `corpus_latest` 时间基准保活，确认独立热度重算产出独立新快照不修改旧版本目录。

### Implementation for User Story 2

- [X] T038 [P] [US2] 实现双时间基准判定（联网 `realtime` 7 天 / 距库内最新有效发布时间超 48 小时自动切换 `corpus_latest` 7 天且社会热点不足 20 条放宽至 30 天）与基于归一化句向量余弦阈值 `0.80` 的单遍增量事件聚类（排除 `data-model.md` 中 `articles.published_at_estimated` 为估算值的文章作为首页代表，写入 `event_clusters.cluster_id`、`event_clusters.rep_doc_id`、`event_clusters.is_social`、`event_clusters.doc_count`、`event_clusters.source_count`、`event_clusters.sources_json`、`event_clusters.hotness_score`、`event_clusters.first_published_ts`、`event_clusters.latest_published_ts`、`event_clusters.updated_at` 与 `system_meta.meta_key`、`system_meta.meta_value`、`system_meta.updated_at`），新建 `src/ir/hotness/clustering.py`
- [X] T039 [US2] 实现五维自主热度评分器（依赖 T038；计算跨源事件覆盖度 0.35、时间新鲜度衰减 0.25 含估算时间 0.3 倍降权、标题核心词突发度 0.20、分站近 30 天 P95 对数归一化原站基础互动可选 0.15 及缺项按比例重分配权重、本系统本地交互热度 0.05，遵循 `data-model.md` 读取 `articles.raw_views`、`articles.raw_comments`、`articles.raw_likes`、`articles.raw_shares`、`articles.local_clicks`、`articles.local_qa_count`、`articles.published_at_estimated` 并更新 `articles.cluster_id`、`articles.hotness_score`、`articles.hotness_cross_score`、`articles.hotness_fresh_score`、`articles.hotness_burst_score`、`articles.hotness_raw_score`、`articles.hotness_local_score` 与 `event_clusters.hotness_score`），新建 `src/ir/hotness/scorer.py`
- [X] T040 [US2] 在索引构建器中接入全量/增量构建后的事件聚类与五维热度刷新，并实现独立热度重算的不可变新版本快照复用机制（在 `v_<ts>.tmp/` 中经 `os.link()` 硬链接、不支持时降级 `shutil.copy2()` 复用未变更索引与向量文件，仅全新写入 `doc_stats.bin` 与 `manifest.json` 后原子切换 `CURRENT`，严禁原地修改旧版本目录），更新 `src/ir/index/builder.py`
- [X] T041 [US2] 在 CLI 中实现 `recompute-hotness` 子命令（依赖 T040；获取排他锁、刷新双时间基准聚类与五维热度、产出独立新快照并写入 `data-model.md` 中 `ingestion_runs.run_type` 为 `reindex` 的运行记录且不覆盖最近采集记录、支持 `--notify-server` 回环热重载，遵循 `contracts/cli.md` 退出码约定），更新 `src/ir/cli.py`
- [X] T042 [US2] 实现首页当前最热社会新闻接口 `GET /api/v1/hot-social`（遵循 `contracts/http-api.yaml` 与 `data-model.md` 中 `articles.is_social`、`articles.published_at_estimated` 及 `HotnessBreakdown` 约束，按事件簇去重返回 Top-N 社会热点、跨源覆盖数与当前时间基准元信息），更新 `src/ir/web/routes.py`
- [X] T043 [P] [US2] 实现百度风格首页界面与交互脚本（居中搜索框含关键词/通配符/语义切换高亮、回车提交及超 300 字符温和提示/一键截断；下方“当前最热社会新闻”榜单展示排名、标题、来源、发布时间、热度值、跨源报道说明、简短导语、当前热点时间基准提示及刷新/查看更多，点击条目进入详情页），新建 `src/ir/web/static/index.html` 与 `src/ir/web/static/js/home.js`

### Tests for User Story 2

- [X] T044 [P] [US2] 编写 US2 单元测试与集成测试：覆盖五维自主热度计算（分站对数归一化、无互动自动重分配权重、兜底时间 0.3x 降权与禁入首页榜）、双时间基准切换（`realtime` → `corpus_latest` 与 7→30 天放宽）、单遍事件聚类去重、独立热度重算不原地修改旧快照验证及 `GET /api/v1/hot-social` 契约测试，新建 `tests/unit/test_hotness_and_clustering.py` 与 `tests/integration/test_hot_social_api.py`

**Checkpoint**: User Story 1 与 User Story 2 均可独立运行并通过验证（首页热点社会新闻与双基准保活完成）

---

## Phase 5: User Story 3 - 多模式新闻检索、多维度排序与摘要生成 (Priority: P1)

**Goal**: 实现自研关键词检索（软合取、显式布尔、双引号短语与 BM25F/VSM 评分）、自研通配符检索（轮排 + 2-gram + 跨分词边界受限校验与 Top-200 截断提示）、本地离线语义检索（可配阈值 + Top-200 候选上限）、三维度确定性排序、防 XSS 120–180 字双高亮摘要与百度资讯风格结果页。

**Independent Test**: 在搜索框依次测试多词软合取、显式 `AND`/`OR`/`NOT`、含虚词双引号短语、纯停用词、`*`/`?` 及跨分词边界通配符、极宽泛通配符截断、自然语言语义查询及“按相关度/时间/热度”排序切换与分页，验证相关性、防 XSS 安全高亮摘要、确定性二级决胜排序与响应耗时（关键词/通配符 `< 1s`、语义 `< 2s`）。

### Implementation for User Story 3

- [X] T045 [P] [US3] 实现域加权 BM25F（默认标题权重 3.0、正文权重 1.0）与经典 TF-IDF 向量空间模型（VSM 余弦相似度基线 `scorer=vsm`）评分器及胜者表 Top-K 选择加速（对应课程第 6、9 讲），新建 `src/ir/search/scoring.py`
- [X] T046 [US3] 实现关键词检索引擎（依赖 T045；空格分隔多词默认软合取召回、全大写独立词 `AND`/`OR`/`NOT` 与括号优先级解析及跳表合并、双引号 `"短语"` 位置倒排检查与含虚词原文片段二次核对、纯停用词或无有效词元友好引导提示），新建 `src/ir/search/keyword.py`
- [X] T047 [US3] 实现通配符检索引擎（依赖 T045；校验至少包含 1 个有效非通配字符；单 `*` 走轮排索引、`?`/多 `*` 走 2-gram 索引主路径；按文档频次截断前 200 词项并输出友好截断提示；跨分词边界模式召回候选文档后在 `*` 最多跨 8 个非标点字符不跨句的受限正则下校验原文并提取匹配子串后执行 BM25F 域加权评分），新建 `src/ir/search/wildcard_search.py`
- [X] T048 [P] [US3] 实现本地离线语义检索引擎（调用 `embedder` 与 `vector_store` 计算精确余弦相似度，应用可配置最低相似度阈值 `SEMANTIC_MIN_SCORE` 与 Top-200 有效候选集上限，无达标文档返回空集，并预留前置文档掩码参数供筛选联动），新建 `src/ir/search/semantic_search.py`
- [X] T049 [P] [US3] 实现防 XSS 动态摘要与双高亮生成器（生成 `<mark>` 标记前先对原始标题与正文执行严格 `html.escape` 转义；关键词/通配符滑动窗口抽取 120–180 字句边界片段、标题与正文同步高亮及仅标题命中回退首段核心句；语义模式抽取与查询最贴近的 120–180 字句段，遵循 `data-model.md` 中 `SearchResultItem.title_highlight` 与 `SearchResultItem.snippet` 定义），新建 `src/ir/search/snippet.py`
- [X] T050 [P] [US3] 实现基于 2-gram 重叠系数与 Levenshtein 编辑距离的零命中拼写校正建议器（对应课程第 3 讲），新建 `src/ir/search/spellcheck.py`
- [X] T051 [US3] 实现统一检索门面 `SearchService`（依赖 T046–T050；协调 `keyword`/`wildcard`/`semantic` 三模式与 `bm25f`/`vsm` 评分器；校验空查询与 300 字符长度上限；实现相关度/时间/热度三维度排序与确定性二级决胜规则；限制最大翻页深度为前 1,000 条并保留真实命中总数 `total` 与 `max_accessible`；测量服务端完整耗时 `elapsed_ms`；命中数 `> 0` 时遵循 `data-model.md` 写入 `query_logs`；组装统一 `SearchResultItem` 列表与零命中拼写建议），新建 `src/ir/search/service.py`
- [X] T052 [US3] 实现多模式新闻检索接口 `GET /api/v1/search`（依赖 T051；按 `contracts/http-api.yaml` 强校验空查询、超 300 字符、非法通配符与超前 1,000 条翻页深度 `PAGE_DEPTH_EXCEEDED` 返回 `400 ErrorResponse`，正常/纯停用词/零命中返回 `200 SearchResponse`），更新 `src/ir/web/routes.py`
- [X] T053 [P] [US3] 实现百度资讯风格检索结果页与交互脚本（顶部吸顶固定搜索栏、检索模式与排序维度高对比高亮切换、命中总数与毫秒耗时、友好边界提示条、安全高亮标题与 120–180 字摘要卡片、“采集时间”估算标注、原文外链 `target="_blank" rel="noopener noreferrer"`、经典分页控件与零命中引导空状态），新建 `src/ir/web/static/search.html` 与 `src/ir/web/static/js/search.js`

### Tests for User Story 3

- [X] T054 [P] [US3] 编写 US3 单元测试与集成测试：覆盖 BM25F（标题权高于正文）与 VSM 对照评分、软合取/显式布尔/含虚词双引号短语、轮排/2-gram/Top-200 截断与跨分词边界 8 字符不跨句通配符、语义阈值与 Top-200 截断、防 XSS HTML 转义高亮摘要与仅标题命中回退、确定性二级决胜排序及 `GET /api/v1/search` 边界错误码契约测试，新建 `tests/unit/test_search_scoring.py`、`tests/unit/test_wildcard_and_snippet.py` 与 `tests/integration/test_search_api.py`

**Checkpoint**: User Stories 1、2、3 全部核心检索与热点演示链路均已独立完备

---

## Phase 6: User Story 4 - 查询自动补齐、相关搜索推荐与相似新闻查找 (Priority: P2)

**Goal**: 实现冷启动即用的 Trie 实时自动补齐与键盘导航、两级兜底 PRF 去重相关搜索推荐（稳定 5–8 个），以及带最低阈值与跨源多样性优先的原位折叠相似新闻查找。

**Independent Test**: 在搜索框键入 1–2 个汉字验证 `< 300 ms` 弹出最多 10 条候选及 `↑`/`↓`/`Enter`/`Esc` 键盘导航；在结果页核验 5–8 个去重且不含当前查询的相关搜索词并点击跳转；在多条结果下点击“查找相似新闻”，验证原位折叠面板展开达标（`≥ 0.50`）的 3–5 篇跨源优先相似新闻或不足 3 篇时的友好提示。

### Implementation for User Story 4

- [X] T055 [P] [US4] 在前缀树模块中实现运行时前缀查询与进程内轻量内存热词加权融合（冷启动由语料高频词与标题短语稳定支撑，有效检索动态提升内存热词权重，返回最多 10 条带来源标签的补齐建议），更新 `src/ir/index/trie.py`
- [X] T056 [P] [US4] 实现两级兜底相关搜索推荐器（基于当前 Top-15 命中文档的伪相关反馈 PRF 提取高 TF-IDF 共现核心词为主路径，命中不足时按“语义近邻高频短语 → 近期全库热点词”两级兜底，强制去重并排除当前查询自身，稳定输出 5–8 个推荐词），新建 `src/ir/search/related.py`
- [X] T057 [P] [US4] 在语义模块中实现跨源优先相似新闻查找（按 `0.80` 句向量余弦相似度 + `0.20` 标题词项重叠度综合评分，排除基准新闻自身，应用 `SIMILAR_MIN_SCORE` 默认 `0.50` 阈值，分差 `< 0.05` 时优先不同 `source_id` 来源，返回 3–5 篇统一 `SearchResultItem` 并在不足 3 篇时返回“暂无更多高度相似报道”提示），更新 `src/ir/search/semantic_search.py`
- [X] T058 [US4] 将相关搜索推荐与有效检索内存热词更新接入 `SearchService`（耗时完整计入 `elapsed_ms`），并在路由层实现 `GET /api/v1/suggest` 与 `GET /api/v1/articles/{doc_id}/similar` 接口（遵循 `contracts/http-api.yaml`），更新 `src/ir/search/service.py` 与 `src/ir/web/routes.py`
- [X] T059 [P] [US4] 实现可复用前端查询自动补齐下拉组件（防抖调用 `/api/v1/suggest`，支持鼠标点击与 `↑`/`↓`/`Enter`/`Esc` 键盘导航），并接入首页搜索框，新建 `src/ir/web/static/js/autocomplete.js` 并更新 `src/ir/web/static/js/home.js`
- [X] T060 [US4] 在检索结果页接入自动补齐组件、渲染右侧 5–8 个“相关搜索”推荐词（点击直接发起新检索）并在每条结果下方实现“查找相似新闻”原位折叠面板（按需调用 `/api/v1/articles/{doc_id}/similar` 展示标题、来源、发布时间、相似度提示与不足 3 篇友好提示），更新 `src/ir/web/static/search.html` 与 `src/ir/web/static/js/search.js`

### Tests for User Story 4

- [X] T061 [P] [US4] 编写 US4 单元测试与集成测试：覆盖 Trie 冷启动补齐与内存热词加权、PRF 主路径与语义近邻/热点两级兜底去重排己（稳定 5–8 词）、相似新闻 0.50 阈值与 0.05 分差跨源优先规则，以及 `GET /api/v1/suggest` 与 `GET /api/v1/articles/{doc_id}/similar` 接口契约测试，新建 `tests/unit/test_suggest_related_similar.py` 与 `tests/integration/test_assist_api.py`

**Checkpoint**: User Story 4 全部检索辅助与相似新闻功能独立就绪

---

## Phase 7: User Story 5 - 单篇新闻详情阅读与大模型智能问答 (Priority: P2)

**Goal**: 实现单篇新闻纯净详情页（含五维热度构成说明、平铺相似新闻与首屏大模型配置感知），以及基于 OpenAI 兼容协议的单篇流式多轮问答（超长正文智能抽取、权威 8 轮历史、未完成轮次隔离、停止生成与超时容错）。

**Independent Test**: 打开普通新闻与超长报道详情页：在未配置 `LLM_API_KEY` 时验证首屏直接提示并禁用发送而阅读与检索完全正常；配置密钥后分别测试原文事实查询、要点归纳、超 10,000 字抽取提示、连续追问（权威 `session_id` 8 轮历史）、点击“停止生成”后未完成轮次不污染后续上下文，以及原文未提及问题如实拒答。

### Implementation for User Story 5

- [X] T062 [P] [US5] 实现严格忠实新闻原文的系统提示词模板与预设快捷引导问题（基于 `data-model.md` 中 `ReferenceDocument` 集合组织上下文，严格约束未提及内容回答“该篇新闻未提及相关信息”，同时预留多篇 `[1][2]` 引用指令结构），新建 `src/ir/qa/prompts.py`
- [X] T063 [US5] 实现基于 `openai` SDK 的单篇大模型流式问答服务（依赖 T062；正文 `<= 10,000` 字完整传入，超长正文按自然段切分固定保留首尾段并按问题相关度抽取高相关中段至上限内且返回 `context_truncated`/`context_notice`；遵循 `data-model.md` 中 `qa_sessions.session_id`、`qa_sessions.mode`、`qa_sessions.reference_doc_ids_json`、`qa_messages.role`、`qa_messages.content`、`qa_messages.citations_json` 权威历史与未完成轮次隔离规则：传入 `session_id` 时以服务端最近 8 轮持久化历史为唯一权威并校验绑定文档一致，未传入时回退客户端 `history`，用户停止/断连/上游报错的未完成轮次绝不写入数据库；配置连接 10s 与流式空闲 30s 超时；以非阻塞容错方式累加 `articles.local_qa_count`），新建 `src/ir/qa/service.py`
- [X] T064 [US5] 实现单篇新闻详情接口 `GET /api/v1/articles/{doc_id}`（返回正文、元信息、五维 `HotnessBreakdown`、`llm_configured` 状态与快捷问题，以非阻塞容错方式累加 `data-model.md` 中 `articles.local_clicks`，不存在返回 `404`）与流式问答接口 `POST /api/v1/qa/ask`（支持 SSE 事件流 `meta`/`delta`/`done`/`error` 与非流式 JSON `QAResponse`，未配置密钥返回 `503 LLM_NOT_CONFIGURED`，遵循 `contracts/http-api.yaml`），更新 `src/ir/web/routes.py`
- [X] T065 [P] [US5] 实现单篇新闻详情与右侧固定大模型流式问答页面及脚本（展示清洗后正文、“采集时间”估算标注、五维热度分项与本地交互刷新时机说明、`target="_blank" rel="noopener noreferrer"` 原文外链、底部平铺相似新闻；首屏依据 `llm_configured` 检测未配置时直接提示并禁用发送；支持快捷问题一键发送、SSE 流式渲染、“停止生成”与离页 `AbortController` 自动中止、前端同步隔离未完成轮次不纳入后续追问），新建 `src/ir/web/static/article.html` 与 `src/ir/web/static/js/article.js`

### Tests for User Story 5

- [X] T066 [P] [US5] 编写 US5 单元测试与集成测试：使用 Mock OpenAI 流式客户端覆盖超长正文分段抽取与提示、权威 `session_id` 8 轮历史优先级、停止生成与报错未完成轮次不持久化不污染上下文、超时错误处理、未配置密钥 `503` 与首屏 `llm_configured=false` 响应，以及详情点击/问答计数非阻塞写容错，新建 `tests/unit/test_qa_service.py` 与 `tests/integration/test_article_and_qa_api.py`

**Checkpoint**: User Story 5 单篇阅读与大模型智能问答独立完备

---

## Phase 8: User Story 6 - 面向加分项的清晰扩展边界预留 (Priority: P3)

**Goal**: 确保预留的四项检索筛选参数在后端全模式真实过滤生效、多篇综合问答扩展开关显式校验不静默忽略，并在检索结果页预留无干扰的 Metaso AI 综合摘要槽位，基础版界面整洁无死按钮。

**Independent Test**: 调用 `GET /api/v1/search` 验证 `source`、`date_from`/`date_to`（东八区闭区间及 `date_from > date_to` 返回 `400 INVALID_DATE_RANGE`）、`category` 与 `social_only` 在关键词/通配符/语义三模式均真实过滤生效；调用 `POST /api/v1/qa/ask` 传入 `mode="multi_rag"` 或多篇文档验证开关关闭时明确返回 `400 MULTI_RAG_DISABLED`；核查全部页面无未实现死按钮。

### Implementation for User Story 6

- [X] T067 [US6] 在统一检索门面与检索路由中实现全部四项扩展筛选条件的真实过滤生效（遵循 `data-model.md` 中 `SearchFilters.sources`、`SearchFilters.date_from`、`SearchFilters.date_to`、`SearchFilters.category` 与 `SearchFilters.social_only` 定义，结合 `contracts/http-api.yaml` 在日期格式非法或起止倒置时返回 `400 INVALID_DATE_FORMAT`/`INVALID_DATE_RANGE`；语义模式在相似度阈值与 Top-200 截断前基于内存 `doc_stats` 构建布尔掩码屏蔽非匹配文档），更新 `src/ir/search/service.py` 与 `src/ir/web/routes.py`
- [X] T068 [US6] 在大模型问答服务与接口层实现多篇综合问答扩展开关显式校验与多篇参考扩展边界（基础版 `ENABLE_MULTI_DOC_QA=false` 时对 `mode="multi_rag"` 或超过 1 篇的 `reference_doc_ids` 显式返回 `400 MULTI_RAG_DISABLED`；开关启用时复用 `ReferenceDocument` 集合与 `[1][2]` 引用解析支持多篇综合问答），更新 `src/ir/qa/service.py` 与 `src/ir/web/routes.py`
- [X] T069 [P] [US6] 在搜索结果页预留默认隐藏的 Metaso 风格“AI 综合回答”顶部卡片槽位与样式规则（保持基础版界面整洁，不暴露未实现占位按钮），更新 `src/ir/web/static/search.html` 与 `src/ir/web/static/css/style.css`

### Tests for User Story 6

- [X] T070 [US6] 编写 US6 扩展边界集成测试：覆盖关键词/通配符/语义模式下四项筛选参数的真实过滤效果、东八区起止当日全天闭区间边界、`400 INVALID_DATE_FORMAT`/`INVALID_DATE_RANGE` 校验、`ENABLE_MULTI_DOC_QA=false` 返回 `400 MULTI_RAG_DISABLED` 及统一 `SearchResultItem` 供多篇引用所需的全部元信息，新建 `tests/integration/test_extension_contracts.py`

**Checkpoint**: 全部 6 个用户故事均已独立完成并通过自动化验证

---

## Phase 9: Polish & Cross-Cutting Concerns（第 10 讲量化评测、体验打磨与交付验收）

**Purpose**: 补齐课程第 10 讲检索质量与延迟量化自测工具、20 篇问答核对表生成、全页面投影可用性打磨、端到端冒烟回归与文档验收

- [X] T071 [P] 创建 30+ 组中文测试查询模板（均衡覆盖关键词 `>= 10` 组、通配符 `>= 10` 组、语义 `>= 10` 组），新建 `src/ir/eval/queries_template.json`
- [X] T072 实现课程第 10 讲量化评测与延迟压测工具（依赖 T071；支持 `--export-pool` 导出 Top-10 池化标注模板，基于固化 `qrels.json` 计算 Precision@5、MAP、NDCG@10、MRR 及 BM25F vs VSM 对比，按服务端完整处理耗时口径压测 P50/P95 延迟，支持 `--include-qa` 抽样 20 篇记录 TTFT 与完整回答耗时并生成 Markdown 报告），并在 CLI 中挂载 `uv run ir eval` 子命令，新建 `src/ir/eval/benchmark.py` 并更新 `src/ir/cli.py`
- [X] T073 [P] 核查并打磨四个前端页面的桌面投影可用性与安全细节（确认 `1280×720` 及以上分辨率无横向滚动条、回车直接提交、自动补齐完整键盘导航、模式/排序高对比度激活状态、全部外链 `target="_blank" rel="noopener noreferrer"` 及防 XSS 渲染一致性），更新 `src/ir/web/static/css/style.css`、`src/ir/web/static/index.html`、`src/ir/web/static/search.html`、`src/ir/web/static/article.html` 与 `src/ir/web/static/status.html`
- [X] T074 [P] 编写覆盖作业全部 8 项必选功能的端到端冒烟测试（模拟多站抓取入库 → 构建版本化索引与离线向量 → 独立热度重算新快照热重载 → 首页热点社会新闻 → 三模式检索/三维度排序/补齐/相关搜索/相似新闻 → 单篇详情与 Mock 流式多轮问答全链路闭环），新建 `tests/integration/test_e2e_smoke.py`
- [X] T075 完善项目启动、离线目录打包交付与验收说明文档，并按 `specs/001-news-ir-system/quickstart.md` 执行端到端冒烟与全套 `uv run pytest` 回归检查，更新 `README.md`

---

## Dependencies & Execution Order

### Phase Dependencies

- **Phase 1（Setup）**：无前置依赖，可立即开始
- **Phase 2（Foundational）**：依赖 Phase 1 完成 —— **阻塞所有用户故事**
- **Phase 3（US1，P1）**：依赖 Phase 2 完成；完成后提供语料库、自研索引、离线向量与版本化快照能力
- **Phase 4（US2，P1）**：依赖 Phase 3 的索引构建器与向量存储完成（用于事件聚类与独立热度快照复用）
- **Phase 5（US3，P1）**：依赖 Phase 3 的倒排/轮排/2-gram/向量快照完成（排序中的热度维度在 Phase 4 完成后生效，不阻塞相关度与时间排序开发）
- **Phase 6（US4，P2）**：依赖 Phase 5 的统一检索门面与检索结果页完成
- **Phase 7（US5，P2）**：依赖 Phase 2 基础设施与 Phase 4 的五维热度拆解完成（详情页底部平铺相似新闻复用 Phase 6 接口）
- **Phase 8（US6，P3）**：依赖 Phase 5（检索门面）与 Phase 7（问答服务）完成
- **Phase 9（Polish）**：依赖全部核心用户故事（US1–US6）完成

### User Story Dependency Graph

```text
Phase 1 (Setup)
  └──► Phase 2 (Foundational)
         └──► Phase 3 (US1: 采建与日内增量更新) 🎯 MVP
                ├──► Phase 4 (US2: 首页热点社会新闻与五维热度)
                │      └──► Phase 7 (US5: 单篇详情与大模型流式问答) ──┐
                └──► Phase 5 (US3: 多模式检索、三维度排序与摘要)        ├──► Phase 8 (US6: 加分项扩展边界)
                       └──► Phase 6 (US4: 自动补齐、相关搜索与相似新闻) ─┘         │
                                                                                  ▼
                                                                     Phase 9 (Polish & 第 10 讲评测)
```

### Within Each User Story

- 基础数据结构/底层模块 → 服务与调度逻辑 → HTTP API / CLI 接口 → 前端视图与脚本 → 单元与集成测试验证
- 标注 `[P]` 的任务修改不同文件且无未完成前置依赖，可直接并行推进

---

## Parallel Examples per User Story

### Parallel Example: User Story 1（采集适配器与自研索引组件）

```text
# 1. 完成 T016 (crawler/base.py) 后，5 个站点适配器可完全并行开发：
Task T018: src/ir/crawler/sites/chinanews.py
Task T019: src/ir/crawler/sites/thepaper.py
Task T020: src/ir/crawler/sites/sina.py
Task T021: src/ir/crawler/sites/cctv.py
Task T022: src/ir/crawler/sites/netease.py

# 2. 自研索引与离线语义基础组件可同步并行开发：
Task T024: src/ir/index/compression.py
Task T027: src/ir/index/wildcard.py
Task T028: src/ir/index/trie.py
Task T029: src/ir/semantic/embedder.py
Task T030: src/ir/semantic/vector_store.py
```

### Parallel Example: User Story 3（多模式检索子模块）

```text
# 独立检索组件可同步并行开发：
Task T045: src/ir/search/scoring.py
Task T048: src/ir/search/semantic_search.py
Task T049: src/ir/search/snippet.py
Task T050: src/ir/search/spellcheck.py
Task T053: src/ir/web/static/search.html & src/ir/web/static/js/search.js
```

### Parallel Example: User Story 4（检索辅助三件套）

```text
# 三个检索辅助核心模块互不冲突，可并行开发：
Task T055: src/ir/index/trie.py（自动补齐运行时查询与热词加权）
Task T056: src/ir/search/related.py（PRF + 两级兜底相关搜索）
Task T057: src/ir/search/semantic_search.py（跨源优先相似新闻）
Task T059: src/ir/web/static/js/autocomplete.js & src/ir/web/static/js/home.js
```

---

## Implementation Strategy

### MVP First（核心数据与检索闭环优先）

1. 完成 **Phase 1（Setup）** + **Phase 2（Foundational）**，打通配置、模型、SQLite、跨平台锁与分词基础；
2. 完成 **Phase 3（US1）**：立即启动 5 站试采与全量采集（尽早积累 `> 30,000` 篇真实语料与 `data/models/fastembed/` 本地模型缓存），验证 24 小时增量更新与状态页；
3. 并行/顺次完成 **Phase 4（US2）** 与 **Phase 5（US3）**：打通首页最热社会新闻与多模式检索/排序/摘要，形成可演示的核心检索系统 MVP。

### Incremental Delivery（按优先级增量验收）

1. **增量 1（MVP）**：Setup + Foundational + US1 + US2 + US3 → 具备真实语料、首页热点社会新闻与多模式核心检索；
2. **增量 2（交互体验）**：增加 US4（自动补齐、相关搜索、原位相似新闻）→ 独立验收检索辅助能力；
3. **增量 3（大模型问答）**：增加 US5（单篇详情页 + 流式多轮问答）→ 独立验收问答准确性、超时与停止生成；
4. **增量 4（扩展边界与评测收口）**：增加 US6（四项真实筛选与多篇开关校验）+ Phase 9（第 10 讲 30+ 查询池化评测、延迟压测、20 篇问答核对与端到端冒烟）→ 达成全量演示与作业提交标准。

---

## Notes

- 标注 `[P]` 的任务修改不同文件且无未完成依赖，可安全并行执行
- 涉及实体字段约束的任务均显式引用 `data-model.md` 对应的 `Entity.field`，实现时以 `data-model.md` 与 `contracts/` 为唯一权威依据
- 严格遵守项目宪章原则 IV：核心功能在未通过真实爬取的中文新闻语料验证前不得视为验收完成
- 严禁将 `data/`（语料、索引、模型缓存）与 `.env` 密钥提交至 Git 仓库

---

## Phase 10: Convergence

- [X] T076 启动 5 站全量采集并持续执行每日增量更新，下载并固化 `data/models/fastembed/` 离线向量模型，构建版本化索引，核验并留存“≥4 站、有效去重总数 >30,000 篇、发布时间有效率 ≥95%、24 小时内可完成增量更新”的语料、索引与 `stats`/运行记录 per SC-001 / SC-002 / FR-003 / Constitution IV
- [X] T077 统一测试夹具与真实爬虫适配器的中文频道口径（或补齐英文频道映射），修复当前 6 项热点社会新闻、筛选、状态与端到端冒烟测试失败，确保 `uv run pytest` 全绿 per SC-004 / T044 / T070 / T074 (partial)
- [X] T078 在详情页问答区增加“停止生成”按钮与 `AbortController` 离页自动中止，保证停止、报错或断连的未完成轮次不写入历史且不污染后续追问 per FR-022 / US5/AC1 / T065 (partial)
- [X] T079 在首页引入并接入 `autocomplete.js`，为 `#home-q` 提供防抖建议下拉与 `↑`/`↓`/`Enter`/`Esc` 键盘导航 per FR-013 / FR-017 / T059 (partial)
- [X] T080 补齐 `contracts/cli.md` 的 CLI 参数与输出契约（`ir stats --json`/`--recent-runs`、`crawl` 限速/重试/熔断参数、`build-index` 块大小/批大小、`serve` 更新间隔，并对齐 `stats` 嵌套输出字段），确保 quickstart 中的契约命令可直接执行 per contracts/cli.md / T035 (partial)
- [X] T081 在全量语料索引就绪后导出 30+ 组查询的 Top-10 池化标注模板与 qrels 骨架，完成人工标注后运行 `ir eval` 生成检索质量、P50/P95 延迟与 20 篇问答抽样报告 per plan: 第 10 讲量化评测 / SC-005 (missing)
- [X] T082 在详情页底部相似新闻不足 3 篇或为空时展示“暂无更多高度相似报道”提示，与检索结果页保持一致 per FR-016 / US4/AC3 (partial)
- [X] T083 为首页与结果页搜索框补充超过 300 字符的温和提示与一键截断交互（后端强校验保持不变） per FR-006 Edge Cases / quickstart 场景四 (partial)
- [X] T084 修正 README 离线打包说明中的 `data/ir.db` 为实际数据库文件名 `data/news.db` per T075 / plan: data/news.db (contradicts)

---

## Phase 11: Convergence

- [X] T085 CRITICAL：将 `src/`、`tests/`、`specs/`、`pyproject.toml`、`uv.lock`、`.gitignore`、`.env.example` 与 `README.md` 纳入 Git 版本管理，妥善处理当前 `.agents/` 删除与 `.specify/` 修改，形成清晰提交记录；确认 `data/`、`.env` 与模型缓存不入库，提交作者保持为本人 per Constitution V
- [X] T086 继续并完成 T076 的全量采集：在修正采集容量后使 5 站去重后有效新闻严格超过 30,000 篇，运行 `uv run ir build-index` 生成版本化索引、事件簇与五维热度，并用 `uv run ir stats --json`、状态页与运行记录核验“≥4 站、>30,000 篇、发布时间有效率 ≥95%、24 小时内可完成增量更新” per T076 / SC-001 / SC-002 / FR-003 / Constitution IV
- [X] T087 调整 5 站全量采集的容量与均衡策略：当前默认 `crawl_target_per_site=7000` 叠加澎湃适配器仅 6 频道 × 5 页（实测停在 50 篇）后，首轮上限约 28,050 篇，无法严格超过 30,000；需提高默认每站目标或扩展澎湃/网易候选页深度，并保持 ≥4 站覆盖 per FR-003 / SC-001 / plan: Scale/Scope
- [X] T088 为 `update` 实现主/辅倒排索引增量合并：当前 `IndexBuilder.build()` 每次增量更新都会遍历全库文章重新执行 BSBI 分块与归并，未使用 `articles.indexed_version` 与 `iter_articles(only_unindexed=True)`，与“无需每次重建全量数据”及计划中的动态主/辅索引更新不符 per FR-004 / plan: 动态主/辅索引更新
- [X] T089 完成 T081 的量化评测：在索引就绪后导出 30+ 组查询的 Top-10 池化标注模板与 qrels 骨架，完成人工标注并运行 `uv run ir eval --include-qa`，生成 P@5/MAP/NDCG@10/MRR、P50/P95 延迟与 20 篇问答抽样报告 per T081 / SC-005 / SC-006 (missing)

---

## Phase 12: Convergence

- [X] T090 CRITICAL：修复量化评测工具缺陷并补全真实语料检索质量与问答自测留存：修正 `src/ir/eval/benchmark.py` 中 `Precision@K` 分母（按 `k` 而非 `len(top)` 计算）、支持 `load_qrels` 直接加载已标注的池化模板文件、在报告中补充全量查询总体 `Precision@5` 并留存完整问答回答至 `data/eval/qa_samples.json`；完成 `data/eval/qrels.json` 34 组查询的 Top-10 池化人工标注并运行 `uv run ir eval`（配置大模型密钥时附带 `--include-qa` 20 篇问答抽测），留存可复查自测报告 per Constitution IV / SC-005 / SC-006 / T081 / T089 (missing)
- [X] T091 修复新浪社会频道 `lid` 误指体育/彩票与网易频道乱码导致的首页社会热点污染：修正 `src/ir/crawler/sites/sina.py` 的社会频道 `lid` 并拦截 `sports.sina.com.cn` 误入社会频道，修复 `src/ir/crawler/sites/netease.py` 的 GBK JSONP 解码与频道标签，补齐 `src/ir/text/channel.py` 中“拍案/世相”分类映射，清洗 `data/news.db` 已污染的 1,351 条新浪体育/彩票社会标记并重算热度，确保首页 Top-15 有效社会新闻占比 ≥ 90% 且无体育/彩票混入 per FR-018 / SC-007 / US2/AC1 (contradicts)
- [X] T092 恢复定向采集礼貌限速默认参数并修复漏采与命令行站点解析缺陷：将 `src/ir/config.py` 与 `src/ir/cli.py` 默认值恢复为单站并发 4、请求间隔 ≥ 0.3s，在 `src/ir/crawler/runner.py` 候选迭代结束后冲刷末尾不足并发数的候选批次，支持 `ir update` / `ir crawl` 传入 `--sites all` 展开全部站点，并让 `src/ir/crawler/sites/cctv.py` 发布时间解析经过 `<2015` / `>now+1d` 合法性校验 per FR-001 / FR-004 / contracts/cli.md (contradicts)
- [X] T093 修复增量更新、独立热度快照、运行状态记录与并发读取线程安全缺陷：在 `src/ir/index/builder.py` 的 `create_derived_snapshot` 中仅对 `doc_stats.doc_ids` 标记 `indexed_version` 以保全断点续建；修正 `src/ir/web/app.py` 定时更新使用 `days=1`、`incremental=True`、`.tmp` 清理与异常状态收尾；保留 `ir update` 与定时更新的 `site_breakdown_json` 及 `partial` 状态，并在抢锁冲突与 `recompute-hotness` 异常时如实写入 `skipped_locked` / `failed`；为 `src/ir/index/inverted.py` 共享文件句柄 `seek/read` 与 LRU 缓存增加线程锁 per FR-004 / FR-005 / data-model.md (contradicts)
- [X] T094 修复关键词布尔查询解析缺陷并透传真实 `matched_terms`：修复 `src/ir/search/keyword.py` 中多词中文布尔操作数被截断为首词、`AND`/`OR`/`NOT` 运算符泄漏进评分与高亮词表、`A NOT B` 解析失败回退软合取及纯 `NOT` 查询误归零的问题，并将 `src/ir/search/scoring.py` 计算出的实际命中词写入 `SearchResultItem.matched_terms` per FR-006 / US3/AC1 (partial)
- [X] T095 修复通配符检索大小写敏感、单字跨分词边界漏召回与高亮词截断缺陷：在 `src/ir/search/wildcard_search.py` 与 `src/ir/index/wildcard.py` 对模式执行小写归一化并对跨边界正则启用 `re.IGNORECASE` 以支持中英混合通配（如 `AI*`）；对跨分词边界短前缀/后缀片段（如 `成?大运会`）始终执行受限 `*seg*` 扩展；在评分阶段直接记录全部展开词的 `matched_terms`，消除仅取前 10 词与逐条重复扫描倒排表 per FR-007 / US3/AC2 (contradicts)
- [X] T096 修复相似新闻阈值误作用于纯余弦分的问题并补全跨源数与预截断：在 `src/ir/search/semantic_search.py` 先对余弦候选做 Top-K 预截断（优化响应延迟），再按综合得分 `0.80 * cosine + 0.20 * title_overlap >= SIMILAR_MIN_SCORE` 过滤，并在 `src/ir/search/service.py` 为相似新闻条目填充真实 `cluster_source_count` per FR-016 / US4/AC3 / contracts/http-api.yaml (contradicts)
- [X] T097 完善自动补齐排序与实时热词、零命中相关搜索兜底及动态摘要边界规则：修复 `src/ir/index/trie.py` 深度遍历排序前过早截断、新内存热词未入树及英文前缀大小写敏感；在 `src/ir/search/service.py` 零命中时仍执行两级相关搜索兜底，且 `src/ir/search/related.py` 按当前热点时间基准而非系统时钟取近期热词；在 `src/ir/search/snippet.py` 严格控制 120–180 字上限、补齐段中前导及语义模式省略号，并为语义模式基于语义相似度挑选最佳句段 per FR-013 / FR-014 / FR-015 / US4/AC1-AC2 (partial)
- [X] T098 修正接口参数校验顺序与契约边界：在 `src/ir/qa/service.py` 中先校验 `400 MULTI_RAG_DISABLED` 再校验 `503 LLM_NOT_CONFIGURED`；在 `src/ir/search/service.py` 中先无条件校验 `date_from`/`date_to` 与通配符语法再走空快照/空筛选短路径，确保稳定返回 `400` 错误码；在 `src/ir/web/routes.py` 为 `GET /api/v1/suggest` 强制校验必填及 `maxLength=50` per FR-026 / contracts/http-api.yaml (partial)
- [X] T099 补齐前端交互与页面信息展示细节：将首页与结果页检索模式升级为高对比高亮切换控件并在 `search.html` 切换即重查；为首页热点社会新闻补充“查看更多”交互；在 `article.html` 未配置大模型时同步禁用快捷问题按钮并为顶部搜索框接入自动补齐与超 300 字温和提示；在 `status.html` 展示 `last_crawl_run` 及任务表 `failed_count`/`notes` 列；将 `search.html` 默认隐藏的预留 AI 综合回答卡片槽位移至结果列表顶部并修正文案对应本地多篇扩展 per FR-009 / FR-017 / FR-022 / FR-023 / FR-027 / US2/AC1 (partial)
- [X] T100 对齐热度分项细化、索引算法实现与站点可选互动补全：在 `src/ir/hotness/scorer.py` 限定分站 P95 原站互动归一化仅取近 30 天文章，在 `src/ir/hotness/clustering.py` 统计社会簇数量时排除仅含估算时间的簇；在 `src/ir/index/inverted.py` 按单项 BM25F 权构建胜者表并在 `src/ir/index/postings.py` 使用 O(1) 步长跳表跳转；补全 `src/ir/crawler/sites/thepaper.py` 可选互动提取且移除 `title[:200]` 静默截断，清理 `src/ir/crawler/sites/sina.py` 互动降级重复请求与任意数字正则，以及清理死代码与核对样式文件名 per FR-002 / FR-011 / data-model.md / plan: 核心模块映射 (partial)

---

## Phase 13: Convergence

- [X] T101 CRITICAL：修复量化评测工具缺陷并补全真实语料检索质量与 20 篇问答自测达标留存：修正 `src/ir/eval/benchmark.py` 中 `load_qrels()` 对 `export_pool()` 生成的 `{"items": [...]}` 字典格式的直接加载支持、计算 `overall_precision_at_5` 时排除 `vsm` 对照基线，并在 `run_qa_benchmark()` 的 `data/eval/qa_samples.json` 中留存完整 `answer`、问题类型与人工核对字段；更新 `data/eval/queries.json` 与 `data/eval/qrels.json` 确保关键词/通配符/语义三类各不少于 10 组有效查询并核查优化检索质量使全体查询 `Precision@5 >= 80%`，配置大模型密钥后运行 `uv run ir eval --include-qa` 留存 20 篇单篇问答抽测核对表 per Constitution IV / SC-005 / SC-006 / T090 (partial)
- [X] T102 CRITICAL：修复澎湃“时事”频道误标社会新闻及独立热度快照未同步频道元数据导致的首页与筛选污染：修改 `src/ir/crawler/sites/thepaper.py` 优先使用 `detail["nodeInfo"]["name"]` 而非将 `channel_25950` 全量硬编码为“社会”；修改 `src/ir/index/builder.py` 的 `create_derived_snapshot()` 从 SQLite 同步 `is_social`、`category`、`published_ts` 与 `published_at_estimated` 到 `doc_stats.bin`；清洗 `data/news.db` 中被误标为社会新闻的澎湃非社会文章并重算热度与快照，确保首页 Top-15 有效社会新闻占比 ≥ 90% 且活跃快照 `doc_stats.bin` 与数据库零偏差 per FR-018 / SC-007 / US2/AC1 / FR-026 (contradicts)
- [X] T103 修复非阻塞容错写入崩溃、SQLite 连接未关闭与自动补齐 Trie 并发读写线程安全缺陷：重构 `src/ir/storage/db.py` 的 `safe_write()` 使用短超时并在建连失败时安全 `yield None` 防止抛出 `RuntimeError: generator didn't yield`，同时在 `initialize()`、`query_all()`、`query_one()` 中显式关闭连接以保障 Windows 文件句柄卫生；为 `src/ir/index/trie.py` 增加 `threading.RLock` 保护并发读与热词写入，并在 `src/ir/search/service.py` 避免将超 20 字查询截断为残缺片段写入前缀树 per FR-011 / FR-022 / FR-005 / FR-013 (contradicts)
- [X] T104 修复动态摘要句边界裁剪失效、HTML 实体破坏与语义摘要选句缺陷：在 `src/ir/search/snippet.py` 中对 `body[start:]` 执行句边界裁剪并修正文末命中时的起始窗口回退，修复 `_decorate()` 避免产出超 180 字或 `"。…"`；将 `_highlight_escaped()` 改为跳过 HTML 实体且与正文统一使用 `quote=True` 转义；为语义模式摘要接入基于语义相似度的最佳句段选择（无向量时回退词项匹配） per FR-015 / US3/AC1 (contradicts)
- [X] T105 修复关键词布尔查询 `NOT` 污染、括号与隐式合取解析及双引号短语过滤/核对缺陷：在 `src/ir/search/keyword.py` 中将 `NOT` 排除子树移出正向评分与高亮词表，支持括号内 `(NOT ...)` 及布尔式中的空格隐式合取（解析回退时剔除 `AND`/`OR`/`NOT`）；对所有双引号短语在 `allowed_docs` 过滤后执行原文片段二次核对且不优先丢弃最新文章，并为纯停用词双引号短语返回友好引导提示 per FR-006 / US3/AC1 (partial)
- [X] T106 修复通配符跨分词边界单字片段漏召回与正文匹配高亮缺失：在 `src/ir/search/wildcard_search.py` 中优化跨分词边界短片段候选召回（避免 `*seg*` 仅按高 DF 截断前 50 词及仅截取最旧 5,000 篇），并在标题已命中时继续收集正文匹配变体纳入 `matched_terms` 以保障标题与正文双高亮完整 per FR-007 / US3/AC2 (partial)
- [X] T107 修复增量断点续建 `doc_stats.bin` 重复、CLI 抢锁日志缺失与全站点熔断退出码缺陷：在 `src/ir/index/builder.py` 增量合并 `doc_stats.bin` 时按 `doc_id` 去重并在 `create_derived_snapshot()` 中重置 `build_seconds`；在 `src/ir/cli.py` 抢锁冲突退出码 `2` 时写入 `ingestion_runs` 的 `skipped_locked` 记录；在 `src/ir/crawler/runner.py` 中将 `circuit_open` 移出 `ok_sites` 使全站熔断返回 `failed` 与退出码 `1`，并使零报错全去重的增量更新标记为 `completed` per FR-004 / data-model.md / contracts/cli.md (contradicts)
- [X] T108 对齐热点事件簇代表文档与热度分项及补全聚类词项倒排更新：在 `src/ir/hotness/scorer.py` 与 `src/ir/hotness/clustering.py` 热度计算后按有效社会新闻成员中热度最高者选定 `rep_doc_id` 并同步簇热度，确保 `/api/v1/hot-social` 榜单分值与 `hotness_breakdown` 及详情页完全一致；合并新文章入簇时同步更新 `term_to_clusters` 映射 per FR-018 / data-model.md / contracts/http-api.yaml (contradicts)
- [X] T109 完善 Web 契约异常响应、消除启动双倍加载与详情页布局/提示及超长上下文封顶：在 `src/ir/web/app.py` 注册 `RequestValidationError` 处理器统一返回 `400 ErrorResponse` 并消除模块导入期 `app = create_app()` 造成的双倍索引快照内存占用；在 `src/ir/web/static/js/article.js` 将 `.query-limit` 挂载至 `main.page` 避免破坏 1280×720 顶栏布局，且在流式 `done` 后保留 `context_notice`；在 `src/ir/qa/prompts.py` 严格保证 `extract_context()` 输出不超过 `max_chars`（含段落分隔符及首尾段超长场景） per contracts/http-api.yaml / FR-017 / FR-021 / data-model.md (partial)
- [X] T110 优化检索相关推荐、相似新闻标题高亮、拼写纠错与语义零命中提示：在 `src/ir/search/service.py` 改为按需懒编码相关搜索查询向量并复用语义模式查询向量，避免关键词/通配符无谓向量推理及语义重复编码；在 `src/ir/search/related.py` 按 `hotness_window_days` 放宽近期热词二级兜底；修正相似新闻条目仅高亮与基准新闻共有词（或纯文本）并去重语义零命中提示；在 `src/ir/search/spellcheck.py` 使用含 `$` 边界的 `bigram_index` 召回候选以支持二字中文纠错并消除全词典线性扫描 per FR-014 / FR-016 / SC-003 (partial)
- [X] T111 修复原站互动与网易时间解析边界及少量提示与校验细节：在 `src/ir/crawler/sites/thepaper.py`、`sina.py`、`netease.py` 对负数互动返回 `None` 并保留网易合法 `0` 评论计数；在 `src/ir/crawler/base.py` 的 `parse_published_datetime()` 中支持网易 `%m-%d-%Y %H:%M:%S` 格式；修正 `src/ir/web/static/js/search.js` 中多篇问答提示文案与 `src/ir/web/routes.py` 严格仅放行 `127.0.0.1`/`::1` 回环热重载，并将 `src/ir/semantic/embedder.py` 中 `HashEmbedder` 改为跨进程确定性哈希 per FR-002 / data-model.md / contracts/http-api.yaml (partial)


---

## Phase 14: Convergence

- [X] T112 完善 `src/ir/eval/benchmark.py` 的 `build_markdown()` 与报告重生逻辑以按 `manual_check` 汇总输出事实性问题准确率（`>= 90%`）与未提及拒答率（`>= 90%`），对照原文完成 `data/eval/qa_samples.json` 全部 20 篇问答逐题核验（复测截断样本 `doc_id=11762` 及 TTFT 首字耗时），并重新生成留存达标核验结果的 `data/eval/report.md` per SC-006 / Constitution IV / T101 (partial)
- [X] T113 在 `src/ir/cli.py` 的 `update` 索引构建异常处理分支调用 `repo.finish_run()` 时透传 `site_breakdown`，避免失败任务覆盖已采集的分站点统计明细 per FR-027 / data-model.md (partial)
