"""Motion and label conventions for red-account automotive explanations."""
import re


def launch_simulation(scene):
    visual=scene.get('visual','')
    launch=re.search(r'起步|起步打滑|launch',visual,re.I)
    failure=re.search(r'打滑|空转|起步失败|驶不动|車輪空轉|車輪打滑|wheelspin|wheels? spin|loss of grip|fail(?:ed|s)?(?: to launch)?|barely (?:pulls|moves)',visual,re.I)
    simulated=re.search(r'示意|模拟|模擬|动效|動效|illustrat|simulat|unnumbered gauge|无数值指针',visual,re.I)
    return bool(launch and failure and simulated)


def is_launch(cue):
    return bool(cue.get('launch_simulation') or cue.get('subject')=='launch_simulation')


def trim_visual_flashes(timed, end, *, min_frames=24):
    """Keep the neighbor's picture when an incidental asset cannot be read."""
    retained=[]
    for j,(start,order,cue) in enumerate(timed):
        next_item=timed[j+1] if j+1<len(timed) else None
        stop=next_item[0] if next_item else end
        if stop-start >= min_frames or is_launch(cue):
            retained.append((start,order,cue))
            continue
        desc=cue.get('description','')+' '+cue.get('anchor','')
        adjacent_launch=next_item and is_launch(next_item[2]) or retained and is_launch(retained[-1][2])
        flash=bool(adjacent_launch and re.search(r'clutch|离合|離合|launch|起步|if it slips',desc,re.I))
        authored=(cue.get('exact_reveal_word') or cue.get('brand') or cue.get('fixed_stage')
                  or cue.get('motion_role')=='diagram' or cue.get('kind')=='full'
                  or cue.get('keep_cut'))
        timed_successor = next_item and next_item[2].get('exact_reveal_word')
        if (not flash and authored) or (not retained and (next_item is None or timed_successor)):
            retained.append((start,order,cue))
    if retained and retained[0][0] != timed[0][0]:
        _,order,cue=retained[0]
        retained[0]=(timed[0][0],order,cue)
    return retained


def simulation_marker(cache):
    """Small standalone provenance marker, separate from a readable headline."""
    from pathlib import Path
    from PIL import Image, ImageDraw, ImageFont

    path=Path(cache)/'red-simulation-marker.png'
    if not path.is_file():
        image=Image.new('RGBA',(190,38))
        draw=ImageDraw.Draw(image)
        draw.rounded_rectangle((0,0,189,37),radius=6,fill=(23,26,30,238))
        font=ImageFont.truetype(str(Path(__file__).resolve().parent/'assets/template/RobotoCondensed-Black.ttf'),24)
        draw.text((95,19),'SIMULATION',font=font,fill=(248,236,222,255),anchor='mm')
        image.save(path)
    return path
