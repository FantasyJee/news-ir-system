/* 运行概览与最近任务。所有数据来自同一份状态快照。 */
(function () {
  "use strict";
  const byId = (id) => document.getElementById(id);
  const escape = API.escapeHTML;
  const number = (n) => Number(n || 0).toLocaleString("zh-CN");
  const formatTime = API.formatTime;
  const previewSize = 5;
  const refresh = byId("refresh-status");
  const more = byId("more-runs");
  let recentRuns = [];
  let expanded = false;
  let lastUpdate = "";

  const statuses = {
    idle: ["待运行", ""], ok: ["正常", "ok"], partial: ["部分成功", "warn"],
    circuit_open: ["熔断", "warn"], failed: ["失败", "error"], running: ["运行中", "running"],
    completed: ["已完成", "ok"], skipped_locked: ["锁冲突跳过", "warn"]
  };
  const types = { incremental: "增量采集", full_crawl: "全量采集", reindex: "重建索引" };

  function state(label, tone) {
    return '<span class="st-state st-' + tone + '">' + escape(label) + '</span>';
  }

  function statusLabel(status) {
    const item = statuses[status] || [status || "—", ""];
    return state(item[0], item[1]);
  }

  function bytes(value) {
    const n = Number(value || 0);
    if (n < 1024) return n + " B";
    if (n < 1024 ** 2) return (n / 1024).toFixed(1) + " KB";
    if (n < 1024 ** 3) return (n / 1024 ** 2).toFixed(1) + " MB";
    return (n / 1024 ** 3).toFixed(2) + " GB";
  }

  function renderAcceptance(acceptance) {
    const criteria = [
      ["活跃站点 ≥ 4 家", acceptance.meets_min_sites],
      ["新闻 > 30,000 篇", acceptance.meets_min_articles],
      ["时间有效率 ≥ 95%", acceptance.meets_time_valid_rate]
    ];
    byId("accept-list").innerHTML = criteria.map(([label, passed]) =>
      '<li><span class="st-test st-' + (passed ? "ok" : "error") +
        '" role="img" aria-label="' + (passed ? "达标" : "未达标") + '">' +
        (passed ? "✓" : "!") + "</span>" + label + "</li>"
    ).join("");
  }

  function renderSites(sites, total) {
    const normal = sites.filter((site) => site.last_status === "ok").length;
    byId("site-summary").textContent = sites.length ? normal + " / " + sites.length + " 家采集正常" : "";
    const rows = sites.slice().sort((a, b) => b.count - a.count);
    byId("site-table").innerHTML = rows.map((site) => {
      const percent = total ? 100 * site.count / total : 0;
      const time = escape(formatTime(site.last_crawled_at));
      return '<tr><th scope="row">' + escape(site.source_name) +
        '<small class="st-source-id">' + escape(site.source_id) + '</small></th>' +
        '<td class="st-volume"><div><span class="st-track" aria-hidden="true"><i style="width:' +
        Math.min(100, Math.max(0, percent)) + '%"></i></span>' + number(site.count) + '</div></td>' +
        '<td class="st-share">' + (total ? percent.toFixed(1) + "%" : "—") + '</td>' +
        '<td class="st-crawl" data-label="最近采集">' + time + '</td>' +
        '<td class="st-health">' + statusLabel(site.last_status) + '</td>' +
        '<td class="st-streak" data-label="连续失败">' + number(site.consecutive_failures) + '</td></tr>';
    }).join("") || '<tr><td colspan="6" class="st-empty">暂无站点数据</td></tr>';
  }

  function renderRuns() {
    const rows = expanded ? recentRuns : recentRuns.slice(0, previewSize);
    byId("run-table").innerHTML = rows.map((run) => {
      const duration = run.duration_sec == null ? "—" : Number(run.duration_sec).toFixed(1) + " 秒";
      return '<tr><th scope="row"><span class="st-task-id">#' + escape(run.run_id) + '</span> ' +
        escape(types[run.run_type] || run.run_type) + '</th>' +
        '<td class="st-start">' + escape(formatTime(run.started_at)) + '</td>' +
        '<td class="st-health">' + statusLabel(run.status) + '</td>' +
        '<td data-label="新增">' + number(run.inserted_count) + '</td>' +
        '<td data-label="重复">' + number(run.duplicate_count) + '</td>' +
        '<td data-label="失败">' + number(run.failed_count) + '</td>' +
        '<td data-label="耗时">' + duration + '</td>' +
        '<td class="st-version" data-label="索引版本">' + escape(run.index_version || "—") + '</td>' +
        '<td class="st-notes" data-label="备注">' + escape(run.notes || "—") + '</td></tr>';
    }).join("") || '<tr><td colspan="9" class="st-empty">暂无任务记录</td></tr>';
    more.hidden = recentRuns.length <= previewSize;
    more.textContent = expanded ? "收起" : "查看全部 " + recentRuns.length + " 项任务";
    more.setAttribute("aria-expanded", String(expanded));
  }

  function render(data) {
    byId("stat-total").textContent = number(data.total_articles);
    byId("stat-social").textContent = number(data.social_articles);
    byId("stat-sites").textContent = number(data.active_site_count);
    byId("stat-rate").textContent = (data.published_time_valid_rate * 100).toFixed(2) + "%";
    renderSites(data.site_counts || [], data.total_articles);
    renderAcceptance(data.acceptance || {});

    byId("stat-version").textContent = data.active_index_version || "尚未构建";
    byId("stat-vocab").textContent = number(data.vocab_size) + " 词";
    byId("index-size").textContent = bytes(data.index_disk_bytes);
    byId("index-ratio").textContent = data.index_compression_ratio
      ? Number(data.index_compression_ratio).toFixed(2) + "×" : "—";

    const baseline = data.hotness_baseline || {};
    byId("baseline-mode").textContent = baseline.mode === "corpus_latest" ? "语料最新时间" : "实时基准";
    byId("baseline-window").textContent = baseline.window_days ? "近 " + baseline.window_days + " 天" : "—";
    byId("baseline-time").textContent = formatTime(baseline.baseline_at);
    byId("baseline-updated").textContent = formatTime(baseline.updated_at);
    byId("llm-api").innerHTML = data.llm_configured ? state("已配置", "ok") : state("未配置", "warn");
    byId("llm-multi").innerHTML = !data.multi_rag_enabled ? state("未启用", "")
      : data.llm_configured ? state("已启用", "ok") : state("待配置接口", "warn");

    const last = data.last_crawl_run;
    byId("last-run").innerHTML = last
      ? '上次采集 #' + escape(last.run_id) + ' · 新增 ' + number(last.inserted_count) +
        ' 篇 · 失败 ' + number(last.failed_count) + ' 条 ' + statusLabel(last.status) : "";
    recentRuns = data.recent_runs || [];
    renderRuns();
  }

  async function load() {
    if (refresh.disabled) return;
    const error = byId("status-error");
    const time = byId("status-updated");
    refresh.disabled = true;
    const abort = new AbortController();
    const timeout = setTimeout(() => abort.abort(), 25000);
    try {
      const data = await API.get("/api/v1/status", null, abort.signal);
      render(data);
      lastUpdate = new Date().toLocaleTimeString("zh-CN", { hour12: false });
      time.textContent = lastUpdate + " 已刷新";
      error.hidden = true;
    } catch (e) {
      time.textContent = lastUpdate ? "上次刷新 " + lastUpdate : "未读取到数据";
      error.textContent = (abort.signal.aborted ? "请求超时" : "暂时无法读取系统状态") +
        "，请稍后重试。" + (lastUpdate ? "当前显示上次刷新时的数据。" : "");
      error.hidden = false;
      if (!lastUpdate) {
        byId("site-table").innerHTML = '<tr><td colspan="6" class="st-empty">未读取到站点数据</td></tr>';
        byId("run-table").innerHTML = '<tr><td colspan="9" class="st-empty">未读取到任务记录</td></tr>';
      }
    } finally {
      clearTimeout(timeout);
      refresh.disabled = false;
    }
  }

  more.addEventListener("click", function () {
    expanded = !expanded;
    renderRuns();
    if (!expanded) more.scrollIntoView({ block: "nearest" });
  });
  refresh.addEventListener("click", load);
  load();
  setInterval(() => { if (!document.hidden) load(); }, 30000);
})();
