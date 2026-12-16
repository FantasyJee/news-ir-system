/* Shared reading controls. Saved titles stay in this browser. */
(function () {
  "use strict";
  const paths = {
    search:'<circle cx="10.5" cy="10.5" r="7.1"/><path d="m16 16 5.4 5.4"/>',
    bookmark:'<path d="M5.5 21V4.7A1.7 1.7 0 0 1 7.2 3h9.6a1.7 1.7 0 0 1 1.7 1.7V21L12 16.6Z"/>',
    close:'<path d="m6 6 12 12M6 18 18 6"/>',
    arrow:'<path d="M4 12h16m-7-7 7 7-7 7"/>',
    forward:'<path d="m9 5 7 7-7 7"/>', back:'<path d="M20 12H4m7-7-7 7 7 7"/>',
    ext:'<path d="M13 4h7v7m0-7L10 14m-1-9H5a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1h13a1 1 0 0 0 1-1v-5"/>',
    date:'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 10h18"/>',
    sun:'<circle cx="12" cy="12" r="4"/><path d="M12 1v3m0 16v3M1 12h3m16 0h3M4 4l2.3 2.3m11.4 11.4L20 20M4 20l2.3-2.3M17.7 6.3 20 4"/>',
    moon:'<path d="M21 14.3A9.2 9.2 0 0 1 9.7 3 9.2 9.2 0 1 0 21 14.3Z"/>',
    hot:'<path d="M12 22c4.1 0 7.8-3.3 7.8-8.1 0-2.4-1.4-5.9-4.6-8.2.2 2.4-1 4.2-2.1 4.9C14 6.9 11.4 3 9.5 2c1.1 5.3-5.3 7.1-5.3 12.2C4.2 18.8 7.6 22 12 22Z"/><path d="M9.1 21c-1.8-3.6 1.6-5 2.6-7.4 1 2.1 4.9 3.7 3.2 7.4"/>',
    refresh:'<path d="M3 5v5h5M3.5 10a8.7 8.7 0 1 1 1 7"/>',
    news:'<path d="M19 20H5a2 2 0 0 1-2-2V4h14v14a2 2 0 0 0 4 0V8h-4M7 8h6M7 12h6M7 16h3"/>',
    spark:'<path d="M10.5 3c.9 6.3 2.2 7.7 8.5 8.7-6.3.9-7.6 2.4-8.5 8.8C9.5 14.1 8 12.6 2 11.7 8 10.7 9.5 9.3 10.5 3ZM19 2v5m-2.5-2.5h5M19 17v4m-2-2h4"/>',
    filter:'<path d="M3 7h3m4 0h11M3 17h11m4 0h3"/><circle cx="8" cy="7" r="2.2"/><circle cx="16" cy="17" r="2.2"/>',
    related:'<path d="M9 14a4.3 4.3 0 0 0 6 .3l5-5A4.2 4.2 0 1 0 14 3.4l-2.4 2.4M15 10a4.3 4.3 0 0 0-6-.3l-5 5a4.2 4.2 0 0 0 6 5.9l2.4-2.4"/>',
    up:'<path d="M12 20V4m-7 7 7-7 7 7"/>',
    chevron:'<path d="m6 9 6 6 6-6"/>',
    tip:'<circle cx="12" cy="12" r="9"/><path d="M12 16v-5m0-3v-.2"/>'
  };
  const icon = (name) => '<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linejoin="round" stroke-linecap="round">'+(paths[name]||'')+'</svg>';
  document.querySelectorAll("[data-icon]").forEach(el => el.insertAdjacentHTML("afterbegin",icon(el.dataset.icon)));
  const today = document.getElementById("today");
  today.textContent = new Intl.DateTimeFormat("zh-CN",{timeZone:"Asia/Shanghai",year:"numeric",month:"long",day:"numeric",weekday:"long"}).format(new Date()).replace("星期","  星期");
  const theme = document.getElementById("theme");
  function syncTheme() {
    const night = document.documentElement.dataset.theme==="night";
    theme.title = night ? "切换到日间模式" : "切换到夜间模式";
    theme.setAttribute("aria-label",theme.title);
    theme.innerHTML = icon(night?"sun":"moon");
  }
  theme.onclick = function(){
    const root = document.documentElement;
    root.dataset.theme = root.dataset.theme==="night"?"day":"night";
    try { localStorage.setItem("news-theme",root.dataset.theme); } catch(e) {}
    syncTheme();
  };
  syncTheme();
  const storageKey="guanlan-saved-v1";
  const dialog=document.getElementById("saved-drawer");
  const list=dialog.querySelector(".saved-list");
  const toast=document.getElementById("feedback");
  let cleanup;
  function say(text) {
    clearTimeout(cleanup); toast.textContent=text;
    cleanup=setTimeout(()=>{toast.textContent="";},1800);
  }
  function read() {
    try {
      const existing=JSON.parse(localStorage.getItem(storageKey) || "[]");
      if(Array.isArray(existing)) return existing.filter(row=>row && Number.isSafeInteger(row.id) && row.id>0);
    } catch(e){}
    return [];
  }
  function saveButton(row) {
    const id = Number(row.doc_id);
    const title = API.escapeHTML(row.title || "");
    const source = API.escapeHTML(row.source_name || "");
    const date = API.escapeHTML(row.published_at || "");
    if (!Number.isSafeInteger(id)||id<=0) return "";
    return '<button type="button" class="save icon-btn" data-save="'+id+'" data-title="'+title+'" data-source="'+source+'" data-date="'+date+'" aria-label="收藏新闻" title="收藏新闻" aria-pressed="false">'+icon("bookmark")+'</button>';
  }
  function syncSaved() {
    const saved = read();
    document.querySelectorAll("[data-save]").forEach(el => {
      const marked=saved.some(row=>row.id===Number(el.dataset.save));
      el.title=marked?"取消收藏":"收藏新闻";
      el.setAttribute("aria-label",el.title);
      el.setAttribute("aria-pressed",String(marked));
    });
    document.getElementById("saved-count").textContent=saved.length||"";
    if (!dialog.open) return;
    list.innerHTML = saved.map(row=>'<div class="saved-row"><div><a href="/article.html?id='+row.id+'">'+API.escapeHTML(row.title)+'</a><p class="small muted">'+API.escapeHTML(row.source)+' · '+API.escapeHTML(API.formatTime(row.date))+'</p></div><button type="button" class="icon-btn" data-remove="'+row.id+'" title="取消收藏" aria-label="取消收藏">'+icon("close")+'</button></div>').join("") ||
      '<div class="empty-state">'+icon("bookmark")+'<strong>还没有收藏</strong><p>点击新闻旁的书签，留到稍后阅读。</p></div>';
  }
  document.addEventListener("click",event=>{
    const btn=event.target.closest("[data-save],[data-remove]");
    if (!btn) return;
    const id=Number(btn.dataset.save || btn.dataset.remove);
    const before=read(), next=before.filter(row=>row.id!==id);
    const add=next.length===before.length && !!btn.dataset.save;
    if(add) next.unshift({id,title:btn.dataset.title,source:btn.dataset.source,date:btn.dataset.date});
    try { localStorage.setItem(storageKey,JSON.stringify(next)); }
    catch (e) { say("浏览器无法保存收藏，请检查本地存储设置");return; }
    syncSaved();
    if(!dialog.open) say(add?"已添加到收藏夹":"已取消收藏");
  });
  document.getElementById("saved-open").onclick=()=>{dialog.showModal();syncSaved();};
  dialog.querySelector(".drawer-close").onclick=()=>dialog.close();
  dialog.onclick=e=>{if(e.target===dialog && e.clientX<dialog.getBoundingClientRect().left)dialog.close();};
  window.addEventListener("storage",syncSaved);
  window.addEventListener("pageshow",syncSaved);
  const toTop=document.getElementById("to-top");
  function scrollState(){toTop.hidden=window.scrollY<640;}
  window.addEventListener("scroll",scrollState,{passive:true});
  scrollState();
  toTop.onclick=()=>window.scrollTo({top:0,behavior:matchMedia("(prefers-reduced-motion: reduce)").matches?"instant":"smooth"});
  window.NewsUI={icon,saveButton,syncSaved};
  syncSaved();
})();
