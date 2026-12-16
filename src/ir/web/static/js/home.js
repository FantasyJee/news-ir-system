/* 首页：搜索跳转与社会热点榜渲染 */
(function () {
  "use strict";
  const $ = function (sel) { return document.querySelector(sel); };

  let hotLimit = 15;
  let hotRequest = null;
  const examples = {
    keyword: ["人工智能", "新能源汽车", "高校毕业生", "低空经济"],
    wildcard: ["新能源*", "*消费", "人?智能", "冰雪*"],
    semantic: ["寒潮来临如何安全出行", "毕业生找工作有哪些支持政策", "电动汽车销量怎么样"]
  };
  const hints = {
    keyword: "输入关键词或新闻标题",
    wildcard: "用 * 匹配任意长度，? 匹配一个字符",
    semantic: "用一句话描述想找的新闻"
  };

  function currentMode() {
    const active = document.querySelector("#home-mode .mode-btn.active");
    return active ? active.dataset.mode : "keyword";
  }

  function showMode(mode) {
    document.querySelectorAll("#home-mode .mode-btn").forEach(function (item) {
      const active = item.dataset.mode === mode;
      item.classList.toggle("active", active);
      item.tabIndex = active ? 0 : -1;
      item.setAttribute("aria-checked", String(active));
    });
    $("#home-q").placeholder = hints[mode];
    $("#hot-chips").innerHTML = examples[mode].map(function (example) {
      return '<button class="quick-chip">' + API.escapeHTML(example) + '</button>';
    }).join("");
  }

  function bindSearch() {
    const form = $("#home-search-form");
    const qInput = $("#home-q");
    const qlimit = qInput ? API.attachQueryLimit(qInput) : null;
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        if (qlimit && !qlimit.check()) { qInput.focus(); return; }
        const q = qInput.value.trim();
        const mode = currentMode();
        if (!q) { qInput.focus(); return; }
        window.location.href = "/search.html?q=" + encodeURIComponent(q) + "&mode=" + encodeURIComponent(mode);
      });
    }
    $("#hot-chips").addEventListener("click", function (event) {
      const chip = event.target.closest(".quick-chip");
      if (!chip) return;
      qInput.value = chip.textContent;
      form.requestSubmit();
    });
  }

  function breakdownHTML(b) {
    if (!b) return "";
    const dims = [
      ["跨源", b.cross_source],
      ["新鲜", b.freshness],
      ["突发", b.burstiness],
      ["互动", b.raw_interaction == null ? null : b.raw_interaction],
      ["本地", b.local_interaction]
    ];
    return dims.map(function (item) {
      if (item[1] == null) return "";
      return '<span>' + item[0] + " " + Math.round(item[1] * 100) + "%</span>";
    }).join("");
  }

  const esc=API.escapeHTML;
  function renderHot(data) {
    const list = $("#hot-list");
    const stamp = API.formatTime(data.updated_at || data.time_baseline_at);
    const offline = data.time_baseline_mode === "corpus_latest";
    $("#baseline-note").textContent = (offline ? "语料截至 " : "更新于 ") + stamp.slice(5);
    $("#baseline-note").title = stamp + " · 近 " + data.window_days + " 天的社会热点";
    if (!(data.items || []).length) {
      list.innerHTML='<div class="empty-state"><strong>暂无社会热点</strong><p>稍后刷新，或先搜索感兴趣的新闻。</p></div>';
      return;
    }
    list.innerHTML = data.items.map(function(item) {
      let summary = String(item.summary||"").trim();
      if (summary.startsWith(item.title)) summary=summary.slice(item.title.length).trim();
      summary = summary.split("\n").filter(s=>!/^(\s*来源[：:]|.{2,10}\s*\|\s*\d{4}|原标题[：:]\s*$)/.test(s)).join(" ");
      const title=esc(item.title);
      const num=String(item.rank).padStart(2,"0");
      const info=breakdownHTML(item.hotness_breakdown);
      return '<article class="hot-item">'+
        '<span class="hot-rank'+ (item.rank<=3?" top":"")+'">'+num+'</span>'+
        '<div class="hot-main"><h3 class="hot-title"><a href="/article.html?id='+Number(item.doc_id)+'">'+title+'</a></h3>'+
        (summary?'<p class="hot-summary">'+esc(summary)+'</p>':"")+
        '<div class="hot-meta"><span class="publisher">'+esc(item.source_name)+'</span><time>'+esc(API.formatTime(item.published_at).slice(5))+'</time>'+
        (item.cluster_doc_count>1?'<span class="report-count">'+Number(item.cluster_doc_count)+' 篇报道</span>':"")+
        (item.cluster_source_count>1?'<span class="origin-count">'+Number(item.cluster_source_count)+' 家媒体</span>':"")+
        '<details class="hot-score"><summary aria-label="查看热度构成">'+NewsUI.icon("hot")+Number(item.hotness_score).toFixed(1)+'</summary><div class="breakdown">'+info+'</div></details></div></div>'+
        NewsUI.saveButton(item)+'</article>';
    }).join("");
    NewsUI.syncSaved();
  }
  document.addEventListener("click",e=>{
    document.querySelectorAll(".hot-score[open]").forEach(el=>{if(!el.contains(e.target))el.open=false;});
  });
  document.addEventListener("keydown",e=>{
    if(e.key==="Escape")document.querySelectorAll(".hot-score[open]").forEach(el=>el.open=false);
  });
  const identifiers={chinanews:"中",thepaper:"澎",sina:"新",cctv:"央",netease:"网"};
  async function showSources(){
    try {
      const info=await API.get("/api/v1/status");
      const sites=(info.site_counts||[]).slice().sort((a,b)=>b.count-a.count);
      $("#coverage").innerHTML='收录 <strong>'+Number(info.total_articles).toLocaleString("zh-CN")+'</strong> 篇报道';
      $("#source-list").innerHTML=sites.map(source=>{
        const id=encodeURIComponent(source.source_id);
        return '<a class="channel" href="/search.html?source='+id+'" title="在'+esc(source.source_name)+'中搜索"><span class="channel-mark '+id+'">'+esc(identifiers[source.source_id]||source.source_name[0])+'</span>'+
          '<span>'+esc(source.source_name)+'</span><small>'+Number(source.count).toLocaleString("zh-CN")+' 篇</small>'+NewsUI.icon("forward")+'</a>';
      }).join("");
    }catch(e){
      $("#source-list").innerHTML='<button type="button" class="text-button" id="reload-sources">媒体加载失败，点击重试</button>';
      $("#reload-sources").onclick=showSources;
    }
  }
  function historyList(){
    let rows=[];
    try { rows=JSON.parse(localStorage.getItem("guanlan-recents")||"[]").filter(x=>x&&Number.isSafeInteger(x.id)&&x.id>0); } catch(e){}
    $(".reading-history").hidden=!rows.length;
    $("#recents").innerHTML=rows.map(i=>'<a href="/article.html?id='+i.id+'">'+esc(i.title)+'</a>').join("");
  }
  $("#clear-recents").onclick=()=>{
    try {localStorage.removeItem("guanlan-recents");} catch(e){}
    historyList();
  };
  window.addEventListener("pageshow",historyList);
  showSources();

  async function loadHot() {
    const list = $("#hot-list");
    if (!list) return;
    if (hotRequest) hotRequest.abort();
    const controller = new AbortController();
    hotRequest = controller;
    $("#refresh-hot").classList.add("pending");
    list.setAttribute("aria-busy","true");
    try {
      const data = await API.get("/api/v1/hot-social", { limit: hotLimit }, controller.signal);
      if (controller.signal.aborted) return;
      renderHot(data);
    } catch (error) {
      if (controller.signal.aborted) return;
      list.innerHTML = '<div class="empty-state"><strong>热点加载失败</strong><p>' +
        API.escapeHTML(error.message) + '</p><button type="button" class="btn btn-sm">重试</button></div>';
      list.querySelector("button").onclick=loadHot;
    } finally {
      if (hotRequest===controller) {
        $("#refresh-hot").classList.remove("pending");
        list.removeAttribute("aria-busy");
      }
    }
  }

  $("#home-mode").addEventListener("click", function (event) {
    const button = event.target.closest(".mode-btn");
    if (button) showMode(button.dataset.mode);
  });
  showMode(currentMode());
  bindSearch();
  const refresh = $("#refresh-hot");
  if (refresh) refresh.addEventListener("click", loadHot);
  const more = $("#more-hot");
  if (more) {
    more.addEventListener("click", function () {
      hotLimit = hotLimit === 15 ? 30 : 15;
      more.textContent = hotLimit === 15 ? "查看更多热点" : "收起热点";
      if(hotLimit===15) $(".ranking").scrollIntoView({block:"start"});
      more.setAttribute("aria-expanded", hotLimit === 30 ? "true" : "false");
      loadHot();
    });
  }
  loadHot();
})();
