# -*- coding: utf-8 -*-
"""只下载 scaffold-master 仓库的 scaffold-vue 前端目录 + 根部设计文档（不克隆整体）。"""
import json
import urllib.request

REPO = "wbr664393425-lgtm/scaffold-master"
DEST = r"D:\Project\ref-scaffold-master"
HDR = {"User-Agent": "demo"}


def gh(url):
    return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=HDR), timeout=30))


tree = gh(f"https://api.github.com/repos/{REPO}/git/trees/HEAD?recursive=1")
blobs = [t for t in tree["tree"] if t["type"] == "blob"]
vue_files = [t for t in blobs if t["path"].startswith("scaffold-vue/")]
root_docs = [t for t in blobs if t["path"] in ("README.md", "PROJECT_MAP.md", "DESIGN.md", "AGENTS.md")]
print("repo blobs:", len(blobs), "| scaffold-vue files:", len(vue_files), "| root docs:", len(root_docs))

import os
picked = vue_files + root_docs
for t in picked:
    dest = os.path.join(DEST, t["path"].replace("/", os.sep))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    urllib.request.urlretrieve(
        f"https://raw.githubusercontent.com/{REPO}/HEAD/{t['path']}", dest)
print("downloaded:", len(picked))
