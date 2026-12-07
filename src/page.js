/* 통합 운영 콘솔 — 페이지 스크립트 (index.html 에 인라인으로 들어간다) */
(() => {
  "use strict";

  const PREFIX = "uap.v1:";
  const INJECTED = typeof window.initialData === "object" && window.initialData !== null;
  const BACKEND_MARKER = (document.querySelector('meta[name="ua-backend"]') || {}).content === "server";
  const MAX_FILE = 96 * 1024;
  const MAX_BODY = 8000;

  const state = {
    mode: null, // "server" | "local"
    data: null,
    view: "ops",
    filters: { tasks: "all" },
    queries: { rules: "", notes: "" },
    expanded: new Set(),
    pendingDelete: null,
    busy: false,
    error: "",
    tetrisRoomId: "",
    tetrisSpeed: 220,
  };

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const esc = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);

  const fmtInt = (value) => new Intl.NumberFormat("ko-KR").format(Number(value) || 0);

  function relTime(iso) {
    if (!iso) return "—";
    const time = new Date(iso).getTime();
    if (Number.isNaN(time)) return "—";
    const diff = Math.max(0, Date.now() - time) / 1000;
    if (diff < 60) return "방금 전";
    if (diff < 3600) return `${Math.floor(diff / 60)}분 전`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}시간 전`;
    if (diff < 86400 * 7) return `${Math.floor(diff / 86400)}일 전`;
    return fullDate(iso);
  }

  function fullDate(iso) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "—";
    return `${date.getMonth() + 1}월 ${date.getDate()}일 ${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  }

  function bytes(size) {
    const value = Number(size) || 0;
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
    return `${(value / 1024 / 1024).toFixed(1)} MB`;
  }

  function b64utf8(text) {
    const bytes = new TextEncoder().encode(String(text));
    let binary = "";
    for (let index = 0; index < bytes.length; index += 0x8000) {
      binary += String.fromCharCode.apply(null, bytes.subarray(index, index + 0x8000));
    }
    return btoa(binary);
  }

  function newId(prefix) {
    return `${prefix}_${Math.random().toString(16).slice(2, 10)}`;
  }

  function safeText(value, max = 400) {
    return String(value ?? "").trim().slice(0, max);
  }

  /* ──────────────────────────────────────────────────────────
     로컬 저장소 (피클/서버가 없는 브라우저 단독 모드)
     ────────────────────────────────────────────────────────── */
  const memoryStore = new Map();

  const LS = {
    get(key) {
      if (memoryStore.has(key)) return memoryStore.get(key);
      try {
        const raw = localStorage.getItem(PREFIX + key);
        return raw === null ? null : JSON.parse(raw);
      } catch {
        return null;
      }
    },
    set(key, value) {
      memoryStore.set(key, value);
      try {
        localStorage.setItem(PREFIX + key, JSON.stringify(value));
      } catch (error) {
        // 저장 공간이 없으면 파일 본문은 반드시 알려 준다. 나머지는 이번 세션에만 유지.
        if (key.startsWith("fileData:")) {
          throw new Error("브라우저 저장 공간이 부족합니다. 파일을 지우거나 더 작은 파일을 선택하세요.");
        }
      }
    },
    remove(key) {
      memoryStore.delete(key);
      try {
        localStorage.removeItem(PREFIX + key);
      } catch {
        /* 무시 */
      }
    },
  };

  const KIND = { rules: "rule", proxies: "proxy", tasks: "task", posts: "post", files: "file" };

  function idx(kind) {
    return LS.get(`index:${kind}`) || [];
  }
  function list(kind) {
    return idx(kind).map((id) => LS.get(`${kind}:${id}`)).filter(Boolean);
  }
  function put(kind, item) {
    const index = idx(kind);
    if (!index.includes(item.id)) {
      index.push(item.id);
      LS.set(`index:${kind}`, index);
    }
    LS.set(`${kind}:${item.id}`, item);
    return item;
  }
  function drop(kind, id) {
    LS.set(`index:${kind}`, idx(kind).filter((value) => value !== id));
    LS.remove(`${kind}:${id}`);
  }

  const SEED_SVG = `<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360" viewBox="0 0 640 360">
<rect width="640" height="360" fill="#0d1418"/>
<g fill="none" stroke="#4ade9f" stroke-width="2">
<circle cx="320" cy="180" r="54"/><circle cx="150" cy="180" r="34"/><circle cx="490" cy="180" r="34"/>
<path d="M184 180h82M374 180h82"/>
</g>
<text x="320" y="186" text-anchor="middle" fill="#edeae2" font-family="monospace" font-size="16">HUB</text>
<text x="150" y="186" text-anchor="middle" fill="#8e9aa5" font-family="monospace" font-size="12">GKD</text>
<text x="490" y="186" text-anchor="middle" fill="#8e9aa5" font-family="monospace" font-size="12">VPN</text>
<text x="320" y="320" text-anchor="middle" fill="#5f7183" font-family="monospace" font-size="12">UNIFIED OPS / topology</text>
</svg>`;

  function ensureSeed() {
    if (LS.get("seeded") === "1") return;
    const rules = [
      { id: "rule_seed_skip", name: "인스타그램 스토리 광고 건너뛰기", package_name: "com.instagram.android", app_name: "인스타그램", group_name: "광고 닫기", category: "광고·팝업", selector: '[text="건너뛰기"][clickable=true]', action_max: 3, match_time: 10000, enabled: true, notes: "스토리 상단의 건너뛰기 버튼. 최대 3회.", created_at: "2026-12-07T08:01:00+09:00" },
      { id: "rule_seed_popup", name: "쿠팡 앱 팝업 닫기", package_name: "com.coupang.mobile", app_name: "쿠팡", group_name: "광고 닫기", category: "광고·팝업", selector: '[vid="popup_close"] < [vid="popup_container"]', action_max: 1, match_time: 8000, enabled: true, notes: "실행 직후 뜨는 이벤트 팝업의 X 버튼.", created_at: "2026-12-07T08:02:00+09:00" },
      { id: "rule_seed_agree", name: "카카오T 약관 전체 동의", package_name: "com.kakaomobility.kakaot", app_name: "카카오 T", group_name: "가입·약관", category: "가입 흐름", selector: '[text="모두 동의"][clickable=true]', action_max: 1, match_time: 15000, enabled: false, notes: "약관 화면이 다시 나올 때만 켠다.", created_at: "2026-12-07T08:03:00+09:00" },
    ];
    const proxies = [
      { id: "prx_seed_seoul", name: "서울-01 · VLESS", protocol: "vless", address: "seoul1.example.net", port: 443, uuid: "6f0f6a1e-3d7a-4a1f-9a41-5b1c2d3e4f50", password: "", security: "tls", sni: "seoul1.example.net", network: "ws", path: "/ws", host: "seoul1.example.net", tags: ["kr", "primary"], enabled: true, created_at: "2026-12-07T08:04:00+09:00" },
      { id: "prx_seed_tokyo", name: "도쿄-01 · VMess", protocol: "vmess", address: "tokyo1.example.net", port: 443, uuid: "b3c8d9e0-1f2a-4b3c-8d4e-5f6a7b8c9d01", password: "", security: "tls", sni: "tokyo1.example.net", network: "ws", path: "/ray", host: "tokyo1.example.net", tags: ["jp", "backup"], enabled: true, created_at: "2026-12-07T08:05:00+09:00" },
    ];
    const tasks = [
      { id: "tsk_seed_packages", device_id: "pixel-8", title: "설치된 패키지 목록 저장", command: "pm list packages | sort > ~/packages.txt", status: "done", output: "417 packages", created_at: "2026-12-07T07:10:00+09:00", updated_at: "2026-12-07T07:10:30+09:00" },
      { id: "tsk_seed_storage", device_id: "pixel-8", title: "저장공간 사용량 확인", command: "du -sh ~ 2>/dev/null | cut -f1", status: "running", output: "", created_at: "2026-12-07T07:40:00+09:00", updated_at: "2026-12-07T07:40:05+09:00" },
      { id: "tsk_seed_battery", device_id: "*", title: "Termux 배터리 최적화 예외 확인", command: "dumpsys deviceidle whitelist | grep -i termux || echo 'not-whitelisted'", status: "queued", output: "", created_at: "2026-12-07T07:45:00+09:00", updated_at: "2026-12-07T07:45:00+09:00" },
    ];
    const posts = [
      { id: "post_seed_1", title: "이번 주 운영 점검 메모", body: "1. GKD 규칙 3종 중 '카카오T 약관'은 꺼 둔 상태 — 앱 업데이트 후 다시 확인.\n2. 프록시는 서울 노드를 기본으로, 도쿄는 백업.\n3. Termux 태스크는 배터리 최적화 예외부터 처리.", author: "예링", created_at: "2026-12-07T07:20:00+09:00" },
      { id: "post_seed_2", title: "GKD 선택자 정리", body: '[text="건너뛰기"][clickable=true] → 글자와 클릭 가능 여부를 함께 본다.\n[vid="popup_close"] < [vid="popup_container"] → 부모 컨테이너 안의 닫기 버튼.', author: "예링", created_at: "2026-12-07T07:05:00+09:00" },
    ];
    rules.forEach((item) => put("rule", item));
    proxies.forEach((item) => put("proxy", item));
    tasks.forEach((item) => put("task", item));
    posts.forEach((item) => put("post", item));

    const dataUrl = `data:image/svg+xml;base64,${b64utf8(SEED_SVG)}`;
    put("file", {
      id: "file_seed_topology",
      post_id: "post_seed_1",
      filename: "unified-topology.svg",
      mime_type: "image/svg+xml",
      size_bytes: new Blob([SEED_SVG]).size,
      is_image: true,
      created_at: "2026-12-07T07:21:00+09:00",
    });
    LS.set("fileData:file_seed_topology", dataUrl);
    LS.set("seeded", "1");
  }

  function localFileData(id) {
    return LS.get(`fileData:${id}`) || "";
  }

  const PRESET_NAME = "테트리스 AI 자동 조작";

  function ensureTetrisSeed() {
    if (LS.get("tetris:seeded") === "1") return;
    LS.set("tetris:rooms", [
      { id: "room_seed_ai", name: "AI 연습실", host: "예링", status: "waiting", max_players: 6, players: 1, created_at: "2026-12-07T08:06:00+09:00" },
      { id: "room_seed_duo", name: "2인 대전", host: "게스트", status: "waiting", max_players: 2, players: 0, created_at: "2026-12-07T08:07:00+09:00" },
    ]);
    LS.set("tetris:scores", [
      { id: "score_seed_1", room_id: "room_seed_ai", player: "예링", score: 12800, lines: 24, level: 3, created_at: "2026-12-07T07:55:00+09:00" },
      { id: "score_seed_2", room_id: "room_seed_ai", player: "AI-튜터", score: 9600, lines: 18, level: 2, created_at: "2026-12-07T07:40:00+09:00" },
      { id: "score_seed_3", room_id: "room_seed_duo", player: "게스트", score: 5400, lines: 11, level: 2, created_at: "2026-12-07T07:22:00+09:00" },
    ]);
    LS.set("tetris:ai", { enabled: false, speed: 220, moves: 0, score: 0, last_command: "", updated_at: "2026-12-07T08:08:00+09:00" });
    LS.set("tetris:seeded", "1");
  }

  function localTetris() {
    ensureTetrisSeed();
    const rooms = LS.get("tetris:rooms") || [];
    const scores = (LS.get("tetris:scores") || []).slice().sort((a, b) => b.score - a.score);
    return {
      rooms,
      leaderboard: scores.slice(0, 10),
      ai_status: LS.get("tetris:ai") || { enabled: false, speed: 220, moves: 0, score: 0, last_command: "", updated_at: "" },
      upstream: { ws_url: "", enabled: false, protocol: "ntetris-ws" },
    };
  }

  function buildLocalData() {
    ensureSeed();
    const rules = list("rule").map((rule) => ({ ...rule, enabled: Boolean(rule.enabled) }));
    const proxies = list("proxy").map((proxy) => ({ ...proxy, enabled: Boolean(proxy.enabled), tags: Array.isArray(proxy.tags) ? proxy.tags : [] }));
    const tasks = list("task").slice().sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
    const posts = list("post").slice().sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
    const files = list("file");
    const logs = LS.get("logs") || [
      { id: "log_seed_1", rule_name: "인스타그램 스토리 광고 건너뛰기", package_name: "com.instagram.android", status: "success", detail: "건너뛰기 버튼 클릭 (1/3)", created_at: "2026-12-07T07:48:00+09:00" },
      { id: "log_seed_2", rule_name: "쿠팡 앱 팝업 닫기", package_name: "com.coupang.mobile", status: "success", detail: "팝업 닫기 완료", created_at: "2026-12-07T07:31:00+09:00" },
      { id: "log_seed_3", rule_name: "카카오T 약관 전체 동의", package_name: "com.kakaomobility.kakaot", status: "disabled", detail: "규칙이 꺼져 있음", created_at: "2026-12-07T07:12:00+09:00" },
      { id: "log_seed_4", rule_name: "인스타그램 스토리 광고 건너뛰기", package_name: "com.instagram.android", status: "skipped", detail: "이미 사라진 노드", created_at: "2026-12-07T06:58:00+09:00" },
    ];

    const postsWithFiles = posts.map((post) => ({
      ...post,
      files: files
        .filter((file) => file.post_id === post.id)
        .map((file) => ({
          id: file.id,
          filename: file.filename,
          mime_type: file.mime_type,
          size_bytes: file.size_bytes,
          is_image: Boolean(file.is_image),
          created_at: file.created_at,
        })),
    }));

    const stats = {
      rules: rules.length,
      rules_enabled: rules.filter((rule) => rule.enabled).length,
      proxies: proxies.length,
      proxies_enabled: proxies.filter((proxy) => proxy.enabled).length,
      tasks: tasks.length,
      tasks_queued: tasks.filter((task) => task.status === "queued").length,
      tasks_running: tasks.filter((task) => task.status === "running").length,
      tasks_done: tasks.filter((task) => task.status === "done").length,
      posts: posts.length,
      files: files.length,
      logs: logs.length,
    };

    return {
      app: {
        name: "통합 운영 콘솔",
        version: "1.0.0",
        modules: [
          { id: "gkd", name: "GKD 접근성", detail: "규칙 구독", state: "ready" },
          { id: "proxy", name: "v2rayNG 프록시", detail: "Base64 구독", state: stats.proxies_enabled ? "ready" : "idle" },
          { id: "termux", name: "Termux 런타임", detail: "태스크 큐", state: "ready" },
          { id: "notes", name: "노트 · 파일", detail: "브라우저 저장소", state: "ready" },
        ],
      },
      rules,
      proxies,
      tasks,
      logs,
      posts: postsWithFiles,
      stats,
      limits: { file_bytes: MAX_FILE, body_chars: MAX_BODY },
      tetris: localTetris(),
    };
  }

  /* ──────────────────────────────────────────────────────────
     서버 통신
     ────────────────────────────────────────────────────────── */
  async function api(path, options = {}) {
    const { method = "GET", body } = options;
    let response;
    try {
      response = await fetch(path, {
        method,
        headers: body === undefined ? {} : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
        cache: "no-store",
      });
    } catch {
      throw new Error("서버에 연결하지 못했습니다. 네트워크를 확인하세요.");
    }
    const text = await response.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = null;
    }
    if (!response.ok) {
      throw new Error(data && data.error ? data.error.message : `요청 실패 (${response.status})`);
    }
    return data;
  }

  async function refresh({ silent = false } = {}) {
    if (state.mode === "server") {
      try {
        const data = await api("api/dashboard");
        state.data = data;
        state.error = "";
      } catch (error) {
        state.error = "서버에 연결하지 못했습니다. 마지막으로 받은 데이터를 보여줍니다.";
        if (!silent) toast(error.message, "err");
      }
    } else {
      state.data = buildLocalData();
    }
    renderAll();
  }

  async function boot() {
    bindEvents();
    updateMode(null);
    try {
      if (INJECTED) {
        state.mode = "server";
        state.data = window.initialData;
      } else if (BACKEND_MARKER) {
        // Flask 가 내려준 페이지: 실제 백엔드를 한 번 확인하고, 실패하면 브라우저 저장소로 내려간다.
        const loaded = await tryServerLoad();
        if (loaded) {
          state.mode = "server";
          state.data = loaded;
        } else {
          state.mode = "local";
          state.data = buildLocalData();
        }
      } else {
        // 정적 호스팅/파일 열기: 존재하지 않는 API 를 찔러 404 를 만들지 않고 바로 로컬 모드.
        state.mode = "local";
        state.data = buildLocalData();
      }
    } catch {
      state.mode = "local";
      state.data = buildLocalData();
    }
    updateMode(state.mode);
    renderAll();
  }

  async function tryServerLoad() {
    try {
      const response = await fetch("api/load", { cache: "no-store", headers: { Accept: "application/json" } });
      const type = response.headers.get("content-type") || "";
      if (!response.ok || !type.includes("application/json")) return null;
      const data = await response.json();
      if (!data || !Array.isArray(data.rules)) return null;
      return data;
    } catch {
      return null;
    }
  }

  function updateMode(mode) {
    const badge = $("#mode-badge");
    if (!badge) return;
    if (mode === "server") {
      badge.className = "mode server";
      badge.querySelector("span").textContent = "서버 연동";
      $("#banner").hidden = true;
    } else if (mode === "local") {
      badge.className = "mode local";
      badge.querySelector("span").textContent = "브라우저 단독";
      $("#banner").hidden = false;
      $("#banner-text").textContent = "브라우저 단독 모드 — 데이터는 이 브라우저(localStorage)에만 저장됩니다.";
    } else {
      badge.className = "mode";
      badge.querySelector("span").textContent = "연결 확인 중";
    }
  }

  /* ──────────────────────────────────────────────────────────
     데이터 변경 (모드별 분기)
     ────────────────────────────────────────────────────────── */
  function localRule(payload) {
    if (!payload.name || !payload.package_name || !payload.selector) throw new Error("필수 항목을 채우세요.");
    if (!/^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$/.test(payload.package_name)) throw new Error("패키지명은 com.example.app 형식이어야 합니다.");
    if (list("rule").some((rule) => rule.name === payload.name && rule.package_name === payload.package_name)) {
      throw new Error("같은 앱에 동일한 이름의 규칙이 이미 있습니다.");
    }
    return put("rule", { ...payload, id: newId("rule"), enabled: true, created_at: new Date().toISOString() });
  }

  const Backend = {
    async createRule(payload) {
      if (state.mode === "server") return (await api("api/rules", { method: "POST", body: payload })).rule;
      return localRule(payload);
    },
    async toggleRule(id, enabled) {
      if (state.mode === "server") return (await api(`api/rules/${encodeURIComponent(id)}/toggle`, { method: "POST", body: { enabled } })).rule;
      const rule = LS.get(`rule:${id}`);
      if (!rule) throw new Error("규칙을 찾을 수 없습니다.");
      put("rule", { ...rule, enabled });
      return rule;
    },
    async deleteRule(id) {
      if (state.mode === "server") return api(`api/rules/${encodeURIComponent(id)}`, { method: "DELETE" });
      drop("rule", id);
      return { ok: true };
    },
    async createProxy(payload) {
      if (state.mode === "server") return (await api("api/proxies", { method: "POST", body: payload })).proxy;
      return put("proxy", { ...payload, id: newId("prx"), enabled: true, created_at: new Date().toISOString() });
    },
    async toggleProxy(id, enabled) {
      if (state.mode === "server") return (await api(`api/proxies/${encodeURIComponent(id)}/toggle`, { method: "POST", body: { enabled } })).proxy;
      const proxy = LS.get(`proxy:${id}`);
      if (!proxy) throw new Error("프로필을 찾을 수 없습니다.");
      put("proxy", { ...proxy, enabled });
      return proxy;
    },
    async deleteProxy(id) {
      if (state.mode === "server") return api(`api/proxies/${encodeURIComponent(id)}`, { method: "DELETE" });
      drop("proxy", id);
      return { ok: true };
    },
    async createTask(payload) {
      if (state.mode === "server") return (await api("api/tasks", { method: "POST", body: payload })).task;
      const now = new Date().toISOString();
      return put("task", {
        id: newId("tsk"),
        device_id: payload.device_id || "*",
        title: payload.title,
        command: payload.command,
        status: "queued",
        output: "",
        created_at: now,
        updated_at: now,
      });
    },
    async setTaskStatus(id, status) {
      if (state.mode === "server") return (await api(`api/tasks/${encodeURIComponent(id)}/status`, { method: "POST", body: { status } })).task;
      const task = LS.get(`task:${id}`);
      if (!task) throw new Error("태스크를 찾을 수 없습니다.");
      put("task", { ...task, status, updated_at: new Date().toISOString() });
      return task;
    },
    async deleteTask(id) {
      if (state.mode === "server") return api(`api/tasks/${encodeURIComponent(id)}`, { method: "DELETE" });
      drop("task", id);
      return { ok: true };
    },
    async createPost(payload) {
      if (state.mode === "server") return (await api("api/posts", { method: "POST", body: payload })).post;
      return put("post", {
        ...payload,
        id: newId("post"),
        author: payload.author || "예링",
        created_at: new Date().toISOString(),
      });
    },
    async deletePost(id) {
      if (state.mode === "server") return api(`api/posts/${encodeURIComponent(id)}`, { method: "DELETE" });
      list("file")
        .filter((file) => file.post_id === id)
        .forEach((file) => {
          drop("file", file.id);
          LS.remove(`fileData:${file.id}`);
        });
      drop("post", id);
      return { ok: true };
    },
    async uploadFile(file, postId) {
      if (state.mode === "server") {
        const form = new FormData();
        form.append("file", file);
        if (postId) form.append("post_id", postId);
        let response;
        try {
          response = await fetch("api/files", { method: "POST", body: form });
        } catch {
          throw new Error("파일을 올리지 못했습니다. 네트워크를 확인하세요.");
        }
        const text = await response.text();
        let data = null;
        try {
          data = text ? JSON.parse(text) : null;
        } catch {
          data = null;
        }
        if (!response.ok) throw new Error(data && data.error ? data.error.message : `파일 업로드 실패 (${response.status})`);
        return data.file;
      }
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(new Error("파일을 읽지 못했습니다."));
        reader.readAsDataURL(file);
      });
      const fileId = newId("file");
      put("file", {
        id: fileId,
        post_id: postId || null,
        filename: file.name || "file",
        mime_type: file.type || "application/octet-stream",
        size_bytes: file.size,
        is_image: (file.type || "").startsWith("image/"),
        created_at: new Date().toISOString(),
      });
      LS.set(`fileData:${fileId}`, dataUrl);
      return LS.get(`file:${fileId}`);
    },
    async deleteFile(id) {
      if (state.mode === "server") return api(`api/files/${encodeURIComponent(id)}`, { method: "DELETE" });
      drop("file", id);
      LS.remove(`fileData:${id}`);
      return { ok: true };
    },
    async tetrisRooms() {
      if (state.mode === "server") return api("api/tetris/rooms");
      return localTetris();
    },
    async createTetrisRoom(name) {
      if (state.mode === "server") return (await api("api/tetris/rooms", { method: "POST", body: { name, host: "예링", max_players: 6 } })).room;
      ensureTetrisSeed();
      const rooms = LS.get("tetris:rooms") || [];
      if (rooms.some((room) => room.name === name)) throw new Error("같은 이름의 방이 이미 있습니다.");
      const room = { id: newId("room"), name, host: "예링", status: "waiting", max_players: 6, players: 1, created_at: new Date().toISOString() };
      LS.set("tetris:rooms", rooms.concat(room));
      return room;
    },
    async joinTetrisRoom(id) {
      if (state.mode === "server") return (await api(`api/tetris/rooms/${encodeURIComponent(id)}/join`, { method: "POST", body: { player: "예링" } })).room;
      ensureTetrisSeed();
      const rooms = LS.get("tetris:rooms") || [];
      const room = rooms.find((item) => item.id === id);
      if (!room) throw new Error("방을 찾을 수 없습니다.");
      if (room.players >= room.max_players) throw new Error("방이 가득 찼습니다.");
      const updated = { ...room, players: room.players + 1 };
      LS.set("tetris:rooms", rooms.map((item) => (item.id === id ? updated : item)));
      return updated;
    },
    async tetrisScores(roomId) {
      if (state.mode === "server") {
        const query = roomId ? `?room_id=${encodeURIComponent(roomId)}` : "";
        return api(`api/tetris/score${query}`);
      }
      const scores = (LS.get("tetris:scores") || []).filter((score) => !roomId || score.room_id === roomId);
      scores.sort((a, b) => b.score - a.score);
      return { leaderboard: scores.slice(0, 10), best: scores.length ? scores[0].score : 0 };
    },
    async submitTetrisScore(payload) {
      if (state.mode === "server") return api("api/tetris/score", { method: "POST", body: payload });
      ensureTetrisSeed();
      const scores = LS.get("tetris:scores") || [];
      const record = { id: newId("score"), ...payload, created_at: new Date().toISOString() };
      const updated = scores.concat(record).sort((a, b) => b.score - a.score).slice(0, 50);
      LS.set("tetris:scores", updated);
      return { ok: true, rank: updated.findIndex((item) => item.id === record.id) + 1, best: record.score };
    },
    async tetrisAiStatus() {
      if (state.mode === "server") return api("api/tetris/ai-status");
      return { ai_status: localTetris().ai_status, upstream: localTetris().upstream };
    },
    async updateTetrisAi(payload) {
      if (state.mode === "server") return api("api/tetris/ai-status", { method: "POST", body: payload });
      ensureTetrisSeed();
      const current = LS.get("tetris:ai") || {};
      const updated = { ...current, ...payload, updated_at: new Date().toISOString() };
      LS.set("tetris:ai", updated);
      return { ok: true, ai_status: updated };
    },
  };

  /* ──────────────────────────────────────────────────────────
     전송 형식 (GKD · 구독 · 부트스트랩)
     ────────────────────────────────────────────────────────── */
  function proxyUri(proxy) {
    const quote = (value) => encodeURIComponent(String(value ?? ""));
    const port = Number(proxy.port) || 443;
    if (proxy.protocol === "vmess") {
      const payload = {
        v: "2",
        ps: proxy.name,
        add: proxy.address,
        port: String(port),
        id: proxy.uuid,
        aid: "0",
        scy: "auto",
        net: proxy.network || "tcp",
        type: "none",
        host: proxy.host || "",
        path: proxy.path || "",
        tls: proxy.security === "tls" ? "tls" : "",
        sni: proxy.sni || "",
      };
      return `vmess://${b64utf8(JSON.stringify(payload))}`;
    }
    if (proxy.protocol === "vless") {
      const params = [
        ["encryption", "none"],
        ["security", proxy.security || "tls"],
        ["sni", proxy.sni],
        ["type", proxy.network || "tcp"],
        ["host", proxy.host],
        ["path", proxy.path],
      ]
        .filter(([, value]) => value)
        .map(([key, value]) => `${key}=${quote(value)}`)
        .join("&");
      return `vless://${proxy.uuid}@${proxy.address}:${port}?${params}#${quote(proxy.name)}`;
    }
    if (proxy.protocol === "trojan") {
      const params = [
        ["security", proxy.security || "tls"],
        ["sni", proxy.sni],
        ["type", proxy.network || "tcp"],
        ["path", proxy.path],
      ]
        .filter(([, value]) => value)
        .map(([key, value]) => `${key}=${quote(value)}`)
        .join("&");
      return `trojan://${quote(proxy.password || proxy.uuid)}@${proxy.address}:${port}?${params}#${quote(proxy.name)}`;
    }
    const userinfo = b64utf8(`aes-256-gcm:${proxy.password || proxy.uuid}`);
    return `ss://${userinfo}@${proxy.address}:${port}#${quote(proxy.name)}`;
  }

  function subscriptionPayload() {
    if (!state.data) return { count: 0, raw: "", base64: "" };
    const lines = state.data.proxies.filter((proxy) => proxy.enabled).map(proxyUri);
    const raw = lines.join("\n");
    return { count: lines.length, raw, base64: lines.length ? b64utf8(raw) : "" };
  }

  function gkdDocument() {
    if (!state.data) return {};
    const categories = new Map();
    const apps = new Map();
    const groupKeys = new Map();
    const ruleKeys = new Map();

    state.data.rules.forEach((rule) => {
      const category = rule.category || "기본";
      if (!categories.has(category)) categories.set(category, categories.size + 1);
      if (!rule.enabled) return;
      if (!apps.has(rule.package_name)) {
        apps.set(rule.package_name, { id: rule.package_name, name: rule.app_name || rule.package_name, groups: new Map() });
      }
      const app = apps.get(rule.package_name);
      const groupName = rule.group_name || "기본";
      if (!app.groups.has(groupName)) {
        const key = groupKeys.size + 1;
        groupKeys.set(`${rule.package_name}::${groupName}`, key);
        app.groups.set(groupName, { key, name: groupName, enable: true, rules: [] });
      }
      const group = app.groups.get(groupName);
      const ruleKey = (ruleKeys.get(`${rule.package_name}::${groupName}`) || 0) + 1;
      ruleKeys.set(`${rule.package_name}::${groupName}`, ruleKey);
      group.rules.push({
        key: ruleKey,
        name: rule.name,
        matches: rule.selector,
        fastQuery: true,
        actionMaximum: Number(rule.action_max) || 1,
        resetMatch: "app",
        matchTime: Number(rule.match_time) || 10000,
        category: categories.get(category),
      });
    });

    return {
      id: 2026120701,
      name: "통합 운영 콘솔 규칙",
      version: 1 + state.data.rules.length,
      author: "yeling",
      updateUrl: "/subscribe/rules.json",
      checkUpdateUrl: "/subscribe/rules.version.json",
      categories: Array.from(categories, ([name, key]) => ({ key, name })),
      globalGroups: [],
      apps: Array.from(apps.values()).map((app) => ({
        id: app.id,
        name: app.name,
        groups: Array.from(app.groups.values()),
      })),
    };
  }

  function bootstrapScript() {
    const server = state.mode === "server" ? location.origin : "http://127.0.0.1:8787";
    return `#!/data/data/com.termux/files/usr/bin/sh
# 통합 운영 콘솔 · Termux 에이전트
# 사용법: DEVICE_TOKEN 을 발급값으로 바꾼 뒤  sh unified-agent.sh
set -u
SERVER="\${UNIFIED_SERVER:-${server}}"
DEVICE_ID="\${UNIFIED_DEVICE_ID:-pixel-8}"
DEVICE_TOKEN="\${UNIFIED_DEVICE_TOKEN:-PUT_DEVICE_TOKEN}"
INTERVAL="\${UNIFIED_INTERVAL:-15}"

command -v curl >/dev/null 2>&1 || pkg install -y curl
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock

while :; do
  curl -fsS -m 10 -o /dev/null -X POST "$SERVER/api/devices/heartbeat" \\
    -H "X-Device-Token: $DEVICE_TOKEN" \\
    --data-urlencode "id=$DEVICE_ID" \\
    --data-urlencode "capabilities=accessibility,vpn,termux" || true

  TASK_FILE="\${TMPDIR:-/tmp}/unified-task.env"
  CODE=$(curl -sS -m 15 -o "$TASK_FILE" -w '%{http_code}' \\
    -X POST "$SERVER/api/tasks/claim?format=shell" \\
    -H "X-Device-Token: $DEVICE_TOKEN" \\
    --data-urlencode "deviceId=$DEVICE_ID") || CODE=000

  if [ "$CODE" = "200" ]; then
    . "$TASK_FILE"
    if [ "\${TASK_FOUND:-0}" = "1" ]; then
      OUT="\${TMPDIR:-/tmp}/unified-out.txt"
      sh -c "$TASK_CMD" > "$OUT" 2>&1
      RC=$?
      [ "$RC" -eq 0 ] && STATUS=done || STATUS=failed
      curl -fsS -m 15 -o /dev/null -X POST "$SERVER/api/tasks/$TASK_ID/result" \\
        -H "X-Device-Token: $DEVICE_TOKEN" \\
        --data-urlencode "status=$STATUS" \\
        --data-urlencode "exitCode=$RC" \\
        --data-urlencode "output@$OUT" || true
    fi
  fi
  sleep "$INTERVAL"
done
`;
  }

