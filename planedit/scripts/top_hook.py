"""Top hook caption PNG (Pillow): bold text + colour emoji, placed just above the video frame."""
import os, unicodedata
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TXT = os.path.join(ROOT, "fonts", "Montserrat-ExtraBold.ttf")
EMO = os.path.join(ROOT, "fonts", "NotoColorEmoji.ttf")

def is_emoji(ch):
    o = ord(ch)
    return o >= 0x1F000 or 0x2600 <= o <= 0x27BF or o in (0x200D, 0xFE0F) or unicodedata.category(ch) == "So"

def runs(s):
    out = []
    for ch in s:
        e = is_emoji(ch)
        if out and out[-1][0] == e: out[-1][1] += ch
        else: out.append([e, ch])
    return out

def draw_line(line, size, color):
    f = ImageFont.truetype(TXT, size)
    try: ef = ImageFont.truetype(EMO, 109)
    except Exception: ef = None
    parts = []
    for e, s in runs(line):
        if e and ef:
            for ch in s:
                if ord(ch) in (0x200D, 0xFE0F): continue
                im = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
                ImageDraw.Draw(im).text((0, 0), ch, font=ef, embedded_color=True)
                bb = im.getbbox()
                if bb: im = im.crop(bb); im = im.resize((int(size * 1.05 * im.width / im.height), int(size * 1.05)), Image.LANCZOS); parts.append(im)
        else:
            bb = f.getbbox(s); w = f.getlength(s)
            im = Image.new("RGBA", (int(w) + 4, int(size * 1.3)), (0, 0, 0, 0))
            ImageDraw.Draw(im).text((0, int(size * 0.1)), s, font=f, fill=color)
            parts.append(im)
    W = sum(p.width for p in parts) + 8 * max(0, len(parts) - 1); H = max([p.height for p in parts] + [1])
    out = Image.new("RGBA", (max(1, W), H), (0, 0, 0, 0)); x = 0
    for p in parts:
        out.alpha_composite(p, (x, (H - p.height) // 2)); x += p.width + 8
    return out

def wrap(text, size, maxw):
    f = ImageFont.truetype(TXT, size); lines = []; cur = ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if f.getlength(t) > maxw and cur: lines.append(cur); cur = w
        else: cur = t
    if cur: lines.append(cur)
    return lines

def make(text, style, fg_top, out_png, width=2160, gap=28):
    """returns (png, x, y). Box bottom sits `gap` px above the video frame; never above y=260 (platform UI)."""
    box = style != "clean_white_on_black"
    size = 104; maxw = width - 2 * 170
    lines = wrap(text, size, maxw)[:3]
    color = (10, 10, 10, 255) if box else (255, 255, 255, 255)
    imgs = [draw_line(l, size, color) for l in lines]
    tw = max(i.width for i in imgs); th = sum(i.height for i in imgs) + 14 * (len(imgs) - 1)
    pad = 46 if box else 10
    bw, bh = tw + 2 * pad, th + 2 * pad
    canvas = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    if box: ImageDraw.Draw(canvas).rounded_rectangle((0, 0, bw - 1, bh - 1), radius=36, fill=(255, 255, 255, 255))
    y = pad
    for i in imgs:
        canvas.alpha_composite(i, ((bw - i.width) // 2, y)); y += i.height + 14
    canvas.save(out_png)
    x = (width - bw) // 2
    y = max(260, fg_top - gap - bh)
    return out_png, x, y, bh

def make_box(text, style, bx, by, bw, out_png, gap=0, y_abs=None):
    """hook box: same width as the video box, bottom edge touching its top (gap px). White box + bold black text
    (default) or black box + white text (clean_white_on_black). Never overlaps the picture."""
    dark = style == "clean_white_on_black"
    color = (255, 255, 255, 255) if dark else (12, 12, 12, 255)
    padx, pady = 70, 44
    for size in (96, 88, 80, 72, 64):
        lines = wrap(text, size, bw - 2 * padx)
        if len(lines) <= 3: break
    lines = lines[:3]
    imgs = [draw_line(l, size, color) for l in lines]
    th = sum(i.height for i in imgs) + 10 * (len(imgs) - 1)
    bh = th + 2 * pady; bh += bh % 2
    canvas = Image.new("RGBA", (bw, bh), (0, 0, 0, 0)); d = ImageDraw.Draw(canvas)
    fill = (0, 0, 0, 255) if dark else (255, 255, 255, 255)
    d.rounded_rectangle((0, 0, bw - 1, bh - 1), radius=0, fill=fill)
    d.rectangle((0, bh // 2, bw - 1, bh - 1), fill=fill)          # square bottom edge -> sits flush on the video
    y = pady
    for i in imgs:
        canvas.alpha_composite(i, ((bw - i.width) // 2, y)); y += i.height + 10
    canvas.save(out_png)
    return out_png, bx, (y_abs if y_abs is not None else by - gap - bh), bh
