#!/usr/bin/env python3
"""통합 운영 콘솔 — 서버 모드와 브라우저 단독 모드를 모바일/데스크톱에서 전수 검증한다."""
import base64
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = os.path.join(ROOT, "screenshots")
SAMPLE = os.path.join(ROOT, "tests", "fixtures", "inspection.png")
results = {"checks": [], "console_errors": [], "page_errors": [], "http_500": [], "screenshots": []}


def check(name, ok, detail=""):
    results["checks"].append({"name": name, "ok": bool(ok), "detail": str(detail)[:500]})
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_url(url, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status < 500:
                    return True
        except Exception:
            time.sleep(0.12)
    return False


def overflow(page):
    return page.evaluate(
        """() => ({
            doc: document.documentElement.scrollWidth,
            body: document.body.scrollWidth,
            inner: window.innerWidth,
            client: document.documentElement.clientWidth
        })"""
    )


def open_sheet(page, action):
    page.click(f'[data-action="{action}"]')
    page.wait_for_selector("#sheet-root form", timeout=5000)


def fill(page, selector, value):
    page.fill(f'#sheet-root {selector}', value)


def submit_sheet(page):
    page.click('#sheet-root button[type="submit"]')
    page.wait_for_selector("#sheet-root form", state="detached", timeout=8000)


def run_suite(browser, base, mode, label, width, height, mobile):
    context = browser.new_context(
        viewport={"width": width, "height": height},
        device_scale_factor=2 if mobile else 1,
        is_mobile=mobile,
        has_touch=mobile,
        locale="ko-KR",
        timezone_id="Asia/Seoul",
        permissions=["clipboard-read", "clipboard-write"],
    )
    page = context.new_page()
    console_errors, page_errors, server_errors = [], [], []
    page.on("console", lambda msg: console_errors.append(f"{msg.type}: {msg.text}") if msg.type == "error" else None)
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on(
        "response",
        lambda response: server_errors.append(f"{response.status} {response.url}") if response.status >= 500 else None,
    )

    tag = f"{mode}-{label}"
    page.goto(base, wait_until="networkidle")
    page.wait_for_selector("#summary .stat", timeout=10000)

    expected = "서버 연동" if mode == "server" else "브라우저 단독"
    check(f"[{tag}] 모드 배지", expected in page.inner_text("#mode-badge"), page.inner_text("#mode-badge"))
    check(f"[{tag}] 초기 오버플로 없음", overflow(page)["doc"] <= overflow(page)["inner"], overflow(page))

    # ── 운영 ──
    page.wait_for_timeout(400)
    page.screenshot(path=os.path.join(SHOTS, f"mapp-{tag}-ops.png"), full_page=False)
    results["screenshots"].append(f"screenshots/mapp-{tag}-ops.png")
    check(f"[{tag}] 운영 요약", page.locator("#summary .stat").count() == 3)
    check(f"[{tag}] 토폴로지 노드", page.locator("#topology [data-goto]").count() == 4)
    page.wait_for_timeout(500)
    if mode == "server":
        check(f"[{tag}] 보안 상태 카드", "차단된 요청" in page.inner_text("#security-body") and "요청 한도" in page.inner_text("#security-body"), page.inner_text("#security-body")[:80])
    else:
        check(f"[{tag}] 보안 상태 카드(로컬)", "브라우저 단독 모드" in page.inner_text("#security-body"), page.inner_text("#security-body")[:60])

    # prompt 링크 → 시트
    page.locator(".action-link").first.click()
    page.wait_for_selector("#sheet-root form", timeout=5000)
    check(f"[{tag}] prompt 링크가 안내 시트로 열림", "예잉에게 보내기" in page.inner_text("#sheet-root"))
    page.click('#sheet-root [data-close]')
    page.wait_for_timeout(150)

    # ── GKD ──
    page.click('[data-view-btn="gkd"]')
    page.wait_for_timeout(300)
    check(f"[{tag}] 자동화 탭", page.is_visible('[data-view="gkd"]'))
    check(f"[{tag}] 자동화 오버플로 없음", overflow(page)["doc"] <= overflow(page)["inner"], overflow(page))
    page.screenshot(path=os.path.join(SHOTS, f"mapp-{tag}-gkd.png"), full_page=False)
    results["screenshots"].append(f"screenshots/mapp-{tag}-gkd.png")

    # 잘못된 입력 → 인라인 오류, 시트 유지
    open_sheet(page, "new-rule")
    page.click('#sheet-root button[type="submit"]')
    page.wait_for_timeout(300)
    check(f"[{tag}] 잘못된 입력 오류 표시", "입력" in page.inner_text('#sheet-root [data-error]') or "필수" in page.inner_text('#sheet-root [data-error]'))
    check(f"[{tag}] 오류 시 시트 유지", page.locator("#sheet-root form").count() == 1)
    page.screenshot(path=os.path.join(SHOTS, f"mapp-{tag}-sheet-error.png"), full_page=False)
    results["screenshots"].append(f"screenshots/mapp-{tag}-sheet-error.png")
    page.click('#sheet-root [data-close]')
    page.wait_for_timeout(150)

    rule_name = f"검증 규칙 {tag}"
    open_sheet(page, "new-rule")
    fill(page, 'input[name="name"]', rule_name)
    fill(page, 'input[name="package_name"]', f"com.check.{mode}")
    fill(page, 'input[name="selector"]', '[text="닫기"][clickable=true]')
    submit_sheet(page)
    page.wait_for_selector(f'text={rule_name}', timeout=8000)
    check(f"[{tag}] 규칙 생성", page.locator("#rules-list .item", has_text=rule_name).count() == 1)

    page.fill("#rule-search", "없는규칙검색")
    page.wait_for_timeout(200)
    check(f"[{tag}] 규칙 검색 빈 상태", "검색 결과가 없습니다" in page.inner_text("#rules-list"))
    page.fill("#rule-search", rule_name)
    page.wait_for_timeout(200)
    check(f"[{tag}] 규칙 검색", page.locator("#rules-list .item").count() == 1)
    page.fill("#rule-search", "")
    page.wait_for_timeout(200)

    rule_item = page.locator("#rules-list .item", has_text=rule_name).first
    rule_item.locator(".switch").click()
    page.wait_for_timeout(500)
    check(f"[{tag}] 규칙 토글", page.locator("#rules-list .item", has_text=rule_name).first.locator(".switch.on").count() == 0)

    page.locator("#rules-list .item", has_text=rule_name).first.locator('[data-action="ask-delete"]').click()
    page.wait_for_timeout(200)
    check(f"[{tag}] 인라인 삭제 확인", page.locator(".confirm").count() == 1)
    page.click('[data-action="confirm-delete"]')
    page.wait_for_timeout(600)
    check(f"[{tag}] 규칙 삭제", page.locator("#rules-list .item", has_text=rule_name).count() == 0)

    json_text = page.inner_text("#rules-json")
    check(f"[{tag}] GKD JSON 미리보기", '"apps"' in json_text and '"matches"' in json_text)

    page.click('[data-view="gkd"] [data-action="copy-rules-json"]')
    page.wait_for_timeout(300)
    try:
        clip = page.evaluate("navigator.clipboard.readText()")
    except Exception:
        clip = ""
    if clip:
        check(f"[{tag}] 구독 JSON 복사", '"apps"' in clip, clip[:40])
    else:
        check(f"[{tag}] 구독 JSON 복사", "복사" in page.inner_text("#toast-root"))

    # ── 프록시 ──
    page.click('[data-view-btn="proxy"]')
    page.wait_for_timeout(300)
    check(f"[{tag}] 프록시 탭", page.is_visible('[data-view="proxy"]'))
    check(f"[{tag}] 프록시 오버플로 없음", overflow(page)["doc"] <= overflow(page)["inner"], overflow(page))
    page.screenshot(path=os.path.join(SHOTS, f"mapp-{tag}-proxy.png"), full_page=False)
    results["screenshots"].append(f"screenshots/mapp-{tag}-proxy.png")

    b64_before = page.inner_text("#proxy-sub")
    proxy_name = f"검증 노드 {tag}"
    open_sheet(page, "new-proxy")
    fill(page, 'input[name="name"]', proxy_name)
    fill(page, 'input[name="address"]', "check.example.net")
    fill(page, 'input[name="port"]', "8443")
    fill(page, 'input[name="uuid"]', "11111111-2222-3333-4444-555555555555")
    submit_sheet(page)
    page.wait_for_selector(f'text={proxy_name}', timeout=8000)
    b64_after = page.inner_text("#proxy-sub")
    check(f"[{tag}] 프로필 생성", page.locator("#proxy-list .item", has_text=proxy_name).count() == 1)
    check(f"[{tag}] Base64 구독 변경", b64_before != b64_after and len(b64_after) > 20)

    page.locator("#proxy-list .item", has_text=proxy_name).first.locator(".switch").click()
    page.wait_for_timeout(500)
    b64_off = page.inner_text("#proxy-sub")
    check(f"[{tag}] 프로필 토글이 구독에 반영", b64_off != b64_after)
    page.locator("#proxy-list .item", has_text=proxy_name).first.locator('[data-action="ask-delete"]').click()
    page.wait_for_timeout(200)
    page.click('[data-action="confirm-delete"]')
    page.wait_for_timeout(600)
    check(f"[{tag}] 프로필 삭제", page.locator("#proxy-list .item", has_text=proxy_name).count() == 0)

    # ── 런타임 ──
    page.click('[data-view-btn="runtime"]')
    page.wait_for_timeout(300)
    check(f"[{tag}] 런타임 탭", page.is_visible('[data-view="runtime"]'))
    check(f"[{tag}] 런타임 오버플로 없음", overflow(page)["doc"] <= overflow(page)["inner"], overflow(page))
    page.screenshot(path=os.path.join(SHOTS, f"mapp-{tag}-runtime.png"), full_page=False)
    results["screenshots"].append(f"screenshots/mapp-{tag}-runtime.png")

    task_title = f"검증 태스크 {tag}"
    open_sheet(page, "new-task")
    fill(page, 'input[name="title"]', task_title)
    fill(page, 'textarea[name="command"]', "echo check")
    submit_sheet(page)
    page.wait_for_selector(f'text={task_title}', timeout=8000)
    check(f"[{tag}] 태스크 생성", page.locator("#task-list .item", has_text=task_title).count() == 1)

    task_item = page.locator("#task-list .item", has_text=task_title).first
    task_item.locator('[data-status="running"]').click()
    page.wait_for_timeout(500)
    check(f"[{tag}] 태스크 실행 중 전환", "running" in page.locator("#task-list .item", has_text=task_title).first.inner_text())
    page.locator("#task-list .item", has_text=task_title).first.locator('[data-status="done"]').click()
    page.wait_for_timeout(500)
    check(f"[{tag}] 태스크 완료 전환", "done" in page.locator("#task-list .item", has_text=task_title).first.inner_text())

    page.click('[data-filter="done"]')
    page.wait_for_timeout(200)
    check(f"[{tag}] 태스크 필터", page.locator("#task-list .item", has_text=task_title).count() == 1)
    page.click('[data-filter="all"]')

    page.locator("#task-list .item", has_text=task_title).first.locator('[data-action="ask-delete"]').click()
    page.wait_for_timeout(200)
    page.click('[data-action="confirm-delete"]')
    page.wait_for_timeout(600)
    check(f"[{tag}] 태스크 삭제", page.locator("#task-list .item", has_text=task_title).count() == 0)
    check(f"[{tag}] 부트스트랩 스크립트", "api/tasks/claim" in page.inner_text("#bootstrap-code"))

    # ── 노트 · 파일 ──
    page.click('[data-view-btn="notes"]')
    page.wait_for_timeout(300)
    check(f"[{tag}] 노트 탭", page.is_visible('[data-view="notes"]'))
    check(f"[{tag}] 노트 오버플로 없음", overflow(page)["doc"] <= overflow(page)["inner"], overflow(page))
    page.screenshot(path=os.path.join(SHOTS, f"mapp-{tag}-notes.png"), full_page=False)
    results["screenshots"].append(f"screenshots/mapp-{tag}-notes.png")

    post_title = f"검증 노트 {tag}"
    open_sheet(page, "new-post")
    fill(page, 'input[name="title"]', post_title)
    fill(page, 'textarea[name="body"]', "파일과 함께 저장하는 검증용 글입니다.\n두 번째 줄.")
    page.set_input_files('#sheet-root input[type="file"]', SAMPLE)
    page.wait_for_timeout(300)
    check(f"[{tag}] 파일 미리보기", page.locator("#sheet-root img").count() == 1)
    sheet_box = overflow(page)
    check(f"[{tag}] 시트 열린 상태 가로 오버플로 없음", sheet_box["doc"] <= sheet_box["inner"], sheet_box)
    page.screenshot(path=os.path.join(SHOTS, f"mapp-{tag}-post-sheet.png"), full_page=False)
    results["screenshots"].append(f"screenshots/mapp-{tag}-post-sheet.png")
    submit_sheet(page)
    page.wait_for_selector(f'text={post_title}', timeout=8000)
    post_item = page.locator("#post-list .item", has_text=post_title).first
    check(f"[{tag}] 글 생성", post_item.count() == 1)
    check(f"[{tag}] 이미지 미리보기 렌더", post_item.locator("img").count() == 1)
    page.wait_for_timeout(400)

    download = post_item.locator('a[download]').first
    href = download.get_attribute("href")
    if mode == "server":
        absolute = href if href.startswith("http") else base.rstrip("/") + "/" + href.lstrip("/")
        with urllib.request.urlopen(absolute, timeout=5) as response:
            body = response.read()
        check(f"[{tag}] 파일 다운로드", len(body) > 0 and response.status == 200, len(body))
    else:
        check(f"[{tag}] 파일 다운로드(data URL)", href.startswith("data:image/png"), href[:40])

    page.fill("#notes-search", "없는글검색")
    page.wait_for_timeout(200)
    check(f"[{tag}] 노트 검색 빈 상태", "검색 결과가 없습니다" in page.inner_text("#post-list"))
    page.fill("#notes-search", "")
    page.wait_for_timeout(200)

    # 파일 삭제
    page.locator("#post-list .item", has_text=post_title).first.locator('[data-action="ask-delete"][data-kind="file"]').click()
    page.wait_for_timeout(200)
    page.click('[data-action="confirm-delete"]')
    page.wait_for_timeout(600)
    check(f"[{tag}] 파일 삭제", page.locator("#post-list .item", has_text=post_title).first.locator(".file-row").count() == 0)

    # 글 삭제
    page.locator("#post-list .item", has_text=post_title).first.locator('[data-action="ask-delete"][data-kind="post"]').click()
    page.wait_for_timeout(200)
    page.click('[data-action="confirm-delete"]')
    page.wait_for_timeout(600)
    check(f"[{tag}] 글 삭제", page.locator("#post-list .item", has_text=post_title).count() == 0)

    # ── XSS 방어 ──
    xss_title = '<img src=x onerror="window.__xss=1">'
    open_sheet(page, "new-post")
    fill(page, 'input[name="title"]', xss_title)
    fill(page, 'textarea[name="body"]', '<script>window.__xss=2</script>')
    submit_sheet(page)
    page.wait_for_selector('#post-list .item:has-text("onerror")', timeout=8000)
    check(f"[{tag}] XSS가 DOM을 오염시키지 않음", page.evaluate("() => window.__xss") is None)
    check(f"[{tag}] script 태그 미생성", page.locator("#post-list script").count() == 0)
    check(f"[{tag}] XSS 문자열은 텍스트로 표시", "onerror" in page.inner_text("#post-list"))
    page.locator("#post-list .item", has_text="onerror").first.locator('[data-action="ask-delete"][data-kind="post"]').click()
    page.wait_for_timeout(200)
    page.click('[data-action="confirm-delete"]')
    page.wait_for_timeout(500)

    # ── 테트리스 · AI 자동화 ──
    page.click('[data-view-btn="game"]')
    page.wait_for_timeout(400)
    check(f"[{tag}] 테트리스 캔버스", page.is_visible("#tetris-canvas"))
    check(f"[{tag}] 게임 오버플로 없음", overflow(page)["doc"] <= overflow(page)["inner"], overflow(page))
    page.click('[data-action="tetris-start"]')
    page.wait_for_timeout(300)
    page.click("#tetris-canvas")
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Space")
    page.wait_for_timeout(400)
    manual_score = int(page.inner_text("#tetris-score"))
    check(f"[{tag}] 키보드 조작과 드롭 점수", manual_score > 0, manual_score)

    page.click('[data-action="tetris-ai"]')
    page.wait_for_timeout(3200)
    ai_state = page.inner_text("#tetris-ai-chip")
    ai_logs = page.locator("#tetris-ai-log .row").count()
    ai_score = int(page.inner_text("#tetris-score"))
    check(f"[{tag}] AI 자동 플레이 켜짐", "ON" in ai_state, ai_state)
    check(f"[{tag}] AI 조작 로그 기록", ai_logs > 0, ai_logs)
    check(f"[{tag}] AI 플레이로 점수 증가", ai_score > manual_score, f"{manual_score} -> {ai_score}")
    page.evaluate("window.scrollTo(0, 0)")
    page.screenshot(path=os.path.join(SHOTS, f"mapp-{tag}-tetris-ai.png"), full_page=False)
    results["screenshots"].append(f"screenshots/mapp-{tag}-tetris-ai.png")

    page.click('[data-action="tetris-ai"]')
    page.wait_for_timeout(1200)
    check(f"[{tag}] AI 자동 플레이 꺼짐", "OFF" in page.inner_text("#tetris-ai-chip"))

    if mode == "server":
        page.wait_for_timeout(1200)
        logs = page.evaluate("() => fetch('api/logs?limit=50').then(r => r.json())")
        check(f"[{tag}] 플랫폼 로그에 AI 기록", any(item.get("rule_name") == "테트리스 AI" for item in logs.get("logs", [])), [item.get("rule_name") for item in logs.get("logs", [])][:5])

    # 방 만들기 · 랭킹
    room_name = f"검증 방 {tag}"
    page.click('[data-action="tetris-new-room"]')
    page.wait_for_selector("#sheet-root form")
    page.fill('#sheet-root input[name="room"]', room_name)
    page.click('#sheet-root button[type="submit"]')
    page.wait_for_selector(f'text={room_name}', timeout=8000)
    check(f"[{tag}] 테트리스 방 생성", room_name in page.inner_text("#tetris-room-label") or room_name in page.inner_text("#tetris-rooms"))
    page.click('[data-action="tetris-join"]')
    page.wait_for_timeout(600)
    check(f"[{tag}] 방 입장", "1/" in page.inner_text("#tetris-room-label") or "2/" in page.inner_text("#tetris-room-label"), page.inner_text("#tetris-room-label"))

    # GKD 게임 자동화 프리셋
    page.click('[data-action="tetris-preset"]')
    page.wait_for_timeout(900)
    check(f"[{tag}] GKD 게임 프리셋 생성", "활성" in page.inner_text("#tetris-preset-chip"), page.inner_text("#tetris-preset-chip"))
    page.click('[data-action="tetris-preset"]')
    page.wait_for_timeout(700)
    check(f"[{tag}] GKD 게임 프리셋 토글", "꺼짐" in page.inner_text("#tetris-preset-chip"), page.inner_text("#tetris-preset-chip"))
    page.evaluate("window.scrollTo(0, 0)")
    page.screenshot(path=os.path.join(SHOTS, f"mapp-{tag}-tetris.png"), full_page=False)
    results["screenshots"].append(f"screenshots/mapp-{tag}-tetris.png")

    # ── 새로고침 후 영속성 ──
    persisted = f"영속 규칙 {tag}"
    page.click('[data-view-btn="gkd"]')
    page.wait_for_timeout(250)
    open_sheet(page, "new-rule")
    fill(page, 'input[name="name"]', persisted)
    fill(page, 'input[name="package_name"]', f"com.persist.{mode}")
    fill(page, 'input[name="selector"]', '[text="확인"]')
    submit_sheet(page)
    page.wait_for_selector(f'text={persisted}', timeout=8000)
    page.reload(wait_until="networkidle")
    page.wait_for_selector("#summary .stat", state="attached", timeout=10000)
    page.wait_for_timeout(400)
    page.click('[data-view-btn="gkd"]')
    page.wait_for_timeout(400)
    check(f"[{tag}] 새로고침 후 유지", page.locator("#rules-list .item", has_text=persisted).count() == 1)
    page.locator("#rules-list .item", has_text=persisted).first.locator('[data-action="ask-delete"]').click()
    page.wait_for_timeout(200)
    page.click('[data-action="confirm-delete"]')
    page.wait_for_timeout(500)

    # ── 모바일 터치 타깃 ──
    if mobile:
        small = page.evaluate(
            """() => [...document.querySelectorAll('button, a, select, input')]
                .filter(el => el.offsetParent !== null)
                .map(el => ({tag: el.tagName, label: (el.getAttribute('aria-label') || el.textContent || el.name || '').trim().slice(0, 24), h: Math.round(el.getBoundingClientRect().height), w: Math.round(el.getBoundingClientRect().width)}))
                .filter(item => item.h > 0 && item.h < 40 && item.w > 0)"""
        )
        check(f"[{tag}] 터치 타깃 40px 이상", len(small) == 0, small[:6])

        # 하단 탭 고정 확인
        nav = page.evaluate("() => { const r = document.querySelector('.tabs').getBoundingClientRect(); return {bottom: Math.round(innerHeight - r.bottom), h: Math.round(r.height)}; }")
        check(f"[{tag}] 하단 탭 고정", nav["bottom"] <= 1 and nav["h"] >= 50, nav)

    # ── 최종 상태 ──
    page.click('[data-view-btn="ops"]')
    page.wait_for_timeout(300)
    box = overflow(page)
    check(f"[{tag}] 최종 가로 오버플로 없음", box["doc"] <= box["inner"], box)
    check(f"[{tag}] 콘솔 에러 0건", len(console_errors) == 0, console_errors[:5])
    check(f"[{tag}] 페이지 에러 0건", len(page_errors) == 0, page_errors[:5])
    check(f"[{tag}] HTTP 500 0건", len(server_errors) == 0, server_errors[:5])
    results["console_errors"].extend(console_errors)
    results["page_errors"].extend(page_errors)
    results["http_500"].extend(server_errors)
    context.close()


def run_file_mode(browser, label="file"):
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, locale="ko-KR")
    page = context.new_page()
    errors, page_errors = [], []
    page.on("console", lambda msg: errors.append(f"{msg.type}: {msg.text}") if msg.type == "error" else None)
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.goto("file://" + os.path.join(ROOT, "index.html"), wait_until="load")
    page.wait_for_timeout(600)
    check("[file] 파일 열기 모드 배지", "브라우저 단독" in page.inner_text("#mode-badge"), page.inner_text("#mode-badge"))
    check("[file] 시드 규칙 렌더", page.locator("#rules-list .item").count() == 3)
    page.click('[data-view-btn="notes"]')
    page.wait_for_timeout(300)
    check("[file] 노트 렌더", page.locator("#post-list .item").count() >= 2)
    page.screenshot(path=os.path.join(SHOTS, "mapp-file-notes.png"), full_page=False)
    results["screenshots"].append("screenshots/mapp-file-notes.png")
    check("[file] 콘솔 오류 0건", len(errors) == 0, errors[:4])
    check("[file] 페이지 오류 0건", len(page_errors) == 0, page_errors[:4])
    context.close()


