"use strict";
(() => {
  function init(account,prefix){
  const get=id=>document.getElementById(prefix+id), root="/api/account-presets/"+account+"/style-library";
  const picker=get("style-library-files"), details=get("style-library-details"), filter=get("style-library-filter"), common=get("style-library-category");
  let data={categories:[],entries:[]}, pending=[],busy=false,loading=false,loaded=false,limit=36;
  const text=(tag,s)=>Object.assign(document.createElement(tag),{textContent:s});
  const status=s=>{get("style-library-status").textContent=s;};
  const category=id=>data.categories.find(c=>c.id===id);
  function choices(select,label,value=""){
    select.replaceChildren(new Option(label,""));
    for(const c of data.categories)select.add(new Option(c.label,c.id));
    select.value=value;return select;
  }
  async function api(url,params){
    const r=await fetch(url,{cache:"no-store",...params});const d=await r.json();
    if(!r.ok)throw new Error(d.error||"参考库暂时不可用。");return d;
  }
  const hints=[
    ["power_wheel",/\bwhp\b|\d\s*\+?\s*whp|轮上马力|輪上馬力/i],["power_factory",/工厂评级|原廠.{0,4}馬力|原厂.{0,4}马力|\bfactory.{0,12}hp\b/i],
    ["price_used",/二手.{0,6}(售价|价格|吊牌)|used.{0,6}price/i],["vehicle_weight",/\d+\s*(磅|lbs?\b)|整备质量/i],
    ["vehicle_side",/纯侧面|純側面/i],["engine_bay",/掀起引擎盖|引擎舱|发动机舱/i],["seat_count",/四座|[24678]座剖面/i],
    ["seat_material",/真皮座椅|座椅材质/i],["ride_height_levels",/骑行高度|车身高度级/i],["manual_gearbox",/六速手动|手动挡/i],
    ["transfer_case",/分动箱/i],["drivetrain_layout",/前轮驱动|\bfwd\b/i],["turbo_part",/涡轮增压器/i],["chassis_overview",/悬挂功能示意/i],
    ["utility_scene",/购物车|载物空间/i],["factory_scene",/工厂前景/i],["engine_displacement",/缸体俯视/i],["engine_config",/双涡轮金属徽章/i],
  ];
  function suggest(name){
    const original=data.entries.find(r=>r.name===name);
    return original?.category_id || hints.find(([id,re])=>category(id)&&re.test(name))?.[0] || "";
  }
  function renderList(){
    const box=get("style-library-items"),shown=data.entries.filter(r=>!filter.value||r.category_id===filter.value);
    box.replaceChildren();box.append(text("p","共 "+shown.length+" 项"));
    for(const r of shown.slice(0,limit)){
      const row=document.createElement("div");row.className="style-ref-row";
      const a=document.createElement("a");a.href=root+"/preview/"+encodeURIComponent(r.id);a.target="_blank";a.rel="noopener";
      const img=document.createElement("img");img.loading="lazy";img.alt=r.name;img.src=a.href;a.append(img);
      const info=document.createElement("div");info.append(text("strong",r.name),text("small", (category(r.category_id)?.label||r.category_id)+" · "+(r.kind==="video"?"视频参考帧":"图片")+" · "+(r.origin==="factory"?"内置":"本机上传")));
      if(r.meaning||r.style){
        const note=document.createElement("details"),summary=text("summary","含义与使用规则");note.className="style-ref-note";note.append(summary);
        for(const [key,label] of [["meaning","含义"],["style","外观"],["guidance","生成时"],["exclusions","避免混用"],["visible_text","原图文字"]]){
          if(r[key])note.append(text("p",label+" · "+r[key]));
        }
        info.append(note);
      }
      if(r.origin==="local"){
        const s=choices(document.createElement("select"),"选择新分类",r.category_id);s.setAttribute("aria-label","修改 "+r.name+" 的分类");
        const b=text("button","保存分类");b.type="button";b.className="font-trigger";
        b.onclick=async()=>{if(!s.value||s.value===r.category_id)return;b.disabled=true;try{
          await api(root+"/category",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:r.id,category_id:s.value})});
          await refresh();status("已更新分类，后续新项目生效。");
        }catch(e){status(e.message);}finally{b.disabled=false;}};
        info.append(s,b);
      }
      row.append(a,info);box.append(row);
    }
    if(shown.length>limit){const b=text("button","查看更多");b.type="button";b.className="font-trigger";b.onclick=()=>{limit+=36;renderList();};box.append(b);}
  }
  function renderPending(){
    const box=get("style-library-pending"),save=get("style-library-save");
    box.replaceChildren();save.hidden=!pending.length;save.disabled=busy||!pending.length||pending.some(p=>!p.category_id);
    picker.disabled=busy||!loaded;get("style-library-fill").disabled=busy||!pending.length;
    for(const r of pending){
      const label=document.createElement("label");label.className="style-ref-pending";
      label.append(text("span",r.file.name));
      const s=choices(document.createElement("select"),"请选择素材含义",r.category_id);s.disabled=busy;
      s.onchange=()=>{r.category_id=s.value;save.disabled=busy||pending.some(p=>!p.category_id);};label.append(s);box.append(label);
    }
  }
  async function refresh(){
    if(loading)return;loading=true;
    try{
      data=await api(root);loaded=true;
      choices(filter,"全部分类",filter.value);choices(common,"统一指定分类",common.value);renderList();renderPending();
      window.mountBlueAssetGenerator?.(get("blue-asset-generator"),data.categories.map(c=>({...c,hasSample:data.entries.some(e=>e.category_id===c.id && e.kind==="image")})),account);
    }finally{loading=false;}
  }
  details.addEventListener("toggle",async()=>{if(!details.open)return;try{await refresh();}catch(e){status(e.message);}});
  picker.disabled=true;
  picker.onchange=()=>{
    const files=[...picker.files];picker.value="";if(!files.length)return;
    if(files.length>32||files.reduce((s,f)=>s+f.size,0)>96*1048576||files.some(f=>f.size>40*1048576)){
      status("文件超出每批限制；请减少选中的文件后重试。");return;
    }
    pending=files.map(file=>({file,category_id:suggest(file.name)}));status("已选 "+pending.length+" 个文件。核对每一项含义后确认入库。");renderPending();
  };
  get("style-library-fill").onclick=()=>{if(!common.value)return;pending.forEach(p=>p.category_id=common.value);renderPending();};
  filter.onchange=()=>{limit=36;renderList();};
  get("style-library-save").onclick=async()=>{
    if(busy||!pending.length||pending.some(p=>!p.category_id))return;
    busy=true;renderPending();status("正在检查并保存参考素材…");
    try{
      const form=new FormData();form.append("assignments",JSON.stringify(pending.map(p=>p.category_id)));
      pending.forEach(p=>form.append("files",p.file,p.file.name));
      const result=await api(root,{method:"POST",body:form});pending=[];
      await refresh();status("已新增 "+result.added+" 项，已有 "+result.skipped+" 项。新建项目或重新生成首镜时使用更新后的库。");
    }catch(e){status(e.message);}finally{busy=false;renderPending();}
  };
}
  init("revlmp","");
})();
