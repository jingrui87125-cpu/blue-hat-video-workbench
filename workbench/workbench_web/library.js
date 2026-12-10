(() => {
  "use strict";

  const shell = document.getElementById("workbench-shell");
  const createView = document.getElementById("create-view");
  if (!shell || !createView) return;

  const $ = id => document.getElementById(id);
  const paths = {
    create: "M12 5v14 M5 12h14",
    projects: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    favorite: "M12 3l2.7 5.5 6.1.9-4.4 4.3 1 6.1-5.4-2.9-5.4 2.9 1-6.1-4.4-4.3 6.1-.9Z",
    rename: "M4 20l4.5-1 12-12-3.5-3.5-12 12Z M14.5 6l3.5 3.5",
    archive: "M3 4h18v4H3z M5 8v12h14V8 M10 12h4",
    restore: "M4 5v6h6 M5 10a8 8 0 1 1 1 8",
    trash: "M3 6h18 M9 6V3h6v3 M6 6l1 15h10l1-15 M10 10v7 M14 10v7",
    film: "M3 4h18v16H3z M7 4v16 M17 4v16 M3 9h4 M3 15h4 M17 9h4 M17 15h4",
    back: "M20 12H4 M10 6l-6 6 6 6",
    file: "M6 3h8l4 4v14H6z M14 3v5h4 M9 12h6 M9 16h6"
  };
  const labels = {create:"新建项目", projects:"项目列表", favorites:"收藏", archive:"已归档", trash:"回收站", detail:"项目详情"};
  const hints = {
    projects:"查看已保存的首镜、项目资料和成片制作进度。",
    favorites:"查看已收藏的在制项目。",
    archive:"查阅归档项目的资料、首镜和制作记录。",
    trash:"右键恢复项目，保留原有资料和制作记录。"
  };
  const navIcons = {create:"create", projects:"projects", favorites:"favorite", archive:"archive", trash:"trash"};
  const statusLabels = {
    draft:"构图稿 · 待补素材", ready:"首镜已就绪", queued:"等待制作", running:"成片制作中",
    completed:"成片已完成", needs_review:"等待返修", failed:"制作失败", cancelled:"已取消"
  };
  const roleLabels = {
    brief:"需求表", front:"IP 正面图", poses:"动作图", expressions:"表情集", performance_video:"IP 动作视频",
    action_clips:"附加动作", background:"背景底图", vehicle:"首镜主体图", emblem:"品牌车标", audio:"英文口播",
    subtitle_font_file:"自定义字幕字体", title_font_file:"自定义花字字体"
  };

  function elem(tag, css, content) {
    const node = document.createElement(tag);
    if (css) node.className = css;
    if (content !== undefined) node.textContent = content;
    return node;
  }
  function icon(key) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns,"svg");
    svg.setAttribute("aria-hidden","true");
    svg.setAttribute("viewBox","0 0 24 24");
    const path = document.createElementNS(ns,"path");
    path.setAttribute("d",paths[key]);
    svg.append(path);
    return svg;
  }
  function link(text, href, css = "wb-button") {
    const anchor = elem("a", css, text);
    anchor.href = href;
    return anchor;
  }
  function button(text, css, handler) {
    const btn = elem("button", css, text);
    btn.type = "button";
    btn.addEventListener("click", handler);
    return btn;
  }
  function localAsset(url) {
    return typeof url === "string" && url.startsWith("/") && !url.startsWith("//") && !url.includes("\\") ? url : "";
  }
  function detailPath(id) { return "#/projects/" + encodeURIComponent(id); }
  function apiPath(id) { return "/api/projects/" + encodeURIComponent(id); }
  function dateLabel(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "" : date.toLocaleString("zh-CN",{year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false});
  }
  function stateLabel(p) { return statusLabels[p.status] || p.status || "尚无制作记录"; }
  function busyJob(p) { return ["running","queued"].includes(p.status); }
  async function request(path, options = {}) {
    let response;
    try { response = await fetch(path, {cache:"no-store", ...options}); }
    catch { throw new Error("无法连接本机工作台，请检查服务后重试。"); }
    const payload = await response.json().catch(() => null);
    if (!response.ok || !payload) throw new Error(payload?.error || ("工作台读取失败（" + response.status + "），请重试。"));
    return payload;
  }

  shell.innerHTML = `
    <aside class="wb-rail">
      <div class="wb-brand"><span class="wb-mark" aria-hidden="true"></span><strong>社媒视频工作台</strong></div>
      <nav class="wb-nav" aria-label="工作台导航"></nav>
    </aside>
    <main class="wb-content">
      <header class="wb-top"><a class="wb-wordmark" href="#/projects">社媒视频<span>工作台</span></a>
        <span class="wb-chevron" aria-hidden="true">›</span><span id="wb-crumb"></span>
        <span class="wb-local">本地工作台</span></header>
      <section id="wb-list" class="wb-screen" aria-labelledby="wb-heading">
        <div class="wb-heading"><div><h1 id="wb-heading" tabindex="-1"></h1><p id="wb-hint"></p></div>
          <div class="wb-actions"><button class="wb-button" type="button" id="wb-refresh">刷新列表</button>
            <a class="wb-button wb-primary" href="#/create">＋ 新建项目</a></div></div>
        <div class="wb-filters"><input type="search" id="wb-search" aria-label="搜索项目名称" placeholder="搜索项目名称">
          <select id="wb-sort" aria-label="项目排序"><option value="updated">最近更新</option><option value="created">最近创建</option><option value="name">项目名称</option></select></div>
        <p class="wb-count" id="wb-count" role="status"></p>
        <div id="wb-feedback" class="wb-feedback" role="alert" hidden></div>
        <div class="wb-grid" id="wb-cards"></div><div class="wb-empty" id="wb-empty" hidden></div>
      </section>
      <section id="wb-detail" class="wb-screen" aria-label="项目详情" hidden></section>
    </main>
    <div id="wb-menu" class="wb-menu" role="menu" aria-labelledby="wb-menu-title" hidden>
      <div id="wb-menu-title" class="wb-menu-title"></div><div id="wb-menu-actions"></div>
    </div>
    <dialog id="wb-rename" aria-labelledby="wb-rename-title">
      <form id="wb-rename-form"><h2 id="wb-rename-title">重命名项目</h2>
      <label for="wb-rename-input">列表显示名称</label>
      <input id="wb-rename-input" type="text" required maxlength="120" autocomplete="off">
      <p class="wb-dialog-note">需求表中的业务名称会保留。</p><p id="wb-rename-error" role="alert" hidden></p>
      <div class="wb-actions"><button id="wb-rename-cancel" class="wb-button" type="button">取消</button>
        <button id="wb-rename-save" class="wb-button wb-primary" type="submit">保存名称</button></div></form>
    </dialog>
    <div id="wb-toast" class="wb-toast" role="status" hidden></div>`;
  shell.querySelector(".wb-content").append(createView);
  const nav = shell.querySelector(".wb-nav");
  const cards = $("wb-cards"), menu = $("wb-menu"), rename = $("wb-rename");
  for (const [key, glyph] of Object.entries(navIcons)) {
    const anchor = link("", "#/" + key, "wb-nav-link");
    anchor.title = labels[key];
    anchor.setAttribute("aria-label", labels[key]);
    anchor.append(icon(glyph), elem("span","",labels[key]));
    nav.append(anchor);
  }

  let page = "", projectId = "", backTo = "projects", selectedId = "", renameId = "";
  let records = new Map(), loaded = false, listSequence = 0, detailSequence = 0;
  let toastTimer, detailTimer, gesture, suppressedClick = null;
  const inFlight = new Set();
  const search = $("wb-search"), sort = $("wb-sort");
  const isList = () => Object.hasOwn(hints,page);

  function feedback(message, retry) {
    const node = $("wb-feedback");
    node.replaceChildren();
    node.hidden = !message;
    if (message) node.append(elem("span","",message));
    if (retry) node.append(button("重试","wb-button",retry));
  }
  function notify(message) {
    clearTimeout(toastTimer);
    const node = $("wb-toast");
    node.textContent = message;
    node.hidden = false;
    toastTimer = setTimeout(() => { node.hidden = true; }, 2400);
  }
  function cardById(id) {
    return Array.from(cards.children).find(node => node.dataset.projectId === id);
  }
  function focusCard(id) {
    const target = cardById(id) || cards.firstElementChild || $("wb-heading");
    if (isList()) target.focus({preventScroll:true});
  }
  function getCard(target) { return target instanceof Element ? target.closest(".wb-card") : null; }
  function clearGesture() { if (gesture) clearTimeout(gesture.timer); gesture = null; }
  function closeMenu(restoreFocus = false) {
    clearGesture();
    const id = selectedId;
    selectedId = "";
    menu.hidden = true;
    cardById(id)?.setAttribute("aria-expanded","false");
    if (restoreFocus && id) focusCard(id);
  }
  function makeThumb(p) {
    const thumb = elem("span","wb-thumb");
    const src = localAsset(p.preview_url);
    if (src) {
      const img = elem("img");
      img.alt = "";
      img.loading = "lazy";
      img.addEventListener("error", () => thumb.replaceChildren(icon("film")), {once:true});
      img.src = src;
      thumb.append(img);
    } else thumb.append(icon("film"));
    return thumb;
  }
  function accountName(p) { return ({torqlyncars:"红帽 · Torqlyncars",revlmp:"蓝帽 · RevLMP"})[p.account_preset] || ""; }
  function makeCard(p) {
    const card = elem("button","wb-card");
    card.type = "button";
    card.dataset.projectId = p.id;
    card.setAttribute("aria-haspopup","menu");
    card.setAttribute("aria-expanded","false");
    card.setAttribute("aria-keyshortcuts","Shift+F10");
    const copy = elem("span","wb-copy"), title = elem("strong","wb-card-title");
    if (p.favorite) {
      const star = icon("favorite");
      star.classList.add("wb-star");
      title.append(star);
      const a11y = elem("span","wb-sr","已收藏，");
      title.append(a11y);
    }
    title.append(document.createTextNode(p.name));
    const count = p.attachments.length + " 项已存附件";
    const time = dateLabel(p.updated_at);
    copy.append(title, elem("small","",[accountName(p),count,stateLabel(p)].filter(Boolean).join(" · ")), elem("small","",time ? "更新于 " + time : "已保存"));
    card.append(makeThumb(p),copy);
    return card;
  }
  function visibleRecords() {
    const query = search.value.trim().toLocaleLowerCase();
    const loc = ["archive","trash"].includes(page) ? page : "active";
    const items = [...records.values()].filter(p => p.location === loc && (page !== "favorites" || p.favorite)
      && (!query || [p.name,p.business_name].some(name => (name || "").toLocaleLowerCase().includes(query))));
    const key = sort.value;
    return items.sort((a,b) => Number(b.favorite) - Number(a.favorite) ||
      (key === "name" ? a.name.localeCompare(b.name,"zh-CN") : String(b[key + "_at"] || "").localeCompare(a[key + "_at"] || "")) ||
      a.id.localeCompare(b.id));
  }
  function paintCards() {
    closeMenu();
    const visible = visibleRecords(), empty = $("wb-empty");
    cards.replaceChildren(...visible.map(makeCard));
    $("wb-count").textContent = loaded ? "共 " + visible.length + " 个项目" : "";
    empty.hidden = visible.length > 0 || !loaded;
    if (empty.hidden) return;
    const isSearch = !!search.value.trim();
    const titles = {projects:"还没有视频项目", favorites:"还没有收藏项目", archive:"还没有归档项目", trash:"回收站为空"};
    const helper = {projects:"导入需求表和 IP 正面图，生成第一张首镜预览。", favorites:"在项目卡片上右键或长按，选择「收藏」。",
      archive:"在项目卡片上右键或长按，选择「归档」。", trash:"移入回收站的项目可以在这里恢复。"};
    empty.replaceChildren(icon("film"),elem("h2","",isSearch ? "没有匹配的项目" : titles[page]),
      elem("p","",isSearch ? "试试需求表中的业务名称，或清除搜索。" : helper[page]));
    if (isSearch) empty.append(button("清除搜索","wb-button",() => { search.value=""; paintCards(); search.focus(); }));
    else if (page === "projects") empty.append(link("新建项目","#/create","wb-button wb-primary"));
    else empty.append(link("查看项目列表","#/projects"));
  }
  async function refreshList() {
    const seq = ++listSequence;
    const refresh = $("wb-refresh");
    refresh.disabled = true;
    refresh.textContent = "刷新中…";
    feedback("");
    if (!loaded) $("wb-count").textContent = "正在读取项目…";
    try {
      const data = await request("/api/projects");
      if (seq !== listSequence || !isList()) return;
      const focused = getCard(document.activeElement)?.dataset.projectId;
      records = new Map(data.projects.map(p => [p.id,p]));
      loaded = true;
      paintCards();
      if (data.unavailable_count > 0) feedback("有 " + data.unavailable_count + " 个本地项目暂时无法读取。其余项目已列出。", refreshList);
      if (focused) focusCard(focused);
    } catch (error) {
      if (seq === listSequence && isList()) {
        if (!loaded) $("wb-count").textContent = "";
        feedback("项目列表读取失败。" + error.message, refreshList);
      }
    } finally {
      if (seq === listSequence) { refresh.disabled = false; refresh.textContent = "刷新列表"; }
    }
  }

  const actions = {
    favorite:["收藏","favorite"], unfavorite:["取消收藏","favorite"], rename:["重命名","rename"],
    archive:["归档","archive"], unarchive:["取消归档","restore"], trash:["移入回收站","trash"], restore:["恢复","restore"]
  };
  function showMenu(card, x, y) {
    const p = records.get(card.dataset.projectId);
    if (!p || inFlight.has(p.id)) return;
    closeMenu();
    selectedId = p.id;
    card.setAttribute("aria-expanded","true");
    $("wb-menu-title").textContent = p.name;
    $("wb-menu-title").title = p.name;
    const area = $("wb-menu-actions");
    area.replaceChildren();
    const choices = p.location === "trash" ? ["restore"] : [p.favorite ? "unfavorite" : "favorite","rename",p.location === "archive" ? "unarchive" : "archive","trash"];
    for (const act of choices) {
      if (act === "trash") {
        const rule = elem("div","wb-rule");
        rule.setAttribute("role","separator");
        area.append(rule);
      }
      const item = elem("button");
      item.type = "button";
      item.setAttribute("role","menuitem");
      item.tabIndex = -1;
      item.dataset.action = act;
      item.append(icon(actions[act][1]), document.createTextNode(actions[act][0]));
      if (["archive","trash"].includes(act) && busyJob(p)) {
        item.disabled = true;
        item.title = "制作任务进行中，完成后可" + actions[act][0];
        item.append(elem("span","wb-menu-lock","制作中"));
      }
      area.append(item);
    }
    menu.style.left = "8px";
    menu.style.top = "8px";
    menu.hidden = false;
    const rect = menu.getBoundingClientRect();
    const viewport = document.documentElement;
    menu.style.left = Math.max(8,Math.min(x,viewport.clientWidth - rect.width - 8)) + "px";
    menu.style.top = Math.max(8,Math.min(y,viewport.clientHeight - rect.height - 8)) + "px";
    menu.querySelector("button:enabled")?.focus({preventScroll:true});
  }
  function keyboardMenu(card) {
    const rect = card.getBoundingClientRect();
    showMenu(card, rect.left + 16, rect.top + 16);
  }
  cards.addEventListener("contextmenu", event => {
    const card = getCard(event.target);
    if (!card) return;
    event.preventDefault();
    if (event.pointerType === "touch" || event.sourceCapabilities?.firesTouchEvents) {
      suppressedClick = {id:card.dataset.projectId,until:performance.now()+1200};
    }
    if (!event.clientX && !event.clientY) keyboardMenu(card);
    else showMenu(card,event.clientX,event.clientY);
  });
  cards.addEventListener("keydown", event => {
    const card = getCard(event.target);
    if (card && (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10"))) {
      event.preventDefault();
      keyboardMenu(card);
    }
  });
  cards.addEventListener("pointerdown", event => {
    clearGesture();
    if (event.pointerType !== "touch" || !event.isPrimary) return;
    const card = getCard(event.target);
    if (!card) return;
    suppressedClick = null;
    const {clientX:x, clientY:y, pointerId} = event;
    gesture = {x,y,pointerId,timer:setTimeout(() => {
      suppressedClick = {id:card.dataset.projectId,until:performance.now()+1200};
      showMenu(card,x,y);
    },550)};
  });
  document.addEventListener("pointermove", event => {
    if (gesture && gesture.pointerId === event.pointerId && Math.hypot(event.clientX - gesture.x,event.clientY - gesture.y) > 10) clearGesture();
  });
  for (const name of ["pointerup","pointercancel"]) document.addEventListener(name, clearGesture);
  cards.addEventListener("click", event => {
    const card = getCard(event.target);
    if (!card) return;
    if (suppressedClick?.id === card.dataset.projectId && suppressedClick.until > performance.now()) {
      event.preventDefault(); suppressedClick = null;
      return;
    }
    location.hash = detailPath(card.dataset.projectId);
  });
  document.addEventListener("pointerdown", event => {
    if (!menu.hidden && !menu.contains(event.target)) closeMenu();
  }, true);
  window.addEventListener("blur", () => closeMenu());
  window.addEventListener("resize", () => closeMenu());
  document.addEventListener("scroll", event => {
    if (!menu.contains(event.target)) closeMenu();
  }, true);
  menu.addEventListener("keydown", event => {
    const enabled = [...menu.querySelectorAll("button:enabled")];
    const i = enabled.indexOf(document.activeElement);
    if (event.key === "Escape") { event.preventDefault(); closeMenu(true); return; }
    if (event.key === "Tab") { closeMenu(true); return; }
    const positions = {ArrowDown:(i+1)%enabled.length, ArrowUp:(i-1+enabled.length)%enabled.length, Home:0, End:enabled.length-1};
    if (Object.hasOwn(positions,event.key)) {
      event.preventDefault();
      enabled[positions[event.key]].focus({preventScroll:true});
    }
  });
  menu.addEventListener("click", event => {
    const item = event.target.closest("button[data-action]");
    if (!item || item.disabled || !selectedId) return;
    const id = selectedId, act = item.dataset.action;
    closeMenu(true);
    if (act === "rename") {
      renameId = id;
      $("wb-rename-input").value = records.get(id).name;
      $("wb-rename-input").setCustomValidity("");
      $("wb-rename-error").hidden = true;
      rename.showModal();
      $("wb-rename-input").select();
    } else manage(id, act);
  });
  $("wb-rename-input").addEventListener("input", event => event.target.setCustomValidity(""));
  $("wb-rename-cancel").addEventListener("click", () => rename.close());
  rename.addEventListener("cancel", event => { if (inFlight.has(renameId)) event.preventDefault(); });
  rename.addEventListener("close", () => { const id = renameId; renameId = ""; if (id) focusCard(id); });
  $("wb-rename-form").addEventListener("submit", event => {
    event.preventDefault();
    const input = $("wb-rename-input"), name = input.value.trim();
    if (!name) { input.setCustomValidity("请填写项目显示名称。"); input.reportValidity(); return; }
    if (renameId) manage(renameId,"rename",name);
  });
  function lockRename(locked) {
    for (const id of ["wb-rename-save","wb-rename-cancel","wb-rename-input"]) $(id).disabled = locked;
    $("wb-rename-save").textContent = locked ? "保存中…" : "保存名称";
  }
  async function manage(id, action, name) {
    if (inFlight.has(id)) return;
    const sourcePage = page;
    inFlight.add(id);
    const renaming = action === "rename";
    if (renaming) { lockRename(true); $("wb-rename-error").hidden = true; }
    feedback("");
    try {
      const {project} = await request(apiPath(id)+"/manage", {
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify(renaming ? {action,name} : {action})
      });
      records.set(id,project);
      if (isList()) {
        ++listSequence;
        $("wb-refresh").disabled = false;
        $("wb-refresh").textContent = "刷新列表";
        paintCards();
        if (sourcePage === page) focusCard(id);
      }
      if (renaming && rename.open && renameId === id) rename.close();
      notify("已" + ({favorite:"收藏",unfavorite:"取消收藏",archive:"归档",unarchive:"取消归档",trash:"移入回收站",restore:"恢复",rename:"保存名称"})[action]);
    } catch (error) {
      if (renaming && rename.open && renameId === id) {
        $("wb-rename-error").textContent = error.message;
        $("wb-rename-error").hidden = false;
      } else if (sourcePage === page) {
        feedback("「" + (records.get(id)?.name || id) + "」" + actions[action][0] + "失败。" + error.message,
          () => manage(id,action,name));
        focusCard(id);
      }
    } finally {
      inFlight.delete(id);
      if (renaming && (!renameId || renameId === id)) {
        lockRename(false);
        if (rename.open) $("wb-rename-input").focus();
      }
    }
  }

  function outputLink(label, url, download = false) {
    if (!localAsset(url)) return null;
    const a = link(label,url);
    if (download) a.download = "";
    else { a.target = "_blank"; a.rel = "noopener"; }
    return a;
  }
  function makePanel(title) {
    const panel = elem("article","wb-panel");
    panel.append(elem("h2","",title));
    return panel;
  }
  function detailHeader(title) {
    const head = elem("div","wb-heading");
    const copy = elem("div"), h1 = elem("h1","",title);
    h1.tabIndex = -1;
    copy.append(h1);
    const back = link("返回" + labels[backTo], "#/" + backTo);
    back.prepend(icon("back"));
    head.append(copy,back);
    return head;
  }
  function productionControls(p) {
    const box = elem("div","wb-production-controls");
    const label = elem("label","wb-director-control"), director = elem("input");
    director.type = "checkbox";
    director.checked = p.job?.director_enabled ?? true;
    label.append(director, $("director-option").querySelector("span").cloneNode(true));
    const credit = elem("p","wb-muted",$("production-credit").textContent);
    credit.id = "wb-production-credit";
    const error = elem("p","wb-production-error");
    error.hidden = true;
    error.setAttribute("role","alert");
    const submit = button("用此配置制作成片","wb-button wb-primary", async () => {
      if (submit.disabled || page !== "detail" || projectId !== p.id) return;
      submit.disabled = true;
      director.disabled = true;
      submit.textContent = "正在提交…";
      error.hidden = true;
      try {
        const result = await window.workbenchStartProduction(p.id,director.checked);
        if (!result?.job_id) throw new Error("制作服务未返回任务编号，请刷新项目确认进度。");
        window.dispatchEvent(new CustomEvent("workbench:production-started",{detail:{id:result.job_id,title:p.name}}));
        if (page === "detail" && projectId === p.id) await readDetail(p.id);
      } catch (cause) {
        error.hidden = false;
        error.textContent = cause.message;
        submit.disabled = false;
        director.disabled = false;
        submit.textContent = "重试制作";
      }
    });
    submit.id = "wb-produce";
    submit.setAttribute("aria-describedby",credit.id);
    box.append(label,credit,submit,error);
    return box;
  }
  function paintDetail(p) {
    const target = $("wb-detail"), head = detailHeader(p.name);
    head.firstElementChild.append(elem("p","",p.business_name ? "业务名称 · " + p.business_name : "项目详情"));
    if(accountName(p)) head.firstElementChild.append(elem("p","",accountName(p)));
    const grid = elem("div","wb-detail-grid");
    const preview = makePanel("首镜预览"), frame = elem("div","wb-preview-frame");
    if (localAsset(p.preview_url)) {
      const image = elem("img");
      image.alt = p.business_name + "的首镜预览";
      image.addEventListener("error",() => frame.replaceChildren(elem("span","","首镜图片读取失败")), {once:true});
      image.src = p.preview_url;
      frame.append(image);
    } else frame.append(elem("span","","当前项目尚无首镜预览"));
    const previewActions = elem("div","wb-actions");
    for (const a of [outputLink("打开纯图",p.preview_url),outputLink("下载首镜 PNG",p.download_url,true)]) if (a) previewActions.append(a);
    preview.append(frame,previewActions);
    const right = elem("div","wb-detail-stack"), production = makePanel("制作进度");
    const absoluteTime = dateLabel(p.updated_at);
    const state = elem("strong","wb-detail-state",stateLabel(p));
    state.dataset.status = p.status;
    production.append(state);
    if (absoluteTime) production.append(elem("p","wb-muted","最近更新 · " + absoluteTime));
    const job = p.job;
    if (job) {
      if (job.message) production.append(elem("p","wb-job-message",job.message));
      let video;
      if (localAsset(job.candidate_url)) {
        video = elem("video","wb-candidate");
        video.controls = true; video.playsInline = true; video.preload = "metadata"; video.src = job.candidate_url;
        production.append(video);
      }
      const links = elem("div","wb-actions");
      for (const a of [outputLink("下载成片",job.output_url,true),outputLink("下载待审稿",job.candidate_url,true)]) if (a) links.append(a);
      const editing=window.workbenchJianyingDelivery(p.id,job);
      if(editing) links.append(outputLink(editing.label,editing.url,true));
      if (links.children.length) production.append(links);
      if(editing) production.append(elem("p","wb-muted",editing.hint));
      if (Array.isArray(job.review?.issues) && job.review.issues.length) {
        const issues = elem("ul","wb-issues");
        for (const issue of job.review.issues) {
          const note = typeof issue === "string" ? issue : [issue.observation,issue.action].filter(Boolean).join(" · ");
          if (!note) continue;
          const row = elem("li");
          if (video && Number.isFinite(issue.time_s)) {
            const position = issue.time_s;
            row.append(button(position.toFixed(2) + " 秒","wb-button",() => { video.currentTime = position; video.focus(); }));
          }
          row.append(elem("span","",note));
          issues.append(row);
        }
        if (issues.childElementCount) production.append(elem("h3","","导演返修意见"),issues);
      }
    } else production.append(elem("p","wb-job-message","尚未提交成片制作任务。"));
    if (p.ready && p.location === "active" && !busyJob(p)) production.append(productionControls(p));
    const attachments = makePanel("项目资料");
    attachments.append(elem("p","wb-muted","已存 " + p.attachments.length + " 项附件"));
    const files = elem("ul","wb-file-list");
    for (const item of p.attachments) {
      const row = elem("li");
      row.append(icon("file"),elem("span","wb-file-name",item.name),elem("span","wb-file-role",roleLabels[item.role] || item.role));
      files.append(row);
    }
    attachments.append(files);
    right.append(production,attachments);
    grid.append(preview,right);
    target.replaceChildren(head,grid);
    $("wb-crumb").textContent = p.name;
  }
  async function readDetail(id, initial = true) {
    const seq = ++detailSequence;
    const target = $("wb-detail");
    clearTimeout(detailTimer);
    if (initial) target.replaceChildren(detailHeader("项目详情"),elem("p","wb-muted","正在读取项目资料…"));
    try {
      const {project} = await request(apiPath(id));
      if (seq !== detailSequence || page !== "detail" || projectId !== id) return;
      records.set(id,project);
      paintDetail(project);
      if (busyJob(project)) detailTimer = setTimeout(() => readDetail(id,false),4500);
    } catch (error) {
      if (seq !== detailSequence || page !== "detail" || projectId !== id) return;
      const failure = elem("div","wb-feedback");
      failure.setAttribute("role","alert");
      failure.append(elem("span","","项目资料读取失败。" + error.message),button("重试","wb-button",() => readDetail(id)));
      if (initial) target.replaceChildren(detailHeader("项目详情"),failure);
      else target.prepend(failure);
    }
  }

  function route() {
    const parts = location.hash.slice(1).split("/").filter(Boolean);
    const detail = parts[0] === "projects" && parts.length === 2;
    const nextPage = detail ? "detail" : parts.length === 1 && Object.hasOwn(navIcons,parts[0]) ? parts[0] : "projects";
    let nextId = "";
    if (detail) try { nextId = decodeURIComponent(parts[1]); } catch { nextId = parts[1]; }
    if (nextPage === page && nextId === projectId) return;
    if (page === "create" && !window.dispatchEvent(new CustomEvent("workbench:before-leave-create",{cancelable:true}))) {
      history.replaceState(null,"","#/create");
      return;
    }
    const oldPage = page, oldId = projectId;
    if (isList() && nextPage === "detail") backTo = page;
    else if (nextPage === "detail" && page !== "detail") backTo = "projects";
    closeMenu();
    if (rename.open) rename.close();
    clearTimeout(detailTimer);
    ++detailSequence;
    page = nextPage;
    projectId = nextId;
    for (const a of nav.querySelectorAll("a")) {
      if (a.hash === "#/" + (page === "detail" ? backTo : page)) a.setAttribute("aria-current","page");
      else a.removeAttribute("aria-current");
    }
    $("wb-crumb").textContent = labels[page];
    $("wb-list").hidden = !isList();
    $("wb-detail").hidden = page !== "detail";
    createView.hidden = page !== "create";
    window.scrollTo(0,0);
    if (isList()) {
      if (oldPage !== "detail" || backTo !== page) search.value = "";
      $("wb-heading").textContent = labels[page];
      $("wb-hint").textContent = hints[page];
      paintCards();
      if (oldPage === "detail" && oldId) focusCard(oldId);
      refreshList();
    } else if (page === "detail") readDetail(projectId);
    window.dispatchEvent(new CustomEvent("workbench:route",{detail:{route:page,id:projectId}}));
  }
  search.addEventListener("input",paintCards);
  sort.addEventListener("change",paintCards);
  $("wb-refresh").addEventListener("click",refreshList);
  window.addEventListener("hashchange",route);
  window.addEventListener("workbench:preview-created",() => { if (isList()) refreshList(); });
  route();
})();
