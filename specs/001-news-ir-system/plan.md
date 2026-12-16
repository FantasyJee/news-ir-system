# 实施计划（Implementation Plan）：中文新闻信息检索系统

**Branch**: `001-news-ir-system` | **Date**: 2026-12-03 | **Spec**: [spec.md](./spec.md)  
**Input**: Feature specification from `specs/001-news-ir-system/spec.md`（含 Session 2026-12-03 全部 29 项规格澄清决策）及课程大纲约束

## Summary

本计划面向信息检索课程大作业，基于 `Python >= 3.14` 与 `uv` 构建一套单机轻量化、端到端可运行、支持离线打包演示的中文新闻信息检索系统，完整实现作业要求 1–8，并为后续 Metaso 风格多篇 AI 综合检索等加分项预留清晰低耦合的扩展边界：

1. **多站点定向采集与 24 小时内可靠增量更新**：默认配置 **中新网、澎湃新闻、新浪新闻、央视网、网易新闻** 5 个公开中文新闻站点（覆盖 `≥ 4` 站且去重有效总数严格 `> 30,000` 篇，不设单站硬性下限，均衡采集防单站故障）。遵循礼貌限速（15s 超时、指数退避最多重试 2 次、单站并发 4、间隔 `≥ 0.3s`）与单站连续失败 20 次自动熔断；严禁抓取任何原站热榜排名，尽力提取或异步补全公开原始基础互动数（失败降级为空不阻塞入库）；通过全库规范化 URL + 同站近 30 天 SimHash 去重（明确保留跨站同题报道）；采用跨平台排他文件锁（`filelock`，原生支持 Linux / macOS / Windows）防并发冲突、未入索引文章自动断点续建、半成品 `.tmp` 目录自动清理、不可变版本化索引目录（含独立热度重算复用未变更索引文件产出独立新快照，严禁原地修改旧版本）与本机回环热重载实现 24 小时内增量更新且在线检索 100% 不中断。
2. **课程大纲驱动的自研检索与评分引擎**：不依赖黑盒全文引擎，依据课程讲义（`ppt/第2讲`–`第10讲`）自主实现中文预处理与精简停用词过滤（`jieba3`）、跳表倒排表、位置倒排（含双引号含虚词短语的原文二次核对）、BSBI 分块构建与 Gap + Variable-Byte（VB）压缩、轮排索引（Permuterm）+ 2-gram 索引与跨分词边界受限字符跨度原文校验（`*` 最多跨 8 个非标点字符不跨句、展开上限 200 词并提示）、Trie 前缀树自动补齐、域加权 BM25F（及 VSM 经典基线对照）、胜者表与确定性二级决胜 Top-K 排序、两级兜底 PRF 相关搜索以及严格 HTML 转义防 XSS 的 120–180 字双高亮动态摘要。
3. **五维自主热度体系与双时间基准保活**：综合**跨源事件覆盖度（0.35）+ 时间新鲜度衰减（0.25，兜底时间降权 0.3 倍）+ 标题核心词突发度（0.20）+ 分站对数归一化原站基础互动（可选 0.15，缺失时自动按比例重分配至其余维度）+ 本系统本地交互热度（0.05，非阻塞容错累加）**计算可解释热度。首页“当前最热社会新闻”严格采用**原站社会/民生/法治等社会类频道直通判定（不对“综合/要闻”频道做分类补充）**、禁止采集兜底时间文章上榜、按事件簇去重，并支持“联网 7 天 / 离线延时超 48 小时自动切换库内最新有效时间基准（不足 20 条放宽至 30 天）”双基准保活。
4. **本地离线语义检索、百度风格界面与单篇大模型问答**：使用 `fastembed`（ONNX Runtime）+ `BAAI/bge-small-zh-v1.5`（512 维，纯 CPU 离线，模型缓存固定置于 `data/models/fastembed/` 随语料整包交付）与 NumPy 归一化矩阵支撑可配阈值 Top-200 语义检索、跨源优先相似新闻查找与单遍事件聚类；采用 FastAPI + 零构建链轻量原生前端呈现百度主页热点 + 百度资讯搜索界面；通过 OpenAI 兼容协议实现支持超长正文分段抽取（10,000 字上限）、最近 8 轮权威会话追问（提供 `session_id` 时以服务端历史为唯一权威，停止生成或报错的未完成轮次不纳入后续上下文）、超时与停止生成及首屏配置检测的单篇流式问答，并确保四项预留筛选参数（来源、东八区包含起止当日全天的闭区间日期过滤且 `date_from > date_to` 报错、频道、仅看社会新闻）真实生效与多篇问答开关显式校验。

