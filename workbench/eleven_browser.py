"""Use the user's ElevenLabs editor and selected voice, preserving completed requests on retry."""
import argparse,hashlib,json,os,re,shutil,subprocess,time
import sys
from pathlib import Path

URL="https://elevenlabs.io/app/speech-synthesis/text-to-speech"

def find_tabbit_cli():
    configured = os.environ.get("TABBIT_CLI")
    if configured:
        return Path(configured).expanduser()
    fallback = Path.home() / ".local/bin/tabbit-cli"
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        fallback = Path(os.environ["LOCALAPPDATA"]) / "Tabbit/LocalAgent/bin/tabbit-cli.exe"
        if fallback.is_file():
            return fallback
    return Path(shutil.which("tabbit-cli") or fallback)

CLI = find_tabbit_cli()

def require_editor(js, selector):
    status = js("""
const editor = page.locator(SELECTOR).first();
const deadline = Date.now() + 45000;
while (Date.now() < deadline) {
    const url = new URL(page.url());
    if (/^\\/(?:app\\/)?(?:sign-in|login)\\/?$/i.test(url.pathname)) return "login";
    if (await editor.isVisible()) return "ready";
    if (await page.getByRole("button", {name: /^Sign in with Google$/i}).first().isVisible()) return "login";
    try {
        await editor.waitFor({state:"visible", timeout:1000});
        return "ready";
    } catch (error) {
        if (error.name !== "TimeoutError" && !/timeout/i.test(error.message)) throw error;
    }
}
return "missing";
""".replace("SELECTOR", json.dumps(selector)), claim=True)
    if status == "login":
        raise RuntimeError("请在 Tabbit 中登录 ElevenLabs，进入 Text to Speech 选择声音和模型，然后在工作台重试制作。")
    if status != "ready":
        raise RuntimeError("未找到 ElevenLabs 配音编辑器。请在 Tabbit 中打开 Text to Speech，确认编辑器加载后再重试制作。")
def run_cli(args,js=None,env=None):
    proc=subprocess.run([str(CLI),*args],input=js,text=True,encoding="utf-8",errors="replace",capture_output=True,env=env,timeout=110)
    try: data=json.loads(proc.stdout)
    except ValueError: raise RuntimeError((proc.stderr or proc.stdout)[-600:])
    if proc.returncode or data.get("status")=="failed":
        raise RuntimeError(data.get("result",{}).get("error") or str(data)[:1400])
    return data,proc.stderr
def walk(data):
    if isinstance(data,dict):
        if "tabId" in data and data.get("url","").split("?")[0]==URL:yield data
        for val in data.values():yield from walk(val)
    elif isinstance(data,list):
        for val in data:yield from walk(val)
