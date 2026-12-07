#!/usr/bin/env python3
"""index.html 을 템플릿과 page.js 로 다시 만든다 (배포본은 자체 완결형)."""
from pathlib import Path

root = Path(__file__).resolve().parent
template = (root / "index.template.html").read_text(encoding="utf-8")
script = (root / "page.js").read_text(encoding="utf-8")
if "/* PAGE_SCRIPT */" not in template:
    raise SystemExit("템플릿에 /* PAGE_SCRIPT */ 자리표시자가 없습니다.")
(root.parent / "index.html").write_text(template.replace("/* PAGE_SCRIPT */", script), encoding="utf-8")
print("index.html 갱신 완료")
