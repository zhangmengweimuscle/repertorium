"""Generate the Repertorium icon family from one vector-like drawing.

The dark squircle, warm paper tiles and orange accent deliberately echo the
Tabularium icon family while forming a different symbol: an index list and a
find/discover lens (reperire -> Repertorium).
"""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "repertorium" / "web"
SCALE = 4
SIZE = 256 * SCALE


def box(values):
    return tuple(int(v * SCALE) for v in values)


img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
dark = (46, 42, 38, 255)
cream = (245, 236, 217, 255)
orange = (217, 121, 62, 255)

# rounded-square archive tile
d.rounded_rectangle(box((10, 10, 246, 246)), radius=50 * SCALE, fill=dark)

# three index entries of decreasing width
for rect in ((42, 43, 198, 78), (42, 92, 160, 127), (42, 141, 140, 176)):
    d.rounded_rectangle(box(rect), radius=11 * SCALE, fill=cream)

# find/discover lens and handle
cx, cy, r, width = 183, 163, 29, 11
d.ellipse(box((cx - r, cy - r, cx + r, cy + r)), outline=orange, width=width * SCALE)
d.line(box((205, 185, 237, 217)), fill=orange, width=width * SCALE)
for px, py in ((205, 185), (237, 217)):
    d.ellipse(box((px - width / 2, py - width / 2, px + width / 2, py + width / 2)), fill=orange)

# restore flat orange over the rounded-capped line ends (Pillow line has no round caps)
for px, py in ((205, 185), (237, 217)):
    rr = width / 2
    d.ellipse(box((px - rr, py - rr, px + rr, py + rr)), fill=orange)

icon = img.resize((256, 256), Image.Resampling.LANCZOS)
icon.save(WEB / "icon-256.png")
icon.save(WEB / "icon-32.png")
icon.resize((32, 32), Image.Resampling.LANCZOS).save(WEB / "icon-32.png")
icon.save(WEB / "favicon.ico", sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)])
print("wrote", WEB / "favicon.ico", (WEB / "favicon.ico").stat().st_size)
