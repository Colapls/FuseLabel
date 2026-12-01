# -*- coding: utf-8 -*-
"""核对 i18n 词典的每个 key 是否真的出现在 CVAT 构建产物里（对不上=永远命不中）。

用法（先 dump 构建产物，再核对）：
    docker exec cvat_ui sh -c 'cat /usr/share/nginx/html/assets/*.js' > bundle.js
    python check_dict.py bundle.js i18n-zh.js

CVAT 的 UI 文案全部硬编码在 bundle 里，词典的键必须与 UI 原文逐字一致
（大小写敏感；`Basic configuration` 和 `Basic Configuration` 是两回事）。
EXTERNAL 里的例外：文案由服务端下发（about.server.subtitle / 浏览器标题），
不在 bundle 里，但确实会出现在页面上。
"""
import io
import re
import sys

EXTERNAL = {
    'Open Data Annotation Platform',   # 服务端 about.server.subtitle
    'Computer Vision Annotation Tool',  # 浏览器标题
}

js = io.open(sys.argv[1], encoding='utf8', errors='replace').read()
src = io.open(sys.argv[2], encoding='utf8').read()

pat = re.compile(r"'((?:[^'\\\n]|\\.)*)'\s*:")
keys = []
for name in ('DICT', 'EXTRA'):
    m = re.search(r'var %s = \{(.*?)\n    \};' % name, src, re.S)
    if not m:
        continue
    for x in pat.finditer(m.group(1)):
        k = x.group(1).replace("\\'", "'")
        if k not in keys:
            keys.append(k)

miss = [k for k in keys if k not in js and k not in EXTERNAL]
print(f"dict entries: {len(keys)}  found in bundle: {len(keys) - len(miss)}  missing: {len(miss)}")
for k in miss:
    print("  MISSING:", repr(k))
sys.exit(1 if miss else 0)
