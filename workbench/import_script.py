"""Read a production table from Word, an Excel workbook or a UTF-8 CSV."""
import argparse
import csv
import json
import posixpath
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
S = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
CHINESE = re.compile(r'[\u3400-\u9fff]')
HEADINGS = {
    'headline_beats': ('headlinebeats', '花字锚点'),
    'time': ('时间', '时段', 'time', 'duration'),
    'narration': ('英文口播', '口播', '英文台词', 'narration', 'voiceover'),
    'visual': ('主画面', '画面', 'visual', 'shot'),
    'titles': ('英文花字', '花字', 'titles', 'displaytext'),
    'sfx': ('音效', 'sfx', 'sound'),
}


def text_of_paragraph(node):
    return ''.join((e.text or '') if e.tag == W+'t' else
                   ('\n' if e.tag in {W+'br', W+'cr'} else '\t')
                   for e in node.iter() if e.tag in {W+'t', W+'br', W+'cr', W+'tab'})


def word_tables(path):
    with zipfile.ZipFile(path) as archive:
        main = ET.fromstring(archive.read('word/document.xml')).find(W+'body')
    notes = [text_of_paragraph(p).strip() for p in main.findall(W+'p')]
    tables = []
    for table in main.iter(W+'tbl'):
        rows = []
        for row in table.findall(W+'tr'):
            rows.append(['\n'.join(text_of_paragraph(p) for p in cell.findall(W+'p'))
                         for cell in row.findall(W+'tc')])
        tables.append(rows)
    return notes, tables


def excel_tables(path):
    with zipfile.ZipFile(path) as archive:
        strings = []
        if 'xl/sharedStrings.xml' in archive.namelist():
            for item in ET.fromstring(archive.read('xl/sharedStrings.xml')).findall(S+'si'):
                strings.append(''.join(e.text or '' for e in item.iter(S+'t')))
        rels = ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
        files = {e.get('Id'): posixpath.normpath(posixpath.join('xl', e.get('Target'))).lstrip('/') for e in rels}
        workbook = ET.fromstring(archive.read('xl/workbook.xml'))
        tables = []
        for sheet in workbook.iter(S+'sheet'):
            grid = ET.fromstring(archive.read(files[sheet.get(R+'id')]))
            data = []
            for row in grid.iter(S+'row'):
                line = []
                for cell in row.findall(S+'c'):
                    ref = re.match(r'[A-Z]+', cell.get('r', ''))
                    col = 0
                    if ref:
                        for letter in ref[0]:
                            col = col * 26 + ord(letter) - 64
                    else:
                        col = len(line) + 1
                    text = cell.findtext(S+'v', '')
                    if cell.get('t') == 's':
                        text = strings[int(text)]
                    elif cell.get('t') == 'inlineStr':
                        text = ''.join(v.text or '' for v in cell.iter(S+'t'))
                    line.extend([''] * max(0, col - len(line)))
                    line[col-1] = text
                data.append(line)
            tables.append(data)
    return [], tables


def english(cell):
    segments = []
    cell = re.split(r'\n\s*\n', cell.strip(), maxsplit=1)[0]
    for line in cell.splitlines():
        if not line.strip():
            continue
        chinese = CHINESE.search(line)
        if chinese:
            if segments:
                break
            head = line[:chinese.start()].strip().rstrip('／/（(').strip()
            if head and re.search('[A-Za-z]', head):
                segments.append(head)
            break
        segments.append(line.strip())
    return ' '.join(' '.join(segments).split())


def titles_in(cell):
    # A cell may alternate English, Chinese gloss, English, Chinese gloss.
    # End the current label at a gloss, without discarding later English labels.
    # Continuation lines with no empty paragraph or translation retain the
    # historical single-label behavior.
    titles,lines=[],[]
    def flush():
        if lines:
            titles.extend(s.strip() for s in re.split(r'\s+/\s+', ' '.join(lines)) if s.strip())
            lines.clear()
    for clause in re.split(r'[；;]',cell.strip()):
        for line in clause.splitlines():
            line=line.strip()
            if not line:flush();continue
            if CHINESE.search(line):
                parts=re.split(r'／|\s+/\s+|\s*[（(](?=[\u3400-\u9fff])',line,maxsplit=1)
                if len(parts)>1 and not CHINESE.search(parts[0]) and parts[0].strip():
                    lines.append(parts[0].strip())
                elif not lines and not titles:
                    prefix=line[:CHINESE.search(line).start()].strip(' ：:／/（(')
                    if re.search('[A-Za-z]',prefix) and not re.search('[，、：]',prefix):lines.append(prefix)
                flush()
            else:
                lines.append(line.split('／')[0].strip())
        flush()
    return titles


