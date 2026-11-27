#!/usr/bin/env python3
# Usage: python3 tools/tray-frames.py <logo-transparent.png> app/src-tauri/icons [frames=12]; then move tray-run-*/tray-wait-* into icons/tray/.
"""Tray icon frames: the logo's gauge ring stays, the needle rotates about its hub."""
import math, sys
from PIL import Image, ImageChops
L, out = sys.argv[1], sys.argv[2]
im = Image.open(L).convert('RGBA'); W, H = im.size
A = im.getchannel('A'); px = A.load()
CX, CY, RIN = 620.0, 632.0, 316.0
ring = Image.new('L', (W, H)); needle = Image.new('L', (W, H)); rp, npx = ring.load(), needle.load()
pts = []
for y in range(H):
    for x in range(W):
        v = px[x, y]
        if not v: continue
        if math.hypot(x - CX, y - CY) < RIN - 12: npx[x, y] = v; pts.append((x, y)) if v > 128 else None
        else: rp[x, y] = v
tip = max(pts, key=lambda p: math.hypot(p[0] - CX, p[1] - CY))
end = max(pts, key=lambda p: math.hypot(p[0] - tip[0], p[1] - tip[1]))
L_ = math.hypot(tip[0] - end[0], tip[1] - end[1]); ux, uy = (tip[0] - end[0]) / L_, (tip[1] - end[1]) / L_
# hub radius: half the needle's width across, near its end
hr = 34
pivot = (end[0] + ux * hr, end[1] + uy * hr)
base = math.degrees(math.atan2(ux, -uy))  # clockwise from straight up
print('tip', tip, 'end', end, 'pivot', pivot, 'angle', round(base, 1))
SIZE = 44
N = int(sys.argv[3]) if len(sys.argv) > 3 else 12
def frame(angle):
    n = needle.rotate(base - angle, resample=Image.BICUBIC, center=pivot)
    a = ImageChops.lighter(ring, n)
    # crop to the logo's square (same framing as the old icon) and scale down
    box = (130, 142, 1110, 1122)
    return a.crop(box).resize((SIZE, SIZE), Image.LANCZOS)
def save(alpha, path, rgb):
    img = Image.new('RGBA', alpha.size, rgb + (0,)); img.putalpha(alpha); img.save(path, optimize=True)
ORANGE = (232, 105, 42)
save(frame(base), f'{out}/tray-template.png', (0, 0, 0))
# one sweep left → right; Rust plays it back and forth
lo, hi = -115.0, 115.0
for i in range(N):
    t = i / (N - 1); ang = lo + (hi - lo) * (0.5 - 0.5 * math.cos(math.pi * t))  # eased
    al = frame(ang)
    save(al, f'{out}/tray-run-{i:02d}.png', (0, 0, 0))
    save(al, f'{out}/tray-wait-{i:02d}.png', ORANGE)
