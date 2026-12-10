"""Match visual changes and typewriter titles to spoken words, then assemble the native edit."""
import hashlib,json,math,re,subprocess,os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from PIL import Image
from shotcut import build_timeline,duration_frames,media_tool
from typewriter import title_movie
from typing_audio import make_typing_track
from frame_guides import ACTION, ACTION_CENTERED_WIDTH, TEXT
from motion_edit import picture_role
from brand_layout import DEFAULT_VIEW, VIEW_FILES, canonical_profile, explicit_view, first_setup, opening_assets, prepare_brand
from continuity import car_key, opening_end, timed_cues, vehicle_still
from technical_hold import render_technical_hold
from parts_layout import plan_parts_layouts, render_parts_layout
from mobile_stage import mobile_stage
from fx_beds import create_location_clips
from episode_audio import episode_seed, music_track
from import_script import titles_disabled
from red_visuals import is_launch, launch_simulation, simulation_marker, trim_visual_flashes

def tokens(s):
    return re.findall(r"[a-z0-9]+",s.lower().replace("’","'"))
def anchor(phrase,words):
    needle=tokens(phrase);seq=[];frames=[]
    for w in words:
        part=tokens(w.get('spoken',w['word']));seq+=part;frames.extend([round(30*w['start'])]*len(part))
    if not needle:return None
    for i in range(len(seq)-len(needle)+1):
        if seq[i:i+len(needle)]==needle:return frames[i]
    return None
# Pronounced forms, abbreviations and plausible screenplay equivalents.
ALIASES={
 'rwd':['rear wheel drive'],'awd':['all wheel drive'],'fwd':['front wheel drive'],
 'stock':['from the factory','stock'],'8 speed auto':['eight speed automatic'],'6 speed manual':['six speed','manual'],
 'custom twin turbo':['custom twin turbo','twin turbo'],'2 g25 550':['two garrett','g25 550'],
 'direct port injection':['both direct','direct'],'auxiliary fuel control':['separate fuel controller','fuel controller'],
 'port injection':['port injectors','port injection'],'forged pistons rods':['forged pistons'],
 'factory avs':['adaptive suspension','adaptive variable suspension'],'comfort sport':['more to work with','comfortable ride'],
 'traction':['serious traction','traction'],'original badges':['original f sport badges','original badges','badges'],
 'stock look exhaust':['factory looking exhaust','exhaust'],'would you build this':['would you build'],
}
def title_anchor(title,words,start,end,index,num):
    text=' '.join(tokens(title))
    for candidate in [title,*ALIASES.get(text,())]:
        found=anchor(candidate,words)
        if found is not None:return found
    # A figure, a model name, or a non-generic content word can anchor technical callouts.
    tt=tokens(title)
    candidates=[v for v in tt if any(c.isdigit() for c in v)] + [v for v in tt if v not in ('stock','build','custom','hp','whp','new','the','a','two','vs','of','s','hp','and') and len(v)>=3]
    for term in candidates:
        found=anchor(term,words)
        if found is not None:return found
    return start+round((end-start)*index/max(num,1))

def _title_style(label, scene_id, index):
    if re.search('TURBO|MANIFOLDS|EXHAUST|TRACTION|WOULD|PISTONS|BODYWORK|^RWD$|[0-9]-SPEED AUTO|TORQUE MANAGEMENT',label):
        return 'C'
    if any(c.isdigit() for c in label) or re.search('INJECTION|CONTROL|CALIBRATION|WHEELS|COMFORT|INTERCOOLER',label):
        return 'B'
    return 'C' if (index+scene_id)%3 else 'B'


