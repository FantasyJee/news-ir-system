/* 搜索结果页：三模式检索、四维筛选、三维排序、分页、相关搜索与相似新闻 */
(function () {
  "use strict";
  const $ = function (sel) { return document.querySelector(sel); };

  const state = {
    q: "",
    mode: "keyword",
    sort: "relevance",
    page: 1,
    page_size: 10,
    sources: [],
    date_from: "",
    date_to: "",
    category: "",
    social_only: false,
    scorer: "bm25f"
  };
  let activeSearch = null;
  let aiEnabled = false;
  let aiSession = null;
  let aiRequest = null;
  let aiArticles = [];
  let qlimit;
  const hints = {
    keyword: '输入关键词或 "完整短语"',
    wildcard: "用 * 匹配任意长度，? 匹配一个字符",
    semantic: "用一句话描述想找的新闻"
  };

  function hasWildcard(q) {
    return /[*?＊？]/.test(q);
  }

  function startQuery(q, mode) {
    state.q = q;
    state.mode = mode;
    state.page = 1;
    runSearch();
    if (window.scrollY > 0) window.scrollTo(0, 0);
  }

  function readState() {
    state.q = API.qs("q").trim();
    state.mode = ["wildcard", "semantic"].includes(API.qs("mode")) ? API.qs("mode") : "keyword";
    state.sort = ["time", "hotness"].includes(API.qs("sort")) ? API.qs("sort") : "relevance";
    const size = Number(API.qs("page_size"));
    state.page_size = [10, 20, 50].includes(size) ? size : 10;
    const page = Number(API.qs("page"));
    state.page = Number.isInteger(page) && page >= 1 && page <= 1000 / state.page_size ? page : 1;
    state.sources = (API.qs("source") || "").split(",").filter(Boolean);
    state.date_from = API.qs("date_from");
    state.date_to = API.qs("date_to");
    state.category = API.qs("category");
    state.social_only = API.qs("social") === "1";
    state.scorer = API.qs("scorer") === "vsm" ? "vsm" : "bm25f";
  }

  function syncForm() {
    const hq = $("#header-q");
    hq.value = state.q;
    hq.placeholder = hints[state.mode];
    qlimit.refresh();
    document.querySelectorAll("#header-mode .mode-btn").forEach(function (button) {
      const active = button.dataset.mode === state.mode;
      button.classList.toggle("active", active);
      button.tabIndex = active ? 0 : -1;
      button.setAttribute("aria-checked", active ? "true" : "false");
    });
    document.querySelectorAll("#source-checks input").forEach(function (input) {
      input.checked = state.sources.indexOf(input.value) >= 0;
    });
    if ($("#filter-from")) $("#filter-from").value = state.date_from;
    $("#filter-to").setCustomValidity("");
    $("#filter-to").value = state.date_to;
    if ($("#filter-category")) $("#filter-category").value = state.category;
    if ($("#filter-social")) $("#filter-social").checked = state.social_only;
    $("#filter-scorer").value = state.scorer;
    $("#filter-scorer").closest(".field").hidden = state.mode !== "keyword";
    $("#page-size").value = String(state.page_size);
    const totalFilters = state.sources.length + [state.date_from || state.date_to, state.category, state.social_only, state.mode === "keyword" && state.scorer !== "bm25f"].filter(Boolean).length;
    $("#filter-count").textContent = totalFilters || "";
    document.title = (state.q ? state.q + " · " : "") + "新闻搜索 · 观澜新闻";
    document.querySelectorAll("#sort-tabs button").forEach(function (button) {
      button.classList.toggle("active", button.dataset.sort === state.sort);
      button.setAttribute("aria-pressed", String(button.dataset.sort === state.sort));
    });
  }

  function currentURLParams() {
    return {
      q: state.q,
      mode: state.mode,
      sort: state.sort,
      page: state.page === 1 ? "" : String(state.page),
      page_size: state.page_size === 10 ? "" : String(state.page_size),
      source: state.sources.join(","),
      date_from: state.date_from,
      date_to: state.date_to,
      category: state.category,
      social: state.social_only ? "1" : "",
      scorer: state.scorer
    };
  }

  function setLoading() {
    $("#results").innerHTML = '<div class="loading"><span class="spinner"></span>正在检索…</div>';
    $("#notices").innerHTML = "";
    $("#pagination").innerHTML = "";
    $("#related-list").innerHTML = '<span class="small muted">暂无推荐</span>';
    $("#result-meta").textContent = "正在检索…";
  }

  function renderNotices(data) {
    const notices = (data.notices || []).slice();
    let html = notices.map(function (text) {
      return '<div class="notice">' + API.escapeHTML(text) + "</div>";
    }).join("");
    if (data.did_you_mean && data.did_you_mean.length) {
      html += '<div class="notice info">您是不是想搜：' + data.did_you_mean.map(function (text, index) {
        return '<button class="related-chip" data-dym="' + index + '">' + API.escapeHTML(text) + "</button>";
      }).join(" ") + "</div>";
    }
    if (state.mode === "keyword" && /[*＊]|[?？]./.test(state.q) && /[\p{L}\p{N}_]/u.test(state.q)) {
      html += '<div class="notice info">查询中含通配符<button class="related-chip" id="try-wildcard">按通配符查找</button></div>';
    }
    const terms = data.expanded_terms || [];
    if (state.mode === "wildcard" && terms.length) {
      html += '<details class="expanded-terms"><summary>查看匹配词（' + terms.length + '）</summary>' +
        '<div class="related-list">' + terms.map(function (term, index) {
          return '<button class="related-chip" data-term="' + index + '" title="按关键词检索">' +
            API.escapeHTML(term) + '</button>';
        }).join("") + '</div></details>';
    }
    $("#notices").innerHTML = html;
    if ($("#try-wildcard")) $("#try-wildcard").onclick = function () { startQuery(state.q, "wildcard"); };
    $("#notices").onclick = function (event) {
      const term = event.target.closest("[data-term]");
      const spelling = event.target.closest("[data-dym]");
      if (term) startQuery(terms[Number(term.dataset.term)], "keyword");
      if (spelling) startQuery(data.did_you_mean[Number(spelling.dataset.dym)], "keyword");
    };
  }

  // 服务端已经转义原文。只允许高亮标记通过，任何其余标签均按文本展示。
  function highlightHTML(text) {
    return String(text || "").replace(/<(?!\/?mark>)/g, "&lt;");
  }

  function snippetFor(item) {
    const snippet = String(item.snippet || "");
    const rows = snippet.split(/\r?\n/);
    if (rows.length > 1 && rows[0].replace(/<\/?mark>/g, "").trim() === String(item.title || "").trim()) {
      rows.shift();
      const cleaned = rows.filter(row => !/^(?:来源[：:]|.{2,10}\s*\|\s*\d{4}|原标题[：:]\s*$)/.test(row.trim())).join(" ").trim();
      if (cleaned.length > 16) return highlightHTML(cleaned);
    }
    return highlightHTML(snippet);
  }

  function sourceLink(url) {
    if (!/^https?:\/\//i.test(url || "")) return "";
    return '<a href="' + API.escapeHTML(url) + '" target="_blank" rel="noopener noreferrer">原文' + NewsUI.icon("ext") + '</a>';
  }

  function renderItems(data) {
    const container = $("#results");
    if (!data.items || data.items.length === 0) {
      container.innerHTML = '<div class="empty-state"><strong>没有找到相关新闻</strong>' +
        "<p>试试更换关键词、切换检索模式，或放宽站点与日期筛选。</p>" +
        (state.mode === "keyword" ? '<button class="btn btn-sm" id="try-semantic">试试语义检索</button>' : "") +
        (state.sources.length || state.date_from || state.date_to || state.social_only || state.category ?
          ' <button class="btn btn-sm" id="clear-filters">清除筛选条件</button>' : "") + "</div>";
      if ($("#try-semantic")) $("#try-semantic").onclick = function () { startQuery(state.q, "semantic"); };
      if ($("#clear-filters")) $("#clear-filters").onclick = function () { $("#reset-filters").click(); };
      return;
    }
    container.innerHTML = data.items.map(function (item) {
      const estimated = item.published_at_estimated
        ? '<span class="badge badge-amber">采集时间</span>' : "";
      const clusterBadge = item.cluster_source_count > 1
        ? '<span class="badge badge-brand">' + item.cluster_source_count + " 源报道</span>" : "";
      return '<article class="result-item" data-doc-id="' + item.doc_id + '">' +
        NewsUI.saveButton(item) +
        '<h3 class="result-title"><a href="/article.html?id=' + item.doc_id + '">' +
          highlightHTML(item.title_highlight) + "</a></h3>" +
        '<p class="result-snippet">' + snippetFor(item) + "</p>" +
        '<div class="result-meta">' +
          '<span class="badge">' + API.escapeHTML(item.source_name) + "</span>" +
          '<span class="badge badge-blue">' + API.escapeHTML(item.category) + "</span>" +
          estimated + clusterBadge +
          "<span>" + API.escapeHTML(API.formatTime(item.published_at)) + "</span>" +
          '<span class="dot">·</span><span>热度 ' + Number(item.hotness_score).toFixed(1) + "</span>" +
          '<span class="dot">·</span><span class="relevance">相关度 ' + Number(item.relevance_score).toFixed(3) + "</span>" +
          '<span class="result-actions">' +
            sourceLink(item.url) +
            '<button class="btn btn-sm similar-btn" aria-expanded="false" data-id="' + item.doc_id + '">相似报道</button>' +
          "</span>" +
        "</div>" +
      "</article>";
    }).join("");

    NewsUI.syncSaved();
    container.querySelectorAll(".similar-btn").forEach(function (button) {
      button.addEventListener("click", function () { toggleSimilar(button); });
    });
  }

  async function toggleSimilar(button) {
    const article = button.closest(".result-item");
    const existing = article.querySelector(".similar-panel");
    if (existing) {
      const hidden = existing.classList.toggle("hidden");
      button.setAttribute("aria-expanded", String(!hidden));
      return;
    }
    button.setAttribute("aria-expanded", "true");
    const panel = document.createElement("div");
    panel.className = "similar-panel";
    panel.innerHTML = '<div class="loading" style="padding:16px;"><span class="spinner"></span>正在查找相似新闻…</div>';
    article.appendChild(panel);
    try {
      const data = await API.get("/api/v1/articles/" + button.dataset.id + "/similar", { limit: 5 }, activeSearch.signal);
      let html = "";
      if (data.notice) html += '<div class="notice" style="margin:12px 0 4px;">' + API.escapeHTML(data.notice) + "</div>";
      if (!data.items || !data.items.length) {
        if (!data.notice) html += '<div class="small muted" style="padding:12px 0;">暂无相似新闻</div>';
      } else {
        html += data.items.map(function (item) {
          return '<div class="similar-item"><div class="title"><a href="/article.html?id=' + item.doc_id + '">' +
            API.escapeHTML(item.title) + "</a></div>" +
            '<div class="meta">' + API.escapeHTML(item.source_name) + " · " +
            API.escapeHTML(API.formatTime(item.published_at)) + " · 相似度 " + Number(item.relevance_score).toFixed(3) +
            (item.published_at_estimated ? ' · <span class="badge badge-amber">采集时间</span>' : "") +
            "</div></div>";
        }).join("");
      }
      panel.innerHTML = html;
    } catch (error) {
      if (!panel.isConnected) return;
      panel.innerHTML = '<div class="notice">' + API.escapeHTML(error.message) +
        ' <button class="btn btn-sm">重试</button></div>';
      panel.querySelector("button").onclick = function () { panel.remove(); toggleSimilar(button); };
    }
  }

  function renderRelated(data) {
    const box = $("#related-list");
    if (!box) return;
    const related = (data.related_queries || []).filter(Boolean);
    if (!related.length) {
      box.innerHTML = '<span class="small muted">暂无推荐</span>';
      return;
    }
    box.innerHTML = related.map(function (text) {
      return '<button class="related-chip" data-related="' + encodeURIComponent(text) + '">' +
        API.escapeHTML(text) + "</button>";
    }).join("");
    box.querySelectorAll("[data-related]").forEach(function (chip) {
      chip.addEventListener("click", function () {
        const text = decodeURIComponent(chip.dataset.related);
        const mode = state.mode === "wildcard" && !hasWildcard(text) ? "keyword" : state.mode;
        startQuery(text, mode);
      });
    });
  }

  function renderPagination(data) {
    const box = $("#pagination");
    const totalPages = Math.max(1, Math.ceil(data.max_accessible / state.page_size));
    if (totalPages <= 1) { box.innerHTML = ""; return; }
    const current = state.page;
    const pages = [];
    const start = Math.max(1, Math.min(current - 2, totalPages - 4));
    const end = Math.min(totalPages, start + 4);
    for (let i = start; i <= end; i += 1) pages.push(i);
    let html = '<button class="page-btn" data-page="' + (current - 1) + '"' + (current <= 1 ? " disabled" : "") + ">上一页</button>";
    if (pages[0] > 1) html += '<button class="page-btn" data-page="1">1</button><span class="page-info">…</span>';
    html += pages.map(function (page) {
      const active = page === current;
      return '<button class="page-btn' + (active ? ' active' : '') + '" data-page="' + page +
        '"' + (active ? ' aria-current="page"' : '') + '>' + page + '</button>';
    }).join("");
    if (pages[pages.length - 1] < totalPages) {
      html += '<span class="page-info">…</span><button class="page-btn" data-page="' + totalPages + '">' + totalPages + "</button>";
    }
    html += '<button class="page-btn" data-page="' + (current + 1) + '"' + (current >= totalPages ? " disabled" : "") + ">下一页</button>";
    html += '<span class="page-info">第 ' + current + " / " + totalPages + " 页</span>";
    box.innerHTML = html;
    box.querySelectorAll(".page-btn[data-page]").forEach(function (button) {
      button.addEventListener("click", function () {
        const page = Number(button.dataset.page);
        if (!page || page === state.page || button.disabled) return;
        state.page = page;
        runSearch();
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
    });
  }

  function showInputHint(message) {
    $("#results").innerHTML = '<div class="empty-state"><strong>' + API.escapeHTML(message) + '</strong>' +
      '<p>' + API.escapeHTML(hints[state.mode]) + '</p></div>';
    $("#result-meta").textContent = "等待搜索";
  }

  function setFilters(open) {
    $("#filter-bar").hidden=!open;
    $("#filter-toggle").setAttribute("aria-expanded",String(open));
  }

  function showStart() {
    const sites=Array.from(document.querySelectorAll("#source-checks input:checked"),el=>el.parentNode.textContent.trim());
    const heading=sites.length===1 ? "在"+sites[0]+"中搜索" : "想查哪条新闻？";
    const examples={
      keyword:["人工智能","新能源汽车",'"人工智能" AND 教育',"冰雪经济"],
      wildcard:["新能源*","*消费","人?智能","高铁*"],
      semantic:["有哪些支持高校毕业生就业的政策","寒潮来临如何安全出行","新能源汽车销量有什么变化"]
    };
    $("#results").innerHTML='<div class="empty-state welcome">'+NewsUI.icon("search")+'<strong>'+API.escapeHTML(heading)+'</strong><p>'+API.escapeHTML(hints[state.mode])+'</p><div class="sample-queries">'+
      examples[state.mode].map(example=>'<button class="related-chip">'+API.escapeHTML(example)+'</button>').join("")+'</div></div>';
    $("#results").querySelectorAll(".related-chip").forEach(btn=>btn.onclick=()=>startQuery(btn.textContent,state.mode));
    $("#result-meta").textContent="等待搜索";
  }

  async function runSearch(replace) {
    // 同一个控制器负责当前搜索及其相似报道；切换状态后旧结果一律丢弃。
    if (activeSearch) activeSearch.abort();
    const controller = new AbortController();
    activeSearch = controller;
    API.setQuery(currentURLParams(), replace);
    syncForm();
    setLoading();
    resetSynthesis([]);
    if (!state.q) {
      showStart();
      return;
    }
    if (!qlimit.check()) { showInputHint("请先缩短查询"); return; }
    if (state.mode === "wildcard") {
      if (!/[\p{L}\p{N}_]/u.test(state.q)) {
        showInputHint("请在通配符前后补充文字或数字，例如 新能源*");
        return;
      }
      if (!hasWildcard(state.q)) {
        showInputHint("请在查询中加入通配符");
        if (API.countChars(state.q) < 300) {
          const prefix = document.createElement("button");
          prefix.className = "btn btn-sm";
          prefix.textContent = "搜索 " + state.q + "*";
          prefix.onclick = function () { startQuery(state.q + "*", "wildcard"); };
          $("#results .empty-state").appendChild(prefix);
        }
        return;
      }
    }
    try {
      const params = {
        q: state.q, mode: state.mode, sort: state.sort, scorer: state.scorer,
        page: state.page, page_size: state.page_size,
        source: state.sources.join(","), date_from: state.date_from,
        date_to: state.date_to, category: state.category, social_only: state.social_only
      };
      const data = await API.get("/api/v1/search", params, controller.signal);
      if (controller.signal.aborted) return;
      if (state.page > 1 && (state.page - 1) * state.page_size >= data.max_accessible) {
        state.page = 1;
        if (data.total > 0) return runSearch(true);
        API.setQuery(currentURLParams(), true);
      }
      $("#result-meta").textContent = "共 " + Number(data.total).toLocaleString("zh-CN") + " 条结果 · " + Math.round(data.elapsed_ms) + " ms" +
        (data.total > data.max_accessible ? " · 仅可翻阅前 " + data.max_accessible + " 条" : "");
      renderNotices(data);
      renderItems(data);
      resetSynthesis(data.items || []);
      renderRelated(data);
      renderPagination(data);
    } catch (error) {
      if (controller.signal.aborted) return;
      $("#results").innerHTML = '<div class="empty-state"><strong>检索失败</strong><p>' +
        API.escapeHTML(error.message) + '</p><button class="btn btn-sm">重试</button></div>';
      $("#results button").onclick = function () { runSearch(true); };
      $("#result-meta").textContent = "检索失败";
    }
  }

  function collectFilters() {
    state.sources = Array.from(document.querySelectorAll("#source-checks input:checked")).map(function (input) { return input.value; });
    state.date_from = $("#filter-from").value;
    state.date_to = $("#filter-to").value;
    state.category = $("#filter-category").value;
    state.social_only = $("#filter-social").checked;
    state.scorer = $("#filter-scorer").value;
    state.page = 1;
  }

  function bindEvents() {
    const headerInput = $("#header-q");
    qlimit = API.attachQueryLimit(headerInput, {
      container: $("#filter-bar").parentNode,
      before: $("#filter-bar")
    });
    // 以输入框中的文字为准，避免切换模式、排序或应用筛选时覆盖正在编辑的查询。
    function submitChanges(mode, sort) {
      if (!qlimit.check()) { headerInput.focus(); return; }
      const from = $("#filter-from");
      const to = $("#filter-to");
      to.setCustomValidity(from.value && to.value && from.value > to.value ? "截止日期不能早于起始日期" : "");
      if (!$("#filter-bar").checkValidity()) {
        setFilters(true);
        $("#filter-bar").reportValidity();
        return;
      }
      collectFilters();
      state.sort = sort;
      startQuery(headerInput.value.trim(), mode);
    }
    $("#filter-toggle").onclick = () => setFilters($("#filter-bar").hidden);
    $("#filter-bar").addEventListener("input", function () { $("#filter-to").setCustomValidity(""); });
    document.querySelectorAll("#header-mode .mode-btn").forEach(function (button) {
      button.addEventListener("click", function () {
        if (state.mode === button.dataset.mode) return;
        submitChanges(button.dataset.mode, state.sort);
      });
    });
    [$("#header-search-form"), $("#filter-bar")].forEach(function (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        submitChanges(state.mode, state.sort);
        if (form.id === "filter-bar" && $("#filter-bar").checkValidity() && matchMedia("(max-width:790px)").matches) {
          setFilters(false);
        }
      });
    });
    document.querySelectorAll("#sort-tabs button").forEach(function (button) {
      button.addEventListener("click", function () {
        submitChanges(state.mode, button.dataset.sort);
      });
    });
    $("#search-examples").addEventListener("click", function (event) {
      const example = event.target.closest("[data-mode]");
      if (example) startQuery(example.textContent, example.dataset.mode);
    });
    $("#page-size").addEventListener("change", function (event) {
      const first = (state.page - 1) * state.page_size;
      state.page_size = Number(event.target.value);
      state.page = Math.floor(first / state.page_size) + 1;
      runSearch();
    });
    $("#reset-filters").addEventListener("click", function () {
      state.sources = []; state.date_from = ""; state.date_to = ""; state.category = "";
      state.social_only = false; state.scorer = "bm25f"; state.page = 1;
      startQuery(headerInput.value.trim(), state.mode);
    });
    window.addEventListener("popstate", function () {
      readState();
      if (state.sources.length || state.category || state.date_from || state.date_to || state.social_only) setFilters(true);
      runSearch(true);
    });
    $("#metaso-btn").onclick = function () {
      const custom = $("#metaso-input").value.trim();
      const summary = "围绕“" + state.q + "”，综合所选新闻的主要事实，区分共同信息、不同报道和后续进展。";
      askSynthesis(custom || summary);
    };
    $("#metaso-ask").onsubmit = function (event) {
      event.preventDefault();
      const question = $("#metaso-input").value.trim();
      if (question) askSynthesis(question);
    };
    $("#metaso-stop").onclick = function () { if (aiRequest) aiRequest.abort(); };
    $("#metaso-clear").onclick = function () { resetSynthesis(aiArticles); };
    $("#metaso-list").onchange = updateChoices;
    $("#metaso-choices").ontoggle = updateChoices;
    window.addEventListener("pagehide", function () { if (aiRequest) aiRequest.abort(); });
  }

  function selectedNews() {
    return Array.from(document.querySelectorAll("#metaso-list input:checked"), el => Number(el.value));
  }

  function updateChoices() {
    if (!aiEnabled || aiSession || aiRequest) return;
    const count = selectedNews().length;
    $("#metaso-status").textContent = "已选 " + count + " 篇 · 可选 2–5 篇";
    $("#metaso-btn").disabled = count < 2;
    $("#metaso-ask").classList.toggle("hidden", !$("#metaso-choices").open);
    $("#metaso-ask button").disabled = count < 2;
    document.querySelectorAll("#metaso-list input").forEach(function (checkbox) {
      checkbox.disabled = !checkbox.checked && count >= 5;
    });
  }

  function resetSynthesis(items) {
    if (aiRequest) aiRequest.abort();
    aiRequest = null;
    aiSession = null;
    aiArticles = items;
    const usable = aiEnabled && items.length >= 2;
    $("#metaso-card").classList.toggle("hidden", !usable);
    $("#metaso-chat").replaceChildren();
    $("#metaso-list").replaceChildren();
    $("#metaso-input").value = "";
    if (!usable) return;
    $("#metaso-input").placeholder = "输入希望比较的问题";
    $("#metaso-choices").open = false;
    $("#metaso-choices").classList.remove("hidden");
    $("#metaso-clear").classList.add("hidden");
    $("#metaso-stop").classList.add("hidden");
    $("#metaso-btn").classList.remove("hidden");
    const seenTitles = new Set();
    items.forEach(function (item) {
      const title = item.title.trim().replace(/\s+/g, "");
      const label = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = item.doc_id;
      checkbox.checked = seenTitles.size < 5 && !seenTitles.has(title);
      seenTitles.add(title);
      label.append(checkbox, item.source_name + " · " + item.title);
      $("#metaso-list").appendChild(label);
    });
    updateChoices();
  }

  async function askSynthesis(question) {
    const ids = selectedNews();
    if (!aiEnabled || aiRequest || ids.length < 2 || ids.length > 5) return;
    const controller = new AbortController();
    aiRequest = controller;
    const status = $("#metaso-status");
    const input = $("#metaso-input");
    const chat = $("#metaso-chat");
    const prompt = document.createElement("div");
    prompt.className = "metaso-question";
    prompt.textContent = question;
    const bubble = document.createElement("div");
    bubble.className = "metaso-answer";
    bubble.textContent = "正在阅读 " + ids.length + " 篇报道…";
    chat.append(prompt, bubble);
    chat.scrollTop = chat.scrollHeight;
    input.value = "";
    $("#metaso-choices").classList.add("hidden");
    $("#metaso-ask").classList.add("hidden");
    $("#metaso-btn").classList.add("hidden");
    $("#metaso-stop").classList.remove("hidden");
    $("#metaso-clear").classList.add("hidden");
    status.textContent = "正在生成";
    let references = [];
    let answer = "";
    let completed = false;
    let contextNotice = "";
    const valid = function () { return aiRequest === controller && !controller.signal.aborted; };
    try {
      await API.streamSSE("/api/v1/qa/ask", {
        mode: "multi_rag", reference_doc_ids: ids, question: question,
        session_id: aiSession, stream: true
      }, {
        meta: function (data) {
          if (!valid()) return;
          references = data.references || [];
          contextNotice = data.context_notice || "";
          aiSession = data.session_id;
        },
        delta: function (data) {
          if (!valid()) return;
          answer += data.content || "";
          bubble.textContent = answer;
          chat.scrollTop = chat.scrollHeight;
        },
        done: function (data) {
          if (!valid()) return;
          completed = true;
          API.renderAnswer(bubble, data.answer || answer, references);
          status.textContent = "依据 " + ids.length + " 篇报道" + (contextNotice ? " · " + contextNotice : "");
          chat.scrollTop = chat.scrollHeight;
        },
        error: function (data) { throw new Error(data.message || "模型暂时不可用"); }
      }, { signal: controller.signal });
      if (!completed) throw new Error("回答中断，请重试");
    } catch (error) {
      if (aiRequest !== controller) return;
      const stopped = controller.signal.aborted;
      status.textContent = stopped ? "已停止" : "回答失败";
      bubble.textContent = stopped ? (answer || "") + "（已停止生成）" : error.message;
      input.value = question;
    } finally {
      if (aiRequest === controller) {
        aiRequest = null;
        $("#metaso-stop").classList.add("hidden");
        $("#metaso-clear").classList.remove("hidden");
        $("#metaso-ask").classList.remove("hidden");
        $("#metaso-ask button").disabled = false;
        input.placeholder = "继续就这组报道追问";
      }
    }
  }

  async function loadEngineStatus() {
    try {
      const data = await API.get("/api/v1/status");
      aiEnabled = Boolean(data.llm_configured && data.multi_rag_enabled);
      resetSynthesis(aiArticles);
      $("#engine-status").textContent = "索引版本：" + (data.active_index_version || "尚未构建") +
        " · 词表 " + data.vocab_size.toLocaleString() + " 词";
    } catch (error) {
      $("#engine-status").textContent = "索引状态不可用";
    }
  }

  readState();
  setFilters(Boolean(state.sources.length||state.category||state.social_only||state.date_from||state.date_to||state.scorer==="vsm"));
  bindEvents();
  loadEngineStatus();
  runSearch(true);
})();
