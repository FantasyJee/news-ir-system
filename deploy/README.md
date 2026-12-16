# 课程演示与复现

## 181 上的实验环境

- 入口 [新闻首页](http://192.168.2.181:18080/)、[运行状态](http://192.168.2.181:18080/status.html)、[单篇示例](http://192.168.2.181:18080/article.html?id=13543)。需要能连接 181 的校园或实验室内网。
- 站点使用本机 CPU 提供检索。问答使用 181 上已有的 Qwen3.5-4B 与 vLLM 0.17.1，监听 127.0.0.1:18081。模型服务使用独立鉴权，正文与问题保留在本机。网页为内网课程演示，应限制访问范围。
- 2026 年 12 月 15 日 15:19 发布快照 v_20261215_151039，共 31,317 篇。时间以北京时间为准。滚动采集中 5 站均有新增，新增 506 篇，32 条请求或解析失败，记录为 partial。按已确认的原始发布时间统计，最新一篇发表于 15:08:09。定时发布会继续改变在线数据，作业包保留此次快照。
- 运行 144 项自动化测试，均通过。浏览器核验了单篇事实、同一会话追问、原文未提及、两篇对比。端到端耗时受网络、模型冷启动和 GPU 占用影响，实测记录另附。回答使用可跳转的编号与原文节选，关键数字仍应核对原文。
- 查询“人工智能 AND 医疗”后依次切换相关度、时间、热度排序，再查看摘要和相似新闻。用“人工＊智能”演示通配符，用“高校毕业生找工作有哪些支持政策”演示语义检索。可选 2 至 5 篇进行 AI 综合搜索。详情页 13543 可问“预计有多少毕业生？”，再问“文中有没有提到平均起薪？”。

## 在另一台机器复现

将 ir-source.zip、ir-data.zip 解压至同一目录，合并其中的 ir-master。保留 data/index/CURRENT 和版本文件夹的层级。进入 ir-master，用 uv 安装锁定依赖。首次安装 Python 3.14 和依赖需要网络或预置缓存。

```bash
uv sync --frozen
uv run ir stats
uv run python tools/verify_release.py
uv run ir serve --host 127.0.0.1 --port 8000
```

另一个终端可用 `uv run python tools/verify_release.py --url http://127.0.0.1:8000` 检查正在运行的接口。内置自测会复制一份数据到临时目录。语料包已含 512 维 BGE 中文编码模型与完整索引，不需要重新爬取。网络隔离时可设置 HF_HUB_OFFLINE=1。无需模型密钥即可浏览、搜索和查看相似新闻。

问答需要单独的 OpenAI 兼容推理端点。181 的服务已接通。迁移时从 .env.example 复制出 .env，设置 LLM_BASE_URL、LLM_MODEL、LLM_API_KEY 和 ENABLE_MULTI_DOC_QA=true。vLLM 的 Qwen3.5-4B 配置另见 .env.181.example。不支持 chat_template_kwargs 的接口需移除 LLM_ENABLE_THINKING 行。提交包不包含真实凭据、历史会话或 Qwen 推理权重。Redis、外部搜索集群及商业 API 均非检索依赖。

## 更新与恢复

181 使用已有的 news-ir-course.service 和两个用户服务。系统配置文件中的路径仅对应这台机器。普通本地启动无需安装 systemd 单元。需要定期增量采集的其他平台可用 `uv run ir serve --enable-scheduler --update-interval-hours 12`，进程需保持运行。181 使用独立定时器并关闭内置调度，以免重复执行。

```bash
systemctl --user list-timers --all news-ir-update.timer
systemctl --user status news-ir-course news-ir-model news-ir-update.timer
cat ../management/update-status.json
tail -n 20 ../logs/update.log
# 需要立即采集时执行，任务通常持续数分钟
systemctl --user start --no-block news-ir-update.service
```

- news-ir-update.timer 按 Asia/Shanghai 每日 07:30、19:30 触发，Persistent=true。用户已启用 Linger。离线期间错过的时段会在恢复后补跑一次。站点不可访问时不能保证逐篇覆盖。
- update_news.py 获取写锁，在独立 SQLite 副本里回溯 48 小时，目标为每站新增 100 篇，沿用请求限速、重试和熔断。tools/build_checked.py 复用存量向量，计算新增向量并更新倒排、词典、补齐和新闻事件热度。即使没有新增文章也会重算热度。发布前校验索引父版本、文档编号、向量数、热点、SQLite 和近 24 小时的已知发布时间。
- 合并时保留在线点击、问答和查询历史。运行库在 /dev/shm/course-news-ir-20261214/data，持久备份在上级目录 news-live-backup.db，脱敏副本在 data/news.db。网页每 15 秒检查 CURRENT 变化。保留三个最新的定时快照和原始版本。若出现失败，先检查 update-status.json 和日志，复核运行库与 CURRENT，再补跑任务。
- news-ir-model.service 启动时选择可用显存最多的 GPU，空闲不足会等待重试。模型和环境路径取自本机现存只读资源。warmup.py 在健康检查后发送两条合成问题，触发首次推理编译。凭据由上级目录 management/news-model.env 提供，变量为 VLLM_API_KEY，文件权限应为 0600，内容和应用 .env 中的 LLM_API_KEY 保持相同。应用与模型分别启动，预热期间仍可检索。
- 同组服务器部署示例包含在 management/ 和 ir-master/deploy/。本机预留的密钥文件和历史备份应始终留在提交目录之外。若迁移整套服务，先调整绝对路径、监听地址、模型运行环境与 GPU 资源，并创建 management 和 logs 目录。

## 评测数据的时间范围

data/eval 中的评测报告和 docs/project_status_report.* 是早期实验归档。docs/search-optimization-20261215 记录 30,811 篇固定语料上的检索对照。新增文章可能进入前五，原标注未覆盖这些新文章，不能直接把旧指标当作新语料上的成绩。答辩使用设计文档中的版本说明。
