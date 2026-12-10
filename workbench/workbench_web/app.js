"use strict";

const $ = (id) => document.getElementById(id);
const create = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
};
const pictureTypes = ".png,.jpg,.jpeg,.webp";
const fields = {
  brief: {title:"需求表", hint:"Word、Excel、CSV 或 TSV", accept:".docx,.xlsx,.csv,.tsv", required:true},
  front: {title:"IP 正面图", hint:"一张完整正面图，推荐透明 PNG", accept:pictureTypes, required:true},
  poses: {title:"动作图", hint:"可多选姿势和手势", accept:pictureTypes, multiple:true},
  expressions: {title:"表情集 · 图2", hint:"可多选同一 IP 的表情。留空时在正式制作阶段按正面图生成。", accept:pictureTypes, multiple:true},
  performance_video: {title:"本 IP 可直接上片的动作视频", hint:"可选。9∶16，至少 9 秒，纯绿幕或透明背景。前三拍为开讲、点头摊手、上指。只有静态图时留空，工作台会生成新表演。", accept:".mp4,.mov,.webm"},
  action_clips: {title:"本 IP 可直接上片的附加动作",hint:"可选。每段至少 3 秒，竖屏纯绿幕或透明背景，按口播意图穿插使用。",accept:".mp4,.mov,.webm",multiple:true},
  background: {title:"背景底图", hint:"可沿用模板底图", accept:pictureTypes},
  vehicle: {title:"首镜主体图", hint:"主车、部件或实景画面", accept:pictureTypes},
  emblem: {title:"品牌车标", hint:"推荐透明 PNG", accept:pictureTypes},
  audio: {title:"英文口播", hint:"可选原速 MP3、WAV 或 M4A。留空时由工作台生成英文旁白。", accept:".mp3,.wav,.m4a"}
};
const files = new Map();
const mouthBoxes = new WeakMap();
const actionRoles = new WeakMap();
const fontFiles = {};
const pickers = {};
const uploadPainters = new Map();
let config, revision = 0, preview = null, busy = false, jobInFlight = false;
const lastJobKey = "social-video.latest-job.v1";
const pendingJobRequests = new Map();

// Both the creation form and a reopened project start the same local job.
window.workbenchStartProduction = function(id, directorEnabled) {
  const existing = pendingJobRequests.get(id);
  if (existing) return existing;
  const request = api("/api/jobs", {
    method:"POST",
    headers:{"Content-Type":"application/json"},
    body:JSON.stringify({id, director_enabled:Boolean(directorEnabled)})
  }).then(result => {
    if (!result.job_id) throw new Error("制作服务未返回任务编号。");
    return result;
  }).finally(() => pendingJobRequests.delete(id));
  pendingJobRequests.set(id,request);
  return request;
};
let trackedJob = null;
let pollSequence = 0;