def titles_disabled(cell):
    return bool(re.fullmatch(
        r'(?:[-—–/]+|无|不加|无花字|(?:不要|无需|不用|不加|不出|不显示|不添加|不出现)花字|'
        r'none|off|n/?a|no (?:titles?|headlines?|callouts?))',
        cell.strip().strip('。.!！').strip(), re.I))


def timecode_range(text):
    text = str(text).strip()
    units = r'(?:\d{1,2}:)?\d+(?:\.\d+)?'
    m = re.search(rf'({units})\s*(?:秒|s)?\s*[–—~至～\-]\s*({units})', text, re.I)
    if not m:
        return None, None
    def seconds(s):
        nums = list(map(float, s.split(':')))
        return nums[0] if len(nums)==1 else nums[0]*60+nums[1]
    return seconds(m[1]), seconds(m[2])


def columns(row):
    result = {}
    for i, cell in enumerate(row):
        norm = re.sub(r'[\s_-]+', '', cell.casefold())
        for field, aliases in HEADINGS.items():
            if any(norm.startswith(k) for k in aliases):
                result[field] = i
                break
    return result


def read_script(path):
    path = Path(path)
    extension = path.suffix.lower()
    if extension == '.docx':
        notes, tables = word_tables(path)
    elif extension == '.xlsx':
        notes, tables = excel_tables(path)
    elif extension in {'.csv', '.tsv'}:
        with path.open(encoding='utf-8-sig', newline='') as stream:
            notes, tables = [], [list(csv.reader(stream, delimiter='\t' if extension=='.tsv' else ','))]
    else:
        raise ValueError('Supported formats: DOCX, XLSX, CSV and TSV')
    sections = []
    for table in tables:
        mapped = None
        for row in table:
            header = columns(row)
            if {'narration', 'visual'} <= set(header):
                mapped = header
                continue
            if not mapped:
                continue
            raw = {k: (row[i].strip() if i < len(row) else '') for k,i in mapped.items()}
            speech_cell = raw['narration']
            if raw.get('time') and speech_cell.startswith(raw['time']):
                speech_cell = speech_cell[len(raw['time']):].lstrip()
            text = english(speech_cell)
            if not text:
                continue
            start, end = timecode_range(raw.get('time', ''))
            if start is not None and end <= start:
                raise ValueError(f'Invalid time range: {raw["time"]}')
            title_cell = raw.get('titles', '')
            disabled = titles_disabled(title_cell)
            scene = dict(id=len(sections)+1, start=start, end=end, narration=text,
                         visual=raw['visual'], titles=[] if disabled else titles_in(title_cell),
                         sfx=raw.get('sfx',''), raw=raw)
            if disabled:
                scene['headline_mode'] = 'off'
            if raw.get('headline_beats') and not disabled:
                try:
                    beats = json.loads(raw['headline_beats'])
                    if not isinstance(beats, list) or any(
                        not isinstance(item, dict) or any(not isinstance(item.get(key), str)
                        or not item[key].strip() for key in ('anchor', 'label')) for item in beats):
                        raise ValueError()
                except ValueError as exc:
                    raise ValueError(f"第 {scene['id']} 行的花字锚点须为含 anchor 和 label 的 JSON 数组") from exc
                scene['headline_beats'] = beats
            sections.append(scene)
    if not sections:
        raise ValueError('Could not find a table with the narration and visual columns')
    return {'title': next((p for p in notes if p), path.stem), 'source_file':path.name,
            'notes': [p for p in notes if p], 'scenes':sections}


def write_script(source, destination):
    dest = Path(destination)
    parsed = read_script(source)
    dest.mkdir(parents=True, exist_ok=True)
    (dest/'script.json').write_text(json.dumps(parsed, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    (dest/'narration.txt').write_text('\n\n'.join(row['narration'] for row in parsed['scenes'])+'\n', encoding='utf-8')
    return parsed


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('table',type=Path)
    p.add_argument('output',type=Path)
    args=p.parse_args()
    doc=write_script(args.table,args.output)
    print(f"{len(doc['scenes'])} scenes, {sum(len(s['narration'].split()) for s in doc['scenes'])} words")
