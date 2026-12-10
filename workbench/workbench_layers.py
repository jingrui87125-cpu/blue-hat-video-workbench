"""Pixel geometry shared by the operations preview and the edited timeline."""
from functools import lru_cache
from PIL import Image, ImageDraw, ImageFont
from frame_guides import TEXT, PICTURE_BOTTOM, TEXT_WIDTH

FRAME_SIZE = (1080, 1920)


def portrait_rect(image_or_size, placement='main'):
    width, height = image_or_size.size if isinstance(image_or_size, Image.Image) else image_or_size
    factor = min(620 / width, 910 / height)
    center, bottom = 540, 1900
    if placement != 'main':
        factor *= .53
        center = 760 if placement == 'parts' else 540
        bottom = 1878
    w, h = max(1, round(width * factor)), max(1, round(height * factor))
    return center - w // 2, bottom - h, w, h


def detail_rect(size, with_title):
    width,height=size
    ratio=min(900/width,(360 if with_title else 480)/height)
    w,h=round(width*ratio),round(height*ratio)
    return (1080-w)//2,(TEXT[1]+100+PICTURE_BOTTOM-h)//2,w,h


@lru_cache(maxsize=96)
def _face(path, size):
    return ImageFont.truetype(str(path), size)


def caption_text(text, case='upper'):
    punctuation = '.,!?;:…“”"()[]' if case == 'source' else '.,!?;:“”"'
    label = str(text).strip(punctuation) or str(text)
    return label if case == 'source' else label.upper()


def caption_layer(text, font_path, size, *, case='upper'):
    """Render the actual supplied font without requiring OS font installation."""
    label = caption_text(text, case)
    px = int(size)
    while True:
        face = _face(str(font_path), px)
        stroke = max(1, round(px * .062))
        box = face.getbbox(label, stroke_width=stroke)
        if box[2] - box[0] <= TEXT_WIDTH - 8 or px <= 1:
            break
        px = max(1, min(px - 1, int(px * (TEXT_WIDTH - 8) / (box[2] - box[0]))))
    image = Image.new('RGBA', FRAME_SIZE)
    if label.strip():
        x = (1080 - box[2] - box[0]) // 2
        y = 918 - (box[3] + box[1]) // 2
        ImageDraw.Draw(image).text((x, y), label, font=face, stroke_width=stroke,
                                   fill='#fffdfb', stroke_fill='#080808')
    return image