def main():
    os.makedirs(SHOTS, exist_ok=True)
    os.makedirs(os.path.dirname(SAMPLE), exist_ok=True)
    # 1x1 PNG — 업로드 화이트리스트(image/png)를 통과하는 최소 파일
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
    )
    with open(SAMPLE, "wb") as handle:
        handle.write(png)

    data_dir = tempfile.mkdtemp(prefix="ua-ui-")
    port = free_port()
    env = {
        **os.environ,
        "PORT": str(port),
        "HOST": "127.0.0.1",
        "DATA_DIR": data_dir,
        "RATE_READ_PER_MIN": "20000",
        "RATE_WRITE_PER_MIN": "2000",
    }
    flask = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "app.py")],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    static_port = free_port()
    static = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(static_port), "--bind", "127.0.0.1", "--directory", ROOT],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        server_base = f"http://127.0.0.1:{port}/"
        static_base = f"http://127.0.0.1:{static_port}/index.html"
        if not wait_url(server_base + "api/health"):
            print(flask.stdout.read() if flask.stdout else "flask failed")
            raise SystemExit("Flask 서버가 뜨지 않았습니다")
        if not wait_url(static_base):
            raise SystemExit("정적 서버가 뜨지 않았습니다")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            run_suite(browser, server_base, "server", "mobile", 390, 844, True)
            run_suite(browser, server_base, "server", "desktop", 1280, 800, False)
            run_suite(browser, static_base, "local", "mobile", 390, 844, True)
            run_suite(browser, static_base, "local", "desktop", 1280, 800, False)
            run_file_mode(browser)
            browser.close()
    finally:
        for process in (flask, static):
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        shutil.rmtree(data_dir, ignore_errors=True)

    failed = [item for item in results["checks"] if not item["ok"]]
    print(json.dumps({"total": len(results["checks"]), "failed": len(failed), "failures": failed}, ensure_ascii=False, indent=2))
    with open(os.path.join(SHOTS, "ui-check-result.json"), "w", encoding="utf-8") as handle:
        json.dump(results, handle, ensure_ascii=False, indent=2)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
