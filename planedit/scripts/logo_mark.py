"""Small, extra-transparent "SKYWALKER" mark (BiBi approved Dec 20): frosted see-through letters in the
bottom-left corner INSIDE the landscape picture. Pre-rendered once as an RGBA PNG and overlaid by ffmpeg, so the
render stays fast. Sizes are given for a 1080x1920 canvas and scaled to the real canvas."""
import os

TEXT = "SKYWALKER"
SIZE, TRACK, PAD = 20, 3, 10          # px at 1080 wide
MARGIN_X, MARGIN_Y = 58, 38           # from the picture's left / bottom edge (px at 1080 wide); Dec 24: moved a little right (+36) and up (+24)
GLASS, LIFT, TINT, EDGE, SHADOW, FILL = 0.34, 1.12, 12, 0.20, 0.08, 0.13
# frosted glass lift of the picture under the letters, expressed as extra white coverage (mid-grey picture)
GLASS_WHITE = GLASS * ((LIFT * (1 - TINT / 255.0) - 1.0) * 128 + TINT) / 127.0
FONT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skycaps", "fonts", "Cinzel-Bold.ttf")


def make(out_png, canvas_w=1080):
    """Write the RGBA mark for this canvas width -> (w, h) in px."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageChops
    s = canvas_w / 1080.0
    f = ImageFont.truetype(FONT, max(8, int(round(SIZE * s))))
    track, pad = TRACK * s, int(round(PAD * s))
    widths = [f.getlength(c) for c in TEXT]
    tw = int(round(sum(widths) + track * (len(TEXT) - 1)))
    bb = f.getbbox(TEXT)
    w, h = tw + 2 * pad, (bb[3] - bb[1]) + 2 * pad
    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask); x = float(pad)
    for c, cw in zip(TEXT, widths):
        d.text((x, pad - bb[1]), c, font=f, fill=255); x += cw + track
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sh = ImageChops.offset(mask.filter(ImageFilter.GaussianBlur(3 * s)), int(round(1 * s)), int(round(2 * s)))
    out.alpha_composite(Image.merge("RGBA", (*[Image.new("L", (w, h), 0)] * 3, sh.point(lambda v: int(v * SHADOW)))))
    fill = mask.point(lambda v: int(v * min(1.0, FILL + GLASS_WHITE)))
    out.alpha_composite(Image.merge("RGBA", (*[Image.new("L", (w, h), 255)] * 3, fill)))
    k = max(3, int(round(3 * s)) | 1)
    edge = ImageChops.subtract(mask, mask.filter(ImageFilter.MinFilter(k))).point(lambda v: int(v * EDGE))
    out.alpha_composite(Image.merge("RGBA", (*[Image.new("L", (w, h), 255)] * 3, edge)))
    out.save(out_png)
    return w, h


def position(pic_x, pic_bottom, w, h, canvas_w=1080):
    """Top-left (x, y) of the mark: bottom-left corner inside the picture."""
    s = canvas_w / 1080.0
    return int(round(pic_x + MARGIN_X * s)), int(round(pic_bottom - h - MARGIN_Y * s))


def caption_side_clear(pic_x, x, w, canvas_w=1080):
    """Horizontal clearance (from each picture side) that keeps centred captions off the mark."""
    return int(x - pic_x + w + 24 * canvas_w / 1080.0)
