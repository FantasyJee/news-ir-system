/* 新闻详情页：正文、五维热度解释、相似新闻与单篇流式问答 */
(function () {
  "use strict";
  const $ = function (sel) { return document.querySelector(sel); };
  const docId = Number(API.qs("id") || API.qs("doc_id") || 0);
  let detail = null;
  let sessionId = null;
  let history = [];
  let busy = false;
  let controller = null;
  let stopped = false;

  const DIM_LABELS = [
    ["cross_source", "跨源覆盖"],
    ["freshness", "新鲜度"],
    ["burstiness", "突发度"],
    ["raw_interaction", "原站互动"],
    ["local_interaction", "本地互动"]
  ];

  function renderHotness(detailData) {
    const b = detailData.hotness_breakdown || {};
    const dims = DIM_LABELS.map(function (pair) {
      const value = b[pair[0]];
      const percent = value == null ? 0 : Math.max(0, Math.min(1, Number(value))) * 100;
      const text = value == null ? "未公开" : Math.round(percent) + "%";
      return '<div class="hotness-dim">' + pair[1] + " " + text +
        '<div class="bar"><span style="width:' + percent.toFixed(1) + '%"></span></div></div>';
    }).join("");
    const notes = [b.local_refresh_note, b.raw_interaction_applied ? "" : "原站未公开互动数据，按其余四项重新分配权重。"].filter(Boolean);
    return '<details class="hotness-box"><summary>' + NewsUI.icon("hot") + '热度 ' +
      Number(detailData.hotness_score).toFixed(1) + NewsUI.icon("chevron") + '</summary>' +
      '<div class="hotness-grid">' + dims + '</div>' +
      '<p class="hotness-note">' + API.escapeHTML(notes.join("。")) + "</p></details>";
  }

  function remember(data) {
    try {
      const old = JSON.parse(localStorage.getItem("guanlan-recents") || "[]");
      const entries = Array.isArray(old) ? old.filter(row => row && Number.isSafeInteger(row.id) && row.id !== data.doc_id) : [];
      entries.unshift({id: data.doc_id, title: data.title, source: data.source_name, date: data.published_at});
      localStorage.setItem("guanlan-recents", JSON.stringify(entries.slice(0, 5)));
    } catch (error) { /* 禁止浏览器本地存储时仍可正常阅读。 */ }
  }

  function bodyParagraphs(data) {
    const paragraphs = String(data.body || "").split(/\n+/).map(p => p.trim()).filter(Boolean);
    // 仅去除开头抓取的重复题名与独立时间栏，保留正文内的日期、署名及小标题。
    const compact = text => text.replace(/\s+/g, "");
    while (paragraphs.length > 1) {
      const first = compact(paragraphs[0]);
      if (first !== compact(data.title) && !/^原标题[：:]?$/.test(first) &&
          !/^(?:来源[：:])?[^|｜]{1,22}[|｜]\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?(?:\d{1,2}:\d{2}(?::\d{2})?)?$/.test(first)) break;
      paragraphs.shift();
    }
    return paragraphs;
  }

  function renderArticle(data) {
    detail = data;
    const categories = [data.category];
    if (data.is_social && data.category !== "社会") categories.push("社会");
    const bodyHTML = bodyParagraphs(data).map(function (p, index) {
      return '<p id="passage-' + index + '">' + API.escapeHTML(p) + "</p>";
    }).join("") || '<p class="muted">正文为空</p>';
    const original = /^https?:\/\//i.test(data.url || "") ?
      '<a class="source-link" href="' + API.escapeHTML(data.url) + '" target="_blank" rel="noopener noreferrer">查看原文' + NewsUI.icon("ext") + '</a>' : "";
    $("#article-main").innerHTML =
      '<header class="story-header"><div class="story-kicker">' +
        API.escapeHTML(categories.filter(Boolean).join(" / ") || "新闻") +
        (data.cluster_source_count > 1 ? '<span>' + Number(data.cluster_source_count) + ' 家媒体报道</span>' : "") + '</div>' +
      '<h1 class="article-title">' + API.escapeHTML(data.title) + "</h1>" +
      '<div class="article-meta"><strong>' + API.escapeHTML(data.source_name) + '</strong>' +
        '<span>' + (data.published_at_estimated ? "采集于 " : "") +
          API.escapeHTML(API.formatTime(data.published_at)) + '</span>' +
        '<span class="article-actions">' + original + NewsUI.saveButton(data) + "</span></div>" +
      renderHotness(data) + '</header>' +
      '<div class="article-body">' + bodyHTML + "</div>";
    document.title = data.title + " · 观澜新闻";
    NewsUI.syncSaved();
    remember(data);

    const quick = $("#qa-quick");
    quick.innerHTML = (data.quick_questions || []).map(function (question) {
      return '<button type="button" data-question="' + API.escapeHTML(question) + '">' +
        API.escapeHTML(question) + NewsUI.icon("arrow") + "</button>";
    }).join("");
    quick.querySelectorAll("[data-question]").forEach(function (button) {
      button.addEventListener("click", function () {
        $("#qa-input").value = button.dataset.question;
        sendQuestion();
      });
    });

    setBusy(false);
    $("#qa-input").disabled = !data.llm_configured;
    if (!data.llm_configured) {
      $("#qa-disabled").classList.remove("hidden");
      $("#qa-card").classList.add("qa-off");
      $("#qa-badge").textContent = "未配置";
      $("#qa-badge").className = "badge badge-amber";
      $("#qa-input").disabled = true;
      $("#qa-send").disabled = true;
      // 未配置大模型时同步禁用快捷问题按钮，避免产生无效交互
      quick.querySelectorAll("button").forEach(function (button) { button.disabled = true; });
    }
  }

  function articleLink(ref) {
    // 引用可能包含已去重的题名，按原文非标题行定位对应自然段。
    const samples = String(ref.excerpt || "").split(/\n+/).map(s => s.trim())
      .filter(s => s && s !== detail.title).map(s => s.slice(0, 44));
    for (const p of document.querySelectorAll(".article-body p")) {
      if (samples.some(s => s.length >= 5 && p.textContent.includes(s))) return "#" + p.id;
    }
    return "#article-main";
  }

  function appendMessage(role, text) {
    const body = $("#qa-body");
    const wrapper = document.createElement("div");
    wrapper.className = "qa-message " + role;
    const roleLabel = document.createElement("span");
    roleLabel.className = "role";
    roleLabel.textContent = role === "user" ? "你" : "阅读助手";
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.textContent = text || "";
    wrapper.appendChild(roleLabel);
    wrapper.appendChild(bubble);
    body.appendChild(wrapper);
    body.scrollTop = body.scrollHeight;
    return bubble;
  }

  function setBusy(value) {
    busy = value;
    document.querySelectorAll("#qa-quick button").forEach(function (button) {
      button.disabled = value || !detail || !detail.llm_configured;
    });
    $("#qa-send").disabled = value || !detail || !detail.llm_configured;
    $("#qa-send").hidden = value;
    $("#qa-card").setAttribute("aria-busy",String(value));
    const stopButton = $("#qa-stop");
    stopButton.classList.toggle("hidden", !value);
    stopButton.disabled = !value;
  }

  function finishStopped(bubble, answer) {
    bubble.textContent = (answer || "").trim() + (answer && answer.trim() ? "\n\n（已停止生成）" : "已停止生成。");
    setBusy(false);
    $("#qa-hint").textContent = "已停止生成 · 本轮内容未计入后续对话";
  }

  function stopGeneration() {
    if (!busy || !controller) return;
    stopped = true;
    controller.abort();
  }

  function abortOnLeave() {
    if (controller && busy) {
      stopped = true;
      controller.abort();
    }
  }

  async function sendQuestion() {
    if (busy || !detail || !detail.llm_configured) return;
    const input = $("#qa-input");
    const question = input.value.trim();
    if (!question) { input.focus(); return; }
    input.value = "";
    $("#qa-card").classList.add("has-chat");
    $("#qa-prompts").open = false;
    appendMessage("user", question);
    const bubble = appendMessage("assistant", "");
    bubble.textContent = "正在思考…";
    setBusy(true);
    $("#qa-hint").textContent = "回答生成中…";
    let answer = "";
    let references = [];
    let contextNotice = "";
    stopped = false;
    controller = new AbortController();
    const roundController = controller;
    try {
      await API.streamSSE("/api/v1/qa/ask", {
        session_id: sessionId,
        mode: "single",
        reference_doc_ids: [docId],
        question: question,
        history: history.slice(-16),
        stream: true
      }, {
        meta: function (data) {
          if (controller !== roundController || stopped) return;
          sessionId = data.session_id;
          references = (data.references || []).map(function (ref) {
            const lines = String(ref.excerpt || "").split(/\n+/);
            if (lines.length > 1 && lines[0].trim() === ref.title) {
              return Object.assign({}, ref, {excerpt: lines.slice(1).join("\n")});
            }
            return ref;
          });
          if (data.context_truncated) {
            contextNotice = data.context_notice || "超长正文已智能抽取重点段落";
            $("#qa-hint").textContent = contextNotice;
          }
        },
        delta: function (data) {
          if (controller !== roundController || stopped) return;
          answer += data.content || "";
          bubble.textContent = answer;
          $("#qa-body").scrollTop = $("#qa-body").scrollHeight;
        },
        done: function (data) {
          if (controller !== roundController || stopped) return;
          answer = data.answer || answer;
          API.renderAnswer(bubble, answer, references, articleLink);
          $("#qa-body").scrollTop = $("#qa-body").scrollHeight;
          history.push({ role: "user", content: question });
          history.push({ role: "assistant", content: answer });
          setBusy(false);
          // 完成后保留超长正文抽取提示，便于核对回答依据
          $("#qa-hint").textContent = "回答完成" +
            (data.ttft_ms == null ? "" : " · 首字 " + (Number(data.ttft_ms) / 1000).toFixed(2) + " 秒") +
            (contextNotice ? " · " + contextNotice : "");
        },
        error: function (data) {
          if (controller !== roundController || stopped) return;
          bubble.textContent = data.message || "问答失败，请稍后重试。";
          bubble.style.color = "var(--red)";
          setBusy(false);
          $("#qa-hint").textContent = "回答失败";
          if (data.code === "LLM_NOT_CONFIGURED") {
            $("#qa-disabled").classList.remove("hidden");
          }
        }
      }, { signal: roundController.signal });
      if (controller !== roundController) return;
      if (stopped) {
        finishStopped(bubble, answer);
      } else if (busy) {
        setBusy(false);
        $("#qa-hint").textContent = "连接中断，请重新提问";
        bubble.textContent = (answer || "") + "（回答未完成）";
      }
    } catch (error) {
      if (controller !== roundController) return;
      if (stopped || roundController.signal.aborted) {
        finishStopped(bubble, answer);
      } else {
        bubble.textContent = error.message || "问答请求失败";
        bubble.style.color = "var(--red)";
        setBusy(false);
        $("#qa-hint").textContent = "回答失败";
      }
    } finally {
      if (controller === roundController) controller = null;
    }
  }

  async function loadSimilar() {
    try {
      const data = await API.get("/api/v1/articles/" + docId + "/similar", { limit: 5 });
      const items = data.items || [];
      const notice = data.notice || (items.length < 3 ? "暂无更多高度相似报道" : "");
      $("#similar-section").classList.remove("hidden");
      let html = "";
      if (notice) {
        html += '<div class="notice" style="margin:12px 16px 4px;">' + API.escapeHTML(notice) + "</div>";
      }
      html += items.map(function (item) {
        return '<div class="similar-item"><div class="title"><a href="/article.html?id=' + item.doc_id + '">' +
          API.escapeHTML(item.title) + "</a></div>" +
          '<div class="meta">' + API.escapeHTML(item.source_name) + " · " +
          API.formatTime(item.published_at) + " · 相似度 " + Number(item.relevance_score).toFixed(3) +
          (item.published_at_estimated ? ' · <span class="badge badge-amber">采集时间</span>' : "") +
          "</div></div>";
      }).join("");
      $("#similar-list").innerHTML = html;
    } catch (error) {
      $("#similar-section").classList.remove("hidden");
      $("#similar-list").innerHTML = '<div class="notice">暂时无法加载相似新闻。 <button type="button" class="btn btn-sm">重试</button></div>';
      $("#similar-list button").onclick = loadSimilar;
    }
  }

  function readerTools() {
    const back = $("#go-back");
    if (document.referrer) {
      const prev = new URL(document.referrer);
      if (prev.origin === location.origin && ["/search", "/search.html", "/article", "/article.html"].includes(prev.pathname)) {
        back.href = prev.href;
        back.innerHTML = NewsUI.icon("back") + (prev.pathname.startsWith("/search") ? "返回搜索结果" : "返回上一篇");
      }
    }
    let size = 18;
    try {
      const saved = Number(localStorage.getItem("guanlan-reader-size"));
      if ([16, 18, 20, 22, 24, 26].includes(saved)) size = saved;
    } catch (error) {}
    function resize(delta) {
      size = Math.max(16, Math.min(26, size + delta));
      $("#article-main").style.setProperty("--article-font", size + "px");
      $("#font-label").textContent = "字号 " + size;
      $("#smaller").disabled = size === 16;
      $("#larger").disabled = size === 26;
      if (delta) {
        try { localStorage.setItem("guanlan-reader-size", String(size)); } catch (error) {}
      }
    }
    $("#smaller").onclick = () => resize(-2);
    $("#larger").onclick = () => resize(2);
    resize(0);
  }

  function bindEvents() {
    const prompts = document.createElement("details");
    prompts.id = "qa-prompts";
    prompts.open = true;
    prompts.innerHTML = "<summary>试试这些问题" + NewsUI.icon("chevron") + "</summary>";
    $("#qa-quick").before(prompts);
    prompts.append($("#qa-quick"));
    $("#qa-input").disabled = true;
    $("#qa-send").disabled = true;
    $("#qa-body").addEventListener("toggle", function (event) {
      const source = event.target;
      if (!source.open || !source.classList.contains("qa-sources")) return;
      const body = event.currentTarget;
      const bounds = body.getBoundingClientRect();
      const box = source.getBoundingClientRect();
      // 在问答框内展开证据时保留文章滚动位置。
      if (box.bottom > bounds.bottom) {
        body.scrollTop += Math.min(box.top - bounds.top, box.bottom - bounds.bottom) + 2;
      }
    }, true);
    $("#qa-body").setAttribute("role", "log");
    $("#qa-body").setAttribute("aria-label", "本篇报道的问答记录");
    $("#qa-send").addEventListener("click", sendQuestion);
    $("#qa-stop").addEventListener("click", stopGeneration);
    $("#qa-input").addEventListener("keydown", function (event) {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        sendQuestion();
      }
    });
    $("#qa-clear").addEventListener("click", function () {
      abortOnLeave();
      $("#qa-input").value = "";
      controller = null;
      sessionId = null;
      history = [];
      setBusy(false);
      $("#qa-card").classList.remove("has-chat");
      $("#qa-prompts").open = true;
      $("#qa-body").innerHTML = '<div class="qa-message assistant"><span class="role">助手</span>' +
        '<div class="bubble">对话已清空，可以开始新的提问。</div></div>';
      $("#qa-hint").textContent = "Enter 发送，Shift+Enter 换行";
    });
    window.addEventListener("pagehide", abortOnLeave);
    window.addEventListener("beforeunload", abortOnLeave);
  }

  async function boot() {
    readerTools();
    if (!Number.isSafeInteger(docId) || docId <= 0) {
      $("#qa-card").hidden = true;
      $(".jump-qa").hidden = true;
      $("#article-main").innerHTML = '<div class="empty-state"><strong>缺少新闻 ID</strong>' +
        '<p>请从搜索结果或首页热点进入新闻详情页。</p></div>';
      return;
    }
    bindEvents();
    try {
      const data = await API.get("/api/v1/articles/" + docId);
      renderArticle(data);
      loadSimilar();
    } catch (error) {
      $("#article-main").innerHTML = '<div class="empty-state"><strong>新闻加载失败</strong><p>' +
        API.escapeHTML(error.message) + "</p></div>";
      $("#qa-card").hidden = true;
      $(".jump-qa").hidden = true;
    }
  }

  boot();
})();
