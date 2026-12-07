#!/usr/bin/env python3
"""통합 운영 콘솔 백엔드 — 표준 unittest 로 모든 API 를 검증한다."""
import base64
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

DATA_DIR = tempfile.mkdtemp(prefix="ua-api-test-")
os.environ["DATA_DIR"] = DATA_DIR

import app as server  # noqa: E402  (DATA_DIR 설정 후 import)


class ApiTest(unittest.TestCase):
    def setUp(self):
        # 매 테스트마다 깨끗한 DB 로 시작
        for path in Path(DATA_DIR).glob("platform.db*"):
            path.unlink(missing_ok=True)
        shutil.rmtree(Path(DATA_DIR) / "uploads", ignore_errors=True)
        server.configure_rate_limits(120, 30)
        self.client = server.app.test_client()

    def json(self, response):
        return json.loads(response.data.decode("utf-8"))

    def create_rule(self, **overrides):
        payload = {
            "name": "테스트 규칙",
            "package_name": "com.test.app",
            "app_name": "테스트",
            "selector": '[text="닫기"]',
            "action_max": 1,
            "match_time": 10000,
        }
        payload.update(overrides)
        return self.client.post("/api/rules", json=payload)

    def create_proxy(self, **overrides):
        payload = {
            "name": "테스트 노드",
            "protocol": "vless",
            "address": "node.example.net",
            "port": 443,
            "uuid": "11111111-2222-3333-4444-555555555555",
            "security": "tls",
            "network": "ws",
            "path": "/ws",
        }
        payload.update(overrides)
        return self.client.post("/api/proxies", json=payload)

    # ── 기본 ──────────────────────────────────────────────
    def test_health_and_index(self):
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertTrue(self.json(health)["ok"])

        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        html = page.data.decode("utf-8")
        self.assertIn("통합 운영 콘솔", html)
        self.assertIn('<html lang="ko" data-wide>', html)
        self.assertIn("window.initialData", html)
        self.assertNotIn("https://cdn", html)
        self.assertNotIn("fonts.googleapis.com", html)

    def test_load_is_deterministic_and_seeded(self):
        first = self.json(self.client.get("/api/load"))
        second = self.json(self.client.get("/api/load"))
        self.assertEqual(first, second)
        self.assertEqual(first["stats"]["rules"], 3)
        self.assertEqual(first["stats"]["rules_enabled"], 2)
        self.assertEqual(first["stats"]["proxies"], 2)
        self.assertEqual(first["stats"]["tasks"], 3)
        self.assertEqual(first["stats"]["posts"], 2)
        self.assertEqual(first["stats"]["files"], 1)
        self.assertEqual(first["posts"][0]["files"][0]["filename"], "unified-topology.png")

    def test_dashboard_has_time_but_load_does_not(self):
        dashboard = self.json(self.client.get("/api/dashboard"))
        self.assertIn("server", dashboard)
        self.assertIn("time", dashboard["server"])
        load = self.json(self.client.get("/api/load"))
        self.assertNotIn("server", load)

    # ── 규칙 ──────────────────────────────────────────────
    def test_rule_crud_and_validation(self):
        created = self.create_rule()
        self.assertEqual(created.status_code, 201)
        rule = self.json(created)["rule"]
        self.assertTrue(rule["enabled"])
        rule_id = rule["id"]

        duplicate = self.create_rule()
        self.assertEqual(duplicate.status_code, 409)

        bad_package = self.create_rule(name="다른 규칙", package_name="not a package")
        self.assertEqual(bad_package.status_code, 400)
        self.assertIn("패키지명", self.json(bad_package)["error"]["message"])

        bad_selector = self.create_rule(name="셀렉터 오류", selector='[text="x"')
        self.assertEqual(bad_selector.status_code, 400)
        self.assertIn("대괄호", self.json(bad_selector)["error"]["message"])

        toggled = self.client.post(f"/api/rules/{rule_id}/toggle", json={})
        self.assertEqual(toggled.status_code, 200)
        self.assertFalse(self.json(toggled)["rule"]["enabled"])

        again = self.client.post(f"/api/rules/{rule_id}/toggle", json={"enabled": True})
        self.assertTrue(self.json(again)["rule"]["enabled"])

        deleted = self.client.delete(f"/api/rules/{rule_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.client.delete(f"/api/rules/{rule_id}").status_code, 404)

    def test_gkd_export_excludes_disabled(self):
        document = self.json(self.client.get("/api/rules/export"))
        self.assertEqual(document["id"], 2026120701)
        app_ids = [item["id"] for item in document["apps"]]
        self.assertIn("com.instagram.android", app_ids)
        self.assertNotIn("com.kakaomobility.kakaot", app_ids)  # 시드에서 꺼진 규칙
        for item in document["apps"]:
            for group in item["groups"]:
                self.assertTrue(group["rules"])
                for rule in group["rules"]:
                    self.assertTrue(rule["matches"])

        download = self.client.get("/api/rules/export?download=1")
        self.assertIn("attachment", download.headers.get("Content-Disposition", ""))

    # ── 프록시 ────────────────────────────────────────────
    def test_proxy_crud_and_subscriptions(self):
        created = self.create_proxy()
        self.assertEqual(created.status_code, 201)
        proxy = self.json(created)["proxy"]
        uri = self.json(created)["uri"]
        self.assertTrue(uri.startswith("vless://11111111-2222-3333-4444-555555555555@node.example.net:443?"))
        self.assertIn("type=ws", uri)

        missing_uuid = self.create_proxy(name="uuid 없음", uuid="")
        self.assertEqual(missing_uuid.status_code, 400)

        bad_port = self.create_proxy(name="포트", port=70000)
        self.assertEqual(bad_port.status_code, 400)

        subscription = self.json(self.client.get("/api/proxies/subscribe"))
        self.assertEqual(subscription["count"], 3)
        decoded = base64.b64decode(subscription["base64"]).decode("utf-8")
        self.assertEqual(len(decoded.split("\n")), 3)
        self.assertIn("vless://", decoded)
        self.assertIn("vmess://", decoded)

        raw = self.client.get("/api/proxies/subscribe?format=raw")
        self.assertEqual(raw.mimetype, "text/plain")
        self.assertIn("vless://", raw.data.decode("utf-8"))

        self.client.post(f"/api/proxies/{proxy['id']}/toggle", json={})
        after = self.json(self.client.get("/api/proxies/subscribe"))
        self.assertEqual(after["count"], 2)
        self.assertNotIn(proxy["id"], [item["id"] for item in self.json(self.client.get("/api/proxies"))["proxies"] if item["enabled"]])

        self.assertEqual(self.client.delete(f"/api/proxies/{proxy['id']}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/proxies/{proxy['id']}").status_code, 404)

    def test_vmess_uri_payload(self):
        created = self.create_proxy(name="VM", protocol="vmess", uuid="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", path="/ray")
        uri = self.json(created)["uri"]
        payload = json.loads(base64.b64decode(uri[len("vmess://"):]).decode("utf-8"))
        self.assertEqual(payload["add"], "node.example.net")
        self.assertEqual(payload["port"], "443")
        self.assertEqual(payload["net"], "ws")
        self.assertEqual(payload["path"], "/ray")

    # ── 태스크 / 로그 ─────────────────────────────────────
    def test_tasks_and_logs(self):
        created = self.client.post("/api/tasks", json={"title": "확인", "command": "echo hi", "device_id": "pixel-8"})
        self.assertEqual(created.status_code, 201)
        task = self.json(created)["task"]
        self.assertEqual(task["status"], "queued")

        self.assertEqual(self.client.post("/api/tasks", json={"title": "", "command": "x"}).status_code, 400)
        self.assertEqual(self.client.post("/api/tasks", json={"title": "x", "command": ""}).status_code, 400)

        running = self.client.post(f"/api/tasks/{task['id']}/status", json={"status": "running"})
        self.assertEqual(self.json(running)["task"]["status"], "running")

        done = self.client.post(f"/api/tasks/{task['id']}/status", json={"status": "done", "output": "ok"})
        self.assertEqual(self.json(done)["task"]["output"], "ok")

        bad = self.client.post(f"/api/tasks/{task['id']}/status", json={"status": "nope"})
        self.assertEqual(bad.status_code, 400)

        filtered = self.json(self.client.get("/api/tasks?status=done"))
        self.assertTrue(any(item["id"] == task["id"] for item in filtered["tasks"]))

        self.assertEqual(self.client.delete(f"/api/tasks/{task['id']}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/tasks/{task['id']}").status_code, 404)

        log = self.client.post("/api/logs", json={"rule_name": "테스트", "status": "success"})
        self.assertEqual(log.status_code, 201)
        self.assertEqual(self.client.post("/api/logs", json={"status": "nonsense"}).status_code, 400)

    # ── 글 / 파일 ─────────────────────────────────────────
    def test_posts_and_files(self):
        created = self.client.post("/api/posts", json={"title": "점검 메모", "body": "내용", "author": "예링"})
        self.assertEqual(created.status_code, 201)
        post = self.json(created)["post"]

        self.assertEqual(self.client.post("/api/posts", json={"title": "", "body": "x"}).status_code, 400)
        self.assertEqual(self.client.post("/api/posts", json={"title": "긴 글", "body": "x" * 8001}).status_code, 400)

        upload = self.client.post(
            "/api/files",
            data={"file": (io.BytesIO(b"hello-file"), "note.txt"), "post_id": post["id"]},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 201)
        file_meta = self.json(upload)["file"]
        self.assertEqual(file_meta["filename"], "note.txt")
        self.assertEqual(file_meta["size_bytes"], 10)
        self.assertFalse(file_meta["is_image"])

        download = self.client.get(f"/api/files/{file_meta['id']}")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.data, b"hello-file")
        self.assertIn("attachment", download.headers.get("Content-Disposition", ""))

        inline = self.client.get(f"/api/files/{file_meta['id']}?inline=1")
        self.assertEqual(inline.status_code, 200)
        # 텍스트는 실행 가능성이 있어 inline 이어도 attachment 로 내려간다.
        self.assertIn("attachment", inline.headers.get("Content-Disposition", ""))

        png = self.client.post(
            "/api/files",
            data={"file": (io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * 32), "pixel.png"), "post_id": post["id"]},
            content_type="multipart/form-data",
        )
        self.assertEqual(png.status_code, 201)
        png_id = self.json(png)["file"]["id"]
        png_inline = self.client.get(f"/api/files/{png_id}?inline=1")
        self.assertEqual(png_inline.status_code, 200)
        self.assertNotIn("attachment", png_inline.headers.get("Content-Disposition", ""))

        posts = self.json(self.client.get("/api/posts"))
        target = next(item for item in posts["posts"] if item["id"] == post["id"])
        self.assertEqual(len(target["files"]), 2)
        self.assertIn("note.txt", [file["filename"] for file in target["files"]])

        # 글 삭제 시 파일도 함께 삭제
        deleted = self.client.delete(f"/api/posts/{post['id']}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.json(deleted)["files_removed"], 2)
        self.assertEqual(self.client.get(f"/api/files/{file_meta['id']}").status_code, 404)

    def test_file_size_limit_and_errors(self):
        big = self.client.post(
            "/api/files",
            data={"file": (io.BytesIO(b"x" * (96 * 1024 + 1)), "big.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(big.status_code, 413)
        self.assertIn("96KB", self.json(big)["error"]["message"])

        ok = self.client.post(
            "/api/files",
            data={"file": (io.BytesIO(b"y" * (90 * 1024)), "ok.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(ok.status_code, 201)

        empty = self.client.post(
            "/api/files",
            data={"file": (io.BytesIO(b""), "empty.txt")},
            content_type="multipart/form-data",
        )
        self.assertEqual(empty.status_code, 400)

        missing_post = self.client.post(
            "/api/files",
            data={"file": (io.BytesIO(b"z"), "z.txt"), "post_id": "post_missing"},
            content_type="multipart/form-data",
        )
        self.assertEqual(missing_post.status_code, 404)

    def test_file_upload_via_json_base64(self):
        payload = base64.b64encode(b"json-file").decode("ascii")
        created = self.client.post("/api/files", json={"filename": "a.txt", "content_b64": payload, "mime_type": "text/plain"})
        self.assertEqual(created.status_code, 201)
        file_id = self.json(created)["file"]["id"]
        self.assertEqual(self.client.get(f"/api/files/{file_id}").data, b"json-file")

        broken = self.client.post("/api/files", json={"filename": "bad.txt", "content_b64": "!!!"})
        self.assertEqual(broken.status_code, 400)

    def test_post_cascade_deletes_upload_from_disk(self):
        post = self.json(self.client.post("/api/posts", json={"title": "파일 글"}))["post"]
        upload = self.client.post(
            "/api/files",
            data={"file": (io.BytesIO(b"disk-check"), "disk.txt"), "post_id": post["id"]},
            content_type="multipart/form-data",
        )
        file_id = self.json(upload)["file"]["id"]
        stored = list((Path(DATA_DIR) / "uploads").glob(f"{file_id}*"))
        self.assertEqual(len(stored), 1)
        self.client.delete(f"/api/posts/{post['id']}")
        self.assertEqual(list((Path(DATA_DIR) / "uploads").glob(f"{file_id}*")), [])


    # ── 보안 ──────────────────────────────────────────────
    def test_security_headers(self):
        for path in ("/", "/api/health"):
            response = self.client.get(path)
            self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(response.headers.get("X-Frame-Options"), "SAMEORIGIN")
            self.assertEqual(response.headers.get("Referrer-Policy"), "no-referrer")
            self.assertIn("camera=()", response.headers.get("Permissions-Policy", ""))
        page = self.client.get("/")
        self.assertIn("default-src 'self'", page.headers.get("Content-Security-Policy", ""))

    def test_rate_limit_returns_429_with_retry_after(self):
        server.configure_rate_limits(120, 2)
        try:
            first = self.client.post("/api/logs", json={"rule_name": "a", "status": "success"})
            second = self.client.post("/api/logs", json={"rule_name": "b", "status": "success"})
            third = self.client.post("/api/logs", json={"rule_name": "c", "status": "success"})
            self.assertEqual(first.status_code, 201)
            self.assertEqual(second.status_code, 201)
            self.assertEqual(third.status_code, 429)
            self.assertGreaterEqual(int(third.headers.get("Retry-After", "0")), 1)
            self.assertEqual(json.loads(third.data)["error"]["code"], "rate_limited")

            status = self.client.get("/api/security/status")
            body = self.json(status)
            self.assertGreaterEqual(body["blocked_total"], 1)
            self.assertTrue(any(event["reason"] == "rate_limit" for event in body["events"]))
        finally:
            server.configure_rate_limits(120, 30)

    def test_upload_rejects_path_traversal_and_disallowed_types(self):
        traversal = self.client.post(
            "/api/files",
            data={"file": (io.BytesIO(b"secret"), "../../etc/passwd.txt")},
            content_type="multipart/form-data",
        )
        self.assertEqual(traversal.status_code, 201)
        meta = self.json(traversal)["file"]
        self.assertEqual(meta["filename"], "passwd.txt")
        self.assertNotIn("..", meta["filename"])
        self.assertNotIn("/", meta["filename"])

        for name in ("evil.html", "evil.svg", "evil.js", "noextension"):
            rejected = self.client.post(
                "/api/files",
                data={"file": (io.BytesIO(b"<script>alert(1)</script>"), name)},
                content_type="multipart/form-data",
            )
            self.assertEqual(rejected.status_code, 415, name)

        files_on_disk = [path.name for path in (Path(DATA_DIR) / "uploads").iterdir()]
        self.assertTrue(all("passwd" not in name or name.startswith("file_") for name in files_on_disk))
        self.assertFalse(any(path.name.startswith("passwd") for path in (Path(DATA_DIR) / "uploads").iterdir()))

    def test_large_request_is_rejected(self):
        response = self.client.post(
            "/api/posts",
            data=b"x" * (190 * 1024),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 413)
        self.assertIn("error", self.json(response))

    def test_sql_injection_string_is_stored_literally(self):
        payload = "x'); DROP TABLE rules;--"
        created = self.client.post("/api/rules", json={"name": payload, "package_name": "com.sqli.test", "selector": '[text="a"]'})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(self.json(created)["rule"]["name"], payload)
        # 테이블이 살아 있고 시드 규칙이 그대로다.
        rules = self.json(self.client.get("/api/rules"))["rules"]
        self.assertGreaterEqual(len(rules), 3)

    # ── 테트리스 ──────────────────────────────────────────
    def test_tetris_load_and_rooms(self):
        load = self.json(self.client.get("/api/load"))
        self.assertIn("tetris", load)
        self.assertGreaterEqual(len(load["tetris"]["rooms"]), 2)
        self.assertGreaterEqual(len(load["tetris"]["leaderboard"]), 3)
        self.assertIn("false", json.dumps(load["tetris"]["ai_status"]["enabled"]).lower())

        rooms = self.json(self.client.get("/api/tetris/rooms"))
        self.assertGreaterEqual(rooms["total"], 2)
        self.assertIn("upstream", rooms)

        created = self.client.post("/api/tetris/rooms", json={"name": "보안 테스트 방", "max_players": 2})
        self.assertEqual(created.status_code, 201)
        room = self.json(created)["room"]
        self.assertEqual(room["players"], 1)
        self.assertEqual(self.client.post("/api/tetris/rooms", json={"name": "보안 테스트 방"}).status_code, 409)

        joined = self.client.post(f"/api/tetris/rooms/{room['id']}/join", json={"player": "게스트"})
        self.assertEqual(joined.status_code, 200)
        full = self.client.post(f"/api/tetris/rooms/{room['id']}/join", json={"player": "게스트2"})
        self.assertEqual(full.status_code, 409)
        self.assertEqual(self.client.post("/api/tetris/rooms/none/join", json={}).status_code, 404)

    def test_tetris_scores_and_ranking(self):
        submit = self.client.post("/api/tetris/score", json={"player": "예링", "score": 4321, "lines": 9, "level": 2, "room_id": "room_seed_ai"})
        self.assertEqual(submit.status_code, 201)
        body = self.json(submit)
        self.assertGreaterEqual(body["rank"], 1)

        leaderboard = self.json(self.client.get("/api/tetris/score?room_id=room_seed_ai&limit=5"))
        self.assertTrue(leaderboard["leaderboard"])
        self.assertEqual(leaderboard["leaderboard"][0]["score"] >= 4321, True)
        self.assertLessEqual(len(leaderboard["leaderboard"]), 5)

        self.assertEqual(self.client.post("/api/tetris/score", json={"player": "x", "score": -1}).status_code, 400)
        self.assertEqual(self.client.post("/api/tetris/score", json={"player": "x", "score": "100"}).status_code, 400)
        self.assertEqual(self.client.get("/api/tetris/score?limit=abc").status_code, 400)

    def test_tetris_ai_status(self):
        initial = self.json(self.client.get("/api/tetris/ai-status"))
        self.assertFalse(initial["ai_status"]["enabled"])

        updated = self.client.post("/api/tetris/ai-status", json={"enabled": True, "speed": 140, "moves": 12, "score": 900, "last_command": "drop"})
        self.assertEqual(updated.status_code, 200)
        status = self.json(updated)["ai_status"]
        self.assertTrue(status["enabled"])
        self.assertEqual(status["speed"], 140)
        self.assertEqual(status["moves"], 12)

        bad = self.client.post("/api/tetris/ai-status", json={"enabled": "yes"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.post("/api/tetris/ai-status", json={"enabled": True, "speed": 5}).status_code, 400)
        self.assertEqual(self.json(self.client.get("/api/load"))["tetris"]["ai_status"]["enabled"], True)

    def test_persistence_between_clients(self):
        self.create_rule(name="영속 규칙", package_name="com.persist.app")
        new_client = server.app.test_client()
        rules = self.json(new_client.get("/api/rules"))["rules"]
        self.assertTrue(any(rule["name"] == "영속 규칙" for rule in rules))

    def test_unknown_route_and_method(self):
        self.assertEqual(self.client.get("/api/nope").status_code, 404)
        self.assertEqual(self.client.get("/api/rules/ghost/toggle").status_code, 405)


if __name__ == "__main__":
    unittest.main(verbosity=2)