function errorMessage(message) {
  $("error").textContent = message || "";
  $("error").hidden = !message;
}
async function api(url, options) {
  let response;
  try { response = await fetch(url, options); } catch {
    throw new Error("工作台连接中断。请检查本机服务，再重试。");
  }
  let data;
  try { data = await response.json(); } catch {
    throw new Error("工作台未能返回结果。请检查本机服务后重试。");
  }
  if (!response.ok) {
    const error = new Error(typeof data.error === "string" ? data.error : "请求失败，请重试。");
    error.status = response.status;
    throw error;
  }
  return data;
}
function missingFields() {
  const missing = [];
  if (!activeAccount() && !$("display-name").value.trim()) missing.push({label:"项目显示名", node:$("display-name")});
  for (const [key, spec] of Object.entries(fields)) {
    if (key === "front" && activeAccount()?.has_ip) continue;
    if (spec.required && !files.get(key)?.length) {
      missing.push({label:spec.title, node:$("choose-" + key)});
    }
  }
  return missing;
}
function locateMissing() {
  const field = missingFields()[0];
  if (!field) return;
  field.node.focus({preventScroll:true});
  field.node.scrollIntoView({behavior:"instant", block:"center"});
}
function isSaved() {
  return Boolean(preview && preview.revision === revision);
}
function draftChanged() {
  return revision > 0 && !isSaved();
}
function warnOnExit(event) {
  event.preventDefault();
  event.returnValue = "";
}
function updateReady() {
  const missing = missingFields(), saved = isSaved();
  const counts = {};
  const labels = {};
  for (const [key, field] of Object.entries(fields)) {
    counts[key] = saved ? (preview.attachment_counts[key] || 0) : (files.get(key)?.length || 0);
    labels[key] = field.title;
    const host = document.querySelector('.drop-field[data-field="'+key+'"]');
    const count = $("count-"+key);
    if (count) {
      host.dataset.status = counts[key] ? (saved ? "saved" : "pending") : "empty";
      count.textContent = counts[key] ? (saved ? "已存 " : "待传 ") + counts[key] + " 个文件" : "未选文件";
    }
  }
  for (const key of Object.keys(pickers)) {
    const role = key + "_font_file";
    labels[role] = key === "subtitle" ? "字幕字体" : "花字字体";
    counts[role] = saved ? (preview.attachment_counts[role] || 0)
      : Number(pickers[key].fontSelect.value === "__upload__" && Boolean(fontFiles[key]));
  }
  const total = saved ? preview.attachment_count : Object.values(counts).reduce((n, count) => n + count, 0);
  const tally = Object.keys(counts).filter(key => counts[key]).map(key => labels[key] + " " + counts[key]).join(" · ");
  const group = saved ? "已存 " : "待传 ";
  const bar = $("requirements").parentElement;
  bar.dataset.status = saved ? "saved" : draftChanged() ? "pending" : "empty";
  const incomplete = missing.length ? " · 待补" + missing.map(item => item.label).join("、") : "";
  $("requirements").textContent = busy ? "正在保存资料并生成首镜…" : saved ? preview.name + " · 已存 " + total + " 个文件"
    : group + total + " 个文件" + incomplete;
  $("requirements-mobile").textContent = $("requirements").textContent;
  $("file-summary").textContent = tally || (!config ? "正在载入制作设置" : "请选择本期资料");
  $("locate-missing").hidden = !missing.length || !draftChanged() || busy;
  if (missing.length) $("locate-missing").textContent = "补填" + missing[0].label;
  $("generate").disabled = !config || busy || saved;
  $("generate").textContent = busy ? "正在生成…" : saved ? "首镜已保存" : "生成首镜预览";
  $("generate-mobile").disabled = $("generate").disabled;
  $("generate-mobile").textContent = $("generate").textContent;
  $("saved-project").hidden = !saved;
  $("render").disabled = jobInFlight || !saved || preview.ready === false || !preview.imageOK || busy;
  $("director-enabled").disabled = jobInFlight || busy;
  if (draftChanged() || busy) window.addEventListener("beforeunload",warnOnExit);
  else window.removeEventListener("beforeunload",warnOnExit);
}
function changed() {
  revision += 1;
  paintAccount();
  errorMessage("");
  if (preview) {
    $("proof").dataset.state = "stale";
    $("preview-state").textContent = "素材已更改";
    $("proof-description").textContent = "重新生成预览，即可查看更改后的首镜。";
    $("proof-actions").hidden = true;
    $("render").hidden = true;
    $("director-option").hidden = true;
    $("production-credit").hidden = true;
    $("warnings").hidden = true;
  }
  updateReady();
}
function button(text, cls, callback, label) {
  const element = create("button", cls, text);
  element.type = "button";
  if (label) element.setAttribute("aria-label", label);
  element.addEventListener("click", callback);
  return element;
}
function filePicker(accept, multiple, callback, label) {
  const input = create("input");
  input.type = "file";
  input.accept = accept;
  input.multiple = Boolean(multiple);
  input.hidden = true;
  input.setAttribute("aria-label", label);
  input.addEventListener("change", () => {
    if (input.files.length) callback(Array.from(input.files));
    input.value = "";
  });
  return input;
}
function accepted(file, accept) {
  return accept.split(",").some(ext => file.name.toLowerCase().endsWith(ext));
}
function editMouth(file, onChange) {
  const dialog = $("mouth-dialog"), image = $("mouth-source"), stage = $("mouth-stage");
  const marker = $("mouth-selection"), message = $("mouth-message");
  const inputs = ["mouth-x0","mouth-y0","mouth-x1","mouth-y1"].map($);
  const url = URL.createObjectURL(file);
  let box = mouthBoxes.get(file)?.slice(), anchor = null;
  const display = () => {
    marker.hidden = !box;
    $("mouth-save").disabled = !box;
    if (!box) return;
    const origin = stage.getBoundingClientRect(), bounds = image.getBoundingClientRect();
    const [x0,y0,x1,y1] = box;
    Object.assign(marker.style, {
      left: (bounds.left-origin.left+x0*bounds.width)+"px", top: (bounds.top-origin.top+y0*bounds.height)+"px",
      width: ((x1-x0)*bounds.width)+"px", height: ((y1-y0)*bounds.height)+"px"
    });
  };
  const fill = () => {
    inputs.forEach((node,i) => { node.value = box ? Number((box[i]*100).toFixed(3)) : ""; });
    display();
  };
  const readInputs = () => {
    const values = inputs.map(node => node.valueAsNumber/100);
    const [x0,y0,x1,y1] = values;
    box = x0>=0 && x0<x1 && x1<=1 && y0>=0 && y0<y1 && y1<=1 ? values : null;
    message.textContent = box ? "" : "请填写有效的左、上、右、下边界。";
    display();
  };
  const point = event => {
    const bounds=image.getBoundingClientRect();
    const clamp = value => Math.max(0,Math.min(1,value));
    return [clamp((event.clientX-bounds.left)/bounds.width),clamp((event.clientY-bounds.top)/bounds.height)];
  };
  const move = event => {
    if (!anchor || !stage.hasPointerCapture(event.pointerId)) return;
    const [x,y] = point(event);
    box = [Math.min(anchor[0],x),Math.min(anchor[1],y),Math.max(anchor[0],x),Math.max(anchor[1],y)];
    if (box[0]===box[2] || box[1]===box[3]) box = null;
    message.textContent = "";
    fill();
  };
  stage.onpointerdown = event => {
    if (!event.isPrimary || event.button!==0 || !image.naturalWidth) return;
    event.preventDefault();
    stage.setPointerCapture(event.pointerId);
    anchor=point(event);
  };
  stage.onpointermove=move;
  stage.onpointerup=event => { move(event); anchor=null; };
  stage.onpointercancel=() => { anchor=null; };
  inputs.forEach(node => { node.oninput=readInputs; });
  $("mouth-cancel").onclick=() => dialog.close();
  $("mouth-auto").onclick=() => { mouthBoxes.delete(file); dialog.close(); onChange(); };
  $("mouth-save").onclick=() => {
    if (!box) return;
    mouthBoxes.set(file,box.slice()); dialog.close(); onChange();
  };
  const observer = new ResizeObserver(display);
  dialog.onclose=() => {
    observer.disconnect(); image.removeAttribute("src"); URL.revokeObjectURL(url);
  };
  message.textContent="";
  image.onload=display;
  image.onerror=() => { message.textContent="无法显示图片，请尝试 PNG、JPEG 或 WebP。"; };
  dialog.showModal(); image.src=url; observer.observe(image); fill();
}
function addUpload(container) {
  const key = container.dataset.field, spec = fields[key];
  files.set(key, []);
  const head = create("div", "drop-head"), copy = create("div","field-copy");
  const title = create("div", "field-title", spec.title);
  if(spec.required) title.append(create("span","need","必填"));
  copy.append(title, create("p", "", spec.hint));
  const list = create("ul","selected-files");
  list.setAttribute("aria-label", spec.title + "已选文件");
  let objectURLs = [];
  function paint() {
    for (const url of objectURLs) URL.revokeObjectURL(url);
    objectURLs = [];
    list.replaceChildren();
    for (const [index, file] of files.get(key).entries()) {
      const li = create("li");
      if (spec.accept === pictureTypes) {
        const thumb = create("img","thumb");
        const url = URL.createObjectURL(file);
        objectURLs.push(url);
        thumb.src = url;
        thumb.alt = "";
        li.append(thumb);
      }
      const name = create("span","",file.name);
      name.title=file.name;
      li.append(name);
      if(key==="action_clips"){
        const role=create("select");
        role.setAttribute("aria-label",file.name+" 动作用途");
        for(const [value,label] of Object.entries({explain:"讲解",inspect:"查看细节",compare:"比较",celebrate:"兴奋赞叹",invite:"向观众提问"})){
          const op=create("option","",label); op.value=value; role.append(op);
        }
        role.value=actionRoles.get(file)||"explain";
        role.addEventListener("change",()=>{actionRoles.set(file,role.value);changed();});
        li.append(role);
      }
      if (["front","poses","expressions"].includes(key)) {
        const calibrate = button(mouthBoxes.has(file) ? "已校准" : "校准嘴部","choose",() => {
          editMouth(file,() => {
            calibrate.textContent = mouthBoxes.has(file) ? "已校准" : "校准嘴部";
            changed();
          });
        }, "校准嘴部 · "+file.name);
        li.append(calibrate);
      }
      li.append(button("×","remove", () => {
        files.get(key).splice(index,1);
        paint(); changed();
        trigger.focus();
      }, "移除" + file.name));
      list.append(li);
    }
    trigger.textContent = files.get(key).length ? (spec.multiple ? "继续添加" : "更换文件") : "选择文件";
  }
  function add(items) {
    if (items.some(file => !accepted(file,spec.accept))) {
      errorMessage(spec.title + "支持 " + spec.accept.replaceAll(".", "").replaceAll(",", "、") + "。");
      $("error").scrollIntoView({block:"nearest"}); return;
    }
    if (!spec.multiple && items.length > 1) {
      errorMessage(spec.title + "一次请选择一个文件。"); $("error").scrollIntoView({block:"nearest"}); return;
    }
    const picked = spec.multiple ? [...files.get(key)] : [];
    for (const file of items) {
      if (!picked.some(f => f.name===file.name && f.size===file.size && f.lastModified===file.lastModified)) picked.push(file);
    }
    files.set(key,picked);
    paint(); changed();
  }
  const input = filePicker(spec.accept, spec.multiple, add, spec.title);
  input.id = "upload-" + key;
  const trigger = button("选择文件","choose",() => input.click(),"选择"+spec.title);
  trigger.id = "choose-" + key;
  const count = create("span","field-count","未选文件");
  count.id = "count-" + key;
  trigger.setAttribute("aria-describedby",count.id);
  head.append(trigger, count);
  container.append(copy, head, list, input);
  uploadPainters.set(key,paint);
  container.addEventListener("dragover", (event) => { event.preventDefault(); container.classList.add("dragging"); });
  container.addEventListener("dragleave", (event) => { if (!container.contains(event.relatedTarget)) container.classList.remove("dragging"); });
  container.addEventListener("drop", (event) => {
    event.preventDefault(); container.classList.remove("dragging");
    const dropped = Array.from(event.dataTransfer.files);
    if (dropped.length) add(dropped);
  });
}
function addType(container) {
  const key = container.dataset.type;
  const label = key === "subtitle" ? "字幕" : "花字";
  const fontSelect = create("select");
  fontSelect.id = key + "_font"; fontSelect.name = fontSelect.id;
  fontSelect.setAttribute("aria-label",label+"字体");
  for (const font of config.fonts) {
    if (!font.only || font.only===key) fontSelect.add(new Option(font.label,font.id));
  }
  fontSelect.value = config.defaults[key+"_font"];
  if (fontSelect.selectedIndex < 0) fontSelect.selectedIndex = 0;
  const title = create("label","",label);
  title.htmlFor = fontSelect.id;
  const sizer = create("div","sizer");
  const size = create("input");
  size.id = key + "_size"; size.name=size.id; size.type="number"; size.required=true;
  size.step="1"; size.min=config.size_limits?.[key]?.[0] || 32;
  size.max=config.size_limits?.[key]?.[1] || 180;
  size.value=config.defaults[key+"_size"]; size.setAttribute("aria-label",label+"字号（像素）");
  sizer.append(size,create("span","","px"));
  const selected = create("div","font-file"); selected.hidden = true;
  const formats=".ttf,.otf";
  const picker = filePicker(formats,false,([file]) => {
    if (!accepted(file,formats)) { errorMessage("请选择 TTF 或 OTF 字体文件。"); return; }
    const existing = fontSelect.querySelector('option[data-user]');
    if (existing) existing.remove();
    const option = new Option("自定义 · "+file.name, "__upload__");
    option.dataset.user = "true"; fontSelect.add(option); fontSelect.value="__upload__";
    fontFiles[key]=file;
    selected.replaceChildren(create("span","", file.name), button("×","remove",clearFile,"清除"+label+"自定义字体"));
    selected.hidden=false; changed();
  }, label+"字体文件");
  picker.id = key + "_font_file";
  function clearFile() {
    delete fontFiles[key];
    fontSelect.querySelector('option[data-user]')?.remove();
    fontSelect.value=config.defaults[key+"_font"];
    selected.hidden=true;
    changed();
  }
  fontSelect.addEventListener("change",() => { selected.hidden=fontSelect.value!=="__upload__"; changed(); });
  size.addEventListener("input",changed);
  const trigger = button("上传字体","font-trigger",() => picker.click(),"上传"+label+"字体");
  container.append(title, fontSelect, sizer, trigger, selected, picker);
  pickers[key]={size,fontSelect};
}
function paintPreview(result, atRevision) {
  preview={...result,revision:atRevision,imageOK:false};
  $("proof").hidden = false;
  $("job-panel").hidden = trackedJob?.id !== result.id;
  $("saved-project").href = "#/projects/"+encodeURIComponent(result.id);
  $("preview-image").src=result.preview_url;
  $("preview-image").alt=result.project_name+"首镜预览";
  $("preview-image").hidden=false; $("no-example").hidden=true;
  $("proof-title").textContent="首镜预览与成片制作";
  $("project-title").textContent=result.name;
  $("proof-description").textContent=result.subtitle ? "首镜字幕　"+result.subtitle : "首镜已生成，可打开纯图或下载 PNG。";
  $("preview-state").textContent=result.ready === false ? "构图稿 · 待补素材" : "本期首镜";
  $("proof").dataset.state=result.ready === false ? "draft" : "ready";
  $("open-image").href=result.preview_url;
  $("download-image").href=result.download_url || result.preview_url;
  $("proof-actions").hidden=false; $("render").hidden=false;
  $("director-option").hidden=result.ready === false;
  $("production-credit").hidden=result.ready === false;
  const frame=result.details?.preview_frame;
  $("frame-time").textContent=Number.isInteger(frame) ? "首镜定帧　"+(frame/30).toFixed(2)+" 秒" : "首镜定帧";
  $("render").textContent=result.ready === false ? "补齐素材后可制作成片" : "开始制作";
  const warnings=$("warnings"); warnings.replaceChildren();
  for(const text of result.warnings || []) warnings.append(create("li","",text));
  warnings.hidden=!warnings.children.length;
  $("live-status").textContent="已生成"+result.project_name+"的首镜预览。";
}
function previewBody(brief,name,account="",saveIP=false) {
    const body=new FormData();
    body.append("display_name",name);
    if (account) body.append("account_preset",account);
    if (saveIP) body.append("save_account_ip","1");
    body.append("performance_mode",$("performance-mode").value);
    if (files.get("action_clips")?.length) body.append("action_roles",JSON.stringify(files.get("action_clips").map(file=>actionRoles.get(file)||"explain")));
    if ($("generate-missing").checked) body.append("generate_missing","1");
    for(const [key,items] of files) {
      if (account==="torqlyncars" && key==="audio") continue;
      if (key==="brief") body.append("brief",brief,brief.name);
      else for(const item of items) body.append(key,item,item.name);
    }
    const mouthAnnotations = {};
    for (const key of ["front","poses","expressions"]) {
      const annotated = files.get(key).map(file => mouthBoxes.get(file) ?? null);
      if (annotated.some(Boolean)) mouthAnnotations[key] = annotated;
    }
    if (Object.keys(mouthAnnotations).length) body.append("mouth_boxes",JSON.stringify(mouthAnnotations));
    for(const [key,{size,fontSelect}] of Object.entries(pickers)) {
      const custom=fontSelect.value==="__upload__";
      body.append(key+"_size",size.value);
      body.append(key+"_font",custom ? config.defaults[key+"_font"] : fontSelect.value);
      if(custom && fontFiles[key]) body.append(key+"_font_file",fontFiles[key],fontFiles[key].name);
    }
    return body;
}
async function generate(event) {
  event.preventDefault();
  if (!config || busy || isSaved()) return;
  if (missingFields().length) {
    errorMessage("请补充" + missingFields().map(item => item.label).join("、") + "。");
    locateMissing();
    return;
  }
  if (!$("project-form").reportValidity()) return;
  const account=activeAccount(), brief=files.get("brief")[0];
  const front=Boolean(files.get("front")?.length), saveIP=Boolean(account && front && $("account-save").checked);
  if(account && (!account.has_ip || (front && account.id==="revlmp")) && !saveIP) {
    errorMessage("请勾选保存账号默认 IP 后再生成。");
    $("account-save").focus(); return;
  }
  errorMessage(""); busy=true; updateReady();
  const previousStatus=$("preview-state").textContent;
  $("preview-state").textContent=$("generate-missing").checked ? "正在匹配或生成素材，可能需要几分钟" : "正在生成首镜…";
  const startRevision=revision;
  try {
    const name=$("display-name").value.trim() || brief.name.replace(/\.[^.]+$/,"");
    const body=previewBody(brief,name.slice(0,120),account?.id,saveIP);
    const result=await api("/api/preview",{method:"POST",body});
    if (!result.id || !result.preview_url || !result.attachment_counts || !Number.isInteger(result.attachment_count)) {
      throw new Error("保存回执不完整，请在项目列表核对本次记录。");
    }
    if (saveIP && result.ready!==false) {
      account.has_ip=true;
      if(activeAccount()===account) paintAccount();
    }
    window.dispatchEvent(new CustomEvent("workbench:preview-created",{detail:{id:result.id}}));
    if(startRevision===revision) {
      paintPreview(result,startRevision);
      if (!$("create-view").hidden) $("proof").scrollIntoView({block:"start"});
    } else {
      errorMessage("上一版本已保存到项目列表。当前资料有改动，请重新生成首镜。");
    }
  } catch(error) { errorMessage(error.message); }
  finally {
    busy=false;
    if ($("preview-state").textContent.startsWith("正在")) $("preview-state").textContent=previousStatus;
    updateReady();
  }
}
function storedJob() {
  try {
    const entry=JSON.parse(localStorage.getItem(lastJobKey));
    if (entry && typeof entry.id === "string" && entry.id && typeof entry.title === "string") return entry;
  } catch { /* Browser storage may be unavailable in a private session. */ }
  return null;
}
function saveJob(entry) {
  try { localStorage.setItem(lastJobKey, JSON.stringify(entry)); } catch { /* Tracking in this tab still works. */ }
}
function showReview(job) {
  const panel=$("review-panel"), player=$("review-player"), list=$("review-issues");
  panel.hidden=!job?.candidate_url;
  list.replaceChildren();
  if (panel.hidden) {
    if (player.hasAttribute("src")) {
      player.pause(); player.removeAttribute("src"); player.load();
    }
    $("candidate-download").removeAttribute("href");
    return;
  }
  player.src=job.candidate_url;
  $("candidate-download").href=job.candidate_url;
  for (const issue of job.review?.issues || []) {
    const item=create("li");
    const seek=button(Number(issue.time_s).toFixed(2)+" 秒","font-trigger",() => {
      player.currentTime=issue.time_s;
      player.focus();
    }, "定位到 "+Number(issue.time_s).toFixed(2)+" 秒");
    item.append(seek, create("span","",issue.observation+"　"+issue.action));
    list.append(item);
  }
}
async function trackJob(entry) {
  const sequence=++pollSequence;
  trackedJob=entry; jobInFlight=true;
  $("proof").hidden=Boolean(activeAccount() && !preview);
  if (!preview) {
    $("proof").dataset.state="job";
    $("proof-title").textContent="最近成片任务";
    $("project-title").textContent=entry.title;
  }
  updateReady();
  $("job-panel").hidden=Boolean(preview && preview.id!==entry.id);
  $("job-download").hidden=true; $("job-reconnect").hidden=true;
  showReview(null);
  showJianying(null);
  $("presenter-receipt").hidden=true;
  const say=message => { $("job-info").textContent=entry.title+"　"+message; };
  say("正在连接成片任务…");
  let failures=0;
  try {
    while(sequence===pollSequence) {
      let job;
      try { job=await api("/api/jobs/"+encodeURIComponent(entry.id)); failures=0; }
      catch(error) {
        if (error.status===404) {
          if (sequence===pollSequence) say("本机已找不到此任务，可重新制作。");
          return;
        }
        if (++failures>=3) throw error;
      }
      if (sequence!==pollSequence) return;
      if (job) {
        showJianying(jianyingDelivery(entry.id,job));
        if(job.presenter_receipt){
          const receipt=job.presenter_receipt;
          const prices=receipt.stages.map(item => {
            let price="等待结算";
            if(item.reused_request && item.run_increment_credits===0) {
              price="复用，本次 ¥0、0 积分";
              if(item.owner_project && item.settled_credits!=null) price+="（项目原计 "+item.settled_credits+" 积分）";
              if(item.owner_project && item.settled_amount!=null) price+="（项目原计 "+(item.settled_currency || item.currency || "CNY")+" "+item.settled_amount+"）";
            }
            else if(item.project_increment_cny==="0" && item.project_increment_credits===0) price="本次 ¥0、0 积分";
            else if(item.settled_credits!=null) price=item.settled_credits+" 积分";
            else if(item.settled_amount!=null) price=(item.settled_currency || item.currency || "CNY")+" "+item.settled_amount;
            else if(item.estimated_amount!=null) price="预估 "+(item.currency || "CNY")+" "+item.estimated_amount+"，待结算";
            return item.role+" "+price;
          });
          $("presenter-receipt").textContent=prices.length ? prices.join(" · ") : ["uploaded","local"].includes(receipt.mode) ? "人物表演本次 ¥0、0 积分" : "";
          $("presenter-receipt").hidden=!$("presenter-receipt").textContent;
        }
        if (["done","success","completed","complete","finished"].includes(job.status)) {
          say("制作完成"+(job.message ? "。"+job.message : "。"));
          if (job.output_url) {
            $("job-download").href=job.output_url; $("job-download").hidden=false;
          }
          return;
        }
        if (job.status==="needs_review") {
          say("导演要求返修。"+job.message);
          showReview(job);
          return;
        }
        if (["failed","error","cancelled","blocked"].includes(job.status)) {
          say("制作未完成"+(job.message ? "。"+job.message : "，可检查素材后重试。"));
          showReview(job);
          return;
        }
        say(job.message || "制作中…");
      }
      await new Promise(resolve=>setTimeout(resolve,2000));
    }
  } catch(error) {
    if (sequence===pollSequence) {
      say(error.message); $("job-reconnect").hidden=false;
    }
  } finally {
    if (sequence===pollSequence) { jobInFlight=false; updateReady(); }
  }
}
async function renderJob() {
  if (!isSaved() || preview.ready===false || !preview.imageOK || busy || jobInFlight) return;
  jobInFlight=true; updateReady();
  $("job-panel").hidden=false; $("job-download").hidden=true; $("job-reconnect").hidden=true;
  showReview(null);
  showJianying(null);
  $("job-info").textContent="正在创建成片任务…";
  const title=preview.name;
  try {
    const {job_id}=await window.workbenchStartProduction(preview.id,$("director-enabled").checked);
    const entry={id:job_id,title};
    saveJob(entry);
    await trackJob(entry);
  } catch(error) {
    $("job-info").textContent=error.message; jobInFlight=false; updateReady();
  }
}
function resetSavedForm() {
  if (!isSaved() || busy) return;
  const keepAccount=activeAccount();
  preview=null;
  revision=0;
  $("project-form").reset();
  if (keepAccount) $("account-preset").value=keepAccount.id;
  $("account-save").checked=Boolean(keepAccount && !keepAccount.has_ip);
  advanced=false;
  for (const [key, paint] of uploadPainters) {
    files.set(key,[]);
    paint();
  }
  for (const key of Object.keys(pickers)) {
    delete fontFiles[key];
    const container = document.querySelector('[data-type="'+key+'"]');
    container.replaceChildren();
    addType(container);
  }
  $("proof").hidden=true;
  $("preview-image").removeAttribute("src");
  $("preview-image").hidden=true;
  $("no-example").hidden=false;
  $("proof-actions").hidden=true;
  $("director-option").hidden=true;
  $("director-enabled").checked=true;
  $("production-credit").hidden=true;
  $("render").hidden=true;
  $("warnings").hidden=true;
  $("saved-project").removeAttribute("href");
  $("proof").removeAttribute("data-state");
  $("project-title").textContent="本期首镜";
  $("proof-description").textContent="上传本期资料后，点击「生成首镜预览」。";
  $("frame-time").textContent="首镜定帧";
  $("preview-state").textContent="等待生成";
  $("live-status").textContent="";
  errorMessage("");
  paintAccount(); updateReady();
}
async function init() {
  installAccountControls();
  document.querySelectorAll("[data-field]").forEach(addUpload);
  const proofImage=$("preview-image");
  const matches=()=>preview && (proofImage.currentSrc || proofImage.src)===new URL(preview.preview_url,location.href).href;
  proofImage.addEventListener("error", () => {
    if(!matches()) return;
    preview.imageOK=false; $("preview-image").hidden=true; $("no-example").hidden=false;
    errorMessage("预览图片读取失败。可从项目详情核对或刷新后重新预览。");
    updateReady();
  });
  proofImage.addEventListener("load", () => {
    if(!matches()) return;
    preview.imageOK=true; $("preview-image").hidden=false; $("no-example").hidden=true;
    updateReady();
  });
  $("project-form").addEventListener("submit",generate);
  $("locate-missing").addEventListener("click",locateMissing);
  $("display-name").addEventListener("input",changed);
  let wasOnCreate = location.hash === "#/create";
  window.addEventListener("workbench:route", () => {
    const onCreate = location.hash === "#/create";
    if (!onCreate && wasOnCreate) resetSavedForm();
    wasOnCreate = onCreate;
  });
  $("render").addEventListener("click",renderJob);
  $("job-reconnect").addEventListener("click",() => { if (trackedJob) trackJob(trackedJob); });
  window.addEventListener("workbench:production-started", event => {
    const entry=event.detail;
    if (typeof entry?.id!=="string" || !entry.id || typeof entry.title!=="string") return;
    saveJob(entry);
    if (entry.id !== trackedJob?.id || !jobInFlight) trackJob(entry);
  });
  window.addEventListener("storage", event => {
    if (event.key!==lastJobKey) return;
    const entry=storedJob();
    if (entry && entry.id!==trackedJob?.id) trackJob(entry);
  });
  $("generate-missing").addEventListener("change",changed);
  $("performance-mode").addEventListener("change",changed);
  try {
    const settings=await api("/api/config");
    if (!settings.defaults || !Array.isArray(settings.fonts) || !settings.fonts.length) throw new Error("字体配置未载入，请检查流水线安装后刷新页面。");
    config=settings;
    if(settings.build) { $("workbench-build").textContent="当前版本 · "+settings.build; $("workbench-build").hidden=false; }
    if (settings.team) {
      const mode = $("performance-mode");
      for (const option of mode.options) option.defaultSelected = option.value === settings.defaults.performance_mode;
      mode.value = settings.defaults.performance_mode;
      mode.querySelector('[value="local"]').textContent = "本地动作与运镜 · 免登录";
      mode.querySelector('[value="dreamina"]').textContent = "即梦双图参考 · 需登录即梦";
      $("generate-missing").defaultChecked = false;
      $("generate-missing").checked = false;
      $("production-credit").textContent = "默认使用内置英文配音、本地人物动作和关键帧运镜。上传表演视频可保留人物原嘴。图片与导演使用本机配置的服务账号，即梦模式另需登录并消耗积分。";
    }
    document.querySelectorAll("[data-type]").forEach(addType);
    await loadAccounts();
  } catch(error) { errorMessage(error.message+" 可刷新页面重试。"); }
  updateReady();
  const entry=storedJob();
  if (entry) trackJob(entry);
}
// Account presets keep the platform-independent identity and one project per episode.
const accounts=new Map();
let lastAccount="", advanced=false;
function activeAccount() { return accounts.get($("account-preset").value); }
function jianyingDelivery(id,job) {
  if (!job || job.jianying_format==="none" || !["completed","needs_review","failed"].includes(job.status)
      || (job.status==="failed" && !job.candidate_url)) return null;
  const base="/projects/"+encodeURIComponent(id)+"/";
  if(job.status==="completed" && job.jianying_format==="jypack" && /^[1-9][0-9]{0,18}$/.test(job.jianying_run||""))
    return {url:base+"jianying/"+job.jianying_run+"/draft.jypack",label:"下载剪映原生草稿 .jypack",
      hint:"本轮已在剪映中核对。双击下载的 .jypack，剪映会导入草稿并打开时间线。"};
  if(job.status==="completed" && job.jianying_format==="jypack_auto" && /^[1-9][0-9]{0,18}$/.test(job.jianying_run||""))
    return {url:base+"jianying-portable/"+job.jianying_run+"/draft.jypack",label:"下载剪映 .jypack（花字可编辑）",
      hint:"打包完成后双击 .jypack 导入剪映。人物、花字、字幕和音频按轨道编辑。"};
  return {url:base+"jianying.zip",label:"下载可编辑草稿 ZIP",
    hint:"完整解压 ZIP → 双击「一键安装并打开剪映.cmd」→ 在剪映首页的本地草稿中打开本期。要备份含素材的原生包，在剪映首页右键对应的草稿卡片，选择「备份至本地」→「备份草稿及素材」→「保存」。"};
}
function showJianying(info) {
  const link=$("job-jianying"),hint=$("job-jianying-help");
  link.hidden=hint.hidden=!info;
  if(info) { link.href=info.url;link.textContent=info.label;hint.textContent=info.hint; }
  else { link.removeAttribute("href");hint.textContent=""; }
}
window.workbenchJianyingDelivery=jianyingDelivery;
window.workbenchJianyingURL=(id,job)=>jianyingDelivery(id,job)?.url || "";
async function loadAccounts() {
  try {
    const data=await api("/api/account-presets");
    for (const preset of data.presets || []) {
      if (preset.id!=="torqlyncars") continue;
      accounts.set(preset.id,preset);
      $("account-preset").add(new Option(preset.label,preset.id));
    }
    if(!accounts.size) throw new Error("未找到运营账号预设。");
    try {
      const saved=localStorage.getItem("workbench.lastAccount");
      const previous=accounts.has(saved) ? saved : "torqlyncars";
      if(accounts.has(previous)) {
        $("account-preset").value=previous;
        lastAccount=previous;
        $("account-save").checked=!activeAccount().has_ip;
      }
    } catch {}
    paintAccount();
    updateReady();
  } catch(err) { $("account-info").textContent=err.message+" 仍可手动配置单个项目。"; }
}
function paintAccount() {
  const p=activeAccount(), customIP=Boolean(files.get("front")?.length);
  $("style-library-panel").hidden=p?.id!=="revlmp";
  if ($("red-style-library-panel")) $("red-style-library-panel").hidden=p?.id!=="torqlyncars";
  const red=p?.id==="torqlyncars";
  const audioField=document.querySelector('[data-field="audio"]');
  if(audioField) audioField.hidden=red;
  const credit=$("production-credit");
  if(credit){
    if(!credit.dataset.defaultCredit)credit.dataset.defaultCredit=credit.textContent;
    credit.textContent=red?"红帽成片固定使用 ElevenLabs Skyler，按 1.20 倍速播放，字幕同步提速。服务未授权或额度不足时会提示，项目会保留。":credit.dataset.defaultCredit;
  }
  const manual=!p, showAll=manual || advanced;
  $("project-form").classList.toggle("quick-account",Boolean(p) && !advanced);
  $("display-name").required=manual;
  $("name-need").textContent=manual ? "必填" : "选填，默认使用需求表文件名";
  $("account-options").hidden=manual;
  $("account-options").setAttribute("aria-expanded",String(advanced));
  $("account-options").textContent=advanced ? "收起制作设置" : "调整本期素材与制作设置";
  $("account-info").textContent=manual ? "手动模式保留独立项目的全部素材与制作设置。" :
    (p.id==="revlmp" ? "蓝帽沿用本账号默认 IP。" : "红帽配音固定为 ElevenLabs Skyler，成片固定为 1.20 倍速。可为本期更换人物，也可沿用账号默认形象。")
    +(p.ip_origin==="factory" ? (p.id==="revlmp" ? "已内置固定蓝帽人物和原始绿幕动作。" : "已内置灰衣青年和原始绿幕动作。") : p.has_ip ? "已使用本机保存的默认 IP。" : "首次使用请上传正面图并保存为本机账号默认 IP。")
    +(p.style_label ? " "+p.style_label : " 当前沿用基础样式，仍需样片逐镜校准。");
  const front=document.querySelector('[data-field="front"]');
  front.hidden=!(showAll || !p?.has_ip || customIP);
  front.querySelector(".need").textContent=manual || !p?.has_ip ? "必填" : "可选";
  for(const key of ["poses","expressions"]) document.querySelector('[data-field="'+key+'"]').hidden=!showAll;
  document.querySelector('[aria-labelledby="scene-title"]').hidden=!showAll;
  document.querySelector('[aria-labelledby="type-title"]').hidden=!showAll;
  $("account-save-wrap").hidden=manual || !(customIP || !p.has_ip);
  $("account-save-text").textContent= !p?.has_ip ? "将此次上传的人物资料保存为本机账号默认 IP" :
    "将此次上传的人物资料替换为本机账号默认 IP，供以后使用";
  $("source-title").textContent=manual ? "需求与人物" : "本期需求";
  document.querySelector('#source-panel header p').textContent=manual ? "命名本期项目，上传脚本和人物参考。" :
    "上传本期需求表；未填写显示名时使用文件名。";
}
function installAccountControls() {
  $("account-preset").addEventListener("change",()=>{
    const p=activeAccount();
    if(lastAccount && lastAccount!==p?.id) {
      for(const [key,paint] of uploadPainters) {
        if(key!=="brief") { files.set(key,[]); paint(); }
      }
    }
    lastAccount=p?.id || ""; advanced=false;
    try { if(p) localStorage.setItem("workbench.lastAccount",p.id); else localStorage.removeItem("workbench.lastAccount"); } catch {}
    $("account-save").checked=Boolean(p && !p.has_ip);
    preview=null; $("proof").hidden=true;
    changed();
  });
  $("account-options").addEventListener("click",()=>{ advanced=!advanced; paintAccount(); });
  $("account-save").addEventListener("change",changed);
}
init();