/* 테트리스 엔진 + AI 휴리스틱 (page.js 안에 삽입된다) */
  const Tetris = (() => {
    const COLS = 10;
    const ROWS = 20;
    const COLORS = {
      I: "#4cd6e3", O: "#f2c94c", T: "#b07cf5", S: "#4ade9f",
      Z: "#f2788c", J: "#6c9cf5", L: "#f2a65a",
    };
    const SHAPES = {
      I: [[1, 1, 1, 1]],
      O: [[1, 1], [1, 1]],
      T: [[0, 1, 0], [1, 1, 1]],
      S: [[0, 1, 1], [1, 1, 0]],
      Z: [[1, 1, 0], [0, 1, 1]],
      J: [[1, 0, 0], [1, 1, 1]],
      L: [[0, 0, 1], [1, 1, 1]],
    };

    let board = [];
    let piece = null;
    let nextType = "T";
    let score = 0;
    let lines = 0;
    let level = 1;
    let running = false;
    let paused = false;
    let over = false;
    let aiEnabled = false;
    let aiSpeed = 220;
    let aiTimer = null;
    let aiPlan = null;
    let aiMoves = 0;
    let logs = [];
    let lastTime = 0;
    let dropAccum = 0;
    let raf = 0;
    let callbacks = {};

    const boardCanvas = () => $("#tetris-canvas");
    const nextCanvas = () => $("#tetris-next");

    function resetBoard() {
      board = Array.from({ length: ROWS }, () => Array(COLS).fill(null));
    }

    function randomType() {
      const keys = Object.keys(SHAPES);
      return keys[Math.floor(Math.random() * keys.length)];
    }

    function rotate(matrix) {
      return matrix[0].map((_, index) => matrix.map((row) => row[index]).reverse());
    }

    function rotated(matrix, times) {
      let result = matrix;
      for (let i = 0; i < times % 4; i += 1) result = rotate(result);
      return result;
    }

    function spawn() {
      const type = nextType;
      nextType = randomType();
      const matrix = SHAPES[type].map((row) => row.slice());
      piece = { type, matrix, x: Math.floor((COLS - matrix[0].length) / 2), y: 0 };
      if (collide(piece.matrix, piece.x, piece.y)) {
        endGame();
      }
    }

    function collide(matrix, x, y) {
      for (let row = 0; row < matrix.length; row += 1) {
        for (let col = 0; col < matrix[row].length; col += 1) {
          if (!matrix[row][col]) continue;
          const bx = x + col;
          const by = y + row;
          if (bx < 0 || bx >= COLS || by >= ROWS) return true;
          if (by >= 0 && board[by][bx]) return true;
        }
      }
      return false;
    }

    function merge() {
      piece.matrix.forEach((row, dy) => {
        row.forEach((cell, dx) => {
          if (!cell) return;
          const by = piece.y + dy;
          const bx = piece.x + dx;
          if (by >= 0 && by < ROWS && bx >= 0 && bx < COLS) board[by][bx] = piece.type;
        });
      });
    }

    function clearLines() {
      let cleared = 0;
      for (let row = ROWS - 1; row >= 0; row -= 1) {
        if (board[row].every(Boolean)) {
          board.splice(row, 1);
          board.unshift(Array(COLS).fill(null));
          cleared += 1;
          row += 1;
        }
      }
      if (cleared > 0) {
        lines += cleared;
        level = 1 + Math.floor(lines / 10);
        score += [0, 100, 300, 500, 800][cleared] * level;
      }
      return cleared;
    }

    function lock() {
      merge();
      const cleared = clearLines();
      spawn();
      aiPlan = null;
      emit();
      if (cleared > 0 && callbacks.onClear) callbacks.onClear({ cleared, score, lines, level });
      draw();
    }

    function move(dx) {
      if (!running || paused || over || !piece) return false;
      if (collide(piece.matrix, piece.x + dx, piece.y)) return false;
      piece.x += dx;
      draw();
      return true;
    }

    function rotatePiece() {
      if (!running || paused || over || !piece) return false;
      const rotatedMatrix = rotate(piece.matrix);
      for (const kick of [0, -1, 1, -2, 2]) {
        if (!collide(rotatedMatrix, piece.x + kick, piece.y)) {
          piece.matrix = rotatedMatrix;
          piece.x += kick;
          draw();
          return true;
        }
      }
      return false;
    }

    function softDrop() {
      if (!running || paused || over || !piece) return false;
      if (!collide(piece.matrix, piece.x, piece.y + 1)) {
        piece.y += 1;
        score += 1;
        emit();
        draw();
        return true;
      }
      lock();
      return false;
    }

    function hardDrop() {
      if (!running || paused || over || !piece) return false;
      let dropped = 0;
      while (!collide(piece.matrix, piece.x, piece.y + 1)) {
        piece.y += 1;
        dropped += 1;
      }
      score += dropped * 2;
      lock();
      emit();
      return true;
    }

    function start() {
      resetBoard();
      score = 0;
      lines = 0;
      level = 1;
      over = false;
      paused = false;
      running = true;
      nextType = randomType();
      spawn();
      aiPlan = null;
      dropAccum = 0;
      logs = [];
      if (callbacks.onLogReset) callbacks.onLogReset();
      emit();
      draw();
      scheduleAi();
    }

    function restart() {
      stopAiTimer();
      aiEnabled = false;
      start();
      emit();
    }

    function endGame() {
      running = false;
      over = true;
      stopAiTimer();
      emit();
      draw();
      if (callbacks.onGameOver) callbacks.onGameOver({ score, lines, level });
    }

    function pause() {
      if (!running) return;
      paused = !paused;
      if (callbacks.onPause) callbacks.onPause(paused);
      emit();
      draw();
    }

    function toggleAi() {
      if (!running || over) start();
      aiEnabled = !aiEnabled;
      if (aiEnabled) {
        paused = false;
        aiPlan = null;
        log("ai-on", "자동 플레이 시작");
        scheduleAi();
      } else {
        stopAiTimer();
        log("ai-off", "자동 플레이 중지");
      }
      emit();
      if (callbacks.onAiToggle) callbacks.onAiToggle(aiEnabled, { speed: aiSpeed, moves: aiMoves, score });
      return aiEnabled;
    }

    function setSpeed(value) {
      aiSpeed = Math.max(60, Math.min(600, Number(value) || 220));
      if (aiEnabled) scheduleAi();
      emit();
      return aiSpeed;
    }

    function stopAiTimer() {
      if (aiTimer) {
        clearTimeout(aiTimer);
        aiTimer = null;
      }
    }

    function scheduleAi() {
      stopAiTimer();
      if (!aiEnabled || !running || paused || over) return;
      aiTimer = setTimeout(aiStep, aiSpeed);
    }

    function aiStep() {
      if (!aiEnabled || !running || paused || over || !piece) return;
      if (!aiPlan) aiPlan = choosePlan();
      if (!aiPlan) {
        hardDrop();
        scheduleAi();
        return;
      }
      if (aiPlan.rotations > 0) {
        if (rotatePiece()) {
          aiPlan.rotations -= 1;
          countMove("rotate");
        } else {
          aiPlan = null;
        }
      } else if (piece.x < aiPlan.x) {
        if (move(1)) countMove("right");
        else aiPlan = null;
      } else if (piece.x > aiPlan.x) {
        if (move(-1)) countMove("left");
        else aiPlan = null;
      } else {
        countMove("drop");
        hardDrop();
        aiPlan = null;
      }
      scheduleAi();
    }

    function countMove(command) {
      aiMoves += 1;
      log(command, `x=${piece ? piece.x : "-"} y=${piece ? piece.y : "-"}`);
      if (callbacks.onAiMove) callbacks.onAiMove({ command, moves: aiMoves, score, lines });
    }

    function log(command, detail) {
      logs.unshift({ command, detail, at: Date.now() });
      logs = logs.slice(0, 40);
      if (callbacks.onLog) callbacks.onLog({ command, detail, at: Date.now() });
    }

    function choosePlan() {
      if (!piece) return null;
      let best = null;
      for (let rotations = 0; rotations < 4; rotations += 1) {
        const matrix = rotated(piece.matrix, rotations);
        for (let x = -2; x < COLS; x += 1) {
          if (collide(matrix, x, 0)) continue;
          let y = 0;
          while (!collide(matrix, x, y + 1)) y += 1;
          const clone = board.map((row) => row.slice());
          matrix.forEach((row, dy) => row.forEach((cell, dx) => {
            if (cell && y + dy >= 0 && y + dy < ROWS) clone[y + dy][x + dx] = piece.type;
          }));
          const cleared = clone.filter((row) => row.every(Boolean)).length;
          const metric = evaluate(clone, cleared);
          if (!best || metric > best.metric) best = { metric, rotations, x };
        }
      }
      return best;
    }

    function evaluate(grid, cleared) {
      const heights = Array(COLS).fill(0);
      let holes = 0;
      for (let col = 0; col < COLS; col += 1) {
        let filled = false;
        for (let row = 0; row < ROWS; row += 1) {
          if (grid[row][col]) {
            if (!filled) {
              heights[col] = ROWS - row;
              filled = true;
            }
          } else if (filled) {
            holes += 1;
          }
        }
      }
      const aggregate = heights.reduce((sum, value) => sum + value, 0);
      let bumpiness = 0;
      for (let col = 0; col < COLS - 1; col += 1) bumpiness += Math.abs(heights[col] - heights[col + 1]);
      return 0.76 * cleared - 0.51 * aggregate - 0.36 * holes - 0.18 * bumpiness;
    }

    function loop(time) {
      const delta = lastTime ? time - lastTime : 0;
      lastTime = time;
      if (running && !paused && !over) {
        dropAccum += delta;
        const interval = Math.max(90, 800 - (level - 1) * 70);
        if (dropAccum >= interval) {
          dropAccum = 0;
          if (!collide(piece.matrix, piece.x, piece.y + 1)) {
            piece.y += 1;
            draw();
          } else {
            lock();
          }
        }
      }
      raf = requestAnimationFrame(loop);
    }

    function draw() {
      const canvas = boardCanvas();
      if (!canvas) return;
      const ctx = canvas.getContext("2d");
      const cell = canvas.width / COLS;
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = "#070b0e";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.strokeStyle = "rgba(255,255,255,0.045)";
      ctx.lineWidth = 1;
      for (let col = 1; col < COLS; col += 1) {
        ctx.beginPath();
        ctx.moveTo(col * cell, 0);
        ctx.lineTo(col * cell, canvas.height);
        ctx.stroke();
      }
      for (let row = 1; row < ROWS; row += 1) {
        ctx.beginPath();
        ctx.moveTo(0, row * cell);
        ctx.lineTo(canvas.width, row * cell);
        ctx.stroke();
      }
      board.forEach((row, y) => row.forEach((type, x) => {
        if (type) paint(ctx, x, y, type, cell);
      }));
      if (piece) {
        piece.matrix.forEach((row, dy) => row.forEach((cellValue, dx) => {
          if (cellValue && piece.y + dy >= 0) paint(ctx, piece.x + dx, piece.y + dy, piece.type, cell);
        }));
      }
      drawNext();
    }

    function paint(ctx, x, y, type, cell) {
      const color = COLORS[type] || "#888";
      ctx.fillStyle = color;
      ctx.fillRect(x * cell + 1, y * cell + 1, cell - 2, cell - 2);
      ctx.fillStyle = "rgba(255,255,255,0.22)";
      ctx.fillRect(x * cell + 2, y * cell + 2, cell - 4, 2);
      ctx.strokeStyle = "rgba(0,0,0,0.35)";
      ctx.strokeRect(x * cell + 1, y * cell + 1, cell - 2, cell - 2);
    }

    function drawNext() {
      const canvas = nextCanvas();
      if (!canvas) return;
      const ctx = canvas.getContext("2d");
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = "#070b0e";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      const matrix = SHAPES[nextType] || SHAPES.T;
      const cell = 16;
      const offsetX = (canvas.width - matrix[0].length * cell) / 2;
      const offsetY = (canvas.height - matrix.length * cell) / 2;
      matrix.forEach((row, y) => row.forEach((value, x) => {
        if (!value) return;
        ctx.fillStyle = COLORS[nextType] || "#888";
        ctx.fillRect(offsetX + x * cell + 1, offsetY + y * cell + 1, cell - 2, cell - 2);
      }));
    }

    function emit() {
      if (callbacks.onChange) {
        callbacks.onChange({
          score, lines, level, running, paused, over, aiEnabled, aiSpeed, aiMoves,
          state: over ? "over" : running ? (paused ? "paused" : "running") : "idle",
        });
      }
      const aiChip = $("#tetris-ai-chip");
      if (aiChip) {
        aiChip.textContent = aiEnabled ? "ON" : "OFF";
        aiChip.className = `chip ${aiEnabled ? "on" : ""}`;
      }
      const status = $("#tetris-ai-status");
      if (status) status.textContent = aiEnabled ? `자동 플레이 · ${aiMoves}수 · ${score}점` : "꺼짐 · 대기 중";
      const startButton = $("#tetris-start");
      if (startButton) startButton.textContent = running ? "재시작" : "시작";
      const pauseButton = $("#tetris-pause");
      if (pauseButton) pauseButton.textContent = paused ? "계속" : "일시정지";
      const overlay = $("#tetris-overlay");
      if (overlay) overlay.hidden = !(over || paused);
      if (over || paused) {
        $("#tetris-overlay-title").textContent = over ? "게임 오버" : "일시정지";
        $("#tetris-final").textContent = score;
        $("#tetris-final-lines").textContent = lines;
      }
      $("#tetris-score").textContent = score;
      $("#tetris-lines").textContent = lines;
      $("#tetris-level").textContent = level;
      draw();
    }

    function init(options) {
      callbacks = options || {};
      boardCanvas()?.addEventListener("pointerdown", () => boardCanvas().focus());
      if (!raf) raf = requestAnimationFrame(loop);
      emit();
    }

    function state() {
      return { score, lines, level, running, paused, over, aiEnabled, aiSpeed, aiMoves, piece: piece ? { ...piece, matrix: undefined } : null };
    }

    return {
      init, start, restart, pause, toggleAi, setSpeed,
      move, rotate: rotatePiece, softDrop, hardDrop,
      state, isAi: () => aiEnabled, isRunning: () => running,
      logs: () => logs,
    };
  })();

  /* ──────────────────────────────────────────────────────────
     렌더링
     ────────────────────────────────────────────────────────── */
  function renderAll() {
    if (!state.data) return;
    renderSummary();
    renderTopology();
    renderSubscriptions();
    renderPromptActions();
    renderLogs();
    renderRules();
    renderProxies();
    renderTasks();
    renderPosts();
    renderTetrisMeta();
    renderDots();
    renderSecurity();
    renderBanner();
    initTetris();
  }

  function renderBanner() {
    if (state.mode === "local") {
      $("#banner").hidden = false;
      $("#banner-text").textContent = "브라우저 단독 모드 — 데이터는 이 브라우저(localStorage)에만 저장됩니다.";
    } else if (state.error) {
      $("#banner").hidden = false;
      $("#banner-text").textContent = state.error;
    } else {
      $("#banner").hidden = true;
    }
  }

  function renderDots() {
    const stats = state.data.stats;
    const map = {
      "dot-gkd": stats.rules_enabled,
      "dot-proxy": stats.proxies_enabled,
      "dot-runtime": stats.tasks_queued + stats.tasks_running,
      "dot-notes": stats.posts,
    };
    Object.entries(map).forEach(([id, value]) => {
      const node = document.getElementById(id);
      if (!node) return;
      node.hidden = value === 0;
      node.textContent = value > 99 ? "99+" : String(value);
    });
  }

  function renderSummary() {
    const stats = state.data.stats;
    $("#summary").innerHTML = `
      <div class="stat">
        <div class="k">활성 규칙</div>
        <div class="v accent">${fmtInt(stats.rules_enabled)}<small>/ ${fmtInt(stats.rules)}</small></div>
      </div>
      <div class="stat">
        <div class="k">활성 노드</div>
        <div class="v">${fmtInt(stats.proxies_enabled)}<small>/ ${fmtInt(stats.proxies)}</small></div>
      </div>
      <div class="stat">
        <div class="k">대기 태스크</div>
        <div class="v ${stats.tasks_queued ? "amber" : ""}">${fmtInt(stats.tasks_queued)}<small>실행 ${fmtInt(stats.tasks_running)}</small></div>
      </div>`;
  }

  function renderTopology() {
    const stats = state.data.stats;
    const nodes = [
      { goto: "gkd", x: 14, y: 20, label: "GKD", value: `규칙 ${stats.rules_enabled}`, active: stats.rules_enabled > 0, line: "M112 43 L136 66" },
      { goto: "proxy", x: 224, y: 20, label: "V2RAY", value: `노드 ${stats.proxies_enabled}`, active: stats.proxies_enabled > 0, line: "M228 43 L204 66" },
      { goto: "runtime", x: 14, y: 126, label: "TERMUX", value: `대기 ${stats.tasks_queued}`, active: stats.tasks_queued + stats.tasks_running > 0, line: "M112 143 L136 122" },
      { goto: "notes", x: 224, y: 126, label: "NOTES", value: `글 ${stats.posts}`, active: stats.posts > 0, line: "M228 143 L204 122" },
    ];

    $("#topology").innerHTML = `
      <svg viewBox="0 0 340 190" role="img" aria-label="GKD, 프록시, Termux, 노트가 허브에 연결된 상태">
        <defs>
          <pattern id="grid" width="10" height="10" patternUnits="userSpaceOnUse">
            <path d="M10 0H0v10" fill="none" stroke="var(--line)" stroke-width="0.4" opacity="0.35"/>
          </pattern>
        </defs>
        <rect width="340" height="190" fill="url(#grid)"/>
        ${nodes.map((node) => `<path d="${node.line}" stroke="${node.active ? "var(--accent)" : "var(--line-2)"}" stroke-width="1.4" stroke-dasharray="${node.active ? "none" : "3 4"}"/>`).join("")}
        <circle cx="170" cy="94" r="31" fill="var(--surface)" stroke="var(--accent)" stroke-width="1.6"/>
        <circle cx="170" cy="94" r="24" fill="none" stroke="var(--accent)" stroke-width="0.8" opacity="0.35"/>
        <text x="170" y="90" text-anchor="middle" font-size="9" fill="var(--muted)" letter-spacing="1">HUB</text>
        <text x="170" y="104" text-anchor="middle" font-size="12" font-weight="700" fill="var(--ink)">${fmtInt(stats.rules_enabled + stats.proxies_enabled + stats.posts)}</text>
        ${nodes
          .map(
            (node) => `<g class="node-hit" data-goto="${node.goto}" tabindex="0" role="button" aria-label="${node.label} 탭 열기">
              <rect x="${node.x}" y="${node.y}" width="102" height="46" rx="10" fill="var(--surface)" stroke="${node.active ? "color-mix(in srgb, var(--accent) 45%, var(--line))" : "var(--line)"}"/>
              <circle cx="${node.x + 13}" cy="${node.y + 14}" r="3" fill="${node.active ? "var(--accent)" : "var(--line-2)"}"/>
              <text x="${node.x + 22}" y="${node.y + 17}" font-size="9.5" letter-spacing="0.6" fill="var(--muted)">${node.label}</text>
              <text x="${node.x + 13}" y="${node.y + 34}" font-size="12" font-weight="700" fill="var(--ink)">${node.value}</text>
            </g>`,
          )
          .join("")}
      </svg>`;
  }

  function renderSubscriptions() {
    const rulesJson = JSON.stringify(gkdDocument());
    const sub = subscriptionPayload();
    if (state.mode === "server") {
      const rulesUrl = `${location.origin}/api/rules/export`;
      const proxyUrl = `${location.origin}/api/proxies/subscribe`;
      $("#subscriptions").innerHTML = `
        <div class="row-item">
          <div><div class="label">GKD 규칙 JSON</div><code>${esc(rulesUrl)}</code></div>
          <button class="btn small" type="button" data-action="copy-text" data-text="rules">URL 복사</button>
        </div>
        <div class="row-item">
          <div><div class="label">v2rayNG 구독</div><code>${esc(proxyUrl)}</code></div>
          <button class="btn small" type="button" data-action="copy-text" data-text="proxy">URL 복사</button>
        </div>
        <div class="row-item">
          <div><div class="label">구독 상태</div><code>활성 노드 ${sub.count}개 · 규칙 ${state.data.stats.rules_enabled}개</code></div>
          <button class="btn small" type="button" data-action="copy-rules-json">JSON</button>
        </div>`;
    } else {
      $("#subscriptions").innerHTML = `
        <div class="row-item">
          <div><div class="label">GKD 규칙 JSON</div><code>브라우저 저장소 · ${state.data.stats.rules_enabled}개 규칙</code></div>
          <button class="btn small" type="button" data-action="copy-rules-json">복사</button>
        </div>
        <div class="row-item">
          <div><div class="label">v2rayNG 구독</div><code>Base64 · 활성 노드 ${sub.count}개</code></div>
          <button class="btn small" type="button" data-action="copy-proxy-b64">복사</button>
        </div>`;
    }
  }

  const PROMPTS = [
    { title: "GKD 규칙 점검", desc: "선택자와 중복 규칙을 확인하고 고쳐줘", prompt: "통합 운영 콘솔에서 GKD 규칙을 점검하고 문제 있는 선택자를 고쳐줘" },
    { title: "프록시 구독 갱신", desc: "Base64 구독이 유효한지 확인해줘", prompt: "통합 운영 콘솔의 v2rayNG 구독을 갱신하고 Base64가 유효한지 확인해줘" },
    { title: "Termux 태스크 실행", desc: "대기 태스크를 실행하고 결과를 정리해줘", prompt: "통합 운영 콘솔의 대기 중인 Termux 태스크를 실행하고 결과를 정리해줘" },
    { title: "운영 점검 노트", desc: "오늘 점검 내용을 노트로 남겨줘", prompt: "통합 운영 콘솔에 오늘 운영 점검 노트를 작성해줘" },
  ];

  function renderPromptActions() {
    $("#prompt-actions").innerHTML = PROMPTS.map(
      (item) => `<a class="action-link" href="prompt:${item.prompt}" data-prompt="${esc(item.prompt)}">
        <span><span class="t">${esc(item.title)}</span><span class="d">${esc(item.desc)}</span></span>
        <svg class="arrow" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>
      </a>`,
    ).join("");
  }

  function renderLogs() {
    const logs = state.data.logs.slice(0, 4);
    $("#recent-logs").innerHTML = logs.length
      ? logs
          .map(
            (log) => `<div class="log">
              <span class="dot-status ${esc(log.status)}" aria-hidden="true"></span>
              <div style="min-width:0">
                <div class="name">${esc(log.rule_name || log.detail || "로그")}</div>
                <div class="pkg">${esc(log.package_name || "—")}</div>
              </div>
              <span class="time">${esc(relTime(log.created_at))}</span>
            </div>`,
          )
          .join("")
      : emptyState("아직 실행 로그가 없습니다", "기기에서 규칙이 동작하면 여기에 쌓입니다.");
  }

  function emptyState(title, desc, action) {
    return `<div class="empty">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="M8 10h8M8 14h5"/></svg>
      <div class="t">${esc(title)}</div>
      <div class="d">${esc(desc)}</div>
      ${action ? `<button class="btn small primary" type="button" data-action="${action.action}">${esc(action.label)}</button>` : ""}
    </div>`;
  }

  function confirmBox(kind, id) {
    if (!state.pendingDelete || state.pendingDelete.kind !== kind || state.pendingDelete.id !== id) return "";
    return `<div class="confirm">
      <span>삭제할까요? 되돌릴 수 없습니다.</span>
      <span class="actions">
        <button class="btn small ghost" type="button" data-action="cancel-delete">취소</button>
        <button class="btn small danger" type="button" data-action="confirm-delete">삭제</button>
      </span>
    </div>`;
  }

  function renderRules() {
    const query = state.queries.rules.trim().toLowerCase();
    const rules = state.data.rules.filter((rule) =>
      !query || [rule.name, rule.package_name, rule.app_name, rule.group_name].join(" ").toLowerCase().includes(query),
    );
    $("#rules-list").innerHTML = rules.length
      ? rules
          .map(
            (rule) => `<article class="item">
              <div class="item-top">
                <div style="min-width:0">
                  <div class="item-title">${esc(rule.name)}</div>
                  <div class="item-sub">${esc(rule.package_name)}${rule.app_name ? ` · ${esc(rule.app_name)}` : ""}</div>
                </div>
                <button class="switch ${rule.enabled ? "on" : ""}" type="button" role="switch" aria-checked="${rule.enabled}"
                  aria-label="${esc(rule.name)} ${rule.enabled ? "끄기" : "켜기"}" data-action="toggle-rule" data-id="${esc(rule.id)}"></button>
              </div>
              <div class="selector">${esc(rule.selector)}</div>
              <div class="item-foot">
                <div class="meta">
                  <span class="chip">${esc(rule.group_name)}</span>
                  <span class="chip">최대 ${esc(rule.action_max)}회</span>
                  <span class="chip">${Math.round((Number(rule.match_time) || 10000) / 1000)}초</span>
                </div>
                <button class="btn small ghost" type="button" data-action="ask-delete" data-kind="rule" data-id="${esc(rule.id)}">삭제</button>
              </div>
              ${confirmBox("rule", rule.id)}
            </article>`,
          )
          .join("")
      : emptyState(query ? "검색 결과가 없습니다" : "규칙이 없습니다", query ? "다른 검색어로 찾아보세요." : "첫 GKD 규칙을 추가해 보세요.", query ? null : { action: "new-rule", label: "규칙 추가" });

    $("#rules-json").textContent = JSON.stringify(gkdDocument(), null, 2);
  }

  function renderProxies() {
    const proxies = state.data.proxies;
    $("#proxy-list").innerHTML = proxies.length
      ? proxies
          .map(
            (proxy) => `<article class="item">
              <div class="item-top">
                <div style="min-width:0">
                  <div class="item-title">${esc(proxy.name)}</div>
                  <div class="item-sub">${esc(proxy.address)}:${esc(proxy.port)}</div>
                </div>
                <button class="switch ${proxy.enabled ? "on" : ""}" type="button" role="switch" aria-checked="${proxy.enabled}"
                  aria-label="${esc(proxy.name)} ${proxy.enabled ? "끄기" : "켜기"}" data-action="toggle-proxy" data-id="${esc(proxy.id)}"></button>
              </div>
              <div class="item-foot">
                <div class="meta">
                  <span class="chip on">${esc(proxy.protocol)}</span>
                  <span class="chip">${esc(proxy.security || "none")}</span>
                  ${(proxy.tags || []).map((tag) => `<span class="chip">#${esc(tag)}</span>`).join("")}
                </div>
                <button class="btn small ghost" type="button" data-action="ask-delete" data-kind="proxy" data-id="${esc(proxy.id)}">삭제</button>
              </div>
              ${confirmBox("proxy", proxy.id)}
            </article>`,
          )
          .join("")
      : emptyState("프로필이 없습니다", "서버 주소를 추가하면 구독이 만들어집니다.", { action: "new-proxy", label: "프로필 추가" });

    const sub = subscriptionPayload();
    $("#proxy-sub-meta").textContent = `활성 ${sub.count}개 · Base64 ${sub.base64.length}자`;
    $("#proxy-sub").textContent = sub.base64 || "활성 프로필이 없습니다.";
  }

  function taskActions(task) {
    const buttons = [];
    if (task.status === "queued") {
      buttons.push(`<button class="btn small" type="button" data-action="task-status" data-id="${esc(task.id)}" data-status="running">실행 중으로</button>`);
      buttons.push(`<button class="btn small ghost" type="button" data-action="task-status" data-id="${esc(task.id)}" data-status="canceled">취소</button>`);
    } else if (task.status === "running") {
      buttons.push(`<button class="btn small" type="button" data-action="task-status" data-id="${esc(task.id)}" data-status="done">완료</button>`);
      buttons.push(`<button class="btn small ghost" type="button" data-action="task-status" data-id="${esc(task.id)}" data-status="failed">실패</button>`);
    } else {
      buttons.push(`<button class="btn small ghost" type="button" data-action="task-status" data-id="${esc(task.id)}" data-status="queued">다시 대기</button>`);
    }
    buttons.push(`<button class="btn small ghost" type="button" data-action="ask-delete" data-kind="task" data-id="${esc(task.id)}">삭제</button>`);
    return buttons.join("");
  }

  function renderTasks() {
    const filter = state.filters.tasks;
    const tasks = state.data.tasks.filter((task) => filter === "all" || task.status === filter);
    $$("#task-filters .filter").forEach((button) => button.classList.toggle("on", button.dataset.filter === filter));
    $("#task-list").innerHTML = tasks.length
      ? tasks
          .map(
            (task) => `<article class="item">
              <div class="item-top">
                <div style="min-width:0">
                  <div class="item-title">${esc(task.title)}</div>
                  <div class="item-sub">${esc(task.device_id === "*" ? "모든 기기" : task.device_id)}</div>
                </div>
                <span class="chip ${task.status === "queued" ? "warn" : task.status === "running" ? "on" : task.status === "failed" ? "bad" : ""}">${esc(task.status)}</span>
              </div>
              <div class="selector">${esc(task.command)}</div>
              ${task.output ? `<pre class="code" style="margin-top:8px;max-height:120px">${esc(task.output)}</pre>` : ""}
              <div class="item-foot">
                <span class="chip">${esc(relTime(task.created_at))}</span>
                <div class="actions">${taskActions(task)}</div>
              </div>
              ${confirmBox("task", task.id)}
            </article>`,
          )
          .join("")
      : emptyState(filter === "all" ? "태스크가 없습니다" : "해당 상태의 태스크가 없습니다", "Termux 에서 실행할 명령을 등록해 보세요.", { action: "new-task", label: "태스크 추가" });

    $("#bootstrap-code").textContent = bootstrapScript();
  }

  function fileHref(file) {
    return state.mode === "server" ? `api/files/${encodeURIComponent(file.id)}` : localFileData(file.id);
  }

  function filePreview(file) {
    return state.mode === "server" ? `api/files/${encodeURIComponent(file.id)}?inline=1` : localFileData(file.id);
  }

  function renderPosts() {
    const query = state.queries.notes.trim().toLowerCase();
    const posts = state.data.posts.filter((post) => {
      if (!query) return true;
      const haystack = [post.title, post.body, post.author, ...(post.files || []).map((file) => file.filename)].join(" ").toLowerCase();
      return haystack.includes(query);
    });

    $("#notes-sub").textContent = `글 ${state.data.stats.posts}개 · 파일 ${state.data.stats.files}개 · 파일당 ${Math.round((state.data.limits?.file_bytes || MAX_FILE) / 1024)}KB`;
    $("#post-list").innerHTML = posts.length
      ? posts
          .map((post) => {
            const open = state.expanded.has(post.id);
            const needsMore = String(post.body || "").length > 160;
            return `<article class="item">
              <div class="item-top">
                <div style="min-width:0">
                  <div class="item-title">${esc(post.title)}</div>
                  <div class="item-sub">${esc(post.author || "예링")} · ${esc(fullDate(post.created_at))}</div>
                </div>
                <button class="btn small ghost" type="button" data-action="ask-delete" data-kind="post" data-id="${esc(post.id)}">삭제</button>
              </div>
              ${post.body ? `<div class="post-body ${open ? "open" : ""}">${esc(post.body)}</div>` : ""}
              ${needsMore ? `<button class="more" type="button" data-action="toggle-post" data-id="${esc(post.id)}">${open ? "접기" : "더 보기"}</button>` : ""}
              ${(post.files || [])
                .map(
                  (file) => `<div class="file-row">
                    ${file.is_image && fileHref(file) ? `<img src="${esc(filePreview(file))}" alt="${esc(file.filename)} 미리보기" loading="lazy" />` : `<span class="ficon" aria-hidden="true"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M14 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8z"/><path d="M14 3.5V8h4.5"/></svg></span>`}
                    <div class="fmeta">
                      <div class="fname">${esc(file.filename)}</div>
                      <div class="fsize">${esc(bytes(file.size_bytes))} · ${esc((file.mime_type || "").split("/")[0])}</div>
                    </div>
                    <div class="file-actions">
                      <a class="btn small" href="${esc(fileHref(file))}" download="${esc(file.filename)}" aria-label="${esc(file.filename)} 내려받기">저장</a>
                      <button class="btn small ghost" type="button" data-action="ask-delete" data-kind="file" data-id="${esc(file.id)}" aria-label="${esc(file.filename)} 삭제">×</button>
                    </div>
                  </div>${confirmBox("file", file.id)}`,
                )
                .join("")}
              ${confirmBox("post", post.id)}
            </article>`;
          })
          .join("")
      : emptyState(query ? "검색 결과가 없습니다" : "아직 글이 없습니다", query ? "다른 검색어로 찾아보세요." : "점검 메모나 파일을 남겨 두세요.", query ? null : { action: "new-post", label: "첫 글 쓰기" });
  }

  /* ──────────────────────────────────────────────────────────
     테트리스 UI · AI 로그 · 방/랭킹
     ────────────────────────────────────────────────────────── */
  let tetrisReady = false;
  let aiQueue = [];
  let aiFlushTimer = null;
  let lastAiPost = 0;

  function initTetris() {
    if (tetrisReady) return;
    tetrisReady = true;
    Tetris.init({
      onChange: (game) => {
        const chip = $("#tetris-status");
        if (chip) {
          chip.textContent = game.over ? "게임 오버" : game.paused ? "일시정지" : game.running ? "진행 중" : "대기";
          chip.className = `chip ${game.over ? "bad" : game.running ? "on" : ""}`;
        }
        const dot = $("#dot-game");
        if (dot) {
          dot.hidden = !game.aiEnabled;
          dot.textContent = "AI";
        }
      },
      onLogReset: () => {
        const log = $("#tetris-ai-log");
        if (log) log.textContent = "";
      },
      onLog: (entry) => appendAiLog(entry),
      onAiMove: (info) => {
        aiQueue.push(info.command);
        if (aiQueue.length > 40) aiQueue = aiQueue.slice(-40);
        if (!aiFlushTimer) {
          aiFlushTimer = setTimeout(() => {
            aiFlushTimer = null;
            flushAiLogs();
          }, 4000);
        }
      },
      onAiToggle: (enabled) => {
        postAiStatus(true);
        if (!enabled) flushAiLogs();
      },
      onClear: () => postAiStatus(),
      onGameOver: (result) => submitGameScore(result),
    });
  }

  function appendAiLog(entry) {
    const log = $("#tetris-ai-log");
    if (!log) return;
    const row = document.createElement("div");
    row.className = "row";
    const time = new Date(entry.at).toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    const command = document.createElement("span");
    command.className = "cmd";
    command.textContent = entry.command;
    const detail = document.createElement("span");
    detail.textContent = `${entry.detail} · ${time}`;
    row.append(command, detail);
    log.prepend(row);
    while (log.children.length > 40) log.lastElementChild.remove();
  }

  function appendLocalLog(entry) {
    const logs = LS.get("logs") || [];
    logs.unshift(entry);
    LS.set("logs", logs.slice(0, 200));
    if (state.data) {
      state.data.logs = logs.slice(0, 50);
      renderLogs();
    }
  }

  async function flushAiLogs() {
    if (!aiQueue.length) {
      postAiStatus();
      return;
    }
    const detail = aiQueue.splice(0, 20).join(", ");
    const payload = {
      rule_name: "테트리스 AI",
      package_name: "game.tetris",
      status: "success",
      detail: `AI 조작: ${detail}`.slice(0, 300),
    };
    if (state.mode === "server") {
      try {
        const response = await api("api/logs", { method: "POST", body: payload });
        if (response && response.log && state.data) {
          state.data.logs.unshift(response.log);
          renderLogs();
        }
      } catch {
        /* 로그 전송 실패는 게임을 막지 않는다 */
      }
    } else {
      appendLocalLog({
        id: newId("log"),
        rule_name: payload.rule_name,
        package_name: payload.package_name,
        status: payload.status,
        detail: payload.detail,
        created_at: new Date().toISOString(),
      });
    }
    postAiStatus();
  }

  async function postAiStatus(force = false) {
    const now = Date.now();
    if (!force && now - lastAiPost < 4000) return;
    lastAiPost = now;
    const game = Tetris.state();
    const speed = Number($("#tetris-speed")?.value) || state.tetrisSpeed;
    try {
      const response = await Backend.updateTetrisAi({
        enabled: game.aiEnabled,
        speed,
        moves: game.aiMoves,
        score: game.score,
        last_command: aiQueue[aiQueue.length - 1] || "",
      });
      if (response && response.ai_status && state.data && state.data.tetris) {
        state.data.tetris.ai_status = response.ai_status;
      }
    } catch {
      /* 텔레메트리 실패는 무시 */
    }
  }

  async function submitGameScore(game) {
    if (!game || !game.score) return;
    const player = localStorage.getItem(PREFIX + "player") || "예링";
    try {
      const response = await Backend.submitTetrisScore({
        room_id: state.tetrisRoomId || "",
        player,
        score: game.score,
        lines: game.lines,
        level: game.level,
      });
      toast(`점수 ${game.score} · ${response.rank || 1}위`);
      await refresh({ silent: true });
    } catch (error) {
      toast(`점수 저장 실패: ${error.message}`, "err");
    }
  }

  function renderTetrisMeta() {
    const tetris = state.data && state.data.tetris;
    if (!tetris) return;
    const rooms = tetris.rooms || [];
    const select = $("#tetris-rooms");
    if (select) {
      const signature = JSON.stringify(rooms.map((room) => [room.id, room.name, room.players, room.max_players]));
      if (select.dataset.sig !== signature) {
        const options = [`<option value="">연습 모드 (방 없음)</option>`].concat(
          rooms.map((room) => `<option value="${esc(room.id)}">${esc(room.name)} · ${room.players}/${room.max_players}</option>`),
        );
        select.innerHTML = options.join("");
        select.dataset.sig = signature;
      }
      select.value = rooms.some((room) => room.id === state.tetrisRoomId) ? state.tetrisRoomId : "";
    }

    const selected = rooms.find((room) => room.id === state.tetrisRoomId);
    const label = $("#tetris-room-label");
    if (label) label.textContent = selected ? `${selected.name} · ${selected.players}/${selected.max_players}` : "연습 모드";

    const scores = (tetris.leaderboard || [])
      .filter((score) => !state.tetrisRoomId || score.room_id === state.tetrisRoomId)
      .slice(0, 5);
    const rank = $("#tetris-rank");
    if (rank) {
      rank.innerHTML = scores.length
        ? scores
            .map(
              (score, index) => `<div class="rank-row">
                <span class="n">${index + 1}</span>
                <span>${esc(score.player)}</span>
                <span class="s">${fmtInt(score.score)}</span>
              </div>`,
            )
            .join("")
        : `<p class="empty" style="padding:12px 0">아직 기록이 없습니다. 첫 점수를 남겨 보세요.</p>`;
    }

    const preset = state.data.rules.find((rule) => rule.name === PRESET_NAME);
    const chip = $("#tetris-preset-chip");
    const button = $("#tetris-preset-btn");
    if (chip) {
      chip.textContent = preset ? (preset.enabled ? "활성" : "꺼짐") : "없음";
      chip.className = `chip ${preset && preset.enabled ? "on" : ""}`;
    }
    if (button) button.textContent = preset ? (preset.enabled ? "끄기" : "켜기") : "프리셋";

    const upstream = tetris.upstream || {};
    const upstreamLabel = $("#tetris-upstream");
    if (upstreamLabel) {
      upstreamLabel.textContent = upstream.enabled
        ? `외부 WS: ${upstream.ws_url}`
        : "외부 서버 미설정 · TETRIS_WS_URL 환경 변수로 연결";
    }

    const speed = Number($("#tetris-speed")?.value) || state.tetrisSpeed;
    const speedLabel = $("#tetris-speed-label");
    if (speedLabel) speedLabel.textContent = `${speed}ms`;
  }

  async function toggleGamePreset() {
    const existing = state.data.rules.find((rule) => rule.name === PRESET_NAME);
    try {
      if (existing) {
        await Backend.toggleRule(existing.id, !existing.enabled);
        toast(existing.enabled ? "게임 자동화 프리셋을 껐습니다" : "게임 자동화 프리셋을 켰습니다");
      } else {
        await Backend.createRule({
          name: PRESET_NAME,
          package_name: "com.yeling.unified",
          app_name: "통합 운영 콘솔",
          group_name: "게임 자동화",
          category: "게임 자동화",
          selector: '[text="AI 자동 플레이"]',
          action_max: 1,
          match_time: 10000,
          enabled: true,
        });
        toast("GKD 게임 자동화 프리셋을 만들었습니다");
      }
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "err");
    }
  }

  function roomSheet() {
    openSheet({
      title: "테트리스 방 만들기",
      lead: "방을 만들면 랭킹이 방 단위로 묶입니다.",
      submitLabel: "방 만들기",
      body: `<div class="field"><span>방 이름</span><input name="room" required maxlength="60" placeholder="예: AI 연습실" /></div>`,
      onSubmit: async (data) => {
        const name = safeText(data.get("room"), 60);
        if (!name) throw new Error("방 이름을 입력하세요.");
        const room = await Backend.createTetrisRoom(name);
        state.tetrisRoomId = room.id;
        LS.set("tetris:room", room.id);
        await refresh({ silent: true });
        toast("방을 만들었습니다");
      },
    });
  }

  let securityLoadedAt = 0;
  async function renderSecurity() {
    const body = $("#security-body");
    if (!body) return;
    if (state.mode !== "server" || (typeof INJECTED !== "undefined" && INJECTED)) {
      body.innerHTML = "";
      const limits = state.data?.limits || {};
      const line = document.createElement("div");
      line.style.color = "var(--muted)";
      line.textContent = state.mode === "server"
        ? `피클 모드 — 읽기 ${limits.rate_read_per_min ?? 120}/분 · 쓰기 ${limits.rate_write_per_min ?? 30}/분 · 업로드 ${Math.round((limits.upload_bytes || 180 * 1024) / 1024)}KB`
        : "브라우저 단독 모드 — 서버 보안 계층이 없습니다. 데이터는 이 기기에만 저장됩니다.";
      body.appendChild(line);
      $("#security-sub").textContent = state.mode === "server" ? "피클" : "로컬";
      return;
    }
    if (Date.now() - securityLoadedAt < 15000) return;
    securityLoadedAt = Date.now();
    try {
      const status = await api("api/security/status");
      body.innerHTML = "";
      const rows = [
        ["차단된 요청", `${fmtInt(status.blocked_total || 0)}건`],
        ["요청 한도", `읽기 ${status.limits?.read ?? "-"}/분 · 쓰기 ${status.limits?.write ?? "-"}/분`],
        ["업로드 한도", `${Math.round((status.max_file_bytes || 0) / 1024)}KB · ${(status.allowed_extensions || []).length}종`],
      ];
      rows.forEach(([label, value]) => {
        const row = document.createElement("div");
        row.className = "row-item";
        row.style.padding = "8px 10px";
        const left = document.createElement("span");
        left.className = "label";
        left.textContent = label;
        const right = document.createElement("span");
        right.style.fontFamily = "var(--mono)";
        right.textContent = value;
        row.append(left, right);
        body.appendChild(row);
      });
      const latest = (status.events || [])[0];
      const note = document.createElement("div");
      note.style.color = "var(--muted)";
      note.style.fontSize = "11.5px";
      note.textContent = latest
        ? `최근 차단: ${latest.reason} · ${latest.path}`
        : "최근 차단 이벤트가 없습니다.";
      body.appendChild(note);
      $("#security-sub").textContent = "실시간";
    } catch {
      body.textContent = "보안 상태를 불러오지 못했습니다.";
      $("#security-sub").textContent = "오류";
    }
  }

  /* ──────────────────────────────────────────────────────────
     시트 · 토스트
     ────────────────────────────────────────────────────────── */
  function toast(message, type = "ok") {
    const rootNode = $("#toast-root");
    if ([...rootNode.children].some((child) => child.textContent === message)) return;
    const node = document.createElement("div");
    node.className = `toast ${type === "err" ? "err" : ""}`;
    node.textContent = message;
    rootNode.appendChild(node);
    while (rootNode.children.length > 2) rootNode.firstElementChild.remove();
    setTimeout(() => {
      node.style.opacity = "0";
      node.style.transition = "opacity .2s";
      setTimeout(() => node.remove(), 220);
    }, 2400);
  }

  let sheetCleanup = null;

  function closeSheet() {
    if (sheetCleanup) {
      sheetCleanup();
      sheetCleanup = null;
    }
    $("#sheet-root").innerHTML = "";
  }

  function openSheet({ title, lead = "", body, submitLabel = "저장", danger = false, onSubmit, onMount }) {
    closeSheet();
    const root = $("#sheet-root");
    root.innerHTML = `<div class="sheet-backdrop" data-backdrop>
      <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-title">
        <div class="handle" aria-hidden="true"></div>
        <h2 id="sheet-title">${esc(title)}</h2>
        ${lead ? `<p class="lead">${esc(lead)}</p>` : ""}
        <form novalidate>
          ${body}
          <p class="error-text" data-error role="alert"></p>
          <div class="form-foot">
            <button type="button" class="btn ghost" data-close>취소</button>
            <button type="submit" class="btn ${danger ? "danger" : "primary"}">${esc(submitLabel)}</button>
          </div>
        </form>
      </div>
    </div>`;

    const form = $("form", root);
    const errorNode = $("[data-error]", root);
    const first = form.querySelector("input, textarea, select");
    if (first) first.focus({ preventScroll: true });

    const onKey = (event) => {
      if (event.key === "Escape") closeSheet();
    };
    const onClick = (event) => {
      if (event.target.matches("[data-backdrop]") || event.target.closest("[data-close]")) {
        event.preventDefault();
        closeSheet();
      }
    };
    document.addEventListener("keydown", onKey);
    root.addEventListener("click", onClick);
    sheetCleanup = () => {
      document.removeEventListener("keydown", onKey);
      root.removeEventListener("click", onClick);
    };

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const submit = form.querySelector('button[type="submit"]');
      const label = submit.textContent;
      submit.disabled = true;
      submit.textContent = "처리 중…";
      errorNode.textContent = "";
      try {
        await onSubmit(new FormData(form), form, errorNode);
        closeSheet();
      } catch (error) {
        errorNode.textContent = error.message || "처리하지 못했습니다.";
        submit.disabled = false;
        submit.textContent = label;
      }
    });

    if (onMount) onMount(form);
  }

  function validateFile(file) {
    if (!file) return null;
    if (file.size > MAX_FILE) {
      throw new Error(`파일은 ${Math.round(MAX_FILE / 1024)}KB까지 올릴 수 있습니다. (현재 ${Math.round(file.size / 1024)}KB)`);
    }
    if (file.size === 0) throw new Error("빈 파일은 올릴 수 없습니다.");
    return file;
  }

  /* ──────────────────────────────────────────────────────────
     시트 폼
     ────────────────────────────────────────────────────────── */
  function ruleSheet() {
    openSheet({
      title: "GKD 규칙 추가",
      lead: "선택자는 화면의 노드를 찾는 식입니다. 예: [text=\"닫기\"][clickable=true]",
      submitLabel: "규칙 저장",
      body: `<div class="field"><span>규칙 이름</span><input name="name" required maxlength="120" placeholder="예: 팝업 닫기" /></div>
        <div class="row2">
          <div class="field"><span>패키지명</span><input name="package_name" required maxlength="200" placeholder="com.example.app" inputmode="latin" /></div>
          <div class="field"><span>앱 이름</span><input name="app_name" maxlength="80" placeholder="예시 앱" /></div>
        </div>
        <div class="row2">
          <div class="field"><span>그룹</span><input name="group_name" maxlength="80" value="광고 닫기" /></div>
          <div class="field"><span>최대 실행</span><input name="action_max" type="number" min="0" max="50" value="1" inputmode="numeric" /></div>
        </div>
        <div class="field"><span>GKD 선택자</span><input name="selector" required maxlength="400" placeholder='[text="건너뛰기"][clickable=true]' /></div>
        <div class="row2">
          <div class="field"><span>인식 시간(ms)</span><input name="match_time" type="number" min="1000" max="60000" step="1000" value="10000" inputmode="numeric" /></div>
          <div class="field"><span>카테고리</span><input name="category" maxlength="80" value="광고·팝업" /></div>
        </div>
        <p class="hint">선택자는 대괄호 짝이 맞아야 하며, 400자까지 저장됩니다.</p>`,
      onSubmit: async (data) => {
        const payload = {
          name: safeText(data.get("name"), 120),
          package_name: safeText(data.get("package_name"), 200),
          app_name: safeText(data.get("app_name"), 80),
          group_name: safeText(data.get("group_name"), 80) || "기본",
          category: safeText(data.get("category"), 80) || "기본",
          selector: safeText(data.get("selector"), 400),
          action_max: Number(data.get("action_max") || 1),
          match_time: Number(data.get("match_time") || 10000),
          enabled: true,
        };
        if (!payload.name) throw new Error("규칙 이름을 입력하세요.");
        if (!/^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$/.test(payload.package_name)) {
          throw new Error("패키지명은 com.example.app 형식이어야 합니다.");
        }
        if (!payload.selector) throw new Error("GKD 선택자를 입력하세요.");
        if ((payload.selector.match(/\[/g) || []).length !== (payload.selector.match(/\]/g) || []).length) {
          throw new Error("선택자의 대괄호 짝이 맞지 않습니다.");
        }
        await Backend.createRule(payload);
        await refresh({ silent: true });
        toast("규칙을 추가했습니다");
      },
    });
  }

  function proxySheet() {
    openSheet({
      title: "프록시 프로필 추가",
      lead: "활성 프로필만 Base64 구독에 포함됩니다.",
      submitLabel: "프로필 저장",
      body: `<div class="field"><span>이름</span><input name="name" required maxlength="80" placeholder="서울-02" /></div>
        <div class="row2">
          <div class="field"><span>프로토콜</span><select name="protocol"><option value="vless">vless</option><option value="vmess">vmess</option><option value="trojan">trojan</option><option value="ss">ss</option></select></div>
          <div class="field"><span>포트</span><input name="port" type="number" min="1" max="65535" value="443" inputmode="numeric" /></div>
        </div>
        <div class="field"><span>서버 주소</span><input name="address" required maxlength="253" placeholder="server.example.net" inputmode="url" /></div>
        <div class="field" data-credential="uuid"><span>UUID</span><input name="uuid" maxlength="120" placeholder="vless / vmess UUID" autocomplete="off" /></div>
        <div class="field" data-credential="password"><span>비밀번호</span><input name="password" maxlength="200" placeholder="trojan / ss" autocomplete="off" /></div>
        <details class="panel">
          <summary>고급 설정</summary>
          <div class="panel-body">
            <div class="row2">
              <div class="field"><span>보안</span><select name="security"><option value="tls">tls</option><option value="none">none</option><option value="reality">reality</option></select></div>
              <div class="field"><span>전송</span><select name="network"><option value="ws">ws</option><option value="tcp">tcp</option><option value="grpc">grpc</option></select></div>
            </div>
            <div class="field"><span>SNI</span><input name="sni" maxlength="253" /></div>
            <div class="row2">
              <div class="field"><span>Path</span><input name="path" maxlength="200" placeholder="/ws" /></div>
              <div class="field"><span>Host</span><input name="host" maxlength="253" /></div>
            </div>
            <div class="field"><span>태그</span><input name="tags" maxlength="120" placeholder="kr, primary" /></div>
          </div>
        </details>`,
      onMount: (form) => {
        const protocol = form.querySelector('[name="protocol"]');
        const sync = () => {
          const needsUuid = ["vless", "vmess"].includes(protocol.value);
          form.querySelector('[data-credential="uuid"]').hidden = !needsUuid;
          form.querySelector('[data-credential="password"]').hidden = needsUuid;
        };
        protocol.addEventListener("change", sync);
        sync();
      },
      onSubmit: async (data) => {
        const payload = {
          name: safeText(data.get("name"), 80),
          protocol: String(data.get("protocol") || "vless"),
          address: safeText(data.get("address"), 253),
          port: Number(data.get("port") || 443),
          uuid: safeText(data.get("uuid"), 120),
          password: String(data.get("password") || "").slice(0, 200),
          security: String(data.get("security") || "tls"),
          network: String(data.get("network") || "ws"),
          sni: safeText(data.get("sni"), 253),
          path: safeText(data.get("path"), 200),
          host: safeText(data.get("host"), 253),
          tags: String(data.get("tags") || "")
            .split(",")
            .map((tag) => tag.trim())
            .filter(Boolean)
            .slice(0, 10),
          enabled: true,
        };
        if (!payload.name) throw new Error("프로필 이름을 입력하세요.");
        if (!payload.address) throw new Error("서버 주소를 입력하세요.");
        if (["vless", "vmess"].includes(payload.protocol) && !payload.uuid) throw new Error("UUID를 입력하세요.");
        if (["trojan", "ss"].includes(payload.protocol) && !payload.password) throw new Error("비밀번호를 입력하세요.");
        await Backend.createProxy(payload);
        await refresh({ silent: true });
        toast("프로필을 추가했습니다");
      },
    });
  }

  function taskSheet() {
    openSheet({
      title: "Termux 태스크 추가",
      lead: "서버는 명령을 대신 실행하지 않습니다. 기기의 에이전트가 가져가 실행합니다.",
      submitLabel: "대기열에 넣기",
      body: `<div class="field"><span>제목</span><input name="title" required maxlength="120" placeholder="예: 저장공간 사용량 확인" /></div>
        <div class="field"><span>명령</span><textarea name="command" required maxlength="2000" placeholder="du -sh ~ | cut -f1" spellcheck="false"></textarea></div>
        <div class="field"><span>대상 기기</span><select name="device_id"><option value="*">모든 기기</option><option value="pixel-8">pixel-8</option></select></div>
        <p class="hint">되돌릴 수 없는 명령은 신중히 등록하세요.</p>`,
      onSubmit: async (data) => {
        const payload = {
          title: safeText(data.get("title"), 120),
          command: String(data.get("command") || "").trim().slice(0, 2000),
          device_id: String(data.get("device_id") || "*"),
        };
        if (!payload.title) throw new Error("제목을 입력하세요.");
        if (!payload.command) throw new Error("명령을 입력하세요.");
        await Backend.createTask(payload);
        await refresh({ silent: true });
        toast("대기열에 넣었습니다");
      },
    });
  }

  function postSheet() {
    openSheet({
      title: "글 · 파일 남기기",
      lead: `본문 ${MAX_BODY}자, 파일 ${Math.round(MAX_FILE / 1024)}KB까지 저장됩니다.`,
      submitLabel: "저장",
      body: `<div class="field"><span>제목</span><input name="title" required maxlength="120" placeholder="예: 12월 7일 점검 메모" /></div>
        <div class="field"><span>본문</span><textarea name="body" maxlength="${MAX_BODY}" rows="5" placeholder="자유롭게 적으세요"></textarea></div>
        <div class="row2">
          <div class="field"><span>작성자</span><input name="author" maxlength="40" value="예링" /></div>
          <div class="field"><span>파일</span><input name="file" type="file" accept="image/*,.pdf,.txt,.md,.json,.zip,.csv" /></div>
        </div>
        <div data-file-preview></div>`,
      onMount: (form) => {
        const input = form.querySelector('[name="file"]');
        const preview = form.querySelector("[data-file-preview]");
        input.addEventListener("change", () => {
          const file = input.files && input.files[0];
          preview.innerHTML = "";
          if (!file) return;
          try {
            validateFile(file);
          } catch (error) {
            form.querySelector("[data-error]").textContent = error.message;
            input.value = "";
            return;
          }
          form.querySelector("[data-error]").textContent = "";
          const row = document.createElement("div");
          row.className = "file-row";
          const name = document.createElement("div");
          name.className = "fmeta";
          name.innerHTML = `<div class="fname">${esc(file.name)}</div><div class="fsize">${esc(bytes(file.size))} · ${esc(file.type || "파일")}</div>`;
          row.appendChild(name);
          if ((file.type || "").startsWith("image/")) {
            const img = document.createElement("img");
            img.alt = `${file.name} 미리보기`;
            img.src = URL.createObjectURL(file);
            img.onload = () => URL.revokeObjectURL(img.src);
            row.insertBefore(img, name);
          }
          preview.appendChild(row);
        });
      },
      onSubmit: async (data) => {
        const title = safeText(data.get("title"), 120);
        const body = String(data.get("body") || "").trim().slice(0, MAX_BODY);
        if (!title) throw new Error("제목을 입력하세요.");
        const picked = data.get("file");
        const file = picked && picked.size > 0 ? validateFile(picked) : null;
        const post = await Backend.createPost({ title, body, author: safeText(data.get("author"), 40) || "예링" });
        let uploadError = null;
        if (file) {
          try {
            await Backend.uploadFile(file, post.id);
          } catch (error) {
            uploadError = error;
          }
        }
        await refresh({ silent: true });
        if (uploadError) {
          toast(`글은 저장됐지만 파일은 실패했습니다: ${uploadError.message}`, "err");
        } else {
          toast("저장했습니다");
        }
      },
    });
  }

  function promptSheet(text) {
    openSheet({
      title: "예잉에게 보내기",
      lead: "Pickle 앱 밖에서는 채팅으로 바로 보낼 수 없습니다. 문구를 복사해 붙여넣으세요.",
      submitLabel: "문구 복사",
      body: `<pre class="code" style="white-space:pre-wrap">${esc(text)}</pre>`,
      onSubmit: async () => {
        await copyText(text, "요청 문구");
      },
    });
  }

  function copyText(text, label = "복사") {
    return (async () => {
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(text);
        } else {
          const area = document.createElement("textarea");
          area.value = text;
          area.setAttribute("readonly", "");
          area.style.position = "fixed";
          area.style.opacity = "0";
          document.body.appendChild(area);
          area.select();
          const ok = document.execCommand("copy");
          area.remove();
          if (!ok) throw new Error("copy failed");
        }
        toast(`${label} 완료`);
        return true;
      } catch {
        toast("복사하지 못했습니다. 문구를 직접 선택하세요.", "err");
        return false;
      }
    })();
  }

  /* ──────────────────────────────────────────────────────────
     동작
     ────────────────────────────────────────────────────────── */
  async function run(action) {
    try {
      await action();
    } catch (error) {
      toast(error.message || "처리하지 못했습니다.", "err");
      await refresh({ silent: true });
    }
  }

  const actions = {
    "new-rule": () => ruleSheet(),
    "new-proxy": () => proxySheet(),
    "new-task": () => taskSheet(),
    "new-post": () => postSheet(),
    "copy-rules-json": () => copyText(JSON.stringify(gkdDocument(), null, 2), "GKD JSON"),
    "copy-proxy-b64": () => copyText(subscriptionPayload().base64, "Base64 구독"),
    "copy-proxy-raw": () => copyText(subscriptionPayload().raw, "구독 원문"),
    "copy-bootstrap": () => copyText(bootstrapScript(), "부트스트랩 스크립트"),
    "tetris-start": () => Tetris.start(),
    "tetris-restart": () => Tetris.restart(),
    "tetris-pause": () => Tetris.pause(),
    "tetris-left": () => Tetris.move(-1),
    "tetris-right": () => Tetris.move(1),
    "tetris-rotate": () => Tetris.rotate(),
    "tetris-down": () => Tetris.softDrop(),
    "tetris-drop": () => Tetris.hardDrop(),
    "tetris-ai": () => {
      const enabled = Tetris.toggleAi();
      toast(enabled ? "AI 자동 플레이를 켰습니다" : "AI 자동 플레이를 껐습니다");
      postAiStatus(true);
    },
    "tetris-new-room": () => roomSheet(),
    "tetris-preset": () => toggleGamePreset(),
    "tetris-join": () =>
      run(async () => {
        if (!state.tetrisRoomId) {
          toast("입장할 방을 먼저 선택하세요.", "warn");
          return;
        }
        await Backend.joinTetrisRoom(state.tetrisRoomId);
        await refresh({ silent: true });
        toast("방에 입장했습니다");
      }),
    "cancel-delete": () => {
      state.pendingDelete = null;
      renderAll();
    },
    "confirm-delete": () =>
      run(async () => {
        const pending = state.pendingDelete;
        if (!pending) return;
        if (pending.kind === "rule") await Backend.deleteRule(pending.id);
        if (pending.kind === "proxy") await Backend.deleteProxy(pending.id);
        if (pending.kind === "task") await Backend.deleteTask(pending.id);
        if (pending.kind === "post") await Backend.deletePost(pending.id);
        if (pending.kind === "file") await Backend.deleteFile(pending.id);
        state.pendingDelete = null;
        await refresh({ silent: true });
        toast("삭제했습니다");
      }),
    "toggle-post": (button) => {
      const id = button.dataset.id;
      if (state.expanded.has(id)) state.expanded.delete(id);
      else state.expanded.add(id);
      renderPosts();
    },
    "copy-text": (button) => copyText(
      button.dataset.text === "rules" ? `${location.origin}/api/rules/export` : `${location.origin}/api/proxies/subscribe`,
      "구독 URL",
    ),
  };

  function bindEvents() {
    document.addEventListener("click", (event) => {
      const tab = event.target.closest("[data-view-btn]");
      if (tab) {
        setView(tab.dataset.viewBtn);
        return;
      }
      const jump = event.target.closest("[data-goto]");
      if (jump) {
        event.preventDefault();
        setView(jump.dataset.goto);
        return;
      }
      const promptLink = event.target.closest('a[href^="prompt:"]');
      if (promptLink) {
        if (INJECTED) return; // Pickle 앱이 자체 시트로 처리
        event.preventDefault();
        let text = promptLink.dataset.prompt || "";
        if (!text) {
          try {
            text = decodeURIComponent(promptLink.getAttribute("href").slice(7));
          } catch {
            text = promptLink.getAttribute("href").slice(7);
          }
        }
        promptSheet(text);
        return;
      }
      const filter = event.target.closest("[data-filter]");
      if (filter) {
        state.filters.tasks = filter.dataset.filter;
        LS.set("filter.tasks", state.filters.tasks);
        renderTasks();
        return;
      }
      const button = event.target.closest("[data-action]");
      if (!button) return;
      const action = button.dataset.action;
      event.preventDefault();

      if (action === "ask-delete") {
        state.pendingDelete = { kind: button.dataset.kind, id: button.dataset.id };
        renderAll();
        return;
      }
      if (action === "toggle-rule") {
        const id = button.dataset.id;
        const rule = state.data.rules.find((item) => item.id === id);
        if (!rule) return;
        button.disabled = true;
        run(async () => {
          await Backend.toggleRule(id, !rule.enabled);
          await refresh({ silent: true });
          toast(rule.enabled ? "규칙을 껐습니다" : "규칙을 켰습니다");
        });
        return;
      }
      if (action === "toggle-proxy") {
        const id = button.dataset.id;
        const proxy = state.data.proxies.find((item) => item.id === id);
        if (!proxy) return;
        button.disabled = true;
        run(async () => {
          await Backend.toggleProxy(id, !proxy.enabled);
          await refresh({ silent: true });
          toast(proxy.enabled ? "프로필을 껐습니다" : "프로필을 켰습니다");
        });
        return;
      }
      if (action === "task-status") {
        run(async () => {
          await Backend.setTaskStatus(button.dataset.id, button.dataset.status);
          await refresh({ silent: true });
          toast("상태를 바꿨습니다");
        });
        return;
      }
      const handler = actions[action];
      if (handler) run(() => handler(button));
    });

    document.addEventListener("keydown", (event) => {
      const target = event.target.closest && event.target.closest('[role="button"][data-goto]');
      if (target && (event.key === "Enter" || event.key === " ")) {
        event.preventDefault();
        setView(target.dataset.goto);
      }
    });

    document.addEventListener("input", (event) => {
      if (event.target.id === "rule-search") {
        state.queries.rules = event.target.value;
        renderRules();
      }
      if (event.target.id === "notes-search") {
        state.queries.notes = event.target.value;
        renderPosts();
      }
      if (event.target.id === "tetris-speed") {
        state.tetrisSpeed = Tetris.setSpeed(event.target.value);
        LS.set("tetris:speed", state.tetrisSpeed);
        const label = $("#tetris-speed-label");
        if (label) label.textContent = `${state.tetrisSpeed}ms`;
        setTimeout(() => postAiStatus(true), 600);
      }
    });

    document.addEventListener("change", (event) => {
      if (event.target.id === "tetris-rooms") {
        state.tetrisRoomId = event.target.value;
        LS.set("tetris:room", state.tetrisRoomId);
        renderTetrisMeta();
      }
    });

    document.addEventListener("keydown", (event) => {
      if (state.view !== "game") return;
      const tag = (event.target.tagName || "").toLowerCase();
      if (["input", "textarea", "select"].includes(tag)) return;
      if (event.key === "ArrowLeft") {
        event.preventDefault();
        Tetris.move(-1);
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        Tetris.move(1);
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        Tetris.softDrop();
      } else if (event.key === "ArrowUp" || event.key === "x" || event.key === "X") {
        event.preventDefault();
        Tetris.rotate();
      } else if (event.key === " " || event.code === "Space") {
        event.preventDefault();
        Tetris.hardDrop();
      } else if (event.key === "p" || event.key === "P") {
        event.preventDefault();
        Tetris.pause();
      }
    });

    $("#refresh-btn").addEventListener("click", async () => {
      const button = $("#refresh-btn");
      button.classList.add("spin");
      await refresh();
      setTimeout(() => button.classList.remove("spin"), 400);
    });

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && state.data) refresh({ silent: true });
    });

    window.addEventListener("storage", (event) => {
      if (state.mode === "local" && event.key && event.key.startsWith(PREFIX)) refresh({ silent: true });
    });
  }

  function setView(view) {
    const allowed = ["ops", "gkd", "proxy", "runtime", "notes", "game"];
    const next = allowed.includes(view) ? view : "ops";
    state.view = next;
    LS.set("view", next);
    $$("[data-view]").forEach((panel) => panel.classList.toggle("is-active", panel.dataset.view === next));
    $$("[data-view-btn]").forEach((button) => {
      const active = button.dataset.viewBtn === next;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-selected", String(active));
    });
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  /* 저장된 선택 복원 — 값이 있을 때만, 초기화하지 않는다 */
  const savedView = LS.get("view");
  if (["ops", "gkd", "proxy", "runtime", "notes", "game"].includes(savedView)) state.view = savedView;
  state.tetrisRoomId = LS.get("tetris:room") || "";
  state.tetrisSpeed = Number(LS.get("tetris:speed")) || 220;
  const savedFilter = LS.get("filter.tasks");
  if (["all", "queued", "running", "done"].includes(savedFilter)) state.filters.tasks = savedFilter;
  setView(state.view);

  boot();
})();
