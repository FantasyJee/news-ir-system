# 中文新闻信息检索系统

## 完整提交材料与最新数据

[课程提交材料索引](submission/README.md)提供正式设计文档（Word/PDF）、12 页汇报 PPT、程序源码和配套数据包入口。2026 年 12 月 16 日数据快照共 32,299 篇新闻，索引版本 `v_20261216_073135`，完整语料、索引及中文语义模型缓存通过 [GitHub Release](https://github.com/FantasyJee/news-ir-system/releases/tag/submission-20261216) 下载。正式文档和 PPT 保留服务器上的 12 月 15 日原件，其中历史数字对应当时版本。

克隆仓库后，将 Release 中的 `news-ir-data-20261216.zip` 解压到仓库根目录形成 `data/`，再安装依赖并启动。真实密钥和用户搜索、问答历史不包含在交付包中。

## 2026 年 12 月 15 日课程演示版

[演示与部署说明](deploy/README.md) · [检索对照实验](docs/search-optimization-20261215/README.md)

将 `ir-source.zip` 和 `ir-data.zip` 解压到同一目录，进入 `ir-master`，运行 `uv sync --frozen`，再执行 `uv run ir serve`。离线演示前请先安装依赖。默认地址为 http://127.0.0.1:8000 。

- 已验证 31,317 篇报道、5 个站点、5,175 篇社会新闻。每日北京时间 07:30 和 19:30 在 181 自动更新，站点受限时会记录失败条目。
- 搜索支持关键词、通配符、语义、来源和日期组合筛选。结果页包含可选多篇的 AI 综合搜索。详情页使用单篇正文回答，提供追问和原文核对。
- 181 的问答已接通本机 Qwen3.5-4B。迁移到其他主机时自行配置兼容端点，见 `.env.181.example`。真实密钥只保存在原机器。评测归档中的历史数据对应当时版本。

## 一、2026 年 12 月 10 日的基线记录

截至 **2026-12-10**，基础版（`001-news-ir-system`）已完成全部 113 项任务与多轮收敛验收，核心实测指标如下：

| 维度 | 当前实测状态 | 作业 / 规格要求 | 结论 |
| --- | --- | --- | --- |
| 语料覆盖与规模 | **5 个站点**（中新网 18,960 / 澎湃 4,239 / 新浪 3,870 / 央视 2,411 / 网易 1,331），去重有效总数 **30,811 篇**（社会新闻 5,129 篇） | `≥ 4` 站、`> 30,000` 篇 | 达标 |
| 字段与时间有效率 | 标题 / 正文 / 来源 / 链接完整率 **100%**；原始发布时间有效率 **99.44%** | 字段 `100%`、时间 `≥ 95%` | 达标 |
| 索引版本与压缩 | 活跃版本 `v_20261210_132611`，词表 316,385 词，体积 ~208 MB，Gap + VB 压缩比 **3.234×** | 不可变版本快照、24h 内增量更新 | 达标 |
| 离线语义模型 | `BAAI/bge-small-zh-v1.5`（512 维，ONNX CPU）已固化至 `data/models/fastembed/` | 断网跨机开箱即用 | 达标 |
| 检索质量（34 组查询） | 全体 `Precision@5 = 0.9706`（关键词 BM25F `1.0000` vs VSM `0.5200`；通配符 `0.9667`；语义 `0.9500`） | `≥ 30` 组、`P@5 ≥ 80%` | 达标 |
| 服务端 P95 延迟 | 关键词 72 ms / 时间排序 86 ms / 热度排序 82 ms / 通配符 428 ms / 语义 1058 ms / 相似 144 ms / 补齐 0.08 ms | 词/通配 `< 1s`、语义/相似 `< 2s`、补齐 `< 300ms` | 达标 |
| 单篇大模型问答（20 篇） | 人工逐题核验：事实准确率 **100%**、未提及拒答率 **100%**、完整回答 P95 **4.68 s** | 准确率/拒答率 `≥ 90%`、完整回答 `≤ 10s` | 达标 |
| 自动化测试 | `uv run pytest` 共 **144 项**单元、集成与端到端冒烟测试全部通过 | 覆盖核心 IR 逻辑与 8 项必选功能 | 达标 |

---

## 二、使用了什么（技术栈与自研模块）

### 1. 开源组件与基础工具

| 组件 | 用途 | 说明 |
| --- | --- | --- |
| `Python >= 3.14` + `uv` | 运行环境与依赖管理 | 通过 `pyproject.toml` 与 `uv.lock` 一键复现环境 |
| `httpx` + `beautifulsoup4` + `lxml` + `trafilatura` | 异步定向采集与正文抽取 | 5 站礼貌限速抓取、DOM 解析与通用正文兜底 |
| `jieba3` | 中文分词 | 原生兼容 Python 3.14，配合精简停用词表 `src/ir/text/stopwords.txt` |
| `numpy` | 数值计算与精确向量检索 | 512 维归一化句向量矩阵存储、精确余弦 Top-K 与单遍事件聚类 |
| `fastembed`（`onnxruntime`）+ `BAAI/bge-small-zh-v1.5` | 本地离线句向量推理 | 纯 CPU 推理无需 PyTorch，模型缓存固定于 `data/models/fastembed/` |
| `SQLite`（标准库 `sqlite3`，WAL 模式） | 元数据、正文、事件簇、历史任务与会话存储 | 单文件 `data/news.db`，零外部数据库运维 |
| `filelock` | 跨平台任务互斥锁 | 原生兼容 Linux / macOS / Windows，防止并发采建冲突 |
| `fastapi` + `uvicorn` + `pydantic-settings` | Web REST / SSE 服务与配置管理 | 直接托管零构建链原生 HTML/CSS/ES6 前端 |
| `typer` | 命令行接口 | 统一入口 `uv run ir <subcommand>` |
| `openai` | 大模型流式问答客户端 | OpenAI Chat Completions 兼容协议，支持 DeepSeek 等主流接口 |
| `pytest` + `pytest-asyncio` | 自动化测试 | 144 项单元、集成与端到端冒烟测试，不依赖外网与密钥 |

### 2. 课程自研核心 IR 模块（非黑盒全文引擎）

不依赖 SQLite FTS5、Whoosh 或 Elasticsearch，全部核心检索算法在 `src/ir/` 中自主实现：

- **倒排与压缩**（`src/ir/index/`）：BSBI 分块构建与主/辅增量归并、Gap 差值 + Variable-Byte（VB）压缩、步长 $\lfloor\sqrt{L}\rfloor$ 跳表指针、位置倒排、胜者表（Champion Lists）、定长 `doc_stats.bin` 与不可变版本快照热重载。
- **通配符、补齐与纠错**（`src/ir/index/wildcard.py`、`trie.py`、`src/ir/search/wildcard_search.py`、`spellcheck.py`）：轮排索引（Permuterm）、2-gram 词典索引、Top-200 截断提示、跨分词边界受限原文校验（`*` 最多跨 8 个非标点字符不跨句）、Trie 前缀树 + 内存热词实时加权、2-gram + 编辑距离零命中拼写建议。
- **评分、排序与摘要**（`src/ir/search/`）：域加权 BM25F（标题权重 3.0 / 正文 1.0）与 TF-IDF VSM 基线对照、软合取 / 显式 `AND`/`OR`/`NOT` / 含虚词双引号短语二次核对、三维度确定性二级决胜排序、防 XSS 120–180 字双高亮动态摘要、两级兜底 PRF 相关搜索、跨源优先相似新闻。
- **五维自主热度与双时间基准**（`src/ir/hotness/`）：严禁抓取原站热榜，综合跨源事件覆盖度（0.35）+ 时间新鲜度衰减（0.25，估算时间降权 0.3×）+ 标题词突发度（0.20）+ 分站 P95 对数归一化原站基础互动（可选 0.15，缺失自动重分配权重）+ 本系统本地交互（0.05）；首页社会新闻采用原站社会类频道直通，支持联网 7 天 / 离线超 48 小时自动切换语料最新时间基准保活。

---

## 三、快速上手与日常运行

### 1. 安装依赖与环境配置

```bash
uv sync
cp .env.example .env
```

按需编辑 `.env`（不配置 `LLM_API_KEY` 时，除大模型问答外的全部检索、热点、相似新闻功能均可离线正常运行）：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `IR_DATA_DIR` | `data` | SQLite、索引、模型与评测数据根目录 |
| `HF_ENDPOINT` | `https://hf-mirror.com` | 首次下载向量模型的镜像地址 |
| `EMBEDDING_MODEL` | `BAAI/bge-small-zh-v1.5` | 本地句向量模型 |
| `SEMANTIC_MIN_SCORE` | `0.45` | 语义检索最低余弦相似度 |
| `SIMILAR_MIN_SCORE` | `0.50` | 相似新闻最低综合相似度 |
| `LLM_BASE_URL` | `https://api.deepseek.com/v1` | OpenAI 兼容接口地址 |
| `LLM_API_KEY` | 空 | 未配置时问答返回 `503`，详情页首屏提示并禁用发送 |
| `LLM_MODEL` | `deepseek-chat` | 问答模型名称 |
| `ENABLE_MULTI_DOC_QA` | `false` | 多篇综合问答加分项开关；关闭时调用返回 `400 MULTI_RAG_DISABLED` |

### 2. 常用命令

```bash
# 查看当前语料、索引、站点与验收达标状态（支持 --json）
uv run ir stats

# 启动 Web 服务（默认 http://127.0.0.1:8000）
uv run ir serve

# 离线模式启动（已存在 data/models/fastembed/ 时完全断网可用）
HF_HUB_OFFLINE=1 uv run ir serve

# 24 小时内增量采集 + 增量索引 + 本机热重载
uv run ir update --lookback-hours 24 --notify-server http://127.0.0.1:8000

# 仅重算事件聚类与五维热度（硬链接复用旧索引生成独立新快照并热重载）
uv run ir recompute-hotness --notify-server http://127.0.0.1:8000

# 从零全量采集与建库（如无现成 data/ 目录）
uv run ir crawl --target-per-site 7000 --days 90
uv run ir build-index

# 运行全套自动化测试（144 项，不依赖外网与密钥）
uv run pytest
```

Web 页面地址：

- 首页（百度风格搜索入口 + 当前最热社会新闻）：<http://127.0.0.1:8000/>
- 检索结果页：<http://127.0.0.1:8000/search.html?q=人工智能>
- 单篇详情与大模型问答页：<http://127.0.0.1:8000/article.html?id=11>
- 系统运行状态概览页：<http://127.0.0.1:8000/status.html>

### 3. 量化评测命令

```bash
# 1. 导出 34 组查询的 Top-10 池化标注模板
uv run ir eval --export-pool data/eval/pool_to_label.json

# 2. 基于固化 qrels.json 运行检索质量与 P50/P95 延迟评测（可选 --include-qa 抽测 20 篇问答）
uv run ir eval --queries data/eval/queries.json --qrels data/eval/qrels.json --output data/eval/report.md

# 3. 人工核验完 data/eval/qa_samples.json 后，不重跑评测直接重生 Markdown 报告
uv run ir eval --regenerate-report --output data/eval/report.md
```

---

## 四、目录结构与常用修改入口速查

```text
.
├── .specify/                 # Spec Kit 项目宪章（memory/constitution.md）、脚本与模板
├── .agents/skills/           # Spec Kit 斜杠命令技能定义（speckit-*）
├── specs/001-news-ir-system/ # 当前基础版的完整需求、方案、数据模型、接口契约与任务清单
├── docs/                     # 详细 LaTeX 现状与交接报告（project_status_report.tex / .pdf）
├── src/ir/
│   ├── config.py             # 集中配置（阈值、限速、路径、功能开关）
│   ├── models.py             # 统一 Pydantic 模型（SearchResultItem / SearchFilters / ReferenceDocument）
│   ├── cli.py                # `uv run ir` 全部子命令
│   ├── status.py             # 运行状态与验收指标聚合
│   ├── storage/              # SQLite WAL（db.py）、跨平台互斥锁（lock.py）、仓储（repository.py）
│   ├── text/                 # 分词与停用词（analyzer.py / stopwords.txt）、频道直通（channel.py）
│   ├── crawler/              # 通用限速基类（base.py）、去重（dedup.py）、调度（runner.py）、5 站适配器（sites/）
│   ├── index/                # 压缩、跳表/位置倒排、轮排/2-gram、Trie、BSBI 构建器、快照热重载
│   ├── semantic/             # 本地 BGE 向量编码（embedder.py）与 NumPy 向量库（vector_store.py）
│   ├── hotness/              # 双时间基准单遍事件聚类（clustering.py）与五维热度（scorer.py）
│   ├── search/               # BM25F/VSM、关键词/通配符/语义引擎、摘要、相关搜索、拼写纠错、统一门面
│   ├── qa/                   # 提示词模板（prompts.py）与流式多轮问答服务（service.py）
│   ├── web/                  # FastAPI 应用（app.py）、REST/SSE 路由（routes.py）与静态页（static/）
│   └── eval/                 # 34 组查询模板与第 10 讲评测工具（benchmark.py）
├── tests/                    # tests/unit/ 单元测试 + tests/integration/ 集成与端到端冒烟测试
└── data/                     # 本地语料、索引、离线模型与评测产出（.gitignore 忽略，不入 Git）
```

### 同学常见修改需求速查表

| 你想做什么修改 | 优先查看 / 修改的文件 | 改完后需要做什么 |
| --- | --- | --- |
| 新增一个新闻站点或修复某站抓取解析 | `src/ir/crawler/sites/<site>.py`、`src/ir/crawler/runner.py`、`src/ir/storage/repository.py` | 补单元测试；跑 `uv run ir crawl --sites <site>` |
| 调整社会新闻频道判定规则 | `src/ir/text/channel.py` | 重算热度：`uv run ir recompute-hotness` |
| 调整五维热度公式权重或事件聚类阈值 | `src/ir/hotness/scorer.py`、`src/ir/hotness/clustering.py` | 重算热度快照：`uv run ir recompute-hotness`（无需重建倒排） |
| 修改 BM25F 权重、排序规则或新增检索特性 | `src/ir/search/scoring.py`、`keyword.py`、`wildcard_search.py`、`semantic_search.py`、`service.py` | 跑 `uv run pytest` 与 `uv run ir eval` 核对 P@5 与延迟 |
| 修改动态摘要、相关搜索或相似新闻逻辑 | `src/ir/search/snippet.py`、`related.py`、`semantic_search.py` | 跑 `tests/unit/test_wildcard_and_snippet.py` 等单测 |
| 修改前端页面样式、新增筛选控件或交互 | `src/ir/web/static/*.html`、`css/app.css`、`js/*.js` | 重载浏览器验证 `1280×720` 无横向滚动、无 XSS |
| 修改大模型问答提示词或开启多篇综合问答 | `src/ir/qa/prompts.py`、`src/ir/qa/service.py`、`.env`（`ENABLE_MULTI_DOC_QA=true`） | 跑 `tests/unit/test_qa_service.py` 与 `tests/integration/test_extension_contracts.py` |

---

## 五、如何使用 Spec Kit（`specs/`）协作与扩展

本项目采用 **Spec-Driven Development（Spec Kit）** 管理需求、设计、接口契约与任务收敛，所有规范文档均已中文编写并保存在仓库中。

### 1. 先读哪些文档（推荐阅读顺序）

1. **项目宪章**：[.specify/memory/constitution.md](.specify/memory/constitution.md) — 6 条最高准则（特别是原则 II“按需工程化、禁止过度设计”、原则 IV“真实语料与量化自测”、原则 V“禁止提交 `data/` 与 `.env`”、原则 VI“平实中文文档”）。
2. **需求规格**：[specs/001-news-ir-system/spec.md](specs/001-news-ir-system/spec.md) — 6 个用户故事、27 条功能需求（`FR-001`–`FR-027`）、8 项量化标准（`SC-001`–`SC-008`）及 29 项澄清决策。
3. **技术方案与调研**：[specs/001-news-ir-system/plan.md](specs/001-news-ir-system/plan.md) 与 [specs/001-news-ir-system/research.md](specs/001-news-ir-system/research.md) — 架构蓝图、所有数学公式与开源组件说明表。
4. **数据模型与契约**：[specs/001-news-ir-system/data-model.md](specs/001-news-ir-system/data-model.md)、[contracts/http-api.yaml](specs/001-news-ir-system/contracts/http-api.yaml)、[contracts/cli.md](specs/001-news-ir-system/contracts/cli.md) — 表结构、二进制索引格式、API 与 CLI 参数约定。
5. **任务清单**：[specs/001-news-ir-system/tasks.md](specs/001-news-ir-system/tasks.md) — 已完成并收敛的 113 项任务记录。

### 2. 两种协作修改流程

#### 场景 A：修 Bug 或微调现有功能（不需要新建 Spec）

1. 先核对 `specs/001-news-ir-system/spec.md` 与 `contracts/`，确认改动不破坏已有接口契约与验收指标；
2. 直接修改 `src/ir/` 与 `tests/` 对应文件；
3. 运行 `uv run pytest` 确保全部 144 项测试通过；若涉及检索质量或热度排序，补跑 `uv run ir recompute-hotness` 或 `uv run ir eval` 验证。

#### 场景 B：开发新功能或创新加分项（推荐使用 Spec Kit 完整流程）

本项目在 `.agents/skills/` 中已配置完整的 Spec Kit 斜杠命令。在支持 Skills 的 AI 编程工具（如 Antigravity CLI / Claude / Cursor 等）中，可按以下顺序推进一个新特性（例如 `002-metaso-ai-search`）：

```text
1. /speckit-specify <用中文描述你要加的新功能>
   └─ 自动创建新特性目录 specs/002-xxx/ 与 spec.md，不破坏 001 基础版文档
2. /speckit-clarify
   └─ 针对模糊需求做最多 5 轮精准澄清并写回 spec.md
3. /speckit-plan
   └─ 生成 plan.md、research.md、data-model.md、contracts/，自动做宪章合规检查
4. /speckit-tasks
   └─ 按用户故事与依赖顺序生成可执行的 tasks.md
5. /speckit-analyze（可选）
   └─ 跨文档一致性与质量体检
6. /speckit-implement
   └─ 按 tasks.md 逐步编码实现并运行测试
7. /speckit-converge
   └─ 核对代码现状与 spec/plan/tasks 的差距，把遗漏项追加到 tasks.md 直至完全收敛
```

> **提示**：切勿直接改写 `specs/001-news-ir-system/` 中已收敛的历史需求来塞入加分项；新建 `002-xxx` 特性规格既能保持基础版可追溯，也方便后期撰写《设计文档》的“创新点”章节。

### 3. 已接入的扩展功能

- `ENABLE_MULTI_DOC_QA=true` 且模型已配置时，可在搜索结果中选取两至五篇报道，按编号关联原文。单篇追问与跨篇会话各自绑定参考文档，切换选篇后重新提问。
- 三种检索模式均可使用来源、日期、分类及仅社会新闻筛选。日期使用北京时间闭区间。

## 六、离线打包交付与 Git 协作规范

1. **严禁入库的文件**：`data/`（语料库 `news.db`、索引 `index/`、离线模型 `models/`、评测数据 `eval/`）和 `.env`（含 API 密钥）均已在 `.gitignore` 中忽略，**切勿强制 `git add -f`**。
2. **离线打包演示**：将整个项目目录（源码 + `.venv/` + `data/news.db` + `data/index/` + `data/models/fastembed/`）拷至演示机，执行：

```bash
HF_HUB_OFFLINE=1 IR_DATA_DIR=data uv run ir serve
```

3. **提交前检查清单**：
   - `uv run pytest` 全绿；
   - `git status` 确认无 `data/` 或 `.env` 泄露；
   - 若修改了公共依赖，确保 `pyproject.toml` 与 `uv.lock` 同步提交。