---

## Technical Context

**Language/Version**: Python 3.14 (`requires-python = ">=3.14"`, 包与环境管理工具 `uv`)  
**Primary Dependencies**:
- 网络采集与正文抽取：`httpx`、`beautifulsoup4`、`lxml`、`trafilatura`
- 中文分词与科学计算：`jieba3`（Python 3.14 原生兼容）、`numpy`
- 本地离线语义推理：`fastembed`（底层 `onnxruntime`，纯 CPU 运行，模型缓存固定存于 `data/models/fastembed/`）+ 开源模型 `BAAI/bge-small-zh-v1.5`（MIT，512 维）
- Web 服务与接口校验：`fastapi`、`uvicorn`、`pydantic`、`pydantic-settings`、`python-dotenv`
- 大模型流式问答：`openai`（OpenAI Chat Completions 兼容协议，支持 SSE 流式与超时控制）
- 命令行入口与跨平台互斥锁：`typer`、`filelock`（原生支持 Linux / macOS / Windows，不依赖单平台 `fcntl`）
- 自研核心 IR 引擎（零黑盒全文搜索引擎依赖）：跳表倒排、位置倒排、BSBI + Gap/VB 压缩、轮排索引、2-gram 索引、跨分词边界通配校验、Trie 前缀树、BM25F/VSM 评分、PRF 两级兜底相关推荐、防 XSS 动态摘要、单遍事件聚类与五维自主热度

**Storage**:
- 元数据、正文、事件簇、历史任务与会话：`SQLite`（标准库 `sqlite3`，WAL 模式，单文件 `data/news.db`）
- 并发互斥锁：`data/.ingestion.lock` + `data/.ingestion.lock.meta.json`（基于 `filelock` 的跨平台排他锁与持锁元数据文件）
- 本地离线句向量模型：`data/models/fastembed/`（不入 Git，随全量语料打包交付）
- 版本化自研索引与向量：`data/index/v_<timestamp>/`（构建与独立热度重算均经 `v_<ts>.tmp/` 关闭句柄后原子改名，再经 `os.replace` 原子切换纯文本指针 `data/index/CURRENT`，绝不原地修改旧版本）

**Testing**: `pytest`、`pytest-asyncio`、`httpx` (`ASGITransport`)，配套课程第 10 讲量化评估工具 `uv run ir eval`（Top-10 池化人工标注 `qrels.json`、Precision@5 / MAP / NDCG@10 / MRR、服务端完整 P50/P95 延迟与 20 篇问答抽测核对表）  
**Target Platform**: 单机 Linux / macOS / Windows（纯 CPU 流畅运行，桌面端现代浏览器 `≥ 1280×720` 无横向滚动条）  
**Project Type**: 单仓库单进程 Python Web 应用 + CLI 采集与评测工具（FastAPI 直接托管原生 HTML/CSS/ES6 前端，零前端构建链）  
**Performance Goals**:
- 关键词检索、通配符检索与三维度排序切换：95% 查询 `< 1000 ms`（服务端完整处理口径，含摘要与相关搜索；设计目标 `< 100 ms`）
- 语义检索与相似新闻查找：95% 查询 `< 2000 ms`（设计目标 `< 150 ms`）
- 查询自动补齐：95% 输入 `< 300 ms`（设计目标 `< 20 ms`）
- 单篇大模型问答：流式首字 `≤ 3 s`，常规完整回答 `≤ 10 s`（连接超时 `10 s`、流式空闲超时 `30 s`）
- 24 小时内增量更新：常规 `< 30 min`（设计目标 `< 20 min`），更新期间在线检索可用率 `100%`
- 质量指标：30+ 组中文查询（关键词/通配符/语义各 `≥ 10` 组）平均 `Precision@5 >= 80%`；20 篇单篇问答事实准确率与未提及拒答率均 `>= 90%`；首页 Top-15 有效社会新闻占比 `>= 90%`

