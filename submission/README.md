# 课程提交材料

四项提交材料的位置如下：

1. 设计文档：[Word](设计文档/中文新闻信息检索系统设计与测试.docx)、[PDF](设计文档/中文新闻信息检索系统设计与测试.pdf)。
2. 汇报 PPT：[中文新闻信息检索系统](汇报/中文新闻信息检索系统.pptx)。
3. 程序源码：仓库中的 [src](../src/)、[tests](../tests/)、[deploy](../deploy/) 和依赖配置。下载本次 Release 的 Source code 可取得对应版本。
4. 支持检索运行的完整新闻语料、索引和中文语义模型缓存：[news-ir-data-20261216.zip](https://github.com/FantasyJee/news-ir-system/releases/download/submission-20261216/news-ir-data-20261216.zip)。

[本次发布页面](https://github.com/FantasyJee/news-ir-system/releases/tag/submission-20261216)还提供原始材料压缩包和 SHA256 校验清单。私有仓库的附件需要登录有权限的 GitHub 账号后下载。

## 版本说明

设计文档、12 页汇报 PPT 和[问答实测记录](验收/问答实测.json)为服务器中 2026 年 12 月 15 日保存的最新正式材料，上传时保留原件。文档中的语料规模、截图和历史测试对应材料撰写时的版本。

本次数据包更新到 2026 年 12 月 16 日：共 32,299 篇新闻，其中社会新闻 5,230 篇，覆盖 5 个站点，索引版本为 `v_20261216_073135`。完整文件清单、模型版本、文件 SHA256 和验证结果见[数据快照清单](data-snapshot-20261216.json)。

数据快照已通过 SQLite 完整性检查、数据库与索引及向量 ID 一致性检查，并在断网模式下验证关键词、通配符、语义检索、自动补齐、热点、相似新闻和排序。项目原有 144 项自动化测试已通过。本次打包没有重新运行新闻问答或重新评测历史质量分数。

## 下载后运行

将仓库源码下载或克隆到本机，把 `news-ir-data-20261216.zip` 解压到仓库根目录，形成 `data/news.db`、`data/index/CURRENT` 和 `data/models/fastembed/`。

安装好 uv 后，在仓库根目录执行：

```bash
uv sync --frozen
```

复制 `.env.example` 为 `.env`（Windows PowerShell 使用 `Copy-Item .env.example .env`，Linux/macOS 使用 `cp .env.example .env`），然后运行：

```bash
uv run ir stats
uv run ir serve
```

浏览器访问 `http://127.0.0.1:8000/`。首次安装 Python 3.14 和依赖需要联网或预先准备依赖缓存；本包已带中文语义模型缓存，安装完成后检索可断网运行。

单篇和多篇 AI 问答需要另行配置兼容的模型端点与密钥，参考[部署说明](../deploy/README.md)和 [.env.181.example](../.env.181.example)。数据包不包含 Qwen 大模型权重或服务器密钥。

## 数据范围

导出的数据库保留新闻正文、元数据、事件簇、热度快照和采集记录，清空历史搜索及问答会话，并清零本地点击与问答计数。线上原库没有修改，保留原索引记录的热度结果。

`data/eval/` 中的基线评测对应历史语料，不能直接当作本次 32,299 篇新闻的重新评分。

`data/`、真实 `.env`、虚拟环境和缓存继续由 `.gitignore` 排除；完整数据通过版本化 Release 附件交付。

数据包 SHA256：

```text
c8037bd613861ba65f0a8b841d1748cead887ab58072334ce564360847dbc24a  news-ir-data-20261216.zip
```
