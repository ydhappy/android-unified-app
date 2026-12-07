# 통합 운영 콘솔 (미니앱 · 단독 웹앱)

GKD 규칙 · v2rayNG 프로필 · Termux 태스크 · 노트/파일 · **테트리스(AI 자동 플레이)** 를 한 화면에서 관리하는 **하나의 HTML 페이지**입니다.
피클 미니앱으로 열든, Render/VPS/Docker 에 올린 일반 웹사이트로 열든, 파일을 그냥 더블클릭해 열든 동작합니다.

## 세 가지 실행 모드

| 모드 | 감지 방법 | 저장 | 표시 |
|---|---|---|---|
| 피클 미니앱 | 앱이 `window.initialData` 주입 | SQLite (Flask) | `서버 연동` |
| 단독 Flask | 페이지의 `ua-backend=server` 표식 | SQLite | `서버 연동` |
| 정적 호스팅 / 파일 열기 | 표식이 `static` | `localStorage` | `브라우저 단독` |

- 정적 모드에서는 API 가 없으므로 **존재하지 않는 주소를 찔러 404 를 만들지 않는다.** 모든 탭이 JS 로컬 구현으로 동작한다.
- 두 모드 모두 글 작성·파일 업로드/미리보기/다운로드/삭제, 규칙 CRUD, 프로필 Base64 구독, 태스크 상태 변경이 된다.
- 로컬 모드 데이터는 키별(`uap.v1:rule:<id>`, `uap.v1:index:rules`, …)로 저장해 한 항목 수정이 다른 항목을 덮지 않는다.

## 실행

```bash
pip install -r requirements.txt
python app.py            # http://127.0.0.1:5000
```

정적 모드로 확인하려면:

```bash
python -m http.server 8000     # index.html 만 서빙 (API 없음)
```

## 배포

- **Render**: `render.yaml` 포함. 기본은 무료 플랜(`plan: free`)으로, 영구 디스크가 없어 SQLite·업로드는 재시작·재배포 시 사라진다(`DATA_DIR=/tmp/data`). 데이터를 보존하려면 유료 플랜 + 디스크를 붙이고 `DATA_DIR` 을 디스크 경로로 바꾼다.
- 무료 웹 서비스 설정: Language `Python 3`, Region `Singapore`, Build `pip install -r requirements.txt`, Start `gunicorn app:app --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 60`, 환경변수 `TRUST_PROXY=1`·`TETRIS_WS_URL`.
- **Docker**:
  ```bash
  docker build -t unified-ops .
  docker run -p 8000:8000 -v unified-data:/data unified-ops
  ```
- **VPS**: gunicorn `app:app --bind 0.0.0.0:8000 --workers 2 --threads 4`.
- `DATA_DIR` 로 SQLite·업로드 위치를 바꾼다(기본: 현재 작업 디렉터리).