def _brief_titles(scene,words,a,b):
    original=list(scene['titles']);paired=None
    if 'CUSTOM BUILD' in [s.strip().upper() for s in original] and len(original)>1:
        original=[s for s in original if s.strip().upper()!='CUSTOM BUILD'];paired='CUSTOM BUILD'
    phrases=[]
    for title in original:
        for phrase in (p.strip() for p in title.split("→") if p.strip()):
            # A sentence-length callout cannot stay large in two mobile lines.
            # Use consecutive spoken beats and retain every word of the brief.
            if len(phrase)<=40 or paired:
                phrases.append(phrase)
                continue
            line=[]
            for word in phrase.split():
                if line and len(" ".join([*line,word]))>30:
                    phrases.append(" ".join(line))
                    line=[]
                line.append(word)
            if line:phrases.append(" ".join(line))
    starts=[]
    for i,s in enumerate(phrases):
        t=title_anchor(s,words,a,b,i,len(phrases))
        t=min(b-5,max(a,t-1))
        starts.append((t,i,s))
    starts.sort()
    # If two paraphrases map to the same word, preserve both within this spoken segment.
    for j in range(1,len(starts)):
        if starts[j][0]-starts[j-1][0]<9:
            t,i,s=starts[j];nxt=next((x[0] for x in starts[j+1:] if x[0]>t+12),b)
            t=min(nxt-4,max(t+8,round((starts[j-1][0]+nxt)/2)))
            starts[j]=(t,i,s)
    out=[]
    for j,(t,i,s) in enumerate(starts):
        end=starts[j+1][0] if j+1<len(starts) else b
        if end-t<3:continue
        # An isolated label has time to read, then returns visual attention to the subject.
        if not paired and len(phrases)==1 and '?' not in s:
            end=min(end,t+max(75,min(117,42+len(s)*3)))
        style=_title_style(s,scene['id'],j)
        if paired:style=('C' if 'disguis' in scene['narration'].lower() else 'B')
        metal=bool(paired or re.search(r'\b\d+[+]?(?: HP STOCK| LB-FT)\b',s))
        out.append(dict(start=t,end=end,label=s,style=style,qualifier=paired,metal=metal))
    return out


# When no director is connected, only lift concrete claims actually spoken in the brief.
_TECHNICAL_PHRASES = re.compile(
    r"\b(?:[\d,.]+(?:[- ](?:liter|cylinder)|\s*(?:hp|whp|horsepower|lb[- ]ft|mph|psi|rpm))"
    r"|(?:all|rear|front)[- ]wheel drive|(?:twin[- ]|single[- ])?turbocharg(?:ed|er)"
    r"|(?:engine|transmission) swap|(?:forged|stock) pistons?|(?:adaptive|air) suspension"
    r"|(?:high[- ]flow |cold[- ]air )?intake(?: temperatures?)?|(?:fuel|cooling|exhaust) system"
    r"|(?:grippier|performance|winter|summer) tires|(?:turbo|supercharger) (?:spool|sound|whine)"
    r"|(?:pro(?:fessionally)? tune[d]?|intercooler|supercharger|horsepower|torque vectoring)"
    r"|(?:four|six|eight|[468])[- ](?:speed|cylinder)|V(?:6|8|10|12) rumble)\b", re.I)
_NAMED_PHRASES = re.compile(
    r'["“]([^"”\n]{3,32})["”]|\b(?:[A-Z]{2,}\d*[A-Z]*|[A-Z]+\d+[A-Za-z0-9.-]*)'
    r'(?:[- ](?:[A-Z]{2,}|\d+[A-Za-z]+))?\b')


def _fallback_headlines(narration):
    # A longer named phrase carries more information than an isolated part name.
    for sentence in re.split(r'(?<=[.!?])\s+', narration):
        choices = list(_TECHNICAL_PHRASES.finditer(sentence)) or list(_NAMED_PHRASES.finditer(sentence))
        if choices:
            choice = max(choices, key=lambda match: len(match[0].split())*12 + len(match[0]))
            phrase = choice[0].strip('"“”')
            # Rather than turn a negated or hypothetical technical claim into a direct claim,
            # leave a sentence with scoped negation to the captions or a directed headline.
            clause = re.split(r'[,;:]', sentence[:choice.start()])[-1]
            if not re.search(r"\b(?:no|not|never|without|instead of|n['’]t)\b|n['’]t\b",clause,re.I):
                yield {'anchor': phrase, 'label': phrase.upper()}


def _reading_frames(label):
    # The renderer reveals the full title within 10 frames. Allow a full-text hold
    # of at least 0.8 s, longer for dense technical labels.
    return 10 + max(24, min(55, round(1.25*len(label.strip()))))


