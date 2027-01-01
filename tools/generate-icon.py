#!/usr/bin/env python3
"""Regenerate embedded app icons (Pillow; only needed when changing artwork).

Embedding keeps the existing, immutable five-asset controller release format
compatible with installed static servers. No extra public route is required.
"""
import base64
import io
import json
import re
from pathlib import Path
from PIL import Image, ImageDraw

ROOT=Path(__file__).resolve().parents[1]/"controller"
# A cloud with a terminal window and prompt; the full-bleed navy field allows
# the operating system to apply its own mask. All artwork fits the safe zone.
SIZE=1024
image=Image.new("RGB",(SIZE,SIZE),"#101C2A")
d=ImageDraw.Draw(image)
d.rounded_rectangle((150,150,874,874),radius=160,fill="#1A2B3C",outline="#2B4252",width=6)
# Cloud silhouette constructed from overlapping circles and a short base.
mint="#9AE3C9"
d.ellipse((246,338,491,583),fill=mint)
d.ellipse((350,230,674,554),fill=mint)
d.ellipse((566,340,778,552),fill=mint)
d.rounded_rectangle((246,437,778,584),radius=73,fill=mint)
# Terminal in front of the cloud. Large simple prompt survives tiny icon sizes.
d.rounded_rectangle((310,433,714,742),radius=55,fill="#0A1723",outline=mint,width=14)
d.rounded_rectangle((336,459,688,506),radius=16,fill="#2C4655")
for x in (358,390,422):
    d.ellipse((x,473,x+15,488),fill=mint)
d.line([(394,552),(453,602),(394,652)],fill=mint,width=22,joint="curve")
for x,y in ((394,552),(394,652)):
    d.ellipse((x-11,y-11,x+11,y+11),fill=mint)
d.rounded_rectangle((500,638,620,658),radius=10,fill=mint)

def uri(size):
    out=io.BytesIO()
    icon=image.resize((size,size),Image.Resampling.LANCZOS).quantize(colors=16, dither=Image.Dither.NONE)
    icon.save(out,format="PNG",optimize=True,bits=4)
    return "data:image/png;base64,"+base64.b64encode(out.getvalue()).decode()

icons={size:uri(size) for size in (48,180,192,512)}
manifest=json.loads((ROOT/"manifest.webmanifest").read_text())
manifest["icons"]=[{"src":icons[size],"sizes":f"{size}x{size}","type":"image/png","purpose":"any maskable"} for size in (192,512)]
(ROOT/"manifest.webmanifest").write_text(json.dumps(manifest,separators=(",",":"))+"\n")
page=(ROOT/"index.html").read_text()
page=re.sub(r'<link rel="(?:icon|apple-touch-icon)"[^>]*>\n?', "",page)
page=page.replace('<link rel="manifest"',f'<link rel="icon" type="image/png" sizes="48x48" href="{icons[48]}">\n<link rel="apple-touch-icon" sizes="180x180" href="{icons[180]}">\n<link rel="manifest"',1)
page=re.sub(r'<(?:span|img) class="logo"[^>]*(?:>⌘</span>|>)',f'<img class="logo" src="{icons[48]}" alt="" width="36" height="36">',page,count=1)
(ROOT/"index.html").write_text(page)