**Constraints**:
- 严禁抓取或复用任何新闻网站现成热榜排名、热搜榜单或编辑推荐榜单；原始基础互动数仅作可选采集，缺失时平滑降级与重分配权重；
- 关键词检索与通配符检索必须依据课程讲义自主实现；
- 大规模语料、索引、离线模型缓存与 `.env` 密钥禁止提交至 Git 仓库，全量可运行数据统一置于 `data/` 便于整目录打包实现断网跨机开箱演示；
- 同一时间仅允许一个采集/建索引/热度重算任务运行，且必须原生兼容 Linux、macOS 与 Windows（禁止依赖仅限 POSIX 的锁机制或符号链接）；所有索引更新与独立热度重算均产出独立新版本快照并原子切换，严禁原地修改旧版本；索引热重载管理端点仅限本机回环地址访问；
- 未配置大模型密钥或断网时，除大模型问答外的全部功能必须离线可用。

**Scale/Scope**: 覆盖不少于 4 个中文新闻网站（默认配置 5 个站点均衡采集），有效去重中文新闻严格超过 `30,000` 篇（工程目标 `35,000+` 篇），原始网页发布时间解析有效率 `>= 95%`；4 个视图页面（百度风格首页、资讯搜索结果页、单篇新闻详情与问答页、运行状态概览页）。

---

## Constitution Check

*GATE: Phase 0 前初检 + Phase 1 设计完成后复检。*

| 宪章原则 | 初检状态 | Phase 1 设计后复检说明 |
|---------|---------|------------------------|
| **I. 作业目标与演示就绪优先** | PASS | 全部功能模块、契约端点与 CLI 命令逐一映射 `作业要求.pptx` 要求 1–8 及 `spec.md` FR-001 ~ FR-027；原生支持 Linux / macOS / Windows，内置双时间基准保活与 `data/models/` 本地模型固化，保障提交后离线跨机现场演示稳定通过。 |
| **II. 按需工程化与防止过度设计** | PASS | 单进程 FastAPI + SQLite（WAL）+ NumPy 精确矩阵 + 跨平台 `filelock` + 原生 HTML/CSS/ES6 前端，社会新闻采用简洁透明的原站社会类频道直通规则（不引入冗余分类器），不引入 Elasticsearch、独立向量库、消息队列、微服务或前端 Node 构建链；所有自研数据结构均直接服务课程核心算法要求。 |
| **III. 合理使用开源组件并做好说明** | PASS | 网页请求与抽取（`httpx`/`bs4`/`lxml`/`trafilatura`）、中文分词（`jieba3`）、离线句向量（`fastembed` + `BAAI/bge-small-zh-v1.5`）、Web（`fastapi`/`uvicorn`）与 LLM 客户端（`openai`）均选用成熟开源组件，并在 [research.md](./research.md) 整理完整《开源组件清单》供《设计文档》直接复用。 |
| **IV. 数据完整、更新及时与检索性能达标** | PASS | 默认 5 站均衡采集抗单站故障（单站 20 次连败自动熔断）；全库 URL + 近 30 天同站 SimHash 去重；文件互斥锁 + 断点续建 + 版本化原子切换保障 24 小时内增量更新零中断；内置 `ir eval` 留存 P@5、MAP、NDCG@10、MRR 与 P50/P95 延迟量化自测数据。 |
| **V. 务实测试与规范版本管理** | PASS | 规划 `tests/unit/` 覆盖分词停用词、倒排跳表、位置短语、Gap+VB 压缩、轮排/2-gram 与跨边界通配、BM25F/VSM、五维自主热度与降级重分配、防 XSS 摘要、去重与互斥锁，规划 `tests/integration/` 覆盖契约校验、筛选生效、回环热重载与端到端冒烟测试；`data/` 与 `.env` 纳入 `.gitignore`。 |
| **VI. 中文为主、清晰易懂的文档规范** | PASS | 本计划、[research.md](./research.md)、[data-model.md](./data-model.md)、[quickstart.md](./quickstart.md) 及 `contracts/` 均以平实清晰的中文编写，专业术语规范且解释明确，无生僻黑话或空洞流行词。 |

**结论**：全部 6 项宪章原则在 Phase 0 前与 Phase 1 设计完成后均完全通过，无未获批准的违规项。

---

## 课程讲义与核心模块映射表

结合本仓库 `ppt/` 课程讲义与《信息检索导论》对应章节，将自研核心模块与课程知识点建立清晰映射，便于撰写《设计文档》与课堂答辩溯源：