## API

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/` | 페이지 (Flask 는 `ua-backend=server` 표식 주입) |
| GET | `/api/load` | `window.initialData` 용 결정적 스냅샷 |
| GET | `/api/dashboard` | 스냅샷 + 서버 시각 |
| GET | `/api/rules` · `/api/rules/export` | 규칙 목록 · GKD 구독 문서 |
| POST | `/api/rules` / `POST /api/rules/<id>/toggle` / `DELETE /api/rules/<id>` | 규칙 CRUD |
| GET | `/api/proxies` · `/api/proxies/subscribe` | 프로필 · Base64 구독 |
| POST | `/api/proxies` / `POST /api/proxies/<id>/toggle` / `DELETE /api/proxies/<id>` | 프로필 CRUD |
| GET | `/api/tasks` / `POST /api/tasks` / `POST /api/tasks/<id>/status` / `DELETE /api/tasks/<id>` | 태스크 |
| POST | `/api/logs` | 실행 로그 |
| GET/POST | `/api/posts` · `DELETE /api/posts/<id>` | 글 |
| POST | `/api/files` (multipart 또는 JSON Base64) | 파일 업로드 |
| GET | `/api/files/<id>` (`?inline=1` 미리보기) | 파일 다운로드 |
| GET/POST | `/api/tetris/rooms` · `POST /api/tetris/rooms/<id>/join` | 방 목록·생성·입장 |
| GET/POST | `/api/tetris/score` | 점수 저장·랭킹 |
| GET/POST | `/api/tetris/ai-status` | AI 자동화 상태·텔레메트리 |
| GET | `/api/security/status` | 레이트 리밋·차단 이벤트 |
| DELETE | `/api/files/<id>` | 파일 삭제 |

오류는 `{"error": {"code", "message"}}` 로 통일한다.

## 테트리스 · AI 자동화

- 10×20 보드, 다음 블록, 줄 삭제 점수(100/300/500/800 × 레벨), 게임 오버/재시작.
- PC: 방향키·스페이스, 모바일: 48px+ 터치 패드(←/⟳/→/↓/드롭).
- **AI 자동 플레이**: 모든 회전·열을 시뮬레이션해 `줄 +0.76, 높이 −0.51, 구멍 −0.36, 요철 −0.18` 휴리스틱으로 최적 배치를 고른다. 속도 60~600ms.
- AI 명령은 화면 로그에 실시간 표시되고, 4초마다 묶어 `/api/logs`(또는 로컬 로그)에 기록된다.
- AI 상태는 `/api/tetris/ai-status` 로 서버에 남는다.
- **GKD 프리셋**: `테트리스 AI 자동 조작` 규칙을 생성/토글해 접근성 자동화와 연결한다.
- 방/랭킹: 방 생성·입장, 점수 저장, 상위 5명 표시. 로컬 모드에서도 동일하게 동작.

N-Tetris 멀티 서버 연동은 [`docs/N-TETRIS-INTEGRATION.md`](docs/N-TETRIS-INTEGRATION.md).

## 보안

- SQLite 슬라이딩 윈도우 레이트 리밋(읽기 120/분, 쓰기 30/분) → 429 + `Retry-After`
- 180KB 본문/96KB 파일, 확장자 화이트리스트(실행 가능 형식 차단), 경로 탐색 파일명 정제
- CSP·nosniff·SAMEORIGIN·Permissions-Policy
- 클라이언트는 모든 사용자 입력을 `esc()`/`textContent` 로만 렌더링
- 자세한 내용: [`docs/SECURITY.md`](docs/SECURITY.md)

## 파일 제한

- 파일 1개 **96KB** (요청 한도 192KB, Base64 팽창 고려).
- 본문 8,000자.
- 글 삭제 시 첨부 파일과 디스크 파일을 함께 지운다.

## 검증

```bash
python3 tests/test_api.py     # 14개 API 테스트
python3 tests/ui_check.py     # 서버/로컬 × 모바일/데스크톱 Playwright
```

마지막 결과: API 22/22(보안·테트리스 포함), UI 255/255(서버·로컬 × 모바일·데스크톱 + file://), 콘솔 오류 0, HTTP 500 0, 가로 오버플로 0.
스크린샷은 `screenshots/` 에 있습니다.

## 디자인 메모

- 모바일 세로를 먼저 설계했다. 하단 5탭(엄지 범위), 44px 이상 터치 타깃, `env(safe-area-inset-bottom)`.
- 데스크톱에서는 탭이 왼쪽 레일로 바뀌고 본문이 2열로 펼쳐진다(`<html data-wide>`).
- 라이트/다크를 각각 토큰으로 정의했고, 외부 CDN·웹폰트를 쓰지 않는다(정적 배포에서도 그대로 동작).
- `alert`·`confirm`·`prompt` 를 쓰지 않고, 삭제는 카드 안 인라인 확인으로 처리한다.
- `prompt:` 링크는 피클 밖에서 가로채 요청 문구를 복사할 수 있는 시트를 띄운다.
