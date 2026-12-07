# 보안 · DDoS 방어

이 앱은 피클 미니앱(백엔드 있음)과 정적 브라우저(백엔드 없음) 두 모드로 동작한다. 보안 계층은 **서버 모드**에 적용된다.

## 1. 레이트 리밋 (SQLite 슬라이딩 윈도우)

- 키: `ip:<IP>` + `user:<X-User>` (헤더가 있을 때)
- 한도: 읽기 **120회/분**, 쓰기 **30회/분** (환경 변수 `RATE_READ_PER_MIN` / `RATE_WRITE_PER_MIN`)
- 초과: `429 Too Many Requests` + `Retry-After` + 보안 이벤트 기록
- `/api/health` 는 한도를 소모하지 않는다.
- `TRUST_PROXY=1` 일 때만 `X-Forwarded-For` 첫 IP 를 신뢰한다. 오리진이 직접 노출되면 위조로 우회할 수 있으므로 Cloudflare/Nginx 뒤에서만 켠다.

```bash
RATE_READ_PER_MIN=120 RATE_WRITE_PER_MIN=30 TRUST_PROXY=1 python app.py
```

## 2. 요청·업로드 방어

| 항목 | 값/동작 |
|---|---|
| 본문 상한 | 180KB (`MAX_CONTENT_LENGTH`) — 초과 시 413 |
| 파일 상한 | 96KB — Base64 팽창 고려 |
| 허용 확장자 | png, jpg/jpeg, gif, webp, txt, md, csv, json, pdf, zip |
| 금지 | svg/html/js/exe 등 실행 가능 형식 → 415 |
| 파일명 | 경로 구분자·`..`·제어문자 제거, 120자 제한, 저장은 id 이름 |
| 다운로드 | 항상 `attachment`(이미지 미리보기만 inline) + `nosniff` + `X-Download-Options: noopen` |
| SQL | 모든 쿼리 파라미터 바인딩(`?`) — 문자열 결합 없음 |

## 3. 응답 헤더

- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: SAMEORIGIN`
- `Referrer-Policy: no-referrer`
- `Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=()`
- HTML CSP: `default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'`
- `Cross-Origin-Opener-Policy: same-origin`

## 4. 클라이언트 XSS

- 모든 사용자 입력은 `esc()` 를 거쳐 `innerHTML` 에 들어가거나, `textContent` 로만 출력한다.
- 게시글·규칙·프로필·파일명·AI 로그가 대상.
- AI 로그는 `document.createElement` + `textContent` 로만 만든다.

## 5. 보안 상태 API

```http
GET /api/security/status
```

```json
{
  "ok": true,
  "limits": { "read": 120, "write": 30 },
  "max_body_bytes": 184320,
  "max_file_bytes": 98304,
  "allowed_extensions": [".csv", ".gif", ".jpg", "..."],
  "blocked_total": 3,
  "totals": { "rate_limit": 2, "blocked_upload": 1 },
  "events": [{ "ts": "...", "ip": "203.0.113.7", "path": "/api/logs", "reason": "rate_limit" }]
}
```

대시보드 운영 탭의 **보안 · 요청 한도** 카드가 이 값을 보여 준다.

## 6. 인프라

- `deploy/nginx-ddos.conf`: `limit_req_zone`·`limit_conn_zone`·`client_max_body_size 180k`·프록시 타임아웃
- `deploy/CLOUDFLARE.md`: WAF 레이트 룰, Bot Fight, 실제 IP 복원, 오리진 방화벽
- 앱은 기본적으로 `127.0.0.1` 바인딩. 공개는 Nginx/CDN 뒤에서만.

## 7. 자동 검증

`tests/test_api.py`:
- 429 + `Retry-After`, 보안 이벤트 기록
- 경로 탐색 파일명(`../../etc/passwd.txt`) 무해화
- `.html`/`.svg`/`.js` 업로드 거부(415)
- 190KB 요청 거부(413)
- SQLi 문자열이 그대로 저장되고 테이블이 살아 있음
- 보안 헤더 존재

`tests/ui_check.py`:
- `<img onerror>`·`<script>` 제목이 DOM 을 오염시키지 않음
- 보안 카드 표시, 429/오류 콘솔 0건
