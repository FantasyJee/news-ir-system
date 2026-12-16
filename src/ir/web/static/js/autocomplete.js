/* 搜索框自动补齐：Trie 前缀提示 + 键盘导航 */
(function () {
  "use strict";

  const SOURCE_LABELS = {
    corpus_term: "词库",
    title_phrase: "标题短语",
    history: "历史查询",
    memory_hot: "热词"
  };

  function attach(input) {
    if (!input || input.dataset.autocompleteAttached) return;
    input.dataset.autocompleteAttached = "1";
    const form = input.closest("form");
    const wrap = document.createElement("div");
    wrap.className = "ac-wrap";
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    const dropdown = document.createElement("div");
    dropdown.className = "ac-dropdown";
    dropdown.id = input.id + "-options";
    dropdown.setAttribute("role", "listbox");
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-controls", dropdown.id);
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-autocomplete", "list");
    wrap.appendChild(dropdown);

    let timer = null;
    let pending = null;
    let composing = false;
    let items = [];
    let activeIndex = -1;

    function hide() {
      clearTimeout(timer);
      timer = null;
      if (pending) pending.abort();
      pending = null;
      dropdown.classList.remove("show");
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
      activeIndex = -1;
    }

    function select(item) {
      input.value = item.text;
      hide();
      if (form) {
        if (typeof form.requestSubmit === "function") form.requestSubmit();
        else form.dispatchEvent(new Event("submit", { cancelable: true }));
      }
    }

    function render() {
      if (!items.length) { hide(); return; }
      dropdown.innerHTML = items.map(function (item, index) {
        return '<button type="button" class="ac-item" role="option" tabindex="-1" aria-selected="false" id="' +
          dropdown.id + '-' + index + '" data-index="' + index + '"><span class="text">' + API.escapeHTML(item.text) +
          '</span><span class="tag">' + API.escapeHTML(SOURCE_LABELS[item.source] || "建议") + "</span></button>";
      }).join("");
      dropdown.classList.add("show");
      dropdown.scrollTop = 0;
      input.setAttribute("aria-expanded", "true");
    }

    // 保持焦点在输入框中，避免点击或触屏选择时提前关闭下拉框。
    dropdown.addEventListener("mousedown", function (event) { event.preventDefault(); });
    dropdown.addEventListener("click", function (event) {
      const button = event.target.closest(".ac-item");
      if (button) select(items[Number(button.dataset.index)]);
    });

    async function fetchSuggestions(query) {
      timer = null;
      const controller = new AbortController();
      pending = controller;
      try {
        const data = await API.get("/api/v1/suggest", { q: query, limit: 8 }, controller.signal);
        if (controller.signal.aborted || input.value.trim() !== query || document.activeElement !== input) return;
        const wildcard = form.querySelector('.mode-btn.active[data-mode="wildcard"]');
        items = data.suggestions || [];
        if (wildcard) {
          items = items.map(function (item) {
            return /[*?＊？]/.test(item.text) ? item : { text: item.text + "*", source: item.source };
          });
        }
        activeIndex = -1;
        render();
      } catch (error) {
        if (!controller.signal.aborted) hide();
      } finally {
        if (pending === controller) pending = null;
      }
    }

    function schedule() {
      hide();
      const value = input.value.trim();
      if (composing || !value || API.countChars(value) > 50 || /[*?＊？]/.test(value)) return;
      timer = setTimeout(function () { fetchSuggestions(value); }, 110);
    }
    input.addEventListener("input", schedule);
    input.addEventListener("compositionstart", function () { composing = true; hide(); });
    input.addEventListener("compositionend", function () { composing = false; schedule(); });

    input.addEventListener("keydown", function (event) {
      if (composing || event.isComposing || event.keyCode === 229) return;
      if (event.key === "Escape") {
        if (dropdown.classList.contains("show") || pending || timer) event.preventDefault();
        hide();
        return;
      }
      if (!dropdown.classList.contains("show") || !items.length) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const previous = dropdown.children[activeIndex];
        if (previous) {
          previous.classList.remove("active");
          previous.setAttribute("aria-selected", "false");
        }
        activeIndex = event.key === "ArrowDown" ? (activeIndex + 1) % items.length :
          (activeIndex <= 0 ? items.length - 1 : activeIndex - 1);
        const current = dropdown.children[activeIndex];
        current.classList.add("active");
        current.setAttribute("aria-selected", "true");
        input.setAttribute("aria-activedescendant", current.id);
        current.scrollIntoView({ block: "nearest" });
      } else if (event.key === "Enter" && activeIndex >= 0) {
        event.preventDefault();
        select(items[activeIndex]);
      }
    });

    input.addEventListener("blur", hide);
    form.addEventListener("submit", hide);
    window.addEventListener("popstate", hide);
    form.querySelector(".mode-switch").addEventListener("keydown", function (event) {
      if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
      event.preventDefault();
      const buttons = Array.from(this.querySelectorAll(".mode-btn"));
      const index = buttons.indexOf(event.target);
      const step = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : -1;
      const next = buttons[(index + step + buttons.length) % buttons.length];
      next.focus();
      next.click();
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("#header-q, #home-q").forEach(attach);
  });
})();