| 课程讲义 / 教材章节 | 核心知识点 | 系统落地模块 | 实现功能 |
|--------------------|-----------|-------------|---------|
| 第 2 讲《布尔检索、词项词典及倒排记录表》 | 倒排索引、词项归一化与停用词、跳表指针、布尔合并、位置倒排与短语查询 | `src/ir/text/analyzer.py`, `src/ir/index/postings.py`, `src/ir/index/inverted.py` | 中文预处理、精简停用词过滤、`AND`/`OR`/`NOT` 跳表合并与双引号短语精确匹配 |
| 第 3 讲《词典及容错式检索》 | Trie 前缀树、轮排索引（Permuterm）、2-gram 索引、编辑距离拼写校正 | `src/ir/index/wildcard.py`, `src/ir/index/trie.py`, `src/ir/search/spellcheck.py` | `*`/`?` 通配符检索（含跨分词边界受限校验）、实时自动补齐与零命中拼写建议 |
| 第 4、5 讲《索引构建》《索引压缩》 | BSBI 分块排序归并、动态主/辅索引更新、Gap 差值 + Variable-Byte 编码 | `src/ir/index/builder.py`, `src/ir/index/compression.py`, `src/ir/index/snapshot.py` | 低内存全量建库、24 小时内增量零中断更新与索引压缩存储 |
| 第 6、9 讲《文档评分与向量空间模型》《排序与完整检索系统》 | 标题/正文域加权、TF-IDF VSM 余弦相似度、BM25F 评分、胜者表与 Top-K 选择 | `src/ir/search/scoring.py`, `src/ir/search/keyword.py`, `src/ir/search/wildcard_search.py` | 自主相关度排序（标题权高于正文）、VSM 基线对照与确定性二级决胜 |
| 第 7 讲《向量模型扩展及前沿》 | 稠密语义表示（BERT 架构句向量 `bge-small-zh-v1.5`）、余弦相似度与语义聚类 | `src/ir/semantic/embedder.py`, `src/ir/semantic/vector_store.py`, `src/ir/hotness/clustering.py` | 离线语义检索（可配阈值 Top-200）、跨源优先相似新闻查找与单遍热点事件聚类 |
| 第 10 讲《检索评价、结果摘要》（及教材第 8、15 章） | P@K / MAP / NDCG / MRR 池化评测、动态摘要高亮、伪相关反馈（PRF）与 RAG 问答 | `src/ir/eval/benchmark.py`, `src/ir/search/snippet.py`, `src/ir/search/related.py`, `src/ir/qa/service.py` | 30+ 组池化评测与延迟压测、防 XSS 120–180 字高亮摘要、两级兜底相关搜索与单篇大模型问答 |

---

## Project Structure

### Documentation (this feature)

```text
specs/001-news-ir-system/
├── plan.md              # 本文件（整体实施计划与架构蓝图）
├── research.md          # Phase 0 技术调研、公式决策与开源组件清单
├── data-model.md        # Phase 1 SQLite 表结构、自研索引二进制格式与统一模型
├── quickstart.md        # Phase 1 端到端安装、采建、增量更新、离线演示与验收指南
├── contracts/
│   ├── http-api.yaml    # Phase 1 OpenAPI 3.1 REST + SSE 接口契约
│   └── cli.md           # Phase 1 `uv run ir` 命令行操作契约
└── tasks.md             # Phase 2 任务拆解清单（由 /speckit-tasks 生成）
```

### Source Code (repository root)

