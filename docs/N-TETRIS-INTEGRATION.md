# N-Tetris WebSocket 서버 연동 가이드

이 미니앱의 테트리스는 **혼자 하는 연습 모드 + AI 자동 플레이**다.
`/workspace/N-Tetris-repo/packages/server` 의 WebSocket 멀티 서버(방·대전·아이템)와 붙이려면 아래를 따른다.

## 1. 서버 실행

```bash
cd /workspace/N-Tetris-repo
npm install
npm run build -w @ntetris/server
PORT=3001 npm run start -w @ntetris/server
# 기본: ws://127.0.0.1:3001
```

- `PORT` 환경 변수로 포트를 바꾼다(기본 3001).
- 정적 클라이언트(`packages/client/dist`)도 같은 서버가 서빙한다.
- 상시 운영은 systemd/pm2 + Nginx WebSocket 프록시(`Upgrade`/`Connection` 헤더)로 둔다.

## 2. 이 앱과 연결

`app.py` 실행 시 환경 변수로 주소를 준다.

```bash
TETRIS_WS_URL=wss://tetris.example.com/ws python app.py
```

- `/api/load`, `/api/tetris/rooms`, `/api/tetris/ai-status` 응답의 `upstream` 에 그대로 노출된다.
- 게임 화면의 방 카드 아래에 `외부 WS: …` 로 표시된다.
- **자동 연결은 하지 않는다.** 브라우저에서 임의 WebSocket 에 붙으면 혼합 콘텐츠·인증 문제가 생기므로, 연결은 클라이언트 통합 지점에서 명시적으로 만든다.

## 3. 프로토콜 (N-Tetris `@ntetris/core`)

클라이언트 → 서버:

```ts
{ t: 'hello', protocol: 1, name: '예링', avatarId: 'default' }
{ t: 'listRooms' }
{ t: 'createRoom', name: 'AI 연습', mode: 'solo', teamMode: 'none', maxPlayers: 2 }
{ t: 'joinRoom', roomId, name: '예링' }
{ t: 'ready', ready: true }
{ t: 'input', action: { type: 'move' | 'rotate' | 'softDrop' | 'hardDrop', ... } }
```

서버 → 클라이언트:

```ts
{ t: 'welcome', id, rooms, users }
{ t: 'rooms', rooms }
{ t: 'room', room }        // 방 상태
{ t: 'start', room, seed }
{ t: 'snapshot', tick, players }
{ t: 'effects', events }   // clear, attack, ko …
{ t: 'finished', winnerIds, ranking }
```

전체 타입: `/workspace/N-Tetris-repo/packages/core/src/protocol.ts`.

## 4. 연동 방식 3가지

### A. iframe 링크 (가장 단순)
운영 콘솔의 게임 탭에 N-Tetris 클라이언트를 iframe 으로 넣고, 점수만 이 앱의 `/api/tetris/score` 로 보낸다.

```html
<iframe src="https://tetris.example.com/" title="N-Tetris 멀티"
        style="width:100%;aspect-ratio:4/3;border:0;border-radius:14px"></iframe>
```

```js
// N-Tetris 클라이언트에서 finished 이벤트를 받았을 때
fetch('/api/tetris/score', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ player: '예링', room_id: 'ntetris', score, lines, level })
});
```

### B. WebSocket 브리지 (권장)
같은 오리진의 작은 프록시가 WS 를 중계하고, `finished` 메시지를 점수 API 로 변환한다.

```python
# 예시: aiohttp/websockets 프록시의 핵심부 (별도 프로세스)
async def pump(client_ws, upstream_url):
    async with websockets.connect(upstream_url) as server_ws:
        async def to_server():
            async for message in client_ws:
                await server_ws.send(message)
        async def to_client():
            async for message in server_ws:
                data = json.loads(message)
                if data.get("t") == "finished":
                    requests.post("http://127.0.0.1:8000/api/tetris/score", json={
                        "player": player_name, "room_id": room_id,
                        "score": data["ranking"][0]["score"], "lines": 0, "level": 1,
                    }, timeout=3)
                await client_ws.send(message)
        await asyncio.gather(to_server(), to_client())
```

### C. 서버 간 동기화
N-Tetris 서버가 끝난 경기의 `finished` 를 웹훅/Redis 로 받아 이 앱의 `/api/tetris/score` 에 기록한다.
같은 SQLite 를 공유하지 말고 HTTP 로만 연결한다(라이선스·장애 경계).

## 5. 운영 체크
- WSS(HTTPS) 뒤에서만 연결. 혼합 콘텐츠 차단.
- `Origin` 허용 목록, 초당 메시지 제한, 최대 프레임 크기 제한.
- 점수 API 는 레이트 리밋(쓰기 30/분)과 서버 검증(점수 범위)을 이미 적용한다.
- N-Tetris 서버는 GPLv3 계열이므로 이 저장소에 코드를 복사하지 않고 **별도 프로세스**로 둔다.
