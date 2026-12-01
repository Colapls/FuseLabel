# -*- coding: utf-8 -*-
"""从 CVAT 构建产物里抽「像 UI 文案」的字符串，找出现在**还没翻译**的那些。

用法：
    docker exec cvat_ui sh -c 'cat /usr/share/nginx/html/assets/*.js' > /tmp/bundle.js
    python extract_candidates.py /tmp/bundle.js i18n-zh.js

输出：`出现次数<TAB>英文文案`，按字母序。往 i18n-zh.js 的 DICT/EXTRA 里补词即可。
"""
import io
import re
import sys

js = io.open(sys.argv[1], encoding='utf8', errors='replace').read()

have = set()
if len(sys.argv) > 2:
    src = io.open(sys.argv[2], encoding='utf8').read()
    pat = re.compile(r"'((?:[^'\\\n]|\\.)*)'\s*:")
    for name in ('DICT', 'EXTRA'):
        m = re.search(r'var %s = \{(.*?)\n    \};' % name, src, re.S)
        if m:
            have |= {x.group(1).strip() for x in pat.finditer(m.group(1))}

CTX = re.compile(
    r'(?:label|title|placeholder|description|message|okText|cancelText|content|header|text|tooltip|alt|name)'
    r'(?::|=|,)\s*"((?:[^"\\\n]|\\.)*)"')
cand = {}
for m in CTX.finditer(js):
    s = m.group(1)
    if 1 <= len(s) <= 90 and re.match(r"^[A-Za-z][A-Za-z0-9 ,.'!?()\[\]/&+%\-–—:#@]*$", s):
        cand[s] = cand.get(s, 0) + 1

for m in re.finditer(r'createElement\(', js):
    seg = js[m.end():m.end() + 4000]
    for sm in re.finditer(r'(?:^|[,(])"((?:[^"\\\n]|\\.)*)"', seg):
        s = sm.group(1)
        if 1 <= len(s) <= 90 and re.match(r"^[A-Za-z][A-Za-z0-9 ,.'!?()\[\]/&+%\-–—:#@]*$", s):
            cand[s] = cand.get(s, 0) + 1
        break

# 模板字符串 `...${x}...` 的静态片段（拼出来的提示语）
for m in re.finditer(r'`((?:[^`\\]|\\.)*)`', js):
    for p in re.split(r'\$\{[^}]*\}', m.group(1)):
        p = p.strip()
        if 3 <= len(p) <= 90 and re.match(r"^[A-Za-z][A-Za-z0-9 ,.'!?()\[\]/&+%\-–—:#@ ]*$", p) \
                and 'cvat-' not in p and 'ant-' not in p:
            cand[p] = cand.get(p, 0) + 1

SKIP = re.compile(r'^(https?:|data:|[a-z-]+/[a-z-]+$)')
out = [(s.strip(), n) for s, n in cand.items()
       if not SKIP.match(s) and s.strip() and s.strip() not in have]
for s, n in sorted(out, key=lambda x: x[0].lower()):
    print(f"{n}\t{s}")
print(f"# not translated yet: {len(out)}")
