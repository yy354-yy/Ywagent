# -*- coding: utf-8 -*-
"""下载 Fira Sans / Fira Code (latin) 并生成 @font-face（离线内网可用）。"""
import os
import re
import urllib.request

os.makedirs("frontend/public/fonts", exist_ok=True)
req = urllib.request.Request(
    "https://fonts.googleapis.com/css2?family=Fira+Code:wght@400;500"
    "&family=Fira+Sans:wght@400;500;600&display=swap",
    headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 Chrome/120 Safari/537.36"})
css = urllib.request.urlopen(req, timeout=30).read().decode()
blocks = re.findall(r"/\* ([a-z-]+) \*/\s*@font-face \{(.*?)\}", css, re.S)
faces = []
n = 0
for subset, body in blocks:
    if subset != "latin":
        continue
    fam = re.search(r"font-family: '([^']+)'", body).group(1)
    weight = re.search(r"font-weight: (\d+)", body).group(1)
    url = re.search(r"url\((https://[^)]+\.woff2)\)", body).group(1)
    fn = fam.replace(" ", "") + "-" + weight + ".woff2"
    urllib.request.urlretrieve(url, "frontend/public/fonts/" + fn)
    faces.append((fam, weight, fn))
    n += 1
print("downloaded:", n)
with open("frontend/public/fonts/fonts.css", "w", encoding="utf-8") as f:
    for fam, weight, fn in faces:
        f.write("@font-face { font-family: '" + fam + "'; font-style: normal; "
                "font-weight: " + weight + "; "
                "src: url(/fonts/" + fn + ") format('woff2'); font-display: swap; }\n")
print("fonts.css written")
