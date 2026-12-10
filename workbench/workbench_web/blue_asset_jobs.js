/* Standalone samples use the same pinned references and image generation as a production job. */
(() => {
  "use strict";
  const mounts=new WeakMap();
  const el=(tag,content)=>{const n=document.createElement(tag);if(content)n.textContent=content;return n;};
  async function api(url, body) {
    const opts=body ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)} : {};
    const resp=await fetch(url,{...opts,cache:"no-store"}); const data=await resp.json();
    if(!resp.ok)throw Error(data.error || "素材服务暂时不可用。");return data;
  }
  window.mountBlueAssetGenerator=(parent,categories,account="revlmp")=>{
    const route=account==="torqlyncars"?"/red-assets":"/blue-assets";
    if(!parent || !Array.isArray(categories)) return;
    let m=mounts.get(parent);
    if(!m){
      const box=el('section');box.className='blue-generate';
      const heading=el('h3','用同类参考试做一张新图');
      const help=el('p','选素材含义，填写本期要呈现的内容。点击生成会把所选参考图发给已配置的图片服务，会使用本机配置的服务账号。');
      const left=el('label','素材含义'); const select=el('select');left.append(select);
      const label=el('label','本期内容（参数牌请逐行填入最终上屏文字）');const input=el('textarea');input.maxLength=900;input.rows=3;label.append(input);
      const button=el('button','参考生成新图');button.type='button';button.className='action outline';
      const status=el('p');status.setAttribute('aria-live','polite');
      const recent=el('div');
      box.append(heading,help,left,label,button,status,recent);parent.append(box);
      m={select,input,button,status,recent,jobs:[],active:false,pending:null};mounts.set(parent,m);
      select.onchange=()=>{button.disabled=m.active||!select.value;input.placeholder=select.value==='power_factory'?'315 HP\nFACTORY RATING':select.value==='power_wheel'?'例如 520 WHP，按需求填写本期轮上功率':'选择素材含义后，填写本期文案或画面要求。';};
      const draw=()=>{
        recent.replaceChildren();
        if(m.jobs.length) recent.append(el('h4','最近试做'));
        for(const item of m.jobs.slice(0,8)){
          const row=el('div');row.className='blue-generate-row';
          const cat=[...select.options].find(o=>o.value===item.category)?.textContent || item.category;
          row.append(el('span',cat+' · '+item.brief.slice(0,110)));
          if(item.status==='done'){
            const link=el('a','下载新 PNG');link.href=item.download_url;link.download='';row.append(link);
            const ref=item.reference?.reference_name;if(ref) row.append(el('small','本次参考：'+ref));
            const pair=el('div');pair.className='blue-ref-pair';
            for (const [caption,file] of [['选中的参考图','reference.webp'],['本次生成','preview.png']]){
              const fig=el('figure'),image=el('img'),open=el('a');
              open.href=route+'/'+item.id+'/'+file;open.target='_blank';open.rel='noopener';
              image.src=open.href;image.alt=caption;image.loading='lazy';open.append(image);fig.append(open,el('figcaption',caption));pair.append(fig);
            }
            row.append(pair);
          }else{
            row.append(el('small',item.message||item.status));
            if(item.status==='interrupted'||item.status==='failed'){
              const retry=el('button','重试原任务');retry.type='button';retry.className='action outline';retry.disabled=m.active;
              retry.onclick=()=>submit({id:item.id,category:item.category,brief:item.brief,retry:true});row.append(retry);
            }
          } recent.append(row);
        }
      };
      const put=item=>{const i=m.jobs.findIndex(j=>j.id===item.id);if(i<0)m.jobs.unshift(item);else m.jobs[i]=item;m.jobs=m.jobs.slice(0,12);draw();};
      let watched=null;
      const poll=async(id)=>{
        if(watched===id)return;watched=id;m.active=true;button.disabled=true;
        try{
          while(parent.isConnected){
            const item=await api('/api'+route+'/'+id);put(item);status.textContent=item.message;
            if(item.status!=='running')break;
            await new Promise(r=>setTimeout(r,1800));
          }
        }catch(e){status.textContent=e.message+' 可重新展开素材库查看结果。';}
        finally{watched=null;m.active=false;button.disabled=!select.value;draw();}
      };
      const submit=async(body)=>{
        if(m.active)return;m.active=true;button.disabled=true;
        try{const state=await api('/api'+route,body);m.pending=null;put(state);status.textContent=state.message;
          if(state.status==='running') {await poll(state.id);}
        }catch(e){status.textContent=e.message;}finally{m.active=false;button.disabled=!select.value;draw();}
      };
      button.onclick=()=>{const brief=input.value.trim(),category=select.value;
        if(!category||!brief){status.textContent='请选择图片类别并填写本期内容。';return;}
        if(!m.pending||m.pending.brief!==brief||m.pending.category!==category)m.pending={id:crypto.randomUUID().replaceAll('-',''),brief,category};
        submit(m.pending);
      };
      api('/api'+route).then(data=>{if(!m.active){m.jobs=data.items||[];draw();const job=m.jobs.find(j=>j.status==='running');if(job)poll(job.id);}}).catch(e=>{status.textContent=e.message;});
    }
    const prior=m.select.value;m.select.replaceChildren(new Option('请选择素材含义',''));
    for(const c of categories){if(c.kind==='video'||(c.accepts_manual===false)||c.id==='ip_vehicle_motion'||/视频|动态参考/.test(c.label))continue;const opt=new Option(c.label+(c.hasSample===false?' · 先上传同类图片':''),c.id);opt.disabled=c.hasSample===false;m.select.add(opt);}
    if([...m.select.options].some(o=>o.value===prior))m.select.value=prior;
    m.select.onchange();
  };
})();