```text
pyproject.toml                   # uv 项目配置与依赖声明（Python >= 3.14）
uv.lock                          # 依赖锁文件
.env.example                     # 环境变量配置模板（LLM 密钥、阈值、模型目录、功能开关）
.gitignore                       # 忽略 data/、.env、.venv、缓存与临时文件

src/ir/
├── __init__.py
├── config.py                    # 基于 pydantic-settings 的集中配置管理（含阈值、超时、开关与路径）
├── cli.py                       # `uv run ir` 命令行入口（crawl/update/build-index/recompute-hotness/serve/stats/eval）
├── models.py                    # 统一 Pydantic 业务模型（SearchResultItem, SearchFilters, HotnessBreakdown, ReferenceDocument）
├── storage/
│   ├── db.py                    # SQLite (WAL) 连接管理、建表初始化与非阻塞容错写封装
│   ├── lock.py                  # 基于 filelock 的跨平台排他文件锁（data/.ingestion.lock + .meta.json，原生支持 Linux/macOS/Windows）
│   └── repository.py            # 新闻增删查、两级去重查询、事件簇、运行元状态、历史记录与问答会话持久化
├── crawler/
│   ├── base.py                  # 通用异步抓取基类（15s 超时、2 次指数退避、并发 4、间隔 >=0.3s、20 连败熔断、URL 规范化、互动短超时辅助与 trafilatura 兜底）
│   ├── dedup.py                 # 规范化 URL 与 64 位 SimHash（同站近 30 天窗口）近似去重
│   ├── runner.py                # 5 站并发全量/增量调度器与 ingestion_runs / news_sources 状态记录
│   └── sites/
│       ├── chinanews.py         # 中新网采集与解析适配器
│       ├── thepaper.py          # 澎湃新闻采集与解析适配器（含可选公开基础互动提取）
│       ├── sina.py              # 新浪新闻采集与解析适配器（含可选公开评论计数补全）
│       ├── cctv.py              # 央视网采集与解析适配器
│       └── netease.py           # 网易新闻采集与解析适配器（含可选公开跟帖计数补全）
├── text/
│   ├── analyzer.py              # NFKC 归一化、jieba3 分词、精简中文停用词过滤与域位置提取
│   ├── stopwords.txt            # 精简中文新闻停用词表
│   └── channel.py               # 原站频道归一化与社会/民生/法治类频道直通判定规则（不对综合/要闻频道做分类补充）
├── index/
│   ├── compression.py           # Gap 差值编码与 Variable-Byte（VB）编解码
│   ├── postings.py              # 带跳表指针倒排记录表与位置倒排合并（软合取 / AND / OR / NOT / 短语）
│   ├── inverted.py              # 内存只读倒排索引视图与胜者表访问
│   ├── wildcard.py              # 轮排索引（Permuterm）+ 2-gram 索引 + Top-200 截断与跨分词边界受限原文校验
│   ├── trie.py                  # 内存前缀树（Trie）自动补齐索引 + 轻量内存热词加权
│   ├── builder.py               # BSBI 分块构建、断点续建、半成品 .tmp 清理、主/辅合并、独立热度快照复用（硬链接/拷贝降级）与版本原子切换
│   └── snapshot.py              # 统一只读检索引擎快照与线程安全内存原子切换管理器
├── semantic/
│   ├── embedder.py              # fastembed (BAAI/bge-small-zh-v1.5) 本地离线向量编码（固定缓存至 data/models/fastembed/）
│   └── vector_store.py          # NumPy 归一化矩阵持久化、增量追加与精确余弦 Top-K 检索
├── hotness/
│   ├── clustering.py            # 双时间基准（联网 7 天 / 离线 >48h 库内最新 7–30 天）单遍增量事件聚类
│   └── scorer.py                # 五维自主热度计算（含分站对数归一化互动、缺项权重自动重分配与兜底时间 0.3x 降权）
├── search/
│   ├── scoring.py               # 域加权 BM25F（默认）与 TF-IDF VSM 余弦相似度评分器
│   ├── keyword.py               # 关键词检索（多词软合取、全大写布尔、双引号短语含虚词二次核对、纯停用词友好提示）
│   ├── wildcard_search.py       # 通配符检索（词典主路径 + 跨分词边界受限校验 + BM25F 评分）
│   ├── semantic_search.py       # 语义检索（可配阈值 + Top-200 有效候选集）与跨源优先相似新闻查找（默认阈值 0.50）
│   ├── snippet.py               # 防 XSS HTML 转义 + 120–180 字句边界双高亮动态摘要与仅标题命中回退
│   ├── related.py               # 去重排己相关搜索推荐（PRF 主路径 -> 语义近邻词 -> 近期全库热点词两级兜底，稳定 5–8 个）
│   ├── spellcheck.py            # 2-gram + Levenshtein 编辑距离零命中拼写建议
│   └── service.py               # 统一检索门面（协调模式、确定性二级决胜排序、前 1,000 条翻页、四维真实生效筛选与东八区日期闭区间校验、耗时统计）
├── qa/
│   ├── prompts.py               # 严格忠实原文的系统提示词模板（支持单篇与预留多篇引用模式）
│   └── service.py               # OpenAI 兼容流式问答服务（10,000 字分段抽取、权威 session_id 8 轮历史、未完成轮次不入库、10s/30s 超时、开关显式校验）
├── web/
│   ├── app.py                   # FastAPI 应用装配、生命周期加载快照、.tmp 清理、定时增量调度与静态托管
│   ├── routes.py                # `/api/v1/*` 全部 REST/SSE 端点实现（含回环地址限定热重载鉴权）
│   └── static/                  # 零构建链轻量原生百度风格前端（适配 >= 1280×720 无横向滚动条）
│       ├── index.html           # 首页（百度风格搜索入口 + 双时间基准最热社会新闻榜单）
│       ├── search.html          # 检索结果页（吸顶搜索栏 + 原位折叠相似新闻 + 预留 AI 综合摘要槽位）
│       ├── article.html         # 单篇新闻详情页（五维热度拆解 + 平铺相似新闻 + 右侧流式多轮问答与停止生成）
│       ├── status.html          # 语料达标、5 站分布、热点基准、索引体积压缩比与最近 >=10 次历史任务页
│       ├── css/style.css        # 百度资讯搜索风格与桌面投影高可读样式
│       └── js/
│           ├── api.js           # REST 与 SSE 流式客户端封装（支持 AbortController 停止生成与离页中止）
│           ├── autocomplete.js  # 实时自动补齐与 ↑/↓/Enter/Esc 键盘导航组件
│           ├── home.js          # 首页热点榜加载、模式切换与超长查询提示/截断交互
│           ├── search.js        # 结果渲染、安全高亮展示、三维度排序、分页、相关搜索与原位相似新闻折叠
│           ├── article.js       # 详情渲染、首屏大模型配置检测与多轮流式问答交互
│           └── status.js        # 运行状态与历史记录可视化渲染
└── eval/
    ├── queries_template.json    # 30+ 组中文测试查询模板（关键词/通配符/语义各 >= 10 组）
    └── benchmark.py             # Top-10 池化标注导出、第 10 讲指标（P@5/MAP/NDCG/MRR）、P50/P95 压测与 20 篇问答核对表生成

tests/
├── unit/                        # 核心 IR 算法、去重、五维热度、防 XSS 摘要、互斥锁等单元测试
└── integration/                 # FastAPI 契约测试、筛选真实生效、多篇开关校验、回环鉴权、热重载与端到端冒烟测试

data/                            # 本地运行与打包数据目录（.gitignore 忽略，提交作业整目录打包）
├── news.db                      # SQLite 主数据库
├── .ingestion.lock              # 跨平台排他互斥锁文件（filelock）
├── .ingestion.lock.meta.json    # 当前持锁任务元数据（跨平台安全读取冲突信息）
├── models/fastembed/            # BAAI/bge-small-zh-v1.5 离线模型缓存
├── index/                       # CURRENT + 不可变版本目录 v_<timestamp>/
└── eval/                        # queries.json / qrels.json / qa_samples.json / report.md
```

**Structure Decision**: 采用单一 Python 项目结构（`src/ir/` + `tests/` + `data/`），由 FastAPI 直接托管轻量原生前端静态资源，零独立前端工程与外部服务运维依赖，严格遵循宪章原则 II“按需工程化”并支持 `uv` 单命令一键演示与 `data/` 整目录离线交付。

---

## Complexity Tracking

> 本方案严格遵守宪章全部六项原则，无违背原则 II 的过度工程化项。以下记录一项必要的技术取舍说明：

| 设计选择 | 为何需要 | 拒绝更简单替代方案的原因 |
|---------|---------|------------------------|
| 在 `src/ir/index/` 自主实现跳表倒排索引、位置倒排、BSBI + Gap/VB 压缩、轮排索引、2-gram 索引与跨分词边界校验（而非使用 SQLite FTS5 或 Whoosh） | 课程大作业的核心考察点在于信息检索基础原理与性能（20 分），自主实现可直接映射课程第 2–10 讲全部核心数据结构与评分模型，支撑设计文档与现场答辩。 | SQLite FTS5 / Whoosh 属于黑盒检索引擎，无法展示倒排表压缩比、跳表合并、课本轮排/2-gram 通配符检索以及 BM25F 与 VSM 对照实验。 |