def plan_titles(scene, words, a, b):
    if scene.get('headline_mode') == 'off' or titles_disabled((scene.get('raw') or {}).get('titles', '')):
        return []
    editor_beats = scene.get('headline_beats')
    directed = (scene.get('director') or {}).get('headline_beats')
    beats = editor_beats if editor_beats is not None else directed
    automatic = beats is None
    if automatic:
        # Leave the introductory brand lockup clear when the brief calls for it.
        if scene['id']==1 and not scene.get('titles') and re.search(r'车标|标识|emblem|logo',scene.get('visual',''),re.I):
            return []
        beats = list(_fallback_headlines(scene['narration']))
    candidates = []
    for beat in beats:
        if not isinstance(beat,dict):
            continue
        phrase, label = beat.get('anchor'), beat.get('label')
        if not isinstance(phrase,str) or not isinstance(label,str) or not label.strip():
            continue
        start = anchor(phrase,words)
        if start is None or not a <= start < b:
            if editor_beats is not None:
                raise ValueError(f"第 {scene['id']} 行花字未匹配到口播词：{phrase}")
            continue
        candidates.append((start,label.strip(),phrase))
    keys = {' '.join(tokens(label)) for _,label,_ in candidates} if not automatic else set()
    remaining = [label for label in scene.get('titles',[]) if ' '.join(tokens(label)) not in keys]
    base = _brief_titles({**scene,'titles':remaining},words,a,b)
    if not candidates:
        return base
    base_keys = {' '.join(tokens(t['label'])) for t in base}
    accepted = list(base)
    auto_count = 0
    for start, label, phrase in sorted(candidates,key=lambda item:item[0]):
        key = ' '.join(tokens(label))
        if key in base_keys:
            continue
        # Auto fallback stays sparse; adjacent concepts can continue in normal captions.
        if automatic and (auto_count >= max(1,(b-a)//145) or
                          any(abs(t['start']-start)<75 for t in accepted)):
            continue
        minimum = _reading_frames(label)
        before = max((t for t in accepted if t['start']<=start), key=lambda t:t['start'],default=None)
        after = min((t['start'] for t in accepted if t['start']>start),default=b)
        if after-start<minimum or (before and start-before['start']<_reading_frames(before['label'])):
            continue
        if before and before['end']>start:
            before['end']=start
        end=min(after,start+max(57,minimum+25))
        accepted.append(dict(start=start,end=end,label=label,style=_title_style(label,scene['id'],len(accepted)),
                             qualifier=None,metal=False,anchor=phrase))
        base_keys.add(key)
        if automatic:
            auto_count+=1
    return sorted(accepted,key=lambda t:t['start'])

def launch_headlines(slots,timed,scene,scene_end):
    if scene.get('headline_mode')=='off' or titles_disabled((scene.get('raw') or {}).get('titles','')):
        return slots
    launch=next(((start,timed[i+1][0] if i+1<len(timed) else scene_end)
                 for i,(start,_,cue) in enumerate(timed) if is_launch(cue)),None)
    if launch is None:
        return slots
    start,end=launch
    placeholders={'illustration','simulation','demo'}
    overlapping=[t for t in slots if t['start']<end and t['end']>start]
    authored={s.strip().casefold() for s in scene.get('titles',())}
    authored.update(str(beat.get('label','')).strip().casefold()
                    for beat in (scene.get('headline_beats') or ()) if isinstance(beat,dict))
    meaningful=[title for title in overlapping if title['label'].strip().casefold() in authored-placeholders]
    if meaningful:
        return [title for title in slots if title not in overlapping or title in meaningful]
    retained=[title for title in slots if title not in overlapping]
    if end-start>=_reading_frames('FAILED LAUNCH'):
        retained.append(dict(start=start,end=end,label='FAILED LAUNCH',style='C',qualifier=None,metal=False))
    return sorted(retained,key=lambda title:title['start'])


def titles_for_cues(slots,timed,scene_end):
    burned={text.strip().casefold() for _,_,cue in timed for text in cue.get('burned_labels',[])}
    if burned:
        slots=[t for t in slots if t['label'].strip().casefold() not in burned]
    for j,(st,_,cue) in enumerate(timed):
        if cue.get('kind')=='full' and cue.get('burned_labels'):
            # A separately labelled insert starts its own claim (e.g. a closed
            # course after stock acceleration figures). End the preceding title on the cut.
            for title in slots:
                if title['start']<st<title['end']:
                    title['end']=st
        if cue.get('subject')=='parameter_badge':
            end=timed[j+1][0] if j+1<len(timed) else scene_end
            text={s.strip().casefold() for s in cue.get('badge_copy',[])}
            slots=[t for t in slots if not (st<=t['start']<end and t['label'].strip().casefold() in text)]
        if cue.get('subject')=='dyno_measurement':
            # Numbers and pressure are typeset in the graphic. During its hold,
            # don't add a second headline, including generic director/fallback
            # terms such as DYNOJET. The separate per-word narrator captions stay.
            end=timed[j+1][0] if j+1<len(timed) else scene_end
            slots=[t for t in slots if not st<=t['start']<end]
            for title in slots:
                if title['start']<st<title['end']:title['end']=st
    # Hold the last technical headline over its follow-up diagram in this scene.
    if slots and timed:
        cut, _, final = timed[-1]
        last = slots[-1]
        if (final.get('motion_role') == 'diagram' and final.get('kind') == 'stage'
                and not final.get('burned_labels') and cut <= last['end'] + 3
                and last['end'] < scene_end and last['start'] < cut):
            last['end'] = scene_end
    # A named part may be replaced by a different part within the same sentence.
    # End only the specified outgoing labels, after every automatic hold rule.
    # Leave normal word captions and the new part's titles untouched.
    for j,(cut,_,cue) in enumerate(timed):
        phrases=[tokens(t) for t in cue.get('end_previous_title_terms',()) if t]
        if not phrases:
            continue
        end=timed[j+1][0] if j+1<len(timed) else scene_end
        kept=[]
        for title in slots:
            words=tokens(title['label'])
            matches=any(p and any(words[i:i+len(p)]==p for i in range(len(words)-len(p)+1)) for p in phrases)
            if matches and title['start']<end and title['end']>cut:
                if title['start']>=cut:
                    continue
                title={**title,'end':cut}
            kept.append(title)
        slots=kept
    return slots


def fit_full(path,a,b,folder):
    # Preserve continuous footage even when the original take is shorter than the delivered voice-over.
    nv=b-a;n=duration_frames(path)
    if n>=nv:return path
    st=path.stat();key=hashlib.sha256(f'{path.name}|{st.st_size}|{st.st_mtime_ns}|{nv}'.encode()).hexdigest()[:12]
    p=folder/f'full_{key}.mp4'
    if not p.exists():
        tmp=p.with_suffix('.part.mp4')
        filt=f'setpts={nv/max(1,n-1):.8f}*PTS,fps=30,tpad=stop_mode=clone:stop_duration=0.10'
        subprocess.run([media_tool('ffmpeg'),'-v','error','-y','-i',str(path),'-an','-vf',filt,'-frames:v',str(nv),'-c:v','libx264','-preset','veryfast','-crf','17','-pix_fmt','yuv420p',str(tmp)],check=True)
        os.replace(tmp,p)
    return p

def stage_geometry(path,canvas,title_reserved,enter,index,first):
    W,H=canvas
    start_y=max(ACTION[1],title_reserved or ACTION[1])
    s=min(ACTION_CENTERED_WIDTH/W,(838-start_y)/H)
    w=W*s;h=H*s;x=(1080-w)/2
    y=838-h if title_reserved else (start_y+838-h)/2
    rect=[x,y,w,h]
    if not enter:return {'rect':rect}
    def pose(scale,dx,dy):
        ww=w*scale;hh=h*scale;yy=min(842-hh,max(ACTION[1],y+(h-hh)/2+dy))
        return [x+(w-ww)/2+dx,yy,ww,hh]
    if first:
        return {'rect_keyframes':{0:pose(.95,-1060,-60),3:pose(.982,-308,-20),6:pose(1.018,18,0),9:rect}}
    sign=1 if index%2 else -1
    if index%3==0:
        return {'rect_keyframes':{0:pose(.90,0,16),3:pose(1.013,0,-4),6:rect}}
    return {'rect_keyframes':{0:pose(.96,sign*122,10),3:pose(1.008,-sign*5,0),6:rect}}

def brand_entrance(rect, frames):
    x,y,w,h=rect
    poses={0:[-w-5,y,w,h],3:[x-.29*w,y,w,h],6:[x+9,y,w,h],9:rect}
    if frames<=9:
        return {'rect':rect}
    return {'rect_keyframes':poses}


def title_placements(title, metadata, zones):
    """Keep a running reveal intact if a brand lockup changes the available space."""
    start,end=title['start'],title['end']
    width,height=metadata['width'],metadata['height']
    default=[(1080-width)/2,TEXT[1]+4,width,height]
    cuts={start,end}
    for a,b,_ in zones:
        if a<end and b>start:
            cuts.update((max(start,a),min(end,b)))
    boundaries=sorted(cuts)
    for left,right in zip(boundaries,boundaries[1:]):
        box=next((rect for a,b,rect in zones if a<=left<b),None)
        rect=default
        if box:
            x,y,w,h=box
            scale=min(1,w/width,h/height)
            rect=[x+(w-width*scale)/2,y+(h-height*scale)/2,width*scale,height*scale]
        yield left,right,rect


def resolve_vehicle_shots(rows, scenes, asset_dir):
    """Select a whole-car photograph before the held shots are timed or deduplicated."""
    base_views={}
    sources={}
    for scene in scenes:
        for i,cue in enumerate(rows[scene['id']]['cues']):
            identity=car_key(cue,include_kept=True)
            if not identity:
                continue
            directed=explicit_view(cue.get('description',''))
            if not directed and i==0:
                directed=explicit_view(first_setup(scene))
            view=cue.get('view') or directed or base_views.get(identity,DEFAULT_VIEW)
            if view not in VIEW_FILES:
                continue
            explicit=cue.get('vehicle') or (cue.get('brand') or {}).get('vehicle')
            cue['view']=view
            key=(identity,view)
            if explicit or key not in sources:
                source=canonical_profile(cue,asset_dir/cue['path'],asset_dir,scene)
                if source:
                    sources[key]=source
                elif explicit:
                    continue
            if key in sources:
                cue['vehicle']=str(sources[key].resolve())
                cue['_whole_car_ready']=True
                base_views.setdefault(identity,view)


def assemble(script,words,narration,index_path,output,*,presentation=None):
    output=Path(output).resolve();asset_dir=Path(index_path).resolve().parent
    manifest=json.loads(Path(index_path).read_text(encoding='utf-8-sig'));rows={int(s['row']):s for s in manifest['scenes']}
    if presentation and presentation.get('vehicle'):
        first_cue=rows[script['scenes'][0]['id']]['cues'][0]
        if presentation.get('opening_mode')=='detail' and first_cue.get('kind','stage')=='stage':
            first_cue.update(path=str(presentation['vehicle']),view='detail',mobile_ready=True,keep_cut=True)
        elif first_cue.get('kind','stage')=='stage' and first_cue.get('view') not in ('detail','cutaway','full','spec'):
            old_vehicle=first_cue.get('vehicle') or (first_cue.get('brand') or {}).get('vehicle') or first_cue['path']
            old_emblem=(first_cue.get('brand') or {}).get('emblem')
            for row in rows.values():
                for cue in row['cues']:
                    brand=cue.get('brand') or {}
                    if cue is first_cue or cue.get('vehicle',brand.get('vehicle'))==old_vehicle:
                        cue['vehicle']=str(presentation['vehicle'])
                        cue['allow_rectangular_vehicle']=True
                        if brand:
                            brand['vehicle']=cue['vehicle']
                    if presentation.get('emblem') and (cue is first_cue or (old_emblem and brand.get('emblem')==old_emblem)):
                        cue['brand']={**brand,'emblem':str(presentation['emblem']),
                                      'vehicle':cue.get('vehicle') or brand.get('vehicle') or cue['path']}
    outdir=output.parent;cache=outdir/'媒体'/'动效';cache.mkdir(parents=True,exist_ok=True)
    words_by={s['id']:[w for w in words if int(w['scene'])==s['id']] for s in script['scenes']}
    doc=script['scenes'];border=[0]+[round(words_by[s['id']][0]['start']*30) for s in doc[1:]]+[max(duration_frames(narration),round(words[-1]['end']*30))+15]
    overlays=[];scenes=[];title_slots=[];full_ranges=[];location_ranges=[];ambience=[];sound=[];idx=0
    resolve_vehicle_shots(rows,doc,asset_dir)
    account=(presentation or {}).get('account_preset')
    red=account=='torqlyncars'
    timelines=[]
    for i,sc in enumerate(doc):
        timed=timed_cues(rows[sc['id']]['cues'],words_by[sc['id']],*border[i:i+2],anchor)
        if red:
            if launch_simulation(sc):
                for _,_,cue in timed:
                    if cue.get('kind')=='full':
                        cue['launch_simulation']=True
            timed=trim_visual_flashes(timed,border[i+1])
        timelines.append(timed)
    slots_by_scene = {}
    from torqlyn_opening import power_hook,badge as hook_badge,rect as hook_rect,badge_start
    hook=power_hook(doc[0],account)
    hook_at=None
    for i, sc in enumerate(doc):
        slots = plan_titles(sc, words_by[sc['id']], *border[i:i+2])
        if i==0 and hook:
            # The previous red-account episode holds the first performance badge above the vehicle.
            slots=[]
            first=timelines[0][0][2];first['torqlyn_power_hook']=True
            hook_at=badge_start(first,words_by[sc['id']],border[0],value=hook)
            hook_roof=None
            first_path=asset_dir/first['path']
            vehicle=canonical_profile(first,first_path,asset_dir,sc)
            if vehicle:
                from brand_layout import trim_vehicle,brand_stack
                emblem=(first.get('brand') or {}).get('emblem')
                badge_image=None
                if emblem and (asset_dir/emblem).is_file():
                    with Image.open(asset_dir/emblem) as image:
                        badge_image=image.convert('RGBA')
                img,xy,*_=brand_stack(trim_vehicle(vehicle),badge_image,max_car_width=846)
                hook_roof=xy[1]+img.getchannel('A').getbbox()[1]
            if hook_at<border[1]:
                overlays.append(dict(track=6,start_frame=hook_at,end_frame=border[1],path=str(hook_badge(hook,cache)),
                                     rect=list(hook_rect(hook_roof)),custom_title=True,caption='片头成绩 · '+hook+' WHP'))
        if i==len(doc)-1 and slots and slots[-1]['label'].rstrip().endswith(('?','？')):
            if re.search(r'定格|结尾|片尾|最终|hold|freeze',sc.get('visual',''),re.I):
                slots[-1]['end']=border[-1]
        timed=timelines[i]
        slots=titles_for_cues(slots,timed,border[i+1])
        if red:
            slots=launch_headlines(slots,timed,sc,border[i+1])
        slots_by_scene[sc['id']] = slots
        title_slots.extend(slots)
    # Give one results card a full-width reflection. Later repetitions of the figure stay still.
    sweep_candidates=[t for t in title_slots if t['metal'] and t['end']-t['start']>=30]
    highlight=next((t for t in sweep_candidates if t['qualifier']),next(iter(sweep_candidates),None))
    def render_title(t):
        return title_movie(cache,t['label'],t['style'],t['end']-t['start'],t['qualifier'],t['metal'],sweep=t is highlight,
                           font_path=presentation.get('title_font_path') if presentation else None,
                           font_size=presentation['title_size'] if presentation and not presentation['series_title'] else None)
    # Deduping identical requests also prevents concurrent writes to the same cache file.
    def title_key(t):
        return (t['label'],t['style'],t['end']-t['start'],t['qualifier'],t['metal'],t is highlight)
    unique={title_key(t):t for t in title_slots}
    with ThreadPoolExecutor(max_workers=3) as pool:
        rendered=dict(zip(unique,pool.map(render_title,unique.values())))
    intro_stop=opening_end(timelines,border[-1])
    first_cue=timelines[0][0][2]
    first_path=asset_dir/first_cue['path']
    if intro_stop:
        badge_until=(hook_at if hook_at is not None else
                     min((t['start'] for t in title_slots if t['start']<intro_stop),default=intro_stop))
        intro=opening_assets(first_cue,first_path,asset_dir,cache,doc[0],frames=intro_stop,badge_until=badge_until)
        if intro:
            intro_path,intro_rect=intro
            overlays.append(dict(track=4,start_frame=0,end_frame=intro_stop,rect=intro_rect,
                                 path=str(intro_path),caption='开场 · 完整主车',motion_role='opening',
                                 approved_placement=bool(hook)))
            landed=min(8,intro_stop-1)
            sound.extend([dict(frame=landed,kind='sweep',gain_db=-11),dict(frame=landed,kind='hit',gain_db=-25)])
        else:
            intro_stop=0
    brand_title_zones=[]
    last_tiered_row=-4
    for i,sc in enumerate(doc):
        a,b=border[i:i+2]
        sw=words_by[sc['id']]
        art=rows[sc['id']]['cues']
        slots=slots_by_scene[sc['id']]
        timed=timelines[i]
        allow_tiered=i-last_tiered_row>=3 or any(c.get('layout')=='tiered' for c in art)
        reserve_all=max((TEXT[1]+4+rendered[title_key(t)][1]['height']+8 for t in slots),default=ACTION[1])
        special=(render_technical_hold(sc,art,asset_dir,cache,a,b,sw,reserve_all,allow_tiered)
                 if a>=intro_stop and all(c.get('kind')=='stage' and not c.get('keep_cut') for c in art) else None)
        if special:
            source,rect,compact,actions=special
            protected=any(c.get('flow') or c.get('parts_flow') or c.get('callouts') or c.get('technical_hold',{}).get('mode') in ('pressure','avs','cutaway') for c in art)
            role='diagram' if protected or picture_role(sc['visual']+' '+' '.join(c['path'] for c in art))=='diagram' else 'group'
            overlays.append(dict(track=4,start_frame=a,end_frame=b,path=str(source),rect=rect,motion_role=role,
                                 caption=f"{sc['id']:02d} · {sw[0]['word']}"))
            scenes.append(dict(start_frame=a,end_frame=b,visual=sc['visual'],fullscreen=False,parts_inset=compact))
            sound.extend(actions)
            if compact:
                last_tiered_row=i
            continue
        groups=plan_parts_layouts(sc,art,asset_dir,allow_tiered=allow_tiered)
        for j,(st,ordr,cue) in enumerate(timed):
            ed=timed[j+1][0] if j+1<len(timed) else b
            if ed<=st:continue
            if st<intro_stop:
                scenes.append(dict(start_frame=st,end_frame=ed,visual=sc['visual'],fullscreen=False))
                continue
            idx+=1;path=asset_dir/cue['path']
            if not path.is_file():raise FileNotFoundError(path)
            identifier=path.stem;full=cue['kind']=='full'
            inset=(bool(re.search('下方固定|缩为|角落|画中画|inset',sc['visual'],re.I)) if full else False)
            shot=dict(start_frame=st,end_frame=ed,visual=sc['visual'],fullscreen=full,presenter_inset=inset)
            if full and red and is_launch(cue):
                shot['caption_y_offset']=550
                labels={label.strip().casefold() for label in cue.get('burned_labels',())}
                if not labels.intersection({'simulation','illustration'}):
                    overlays.append(dict(track=7,start_frame=st,end_frame=ed,rect=[816,45,190,38],
                                         path=str(simulation_marker(cache)),caption='示意标识 · SIMULATION'))
            if full and cue.get('motion_role')=='car' and any(
                label.strip().casefold()=='closed course' for label in cue.get('burned_labels',[])
            ):
                shot['caption_y_offset']=-140
            scenes.append(shot)
            base={'track':2 if full else 4,'start_frame':st,'end_frame':ed,'caption':f"{sc['id']:02d} · {cue['anchor']}"}
            if full:
                source=path if cue.get('subject')=='parameter_badge' else fit_full(path,st,ed,cache)
                base.update(rect=[0,0,1080,1920],path=str(source));full_ranges.append((st,ed))
                if cue.get('ambient_path'):
                    ambient=(asset_dir/cue['ambient_path']).resolve(strict=True)
                    ambience.append(dict(frame=st,track=15,path=str(ambient),duration_frames=min(ed-st,duration_frames(ambient)),gain_db=float(cue.get('ambient_gain_db',-20)),fade_frames=min(12,(ed-st)//3),caption='实景环境声'))
                elif re.search('通勤|停车|取餐|餐馆|parking|car park|dinner|restaurant|commut',sc['visual']+' '+sc['narration'],re.I):
                    spoken = ' '.join(w.get('spoken', w['word']) for w in sw if st <= round(w['start'] * 30) < ed)
                    shot_text = f"{cue['anchor']} {identifier} {spoken}"
                    if len(timed) == 1:
                        shot_text += ' ' + sc['visual']
                    dinner = bool(re.search('取餐|餐馆|dinner|restaurant', shot_text, re.I))
                    location_ranges.append((st, ed, dinner))
            elif st==0 and presentation and presentation.get('opening_mode')=='detail' and presentation.get('vehicle'):
                from PIL import Image
                from workbench_layers import detail_rect
                source=Path(presentation['vehicle'])
                with Image.open(source) as subject:
                    rect=detail_rect(subject.size,presentation['first_has_title'])
                base.update(rect=rect,path=str(source),motion_role='part',approved_placement=True)
            else:
                # Timed labels reserve only the necessary vertical space; previous scenes can share the same asset anchor.
                relevant=[t for t in slots if t['start']<ed and t['end']>st]
                reserve=max((TEXT[1]+4+rendered[title_key(t)][1]['height']+8 for t in relevant),default=0)
                sizes=[(rendered[title_key(t)][1]['width'],rendered[title_key(t)][1]['height']) for t in relevant]
                brand=prepare_brand(path,cue,asset_dir,cache,sc,opening=st==0,closing=i==len(doc)-1,
                                    has_title=max(sizes,default=False))
                if brand:
                    source,rect,title_box=brand
                    placement=brand_entrance(rect,ed-st) if st==0 else {'rect':rect}
                    base.update(placement,path=str(source),motion_role='ending' if i==len(doc)-1 else 'opening' if st==0 else 'car')
                    if title_box:
                        brand_title_zones.append((st,ed,title_box))
                elif cue.get('_whole_car_ready'):
                    source,rect=vehicle_still(cue['vehicle'],cache,reserve or ACTION[1])
                    base.update(rect=rect,path=str(source),motion_role='car')
                elif ordr in groups:
                    source,rect,compact=render_parts_layout(groups[ordr],cache,ed-st,reserve or ACTION[1])
                    base.update(rect=rect,path=str(source),motion_role='diagram' if cue.get('parts_flow') else 'group')
                    if compact:
                        scenes[-1]['parts_inset']=True
                        last_tiered_row=i
                else:
                    source=mobile_stage(path,cue,cache,ed-st)
                    base['motion_role']='diagram' if cue.get('flow') or cue.get('callouts') else picture_role(str(cue.get('description',''))+' '+path.stem+' '+cue.get('anchor',''))
                    canvas = [920,420] if source!=path else manifest.get('canvas',[920,420])
                    enter=not cue.get('fixed_stage') and path.suffix.lower() not in ('.mov','.mp4','.mkv')
                    base.update(stage_geometry(source,canvas,reserve,enter,idx,st==0),path=str(source))
                    if cue.get('fixed_stage') and cue.get('subject')=='dyno_measurement':
                        # Register the entire 920x420 canvas identically across all
                        # reveal states. Downstream motion/spacing must keep it;
                        # fitting each PNG to its visible alpha makes the result jump.
                        base['approved_placement']=True
                    if 'rect_keyframes' in base:base['rect_keyframes']={k:v for k,v in base['rect_keyframes'].items() if k<ed-st}
            if not full and cue.get('motion_role') in ('car','part','group','diagram'):
                base['motion_role']=cue['motion_role']
            prior=overlays[-1] if overlays else None
            if (prior and prior['end_frame']==st and prior['track']==base['track']==4 and
                prior['path']==base['path'] and Path(base['path']).suffix.lower()=='.png' and
                'rect' in base and prior.get('rect')==base['rect'] and not cue.get('keep_cut')):
                prior['end_frame']=ed
                continue
            overlays.append(base)
            if 'rect_keyframes' in base:
                landed=min(ed-1,st+max(base['rect_keyframes']))
                sound.append(dict(frame=landed,kind='sweep' if st==0 else 'short',gain_db=-12))
                if st==0:
                    sound.append(dict(frame=landed,kind='hit',gain_db=-24))
    for t in title_slots:
        path,m=rendered[title_key(t)]
        for start,end,rect in title_placements(t,m,brand_title_zones):
            overlays.append({'track':6,'start_frame':start,'end_frame':end,'source_in':start-t['start'],
                             'path':str(path),'rect':rect,'title_lane':any(lo<=start<hi for lo,hi,_ in brand_title_zones),'caption':f"{t['style']} · "+t['label']})
        if t is highlight:
            sound.append(dict(frame=t['start']+m['fully_visible_frame'],kind='hit',gain_db=-24))
    seed=episode_seed(presentation,outdir)
    typing=make_typing_track([(t['start'],rendered[title_key(t)][1]) for t in title_slots],
                             narration,border[-1],outdir/'媒体'/'花字声音',fresh_seed=seed)
    if typing:
        sound.append(dict(frame=0,track=16,path=str(typing),duration_frames=border[-1],
                          gain_db=0,fade_frames=0,caption='机械打字机 · 跟随花字'))
    if seed is not None and not red:
        music=music_track(outdir/'媒体'/'配乐',border[-1],narration,seed)
        sound.append(dict(frame=0,track=13,path=str(music),duration_frames=border[-1],
                          gain_db=-6,fade_frames=0,caption='原创轻配乐'))
    locations=create_location_clips(outdir/'媒体'/'气氛音轨',border[-1],location_ranges,narration=narration,seed=seed)
    for start, end, path in locations:
        ambience.append(dict(frame=start, track=15, path=str(path), duration_frames=end-start,
                             gain_db=0, fade_frames=0, caption='实景环境拟音'))
    build_timeline(output,narration,words,scenes,overlays=overlays,sfx=sound+ambience,duration_frames=border[-1],presentation=presentation)
    pictures=[(o['start_frame'],o['end_frame'],o['caption']) for o in overlays if o['track'] in (2,4)]
    summary={'frames':border[-1],'shots':len(pictures),'picture':pictures,'total_words':len(words),'titles':title_slots,'full':full_ranges,'scenes':list(zip([s['id'] for s in doc],border,border[1:]))}
    (outdir/'work'/'edit.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2), encoding='utf-8')
    return summary
