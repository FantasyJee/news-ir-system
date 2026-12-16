/* 通用 API 封装、时间格式化与 SSE 流式读取 */
(function () {
  "use strict";

  class ApiError extends Error {
    constructor(code, message, status) {
      super(message || "请求失败");
      this.code = code || "REQUEST_FAILED";
      this.status = status || 0;
    }
  }

  async function request(path, options) {
    const opts = Object.assign({ headers: { "Accept": "application/json" } }, options || {});
    if (opts.body && typeof opts.body !== "string") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const response = await fetch(path, opts);
    if (!response.ok) {
      let payload = {};
      try { payload = await response.json(); } catch (e) { payload = {}; }
      throw new ApiError(payload.code, payload.message, response.status);
    }
    return response.json();
  }

  function get(path, params, signal) {
    const url = new URL(path, window.location.origin);
    if (params) {
      Object.keys(params).forEach(function (key) {
        const value = params[key];
        if (value === undefined || value === null || value === "" || value === false) return;
        if (Array.isArray(value)) {
          value.forEach(function (v) { url.searchParams.append(key, v); });
        } else {
          url.searchParams.set(key, value);
        }
      });
    }
    return request(url.pathname + url.search, { signal });
  }

  function post(path, body) {
    return request(path, { method: "POST", body: body || {} });
  }

  function formatTime(iso) {
    if (!iso) return "—";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    const pad = function (n) { return String(n).padStart(2, "0"); };
    return date.getFullYear() + "-" + pad(date.getMonth() + 1) + "-" + pad(date.getDate()) +
      " " + pad(date.getHours()) + ":" + pad(date.getMinutes());
  }

  function timeAgo(iso) {
    if (!iso) return "";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "";
    const diff = (Date.now() - date.getTime()) / 1000;
    if (diff < 60) return "刚刚";
    if (diff < 3600) return Math.floor(diff / 60) + " 分钟前";
    if (diff < 86400) return Math.floor(diff / 3600) + " 小时前";
    if (diff < 86400 * 30) return Math.floor(diff / 86400) + " 天前";
    return formatTime(iso);
  }

  function escapeHTML(text) {
    return String(text == null ? "" : text)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function qs(name) {
    return new URLSearchParams(window.location.search).get(name) || "";
  }

  function setQuery(params, replace) {
    const url = new URL(window.location.href);
    Object.keys(params).forEach(function (key) {
      const value = params[key];
      if (value === undefined || value === null || value === "" || value === false) {
        url.searchParams.delete(key);
      } else {
        url.searchParams.set(key, value);
      }
    });
    if (url.href === window.location.href) return;
    if (replace) history.replaceState(null, "", url);
    else history.pushState(null, "", url);
  }

  function countChars(text) {
    return Array.from(String(text == null ? "" : text)).length;
  }

  /**
   * 搜索框 300 字上限的温和提示与一键截断。
   * options.container / options.before 可指定提示条挂载位置。
   */
  function attachQueryLimit(input, options) {
    const opts = options || {};
    const max = opts.max || 300;
    const form = input.closest("form");
    const notice = document.createElement("div");
    notice.className = "query-limit hidden";
    notice.innerHTML = '<span class="msg"></span>' +
      '<button type="button" class="btn btn-sm">一键截断</button>';
    const message = notice.querySelector(".msg");
    const trimButton = notice.querySelector("button");
    if (opts.container) {
      opts.container.insertBefore(notice, opts.before || opts.container.firstChild);
    } else if (form) {
      form.parentNode.insertBefore(notice, form.nextSibling);
    } else {
      input.parentNode.insertBefore(notice, input.nextSibling);
    }

    function refresh() {
      const length = countChars(input.value.trim());
      if (length > max) {
        message.textContent = "搜索内容最多 " + max + " 字，当前 " + length + " 字。";
        notice.classList.remove("hidden");
      } else {
        notice.classList.add("hidden");
      }
    }

    trimButton.addEventListener("click", function () {
      input.value = Array.from(input.value.trim()).slice(0, max).join("");
      refresh();
      input.focus();
    });
    input.addEventListener("input", refresh);

    return {
      refresh: refresh,
      check: function () {
        refresh();
        return countChars(input.value.trim()) <= max;
      }
    };
  }

  async function streamSSE(path, body, handlers, options) {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "text/event-stream" },
      body: JSON.stringify(body),
      signal: options && options.signal ? options.signal : undefined
    });
    if (!response.ok) {
      let payload = {};
      try { payload = await response.json(); } catch (e) { payload = {}; }
      throw new ApiError(payload.code, payload.message, response.status);
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    while (true) {
      const result = await reader.read();
      if (result.done) break;
      buffer = (buffer + decoder.decode(result.value, { stream: true })).replace(/\r\n/g, "\n");
      let index;
      while ((index = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, index);
        buffer = buffer.slice(index + 2);
        let event = "message";
        let dataText = "";
        block.split("\n").forEach(function (line) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          else if (line.startsWith("data:")) dataText += line.slice(5).trim();
        });
        if (!dataText) continue;
        let data = {};
        try { data = JSON.parse(dataText); } catch (e) { data = { content: dataText }; }
        if (handlers[event]) handlers[event](data);
      }
    }
  }

  // 应答按纯文本渲染。编号只能跳向本轮已返回的新闻，禁止模型提供任意链接。
  function renderAnswer(bubble, answer, references, localLink) {
    const refs = new Map();
    const used = new Set();
    references.forEach(function (ref) {
      if (Number.isSafeInteger(ref.doc_id) && ref.doc_id > 0) refs.set(ref.ref_index, ref);
    });

    function linkFor(ref, label) {
      const a = document.createElement("a");
      a.textContent = label;
      a.title = ref.title;
      const anchor = localLink && localLink(ref);
      if (anchor) {
        a.href = anchor;
      } else {
        a.href = "/article.html?id=" + ref.doc_id;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
      }
      return a;
    }

    bubble.replaceChildren();
    let offset = 0;
    for (const m of answer.matchAll(/\[(\d{1,2})\]/g)) {
      const ref = refs.get(Number(m[1]));
      if (!ref) continue;
      bubble.append(answer.slice(offset, m.index));
      const cite = linkFor(ref, m[0]);
      cite.className = "qa-citation";
      bubble.appendChild(cite);
      used.add(ref.ref_index);
      offset = m.index + m[0].length;
    }
    bubble.append(answer.slice(offset));
    if (!refs.size) return;
    const sources = document.createElement("details");
    sources.className = "qa-sources";
    const label = document.createElement("summary");
    label.textContent = used.size
      ? "查看引用原文（" + used.size + "）"
      : "核对参考报道（" + refs.size + "）";
    sources.appendChild(label);
    refs.forEach(function (ref, id) {
      if (used.size && !used.has(id)) return;
      const item = document.createElement("div");
      const heading = document.createElement("div");
      heading.className = "small muted";
      heading.textContent = ref.source_name + (ref.published_at ? " · " + formatTime(ref.published_at) : "");
      item.append(linkFor(ref, "[" + id + "] " + ref.title), heading);
      if (ref.excerpt) {
        const excerpt = document.createElement("blockquote");
        excerpt.textContent = ref.excerpt;
        item.appendChild(excerpt);
      }
      sources.appendChild(item);
    });
    bubble.after(sources);
  }

  window.API = {
    ApiError: ApiError,
    get: get,
    post: post,
    formatTime: formatTime,
    timeAgo: timeAgo,
    escapeHTML: escapeHTML,
    qs: qs,
    setQuery: setQuery,
    countChars: countChars,
    attachQueryLimit: attachQueryLimit,
    renderAnswer: renderAnswer,
    streamSSE: streamSSE
  };
})();