def speak(text_path,audio_path,only=None):
    text_path,audio_path=Path(text_path),Path(audio_path)
    text=" ".join(text_path.read_text(encoding='utf-8-sig').split());sig=hashlib.sha256(text.encode()).hexdigest()[:16]
    audio_path.parent.mkdir(parents=True,exist_ok=True)
    statefile=audio_path.with_suffix(".eleven.json")
    state=json.loads(statefile.read_text(encoding='utf-8-sig')) if statefile.exists() else {}
    if state.get("text_hash") not in (None,sig):raise RuntimeError("该输出路径已有另一段文稿的配音记录。请选择新的节目输出目录。")
    if audio_path.exists() and audio_path.stat().st_size>1024 and state.get("text_hash")==sig:return audio_path
    def save(**kw):
        state.update(kw,text_hash=sig);p=statefile.with_suffix(".part");p.write_text(json.dumps(state,ensure_ascii=False,indent=2), encoding='utf-8');os.replace(p,statefile)
    task=state.get("task") or ("配音 "+sig[:8])
    diag,log=run_cli(["diagnose"]);env=dict(os.environ)
    m=re.search(r'TABBIT_PLAYWRIGHT_INSTANCE=([A-F0-9]+)',log)
    if m:env["TABBIT_PLAYWRIGHT_INSTANCE"]=m.group(1)
    tabs={x['tabId']:x for x in walk(diag)}
    tab=next((x for x in tabs.values() if x.get("active")),next(iter(tabs.values()),None))
    def js(code,claim=False,rid=None):
        args=["nodejs","--task",task,"--timeout-ms","90000"]
        if claim and tab:args+=["--claim",f"tab:{tab['tabId']}"]
        if rid:args+=["--request-id",rid]
        data,_=run_cli(args,code,env);return data['result'].get('value',data['result'])
    if not tab:js("await page.goto("+json.dumps(URL)+",{waitUntil:'domcontentloaded'});return page.url();")
    sel="[role=textbox][contenteditable=true] [data-node-view-content]"
    require_editor(js, sel)
    if not state.get("submitted"):
        code="""
const text=TEXT;const area=page.locator(SEL).first();
const visibleBefore=await page.locator('body').innerText();
const voice=await page.locator('[role=textbox] [contenteditable=false]').first().innerText();
if((await area.innerText()).trim().replace(/\\s+/g,' ')!==text){await area.click();await page.keyboard.press(SELECT_ALL);await page.keyboard.press('Backspace');
const cleared=(await area.innerText()).trim();if(cleared)throw Error('Existing draft did not clear');
await tabbit.pasteText(text,{format:'text',requireEditableFocus:true});}
const got=(await area.innerText()).replace(/\\s+/g,' ').trim();if(got!==text)throw Error('浏览器文稿回读不一致: '+got.slice(0,55));
const btn=page.locator('button').filter({hasText:/^Generate speech$/i});await expect(btn).toBeEnabled();
return {voice,characters:got.length,model: visibleBefore.match(/Eleven v[234](?=\\nStability)/)?.[0]};
""".replace('SELECT_ALL',json.dumps('Control+a' if os.name=='nt' else 'Meta+a')).replace('TEXT',json.dumps(text,ensure_ascii=False)).replace('SEL',json.dumps(sel))
        settings=js(code,rid="checked-draft-"+sig);save(task=task,settings=settings)
        if only=="draft":return settings
        # Record intent first, to avoid repeating a billable request after a disconnection.
        save(submitted=True,started=time.time(),downloaded=False)
        result=js("await page.locator('button').filter({hasText:/^Generate speech$/i}).click();return {clicked:true};",rid="generate-"+sig)
        print("ElevenLabs",settings,result,flush=True)
    if only=="submit":return state
    return download_audio(js,run_cli,task,env,text,audio_path,state,save)

def download_audio(js,run_cli,task,env,text,audio_path,state,save):
    deadline=time.monotonic()+240
    # A completed generation shows its own transcript in the playback UI as well as the editable draft.
    while time.monotonic()<deadline:
        info=js("""const body=(await page.locator('body').innerText()).replace(/\\s+/g,' ');const snippets=SNIPPETS;
return {matched:snippets.every(s=>body.split(s).length>=3),downloads:await page.getByRole('button',{name:/Download/i}).count(),alerts:await page.getByRole('alert').allInnerTexts(),buttons:await page.getByRole('button',{name:/Download/i}).allTextContents()};""".replace('SNIPPETS',json.dumps([text[:min(48,len(text))],text[len(text)//2:len(text)//2+32],text[-min(52,len(text)):]],ensure_ascii=False)))
        if info['matched'] and info['downloads']:break
        if any(re.search('insufficient|not enough credits|unusual activity|failed to generate',x,re.I) for x in info['alerts']):raise RuntimeError(str(info['alerts']))
        time.sleep(2)
    else:raise RuntimeError("浏览器尚未显示这篇稿件已完成的下载结果。生成记录已保留，可再次运行以继续下载。")
    if not state.get('download_click'):
        save(download_click=time.time())
        js("const b=page.getByRole('button',{name:/Download/i});await b.first().click();return 'download';",rid="download-"+state['text_hash'])
    deadline=time.monotonic()+45
    locations=[Path.home()/"Downloads",Path.home()/"Desktop"]
    if os.environ.get('TABBIT_DOWNLOAD_DIR'):locations.insert(0,Path(os.environ['TABBIT_DOWNLOAD_DIR']).expanduser())
    while time.monotonic()<deadline:
        candidates=[p for loc in locations for p in loc.glob("*.mp3") if p.is_file() and p.stat().st_mtime>=state['download_click']-2 and p.stat().st_size>10000 and 'elevenlabs' in p.name.lower()]
        if candidates:
            out=max(candidates,key=lambda p:p.stat().st_mtime);tmp=audio_path.with_suffix('.part');shutil.copyfile(out,tmp);os.replace(tmp,audio_path);save(downloaded=True,filename=out.name)
            run_cli(['finish','--task',task],env=env);return audio_path
        time.sleep(1)
    save(download_click=None)
    raise RuntimeError("没有找到浏览器下载的 MP3。可以设置 TABBIT_DOWNLOAD_DIR 后重新运行，复用已生成的语音。")

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("script");p.add_argument("audio");p.add_argument("--only",choices=["draft","submit"]);a=p.parse_args();print(speak(a.script,a.audio,a.only))
