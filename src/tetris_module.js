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
