const RANKS = ["一", "二", "三", "四", "五", "六", "七", "八", "九"];
const FILES = ["９", "８", "７", "６", "５", "４", "３", "２", "１"];
const JA = {
  P: "歩", L: "香", N: "桂", S: "銀", G: "金", B: "角", R: "飛", K: "玉",
  "+P": "と", "+L": "杏", "+N": "圭", "+S": "全", "+B": "馬", "+R": "龍",
};
const HAND_ORDER = ["R", "B", "G", "S", "N", "L", "P"];

const boardEl = document.getElementById("board");
const fileEl = document.getElementById("file-labels");
const rankEl = document.getElementById("rank-labels");
const statusEl = document.getElementById("status");
const movesEl = document.getElementById("moves");
const promoEl = document.getElementById("promo");
const freshEl = document.getElementById("fresh");
const noticeTextEl = document.getElementById("notice-text");
const continueEl = document.getElementById("gate-go");
const branchPlayEl = document.getElementById("branch-play");
const lessonEl = document.getElementById("lesson");
const lessonDock = document.getElementById("lesson-dock");
const lessonFace = document.getElementById("lesson-dock-face");
const askForm = document.getElementById("ask-form");
const askText = document.getElementById("ask-text");
const stripsEl = document.getElementById("strips");
const kifuEl = document.getElementById("kifu");
const arrowsEl = document.getElementById("arrows");
const bookLimitInput = document.getElementById("book-limit");
const bookLimitN = document.getElementById("book-limit-n");
const depthInput = document.getElementById("depth");
const depthN = document.getElementById("depth-n");
const backEl = document.getElementById("back");
const forwardEl = document.getElementById("forward");
const plyRange = document.getElementById("ply-range");
let state = null;
let selected = null;
let pending = null;
let posting = false;
let gateToken = 0;
let held = null;
let gateText = "";
let lesson = "";
let guide = [];
let branches = [];
let viewId = "live";
let cursor = 0;
let userPicked = false;
let explaining = false;
let marks = { from: new Set(), to: new Set() };
let holding = false;
let latestRev = 0;
let bootId = "";
const pageId = (window.crypto && typeof crypto.randomUUID === "function")
  ? crypto.randomUUID()
  : String(Date.now()) + Math.random().toString(16).slice(2);
const agentEl = document.getElementById("agent");
const effortEl = document.getElementById("effort");
const strengthEl = document.getElementById("strength");
const engineNote = document.getElementById("engine-note");
const engineProblem = document.getElementById("engine-problem");
const engineStartEl = document.getElementById("engine-start");
let modelCatalog = [];
let modelReady = false;
let wantedAgent = { id: "", effort: "" };
let agentPosting = false;
let strength = "best";
let strengthPosting = false;
let enginePosting = false;
let stopped = null;
let bookLimit = 1;
let bookAlways = false;
let replyManual = false;
let gameCursor = null;
let pendingSave = null;
const BOOK_COLORS = ["#d56a28", "#e2bc4e", "#6eae58"];

fileEl.innerHTML = FILES.map((label) => `<span>${label}</span>`).join("");
rankEl.innerHTML = RANKS.map((label) => `<span>${label}</span>`).join("");

function thinking() {
  return state && state.study && state.study.thinking;
}

function shownBranches() {
  if (!state || !state.stopped || !state.departure) return [];
  return state.departure.branches || [];
}

function currentBranch() {
  return shownBranches().find((item) => item.id === viewId) || null;
}

function forkFrame() {
  const branch = shownBranches()[0];
  if (!branch || !branch.frames || branch.fork == null) return null;
  return branch.frames[Math.min(branch.fork, branch.frames.length - 1)] || null;
}

function frameAt(branch) {
  return branch.frames[Math.min(cursor, branch.frames.length - 1)];
}

function reviewFrame() {
  if (!state || viewOf().live) return null;
  if (viewId === "ply" && gameCursor != null) return (state.frames || [])[gameCursor] || null;
  if (viewId === "base") return forkFrame();
  return currentBranch() ? frameAt(currentBranch()) : null;
}

function mayMoveSide(side) {
  return side === playerColor() || replyManual;
}

function canPlay(view) {
  if (!state || !view || holding || thinking()) return false;
  if (view.live && (state.result || {}).over) return false;
  if (!mayMoveSide(view.side)) return false;
  if (view.live) return true;
  return viewId === "base" || viewId === "ply" || !!currentBranch();
}

function legalNow() {
  const frame = reviewFrame();
  if (frame && frame.legal) return frame.legal;
  return state.legal || [];
}

function esc(text) {
  return String(text).replace(/[&<>]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[ch]));
}

function squaresOf(usi) {
  if (!usi || usi.includes("*")) return usi ? [usi.slice(2, 4)] : [];
  return [usi.slice(0, 2), usi.slice(2, 4)];
}

function parseSfen(sfen) {
  const parts = sfen.split(" ");
  const rows = [];
  parts[0].split("/").forEach((rank, rankIndex) => {
    const row = [];
    for (let i = 0; i < rank.length; i += 1) {
      if (rank[i] >= "1" && rank[i] <= "9") {
        const blank = Number(rank[i]);
        for (let n = 0; n < blank; n += 1) {
          row.push({ sq: squareName(row.length, rankIndex), piece: null });
        }
        continue;
      }
      let symbol = rank[i];
      if (symbol === "+") {
        i += 1;
        symbol += rank[i];
      }
      const letter = symbol[0] === "+" ? symbol.slice(1) : symbol;
      const upper = (symbol[0] === "+" ? "+" : "") + letter.toUpperCase();
      const color = letter === letter.toUpperCase() ? "sente" : "gote";
      row.push({
        sq: squareName(row.length, rankIndex),
        piece: { ja: JA[upper] || upper, color },
      });
    }
    rows.push(row);
  });
  return { rows, hands: parseHands(parts[2]), side: parts[1] === "b" ? "sente" : "gote" };
}

function squareName(index, rankIndex) {
  return String(9 - index) + "abcdefghi"[rankIndex];
}

function parseHands(text) {
  const counts = { sente: {}, gote: {} };
  if (text && text !== "-") {
    const found = text.match(/(\d*)([PLNSGBRK])/gi) || [];
    found.forEach((item) => {
      const symbol = item.slice(-1);
      const count = Number(item.slice(0, -1) || "1");
      const color = symbol === symbol.toUpperCase() ? "sente" : "gote";
      counts[color][symbol.toUpperCase()] = count;
    });
  }
  const hands = {};
  for (const color of ["sente", "gote"]) {
    hands[color] = HAND_ORDER.filter((symbol) => counts[color][symbol]).map((symbol) => ({
      symbol,
      ja: JA[symbol],
      count: counts[color][symbol],
    }));
  }
  return hands;
}

function liveView(special, marks) {
  return {
    rows: state.rows,
    hands: state.hands,
    side: state.side,
    lastUsi: state.lastUsi,
    live: true,
    special: !!special,
    marks: marks == null ? state.marks || [] : marks,
  };
}

function frameView(frame, special) {
  if (frame && frame.sfen === state.sfen) {
    return liveView(special, frame.marks);
  }
  const parsed = parseSfen(frame.sfen);
  return {
    rows: parsed.rows,
    hands: parsed.hands,
    side: parsed.side,
    lastUsi: frame.usi,
    live: false,
    special: !!special,
    marks: frame.marks || [],
  };
}

function focusView() {
  if (!state || !state.reading || !state.focus || !state.focus.sfen) return null;
  const parsed = parseSfen(state.focus.sfen);
  return {
    rows: parsed.rows,
    hands: parsed.hands,
    side: parsed.side,
    lastUsi: state.focus.lastUsi,
    live: false,
    special: true,
    marks: state.focus.marks || [],
  };
}

let orientAs = null;

function playerColor() {
  return orientAs || (state && state.player) || "sente";
}

function flipped() {
  return playerColor() === "gote";
}

function facing(color) {
  return color === playerColor() ? color : color + " up";
}

function orientedRows(rows) {
  if (!flipped()) return rows;
  return rows.slice().reverse().map((row) => row.slice().reverse());
}

function timelineView(index) {
  const frames = (state && state.frames) || [];
  const frame = frames[index];
  if (!frame) return liveView(false, null);
  const parsed = parseSfen(frame.sfen);
  const atEnd = index === ((state.moves || []).length);
  return {
    rows: parsed.rows,
    hands: parsed.hands,
    side: parsed.side,
    lastUsi: frame.usi,
    live: atEnd,
    special: false,
    marks: frame.marks || [],
  };
}

function viewOf() {
  const early = focusView();
  if (early) return early;
  if (viewId === "ply" && gameCursor != null) return timelineView(gameCursor);
  if (viewId === "base") {
    const frame = forkFrame();
    if (frame) return frameView(frame, true);
  }
  const branch = currentBranch();
  if (!branch) return liveView(false, null);
  return frameView(frameAt(branch), false);
}

function statusText() {
  if (!state) return "読み込み中";
  const result = state.result || {};
  if (result.over && result.kind === "checkmate") {
    return "詰み。" + (result.winner === "sente" ? "先手" : "後手") + "の勝ち";
  }
  if (state.readingForecast) return "分岐を読んでいます";
  if (state.reading && state.focus) return "分岐の直前です";
  if (viewId === "ply") {
    if (!gameCursor) return "開始局面です";
    return gameCursor + "手目を見ています";
  }
  const branchNow = currentBranch();
  if (branchNow) return branchNow.title + "を見ています";
  const view = viewOf();
  if (!view.live) {
    if (viewId === "base") return state.stopped && state.stopped.forecast ? "分岐の予想です" : "分岐の直前です";
    return "分岐を見ています";
  }
  if (result.over && result.kind === "repetition") return "千日手";
  if (result.over && result.kind === "no-move") {
    return (result.winner === "sente" ? "先手" : "後手") + "の勝ち。指せる手がありません";
  }
  if (thinking()) {
    const who = state.side === "sente" ? "先手" : "後手";
    const played = state.moves.length && state.moves[state.moves.length - 1].side === (state.player || "sente");
    return (played ? "あなたの手は指しました。" : "") + who + "を読んでいます";
  }
  const mine = state.side === (state.player || "sente");
  const name = state.side === "sente" ? "先手" : "後手";
  let who = mine ? "あなたの番（" + name + "）" : "こちらの番（" + name + "）";
  if (!mine && replyManual) who = "相手の番（" + name + "）";
  return state.inCheck ? who + "。王手" : who;
}

function handTitle(color, sideMode) {
  const name = color === "gote" ? "後手" : "先手";
  if (!sideMode) return name + "の持駒";
  const text = name + "持駒";
  const lines = [];
  for (let i = 0; i < text.length; i += 2) lines.push(text.slice(i, i + 2));
  return lines.join("<br>");
}

function renderHands() {
  if (!state) return;
  const view = viewOf();
  const player = playerColor();
  const wrap = document.querySelector(".board-wrap");
  if (wrap) wrap.classList.toggle("player-gote", player === "gote");
  const sideMode = !!(wrap && wrap.classList.contains("hands-side"));
  const topColor = player === "sente" ? "gote" : "sente";
  for (const color of ["gote", "sente"]) {
    const el = document.getElementById(color === "gote" ? "hand-gote" : "hand-sente");
    if (!el) continue;
    const turn = view.side;
    const mine = canPlay(view) && turn === color;
    const up = !sideMode && color === topColor;
    const pieces = (view.hands[color] || [])
      .map((piece) => {
        const on = canPlay(view) && selected && selected.drop === piece.symbol;
        const turned = up ? " up" : "";
        return `<button type="button" class="hand-piece ${color}${turned}${on ? " selected" : ""}" data-drop="${piece.symbol}" ${mine ? "" : "disabled"}>${piece.ja}${piece.count > 1 ? piece.count : ""}</button>`;
      })
      .join("");
    const title = `<span class="hand-label">${handTitle(color, sideMode)}</span>`;
    if (!sideMode) {
      el.innerHTML = title + pieces;
      continue;
    }
    const stack = `<span class="hand-pieces">${pieces}</span>`;
    el.innerHTML = color === "gote" ? title + stack : stack + title;
  }
}

function renderCoords() {
  const files = flipped() ? FILES.slice().reverse() : FILES;
  const ranks = flipped() ? RANKS.slice().reverse() : RANKS;
  fileEl.innerHTML = files.map((label) => `<span>${label}</span>`).join("");
  rankEl.innerHTML = ranks.map((label) => `<span>${label}</span>`).join("");
}

function activeMarks() {
  const view = viewOf();
  const marks = (view.marks && view.marks.length) ? view.marks : guide;
  return (marks || []).slice();
}

function bookLimitLabel(value) {
  return Number(value) >= 5 ? "全部" : String(value);
}

function arrowWindow(always, manual, atFork, early, side, player) {
  if (!always && !atFork && !early) return false;
  if (!manual && side !== player) return false;
  return true;
}

function shownBookMarks() {
  const earlyFork = state && state.reading && state.focus;
  const atFork = viewId === "base" && state && state.stopped;
  const view = viewOf();
  if (!arrowWindow(bookAlways, replyManual, !!atFork, !!earlyFork, view.side || "sente", playerColor())) return [];
  const marks = activeMarks();
  if (bookLimit >= 5) return marks;
  return marks.slice(0, bookLimit);
}

function renderBoard() {
  const view = viewOf();
  const last = new Set(squaresOf(view.lastUsi));
  boardEl.innerHTML = orientedRows(view.rows)
    .flat()
    .map((cell) => {
      const classes = ["square"];
      if (last.has(cell.sq)) classes.push("last");
      if (selected && selected.from === cell.sq) classes.push("selected");
      if (selected && selected.targets.has(cell.sq)) {
        classes.push("target");
        if (cell.piece) classes.push("has-piece");
      }
      const glyph = cell.piece ? `<span class="glyph ${facing(cell.piece.color)}">${cell.piece.ja}</span>` : "";
      if (cell.piece) classes.push(cell.piece.color);
      return `<button type="button" class="${classes.join(" ")}" data-sq="${cell.sq}">${glyph}</button>`;
    })
    .join("");
  renderArrows();
}

function arrowMetrics() {
  const style = getComputedStyle(boardEl);
  const borderX = parseFloat(style.borderLeftWidth) || 0;
  const borderY = parseFloat(style.borderTopWidth) || 0;
  const width = boardEl.clientWidth || 468;
  const height = boardEl.clientHeight || 504;
  const stack = arrowsEl.parentElement;
  return {
    originX: boardEl.offsetLeft + borderX,
    originY: boardEl.offsetTop + borderY,
    width,
    height,
    viewW: stack.clientWidth || width + borderX * 2,
    viewH: stack.clientHeight || height + borderY * 2,
  };
}

function squarePoint(sq, metrics) {
  const file = Number(sq[0]);
  const rank = sq.charCodeAt(1) - 97;
  const col = flipped() ? file - 1 : 9 - file;
  const row = flipped() ? 8 - rank : rank;
  const cellW = metrics.width / 9;
  const cellH = metrics.height / 9;
  return {
    x: metrics.originX + col * cellW + cellW / 2,
    y: metrics.originY + row * cellH + cellH / 2,
    cell: Math.min(cellW, cellH),
  };
}

function renderArrows() {
  if (!arrowsEl) return;
  const metrics = arrowMetrics();
  arrowsEl.setAttribute("viewBox", `0 0 ${metrics.viewW} ${metrics.viewH}`);
  arrowsEl.replaceChildren();
  const marks = shownBookMarks();
  const side = viewOf().side || "sente";
  for (let index = marks.length - 1; index >= 0; index -= 1) {
    const mark = marks[index];
    if (!mark.to) continue;
    const to = squarePoint(mark.to, metrics);
    let from = mark.from ? squarePoint(mark.from, metrics) : null;
    if (!from) {
      const dir = side === playerColor() ? 1 : -1;
      from = { x: to.x, y: to.y + dir * to.cell * 0.72 };
    }
    drawArrow(arrowsEl, from, to, BOOK_COLORS[Math.min(index, 2)], Boolean(mark.from));
  }
}

function drawArrow(svg, from, to, color, shortenStart) {
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  const len = Math.hypot(dx, dy) || 1;
  const ux = dx / len;
  const uy = dy / len;
  const head = 17;
  const minShaft = 8;
  const axial = Math.min(Math.abs(dx), Math.abs(dy)) < 2;
  let startReach = axial ? 21 : 24;
  let endReach = axial ? 1 : 4;
  const startCut0 = shortenStart ? startReach : 0;
  if (startCut0 + endReach + head + minShaft > len) {
    const room = Math.max(4, len - head - minShaft);
    const parts = startCut0 + endReach;
    const scale = parts > 0 ? room / parts : 1;
    startReach *= scale;
    endReach *= scale;
  }
  const x1 = from.x + ux * (shortenStart ? startReach : 0);
  const y1 = from.y + uy * (shortenStart ? startReach : 0);
  const x2 = to.x - ux * endReach;
  const y2 = to.y - uy * endReach;
  const drawn = Math.hypot(x2 - x1, y2 - y1) || 1;
  const neck = 4;
  const wing = 9.4;
  const tail = 4;
  const flare = 3;
  const base = Math.max(6, drawn - head);
  const bx = x1 + ux * base;
  const by = y1 + uy * base;
  const px = -uy;
  const py = ux;
  const points = [
    [x1 + px * tail, y1 + py * tail],
    [bx + px * neck, by + py * neck],
    [bx - ux * flare + px * wing, by - uy * flare + py * wing],
    [x2, y2],
    [bx - ux * flare - px * wing, by - uy * flare - py * wing],
    [bx - px * neck, by - py * neck],
    [x1 - px * tail, y1 - py * tail],
  ].map((point) => point[0].toFixed(1) + "," + point[1].toFixed(1)).join(" ");
  const poly = document.createElementNS("http://www.w3.org/2000/svg", "polygon");
  poly.setAttribute("points", points);
  poly.setAttribute("fill", color);
  poly.setAttribute("stroke", "#3a2818");
  poly.setAttribute("stroke-width", "1.1");
  poly.setAttribute("stroke-linejoin", "round");
  svg.appendChild(poly);
}

function syncBookSlider() {
  if (!bookLimitInput) return;
  bookLimitInput.min = "1";
  bookLimitInput.max = "5";
  if (document.activeElement !== bookLimitInput) bookLimitInput.value = String(bookLimit);
  if (bookLimitN) bookLimitN.textContent = bookLimitLabel(document.activeElement === bookLimitInput ? bookLimitInput.value : bookLimit);
}

function syncDepth() {
  if (!depthInput || !state) return;
  const value = state.depth || 2;
  if (document.activeElement !== depthInput) depthInput.value = String(value);
  if (depthN) depthN.textContent = document.activeElement === depthInput ? depthInput.value : String(value);
}

const VIA = { book: "定跡", eval: "評価値最善", random: "ランダム" };

function viaLabel(move) {
  if (move.via === "eval") return (move.side === "gote" ? "後手" : "先手") + "の最善";
  if (move.book) return move.book;
  if (move.via === "book") return VIA.book;
  return VIA[move.via] || "";
}

function moveTo(usi) {
  if (!usi || usi.length < 4) return "";
  return usi.slice(2, 4);
}

function kifuText(move, previous) {
  const text = face((move && move.kif) || "");
  if (!previous || !text || text.length < 3 || text.startsWith("同") || text.endsWith("打")) return text;
  const to = moveTo(move.usi);
  if (!to || to !== moveTo(previous.usi)) return text;
  return text.slice(0, 2) + "同" + text.slice(2);
}

function viewedMoves() {
  const branch = currentBranch();
  if (branch) {
    return branch.frames.slice(1).map((frame) => ({
      kif: frame.kif,
      side: frame.side,
      via: frame.via || "",
      usi: frame.usi,
    }));
  }
  const moves = (state && state.moves) || [];
  if (state && state.reading && state.focus && state.focus.ply != null) {
    return moves.slice(0, state.focus.ply);
  }
  if (viewId === "ply" && gameCursor != null) return moves.slice(0, gameCursor);
  if (viewId === "base" && state.stopped && state.stopped.ply != null) {
    return moves.slice(0, state.stopped.ply);
  }
  return moves;
}

function renderMoves() {
  const items = viewedMoves();
  const branch = currentBranch();
  const focus = branch
    ? (cursor <= 0 ? -1 : Math.min(items.length - 1, cursor - 1))
    : items.length - 1;
  movesEl.innerHTML = items
    .map((move, index) => {
      const mark = move.side === "gote" ? "△" : "▲";
      const label = viaLabel(move);
      const tag = label ? `<span class="tag">${label}</span>` : "<span></span>";
      const now = index === focus ? " now" : "";
      const shown = kifuText(move, items[index - 1]);
      return `<li class="${now.trim()}"><span class="n">${index + 1}</span><span>${mark}${esc(shown)}</span>${tag}</li>`;
    })
    .join("");
  const current = movesEl.querySelector(".now") || movesEl.lastElementChild;
  if (current) {
    const pane = movesEl.getBoundingClientRect();
    const box = current.getBoundingClientRect();
    if (box.top < pane.top) movesEl.scrollTop -= pane.top - box.top;
    else if (box.bottom > pane.bottom) movesEl.scrollTop += box.bottom - pane.bottom;
  }
}

let fitting = false;

const LESSON_MIN = 200;
const SHELF_MIN_FLOOR = 160;
const SHELF_MAX = 560;
const KIFU_ROWS_MAX = 9;
const KIFU_ROWS_MIN = 4;
const BLUE_MAX = 200;
const BLUE_MIN_WAS = 120;
const SHRINK_LEAD = 140;

function setBoardScale(scale) {
  document.documentElement.style.setProperty("--board-scale", String(scale));
}

function shelfFloorHeight() {
  const frame = document.querySelector("#branch-frame");
  if (!frame) return 220;
  const cs = getComputedStyle(frame);
  const pad = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
  const border = (parseFloat(cs.borderTopWidth) || 0) + (parseFloat(cs.borderBottomWidth) || 0);
  const heading = frame.querySelector("h2");
  let head = 0;
  if (heading) {
    const hs = getComputedStyle(heading);
    head = heading.offsetHeight + (parseFloat(hs.marginTop) || 0) + (parseFloat(hs.marginBottom) || 0);
  }
  const card = frame.querySelector(".thumb");
  const cardH = card ? card.offsetHeight : 104;
  const strips = frame.querySelector(".strips");
  const gap = strips ? (parseFloat(getComputedStyle(strips).gap) || 0) : 8;
  return pad + border + head + cardH * 1.5 + gap;
}

function blueFloorHeight() {
  const blue = document.querySelector(".side");
  const status = document.getElementById("status");
  const button = document.getElementById("gate-go");
  if (!blue || !status) return BLUE_MIN_WAS;
  const box = getComputedStyle(blue);
  const pad = (parseFloat(box.paddingTop) || 0) + (parseFloat(box.paddingBottom) || 0);
  const border = (parseFloat(box.borderTopWidth) || 0) + (parseFloat(box.borderBottomWidth) || 0);
  const statusStyle = getComputedStyle(status);
  const text = document.getElementById("notice-text");
  const textStyle = text ? getComputedStyle(text) : statusStyle;
  const textLine = parseFloat(textStyle.lineHeight);
  const statusH = status.offsetHeight + (parseFloat(statusStyle.marginBottom) || 0);
  const textH = (Number.isFinite(textLine) ? textLine : (text ? text.offsetHeight : 24)) + (parseFloat(textStyle.marginBottom) || 0);
  let buttonH = button && button.offsetHeight;
  if (!buttonH && button) {
    const buttonStyle = getComputedStyle(button);
    const font = parseFloat(buttonStyle.fontSize) || 16;
    buttonH =
      (parseFloat(buttonStyle.paddingTop) || 0) +
      (parseFloat(buttonStyle.paddingBottom) || 0) +
      (parseFloat(buttonStyle.borderTopWidth) || 0) +
      (parseFloat(buttonStyle.borderBottomWidth) || 0) +
      Math.ceil(font * 1.5);
  }
  return Math.ceil(pad + border + statusH + textH + (buttonH || 0));
}

function pinHeight(el, px) {
  const h = Math.round(px * 100) / 100;
  el.style.flex = "0 0 " + h + "px";
  el.style.height = h + "px";
  el.style.minHeight = h + "px";
  el.style.maxHeight = h + "px";
}

const HAND_COL = 48;
const HAND_GAP = 8;

function sideRoom(wrap) {
  const block = wrap.querySelector(".board-block");
  if (!block) return 0;
  return (wrap.clientWidth - block.offsetWidth) / 2;
}

function compressSideHands() {
  const wrap = document.querySelector(".board-wrap");
  if (!wrap || !wrap.classList.contains("hands-side")) return;
  wrap.querySelectorAll(".hand").forEach((hand) => {
    const pieces = hand.querySelector(".hand-pieces");
    const label = hand.querySelector(".hand-label");
    if (!pieces) return;
    const buttons = [...pieces.querySelectorAll(".hand-piece")];
    buttons.forEach((button) => {
      button.style.height = "";
      button.style.minHeight = "";
    });
    if (!buttons.length) return;
    const gap = 4;
    const labelH = label ? label.offsetHeight : 0;
    const style = getComputedStyle(hand);
    const pad = (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
    const innerGap = parseFloat(style.gap) || 0;
    const available = hand.clientHeight - labelH - pad - innerGap;
    const need = buttons.length * 42 + (buttons.length - 1) * gap;
    if (need <= available) return;
    const height = Math.max(24, Math.floor((available - (buttons.length - 1) * gap) / buttons.length));
    buttons.forEach((button) => {
      button.style.height = height + "px";
      button.style.minHeight = height + "px";
    });
  });
}

function placeHands() {
  const wrap = document.querySelector(".board-wrap");
  if (!wrap) return false;
  wrap.classList.remove("hands-side");
  wrap.querySelectorAll(".hand").forEach((el) => {
    el.style.height = "";
    el.style.minHeight = "";
    el.style.maxHeight = "";
  });
  const pad = parseFloat(getComputedStyle(wrap).paddingTop) || 0;
  const side = sideRoom(wrap) + 0.5 >= HAND_COL + HAND_GAP + pad;
  wrap.classList.toggle("hands-side", side);
  if (side) {
    const block = wrap.querySelector(".board-block");
    const height = block ? block.offsetHeight : 0;
    wrap.querySelectorAll(".hand").forEach((el) => {
      el.style.height = height + "px";
      el.style.minHeight = "0";
      el.style.maxHeight = height + "px";
    });
  }
  renderHands();
  if (side) compressSideHands();
  return side;
}

function readLayout() {
  const header = document.querySelector("header.topbar");
  const main = document.querySelector("main");
  const stage = document.querySelector(".stage");
  const wrap = document.querySelector(".board-wrap");
  const boardEl = document.getElementById("board");
  const lesson = document.querySelector(".lesson-frame");
  const side = document.querySelector(".side-col");
  const blue = document.querySelector(".side");
  const actions = document.querySelector(".actions");
  const kifu = document.querySelector("#kifu");
  const shelf = document.querySelector(".shelf-row");
  if (!header || !main || !stage || !wrap || !boardEl || !lesson || !side || !blue || !actions || !kifu || !shelf) return null;
  wrap.classList.remove("hands-side");
  wrap.querySelectorAll(".hand").forEach((el) => {
    el.style.height = "";
    el.style.minHeight = "";
    el.style.maxHeight = "";
  });
  setBoardScale(1);
  wrap.style.width = "";
  wrap.style.minWidth = "";
  wrap.style.maxWidth = "";
  const naturalW = wrap.offsetWidth;
  const naturalWrap = wrap.offsetHeight;
  const naturalGrid = boardEl.offsetHeight;
  wrap.style.width = naturalW + "px";
  wrap.style.minWidth = naturalW + "px";
  wrap.style.maxWidth = naturalW + "px";
  const headerH = header.offsetHeight;
  const mainStyle = getComputedStyle(main);
  const mainPad = (parseFloat(mainStyle.paddingTop) || 0) + (parseFloat(mainStyle.paddingBottom) || 0);
  const stageGap = parseFloat(getComputedStyle(stage).gap) || 0;
  const actionGap = parseFloat(getComputedStyle(actions).gap) || 0;
  const kids = [...actions.children].filter((el) => !el.hidden);
  let chrome = 0;
  for (const el of kids) {
    if (el === kifu || el === shelf || el === blue) continue;
    chrome += el.offsetHeight;
  }
  const gaps = Math.max(0, kids.length - 1) * actionGap;
  const kifuStyle = getComputedStyle(kifu);
  const heading = kifu.querySelector("h2");
  const headingStyle = heading ? getComputedStyle(heading) : null;
  const kChrome =
    (parseFloat(kifuStyle.paddingTop) || 0) +
    (parseFloat(kifuStyle.paddingBottom) || 0) +
    (parseFloat(kifuStyle.borderTopWidth) || 0) +
    (parseFloat(kifuStyle.borderBottomWidth) || 0) +
    (heading ? heading.offsetHeight + (parseFloat(headingStyle.marginTop) || 0) + (parseFloat(headingStyle.marginBottom) || 0) : 0);
  const row = parseFloat(kifuStyle.getPropertyValue("--move-row")) || 24;
  const kMin = kChrome + row * KIFU_ROWS_MIN;
  const kMax = kChrome + row * KIFU_ROWS_MAX;
  let sMin = naturalWrap + stageGap + LESSON_MIN - chrome - BLUE_MAX - gaps - kMin;
  if (sMin < SHELF_MIN_FLOOR) sMin = SHELF_MIN_FLOOR;
  const sMax = Math.max(SHELF_MAX, sMin + (kMax - kMin));
  const blueFit = blueFloorHeight();
  let sFloor = Math.min(sMin, shelfFloorHeight()) + (BLUE_MIN_WAS - blueFit);
  if (sFloor > sMin) sFloor = sMin;
  if (sFloor < 80) sFloor = 80;
  const shelfDrop = sMin - sFloor;
  let blueMin = shelfDrop > 0 ? blueFit : BLUE_MAX;
  let blueDrop = BLUE_MAX - blueMin;
  let scaleMin = naturalGrid > 0 ? 1 - (shelfDrop + blueDrop) / naturalGrid : 1;
  if (scaleMin < 0.42) {
    scaleMin = 0.42;
    blueDrop = Math.max(0, naturalGrid * (1 - scaleMin) - shelfDrop);
    blueMin = BLUE_MAX - blueDrop;
    blueDrop = BLUE_MAX - blueMin;
    scaleMin = naturalGrid > 0 ? 1 - (shelfDrop + blueDrop) / naturalGrid : 1;
  }
  const colMin = naturalWrap + stageGap + LESSON_MIN;
  const colFloor = colMin - naturalGrid * (1 - scaleMin);
  return {
    headerH, mainPad, stageGap, naturalWrap, naturalGrid, naturalW,
    chrome, gaps, kMin, kMax, sMin, sMax, sFloor, scaleMin, blueMin,
    colMin, colFloor,
  };
}

function applyColumns(zoom, spec) {
  const header = document.querySelector("header.topbar");
  const main = document.querySelector("main");
  const stage = document.querySelector(".stage");
  const wrap = document.querySelector(".board-wrap");
  const lesson = document.querySelector(".lesson-frame");
  const side = document.querySelector(".side-col");
  const blue = document.querySelector(".side");
  const kifu = document.querySelector("#kifu");
  const shelf = document.querySelector(".shelf-row");
  const avail = Math.max(0, Math.floor(window.innerHeight / zoom - spec.headerH - spec.mainPad));
  let scale = 1;
  let blueH = BLUE_MAX;
  let kH;
  let sH;
  let lessonH;
  let colH;
  const scaleStart = spec.colMin + SHRINK_LEAD;
  const scaleSpan = Math.max(1, scaleStart - spec.colFloor);
  function clearHands() {
    wrap.classList.remove("hands-side");
    wrap.querySelectorAll(".hand").forEach((el) => {
      el.style.height = "";
      el.style.minHeight = "";
      el.style.maxHeight = "";
    });
  }
  function naturalScale(height) {
    if (height >= scaleStart || spec.scaleMin >= 1) return 1;
    const t = Math.min(1, Math.max(0, (scaleStart - height) / scaleSpan));
    return 1 - t * (1 - spec.scaleMin);
  }
  function roomAt(next) {
    setBoardScale(next);
    clearHands();
    return sideRoom(wrap);
  }
  const handPad = parseFloat(getComputedStyle(wrap).paddingTop) || 0;
  const handNeed = HAND_COL + HAND_GAP + handPad;
  let scaleA = null;
  let availA = scaleStart;
  let saved = 0;
  if (roomAt(spec.scaleMin) + 0.5 >= handNeed && roomAt(1) + 0.5 < handNeed) {
    let lo = spec.scaleMin;
    let hi = 1;
    for (let i = 0; i < 10; i++) {
      const mid = (lo + hi) / 2;
      if (roomAt(mid) + 0.5 >= handNeed) lo = mid;
      else hi = mid;
    }
    scaleA = lo;
    availA = scaleStart - ((1 - scaleA) / (1 - spec.scaleMin)) * scaleSpan;
    setBoardScale(scaleA);
    clearHands();
    const before = wrap.offsetHeight;
    placeHands();
    saved = Math.max(0, before - wrap.offsetHeight);
  }
  if (scaleA === null || avail >= availA) scale = naturalScale(avail);
  else if (avail >= availA - saved) scale = scaleA;
  else scale = naturalScale(avail + saved);
  function lessonBox(fillH) {
    setBoardScale(scale);
    placeHands();
    const wrapH = wrap.offsetHeight;
    const lesson = Math.max(LESSON_MIN, fillH - wrapH - spec.stageGap);
    return { lesson, col: Math.max(fillH, wrapH + spec.stageGap + lesson) };
  }
  if (avail >= spec.colMin) {
    colH = avail;
    const room = colH - spec.chrome - BLUE_MAX - spec.gaps;
    const floor = spec.kMin + spec.sMin;
    const ceiling = spec.kMax + spec.sMax;
    if (room >= ceiling) {
      kH = spec.kMax;
      sH = room - spec.kMax;
    } else if (room <= floor) {
      kH = spec.kMin;
      sH = spec.sMin;
    } else {
      const t = (room - floor) / (ceiling - floor);
      kH = spec.kMin + t * (spec.kMax - spec.kMin);
      sH = spec.sMin + t * (spec.sMax - spec.sMin);
    }
    const box = lessonBox(colH);
    lessonH = box.lesson;
    colH = box.col;
    sH += colH - (blueH + spec.chrome + spec.gaps + kH + sH);
  } else {
    const span = spec.colMin - spec.colFloor;
    const t2 = span > 0 ? Math.min(1, (spec.colMin - avail) / span) : 1;
    blueH = BLUE_MAX - t2 * (BLUE_MAX - spec.blueMin);
    kH = spec.kMin;
    sH = spec.sMin - t2 * (spec.sMin - spec.sFloor);
    setBoardScale(scale);
    const box = lessonBox(avail);
    lessonH = box.lesson;
    colH = box.col;
    sH += colH - (blueH + spec.chrome + spec.gaps + kH + sH);
  }
  if (sH < 80) sH = 80;
  const mainH = colH + spec.mainPad;
  document.body.style.minHeight = Math.max(spec.headerH + mainH, Math.floor(window.innerHeight / zoom)) + "px";
  pinHeight(main, mainH);
  pinHeight(stage, colH);
  pinHeight(side, colH);
  pinHeight(lesson, lessonH);
  pinHeight(kifu, kH);
  pinHeight(shelf, sH);
  pinHeight(blue, blueH);
  renderArrows();
}

function fitPage() {
  if (fitting) return;
  fitting = true;
  const root = document.documentElement;
  try {
    root.style.zoom = "1";
    document.body.style.overflow = "hidden";
    const spec = readLayout();
    if (!spec) return;
    const header = document.querySelector("header.topbar");
    const main = document.querySelector("main");
    const boxW = Math.max(header ? header.offsetWidth : 0, main ? main.offsetWidth : 0);
    const needW = Math.max(boxW, spec.naturalW + 18 + 280 + 48);
    if (!needW) return;
    const zW = Math.min(1, window.innerWidth / needW);
    const zH = Math.min(1, window.innerHeight / (spec.headerH + spec.mainPad + spec.colFloor + 4));
    const z = Math.min(zW > 0 ? zW : 1, zH > 0 ? zH : 1);
    root.style.zoom = String(z);
    applyColumns(z, spec);
  } finally {
    fitting = false;
  }
}

function lockToBoard() {
  const wrap = document.querySelector(".board-wrap");
  if (!wrap || !wrap.offsetWidth) return;
  const width = wrap.offsetWidth + "px";
  const header = document.querySelector("header.topbar");
  if (header) header.style.gridTemplateColumns = width + " minmax(0, 280px)";
  const targets = [document.querySelector(".lesson-frame")];
  for (const el of targets) {
    if (!el) continue;
    el.style.width = width;
    el.style.minWidth = width;
    el.style.maxWidth = width;
    el.style.marginLeft = "0";
  }
}

const MOVE_RE = /[▲△](?:同[歩香桂銀金角飛王玉と杏圭全馬龍竜](?:右|左|上|引|寄|直)?(?:不成|成|打)?|[１２３４５６７８９1-9][一二三四五六七八九]同?[歩香桂銀金角飛王玉と杏圭全馬龍竜](?:右|左|上|引|寄|直)?(?:不成|成|打)?|[右左上引寄直]?[歩香桂銀金角飛王玉と杏圭全馬龍竜](?:右|左|上|引|寄|直)?(?:不成|成|打)?)|同[歩香桂銀金角飛王玉と杏圭全馬龍竜](?:右|左|上|引|寄|直)?(?:不成|成|打)?|[１２３４５６７８９1-9][一二三四五六七八九]同?[歩香桂銀金角飛王玉と杏圭全馬龍竜](?:右|左|上|引|寄|直)?(?:不成|成|打)?/g;

const FILE_OUT = "１２３４５６７８９";
const RANK_OUT = "一二三四五六七八九";
const DIGIT = {};
[..."123456789１２３４５６７８９"].forEach((ch, index) => {
  DIGIT[ch] = (index % 9) + 1;
});
const SQUARE_NEXT = new Set([..."のへにをはがでと、。．！？ \n\t）」』】歩香桂銀金角飛王玉と杏圭全馬龍竜右左上引寄直成打"]);
const NUMBER = new Set([..."0123456789０１２３４５６７８９"]);
const SIGN = new Set([..."+-＋－"]);

function fixSquares(text) {
  const body = String(text || "");
  let out = "";
  for (let index = 0; index < body.length; index += 1) {
    const fileNo = DIGIT[body[index]];
    const rankNo = DIGIT[body[index + 1]];
    const next = body[index + 2] || "";
    const prev = index ? body[index - 1] : "";
    if (fileNo && rankNo && !NUMBER.has(prev) && !SIGN.has(prev) && (!next || SQUARE_NEXT.has(next))) {
      out += FILE_OUT[fileNo - 1] + RANK_OUT[rankNo - 1];
      index += 1;
      continue;
    }
    out += body[index];
  }
  return out;
}

function paintMoves(html) {
  return html.replace(MOVE_RE, (token, offset, source) => {
    const next = source.charAt(offset + token.length);
    if (token.endsWith("と") && DIGIT[next]) return token;
    return `<span class="move">${token}</span>`;
  });
}

function paintModel(text) {
  return paintMoves(paintEvals(text)).replace(/\n/g, "<br>");
}

function paintEvals(text) {
  const safe = esc(face(text || ""));
  return safe.replace(/([先後])手([+-])(\d+)/g, (all, side, sign, digits) => {
    const value = Number(sign + digits);
    const sente = side === "先" ? value : -value;
    const player = state.player || "sente";
    let cls = "";
    if (sente > 0) cls = player === "sente" ? "eval-good" : "eval-bad";
    if (sente < 0) cls = player === "sente" ? "eval-bad" : "eval-good";
    const phrase = `${side}手${sign}${digits}`;
    return cls ? `<span class="${cls}">${phrase}</span>` : phrase;
  });
}

function viewedUsis() {
  if (!state) return [];
  if (viewId === "ply" && gameCursor != null) return (state.moves || []).slice(0, gameCursor).map((move) => move.usi);
  return (state.moves || []).map((move) => move.usi);
}

function studyMatches(moves) {
  const got = (state && state.studyMoves) || [];
  if (!moves || got.length !== moves.length) return false;
  return got.every((usi, index) => usi === moves[index]);
}

function commentaryWhere() {
  if (!state || viewId === "ply") return { kind: "ply", id: "ply" };
  const branch = currentBranch();
  if (branch) return { kind: "branch", id: branch.id };
  const departure = state.departure;
  const fork = forkFrame();
  if (departure && (viewId === "base" || (fork && fork.sfen === state.sfen))) return { kind: "base", id: "base" };
  return { kind: "live", id: "live" };
}

function explainView() {
  const where = commentaryWhere();
  if (where.kind === "ply") {
    const moves = viewedUsis();
    const on = studyMatches(moves);
    return {
      model: on ? state.studyText || "" : "",
      lines: [],
      chat: on ? state.studyChat || [] : [],
    };
  }
  if (where.kind === "branch") {
    const branch = currentBranch();
    return {
      model: branch.fromModel ? (branch.text || "") : "",
      lines: [branch.plain || ""],
      chat: branch.chat || [],
    };
  }
  if (where.kind === "base") {
    const departure = state.departure;
    return {
      model: departure.lessonFromModel ? (departure.lesson || "") : "",
      lines: [departure.lessonPlain || ""],
      chat: departure.chat || [],
    };
  }
  const study = state.study || {};
  return {
    model: state.comment || "",
    lines: [study.plain || ""],
    chat: state.commentChat || [],
  };
}

function renderExplain() {
  const view = explainView();
  const lines = [];
  view.lines.forEach((line) => {
    if (line && lines.indexOf(line) < 0) lines.push(line);
  });
  const branch = currentBranch();
  const result = state.result || {};
  const joined = view.model + lines.join("");
  if (!branch && viewId !== "base" && result.kind === "checkmate" && joined.indexOf("詰み") < 0) {
    const who = result.winner === "sente" ? "先手" : "後手";
    const mate = "詰みです。" + who + "の勝ちです。";
    if (lines.length) lines[lines.length - 1] += mate;
    else lines.push(mate);
  }
  const blocks = [];
  if (lines.length) {
    blocks.push({ kind: "mech", html: lines.map((line) => paintMoves(paintEvals(fixSquares(line)))).join("<br>") });
  }
  if (view.model) blocks.push({ kind: "model", html: paintModel(fixSquares(view.model)) });
  (view.chat || []).forEach((turn) => {
    const mine = turn.role === "user";
    const text = mine ? turn.text || "" : fixSquares(turn.text || "");
    blocks.push({ kind: mine ? "user" : "model", html: mine ? paintEvals(text) : paintModel(text) });
  });
  let html = "";
  let prev = "";
  blocks.forEach((block) => {
    if (prev && block.kind !== "user" && prev !== "user") html += `<hr class="lesson-rule">`;
    const cls = block.kind === "user" ? "lesson-user" : block.kind === "mech" ? "mechanical" : "";
    html += `<p${cls ? ` class="${cls}"` : ""}>${block.html}</p>`;
    prev = block.kind;
  });
  if (lessonEl.innerHTML !== html) {
    const distance = lessonEl.scrollHeight - lessonEl.scrollTop - lessonEl.clientHeight;
    lessonEl.innerHTML = html;
    if (distance < 40) lessonEl.scrollTop = lessonEl.scrollHeight;
  }
  renderDock(!!view.model);
}

let dockKey = "";
let dockPlace = "";

function essayAt(id) {
  if (!state || !id) return false;
  if (id === "ply") return studyMatches(viewedUsis()) && !!(state.studyText || "");
  if (id === "live") return !!state.comment;
  if (id === "base") return !!(state.departure && state.departure.lessonFromModel);
  const branch = ((state.departure && state.departure.branches) || []).find((item) => item.id === id);
  return !!(branch && branch.fromModel);
}

function renderDock(hasModel) {
  if (!lessonDock || !lessonFace) return;
  const where = state ? commentaryWhere() : { kind: "ply", id: "" };
  if (where.kind !== "ply" && where.id) dockPlace = where.id;
  const key = state ? (state.positionId || "") + ":" + dockPlace : "";
  if (key !== dockKey) {
    dockKey = key;
    if (askText) askText.value = "";
  }
  const asking = !!(state && state.asking && (state.asking === where.id || (where.kind === "ply" && state.asking === "ply")));
  const busy = holding || thinking();
  let mode = "none";
  if (!state) mode = "none";
  else if (state.readingForecast) mode = "spinner";
  else if (asking || (!hasModel && (busy || viewWaiting() || state.reading))) mode = "input-spin";
  else if (hasModel) mode = state.reading || busy ? "input-dim" : "input";
  else if (llmReady()) mode = "ask";
  const forecast = forecastReady() ? `<button type="button" id="forecast">分岐予想</button>` : "";
  lessonDock.hidden = mode === "none" && !forecast;
  if (askForm) {
    askForm.hidden = mode !== "input" && mode !== "input-spin" && mode !== "input-dim" && mode !== "ask";
    askForm.classList.toggle("is-dim", mode === "input-spin" || mode === "input-dim");
  }
  lessonFace.classList.toggle("is-cover", mode === "input-spin");
  let face = "";
  if (mode === "ask") face = `<p class="wait">${forecast}<button type="button" id="llm-ask">LLM解説</button></p>`;
  else if (mode === "spinner" || mode === "input-spin") face = `<p class="wait"><span class="spinner"></span>読み込み中</p>`;
  else if (forecast) face = `<p class="wait">${forecast}</p>`;
  if (lessonFace.innerHTML !== face) lessonFace.innerHTML = face;
}

function miniBoard(sfen, lastUsi, player) {
  const parsed = parseSfen(sfen);
  const last = new Set(squaresOf(lastUsi));
  const previous = orientAs;
  orientAs = player || null;
  const html = `<span class="mini">${orientedRows(parsed.rows).flat().map((cell) => {
    if (!cell.piece) return `<i class="${last.has(cell.sq) ? "last" : ""}"></i>`;
    return `<i class="${facing(cell.piece.color)}${last.has(cell.sq) ? " last" : ""}">${cell.piece.ja}</i>`;
  }).join("")}</span>`;
  orientAs = previous;
  return html;
}

function splitSaveName(name) {
  const text = String(name || "");
  if (text.includes("\n")) return text.split("\n");
  const matched = text.match(/^(\d+手目)([▲△].+)$/);
  if (matched) return [matched[1], matched[2]];
  return [text, ""];
}

function saveLabel(name) {
  return splitSaveName(name).map((line) => `<span>${esc(line)}</span>`).join("");
}

function renderShelf() {
  const el = document.getElementById("shelf-strips");
  if (!el) return;
  const saves = (state && state.saves) || [];
  el.innerHTML = saves.map((item) => {
    const id = esc(item.id);
    return `<span class="thumb-card"><button type="button" class="thumb" data-save="${id}">${miniBoard(item.sfen, item.lastUsi, item.player)}<span class="thumb-label">${saveLabel(item.name)}</span></button><button type="button" class="thumb-x" data-drop-save="${id}" aria-label="削除">×</button></span>`;
  }).join("");
}

function linesLabel(text) {
  const parts = String(text || "").split("\n");
  if (parts.length < 2) return esc(parts[0] || "");
  return parts.map((line) => `<span>${esc(line)}</span>`).join("");
}

function renderStrips() {
  const shown = shownBranches();
  if (!shown.length) {
    stripsEl.innerHTML = "";
    return;
  }
  const base = forkFrame();
  const liveSfen = base ? base.sfen : state.sfen;
  const liveLast = base ? base.usi : state.lastUsi;
  const liveOn = viewId === "base" || (viewId === "live" && !base);
  const live = `<button type="button" class="thumb${liveOn ? " on" : ""}" data-branch="live">${miniBoard(liveSfen, liveLast)}<span class="thumb-label">直前</span></button>`;
  const items = shown.map((branch) => {
    const at = Math.min(branch.fork + 1, branch.frames.length - 1);
    const frame = branch.frames[at];
    return `<button type="button" class="thumb${viewId === branch.id ? " on" : ""}" data-branch="${branch.id}">${miniBoard(frame.sfen, frame.usi)}<span class="thumb-label">${linesLabel(face(branch.title))}</span></button>`;
  });
  stripsEl.innerHTML = [live, ...items].join("");
}

function gameMax() {
  return ((state && state.moves) || []).length;
}

function transportMax() {
  const branch = currentBranch();
  if (branch && branch.frames && branch.frames.length) return branch.frames.length - 1;
  return gameMax();
}

function transportValue() {
  const branch = currentBranch();
  if (branch && branch.frames && branch.frames.length) {
    return Math.max(0, Math.min(branch.frames.length - 1, cursor));
  }
  if (gameCursor != null) return gameCursor;
  if (viewId === "base" && state && state.stopped && state.stopped.ply != null) return state.stopped.ply;
  return gameMax();
}

function setTransport(value) {
  if (holding || !state) return;
  clearSelection();
  userPicked = true;
  const branch = currentBranch();
  if (branch && branch.frames && branch.frames.length) {
    const max = branch.frames.length - 1;
    cursor = Math.max(0, Math.min(max, value));
    viewId = branch.id;
    render();
    return;
  }
  const max = gameMax();
  const next = Math.max(0, Math.min(max, value));
  const forecastAt = state.stopped && state.stopped.forecast ? state.stopped.ply : null;
  if (state.stopped && next === state.stopped.ply) {
    gameCursor = null;
    viewId = "base";
  } else if (next === max) {
    gameCursor = null;
    viewId = "live";
  } else {
    gameCursor = next;
    viewId = "ply";
  }
  render();
  if (forecastAt != null && viewId !== "base") post("/api/forecast", { clear: true });
}

function continueVisible() {
  return !!(stopped && !stopped.forecast && !holding && viewId === "base" && !currentBranch());
}

function branchMove() {
  const branch = currentBranch();
  if (!branch || !branch.frames) return null;
  const fork = branch.fork || 0;
  const frame = branch.frames[Math.min(fork + 1, branch.frames.length - 1)];
  if (!frame || !frame.usi) return null;
  const line = branch.frames.slice(1, fork + 1).map((item) => item.usi).filter(Boolean);
  return { usi: frame.usi, line };
}

function branchPlayVisible() {
  return !!(stopped && !holding && branchMove());
}

function branchPlayLabel() {
  const branch = currentBranch();
  const move = branchMove();
  if (!branch || !move) return "この手を指す";
  const frame = branch.frames[Math.min((branch.fork || 0) + 1, branch.frames.length - 1)];
  if (frame && frame.side && frame.side !== (state.player || "sente")) return "この手を指させる";
  return "この手を指す";
}

function playBranchMove() {
  const move = branchMove();
  if (!move) return;
  gameCursor = null;
  post("/api/play", { ply: move.line.length, usi: move.usi, line: move.line });
}

function forecastPly() {
  if (!state || holding || thinking() || viewWaiting() || state.readingForecast) return null;
  if (currentBranch() || viewId === "base") return null;
  const player = state.player || "sente";
  let ply = null;
  if (viewId === "ply" && gameCursor != null) {
    const view = timelineView(gameCursor);
    if (mayMoveSide(view.side) || view.side === player) ply = gameCursor;
  } else if (!state.stopped) {
    if (!(state.result || {}).over && (state.side === player || replyManual)) ply = (state.moves || []).length;
  }
  if (ply == null) return null;
  if (state.stopped && state.stopped.forecast && state.stopped.ply === ply) return null;
  return ply;
}

function forecastReady() {
  return forecastPly() != null;
}

function llmReady() {
  if (!state || holding || thinking() || viewWaiting()) return false;
  const where = commentaryWhere();
  if (where.kind === "ply") return !(studyMatches(viewedUsis()) && state.studyText);
  if (where.kind === "branch") return !currentBranch().fromModel;
  if (where.kind === "base") return !state.departure.lessonFromModel;
  return !state.comment;
}

function renderTransport() {
  const max = transportMax();
  const value = Math.max(0, Math.min(max, transportValue()));
  backEl.disabled = value <= 0;
  forwardEl.disabled = value >= max;
  if (plyRange) {
    plyRange.max = String(max);
    if (document.activeElement !== plyRange) plyRange.value = String(value);
  }
}

function render() {
  const scrollX = window.scrollX;
  const scrollY = window.scrollY;
  document.body.classList.toggle("holding", holding);
  if (holding) {
    if (state) {
      statusEl.textContent = statusText();
      document.body.classList.toggle("no-play", !canPlay(viewOf()));
      noticeTextEl.textContent = "";
      continueEl.hidden = true;
      if (branchPlayEl) branchPlayEl.hidden = true;
      renderCoords();
      renderHands();
      renderBoard();
      syncBookSlider();
      syncDepth();
      renderMoves();
      renderTransport();
    }
    renderShelf();
    renderExplain();
    lockToBoard();
    fitPage();
    window.scrollTo(scrollX, scrollY);
    requestAnimationFrame(() => window.scrollTo(scrollX, scrollY));
    return;
  }
  if (!state) return;
  statusEl.textContent = statusText();
  document.body.classList.toggle("no-play", !canPlay(viewOf()));
  const departure = state.departure;
  const onFork = viewId === "base" && departure;
  noticeTextEl.textContent = face(gateText || (onFork ? departure.notice : ""));
  const bookModeEl = document.getElementById("book-mode");
  if (bookModeEl) {
    bookModeEl.classList.toggle("is-on", bookAlways);
    bookModeEl.setAttribute("aria-checked", bookAlways ? "true" : "false");
  }
  continueEl.hidden = !continueVisible();
  if (branchPlayEl) {
    branchPlayEl.hidden = !branchPlayVisible();
    if (!branchPlayEl.hidden) branchPlayEl.textContent = branchPlayLabel();
  }
  const replyModeEl = document.getElementById("reply-mode");
  if (replyModeEl) {
    replyModeEl.classList.toggle("is-on", replyManual);
    replyModeEl.setAttribute("aria-checked", replyManual ? "true" : "false");
  }
  renderCoords();
  renderHands();
  renderBoard();
  syncBookSlider();
  syncDepth();
  renderMoves();
  renderExplain();
  renderStrips();
  renderShelf();
  renderTransport();
  lockToBoard();
  fitPage();
  window.scrollTo(scrollX, scrollY);
  requestAnimationFrame(() => window.scrollTo(scrollX, scrollY));
}

function targetsForSelection() {
  if (!selected) return new Set();
  const matches = legalNow().filter((move) => {
    if (selected.drop) return move.drop === selected.drop;
    return move.from === selected.from;
  });
  return new Set(matches.map((move) => move.to));
}

function emptyMarks() {
  return { from: new Set(), to: new Set() };
}

function clearSelection() {
  selected = null;
  pending = null;
  promoEl.hidden = true;
}

function resetBranches() {
  gateToken += 1;
  held = null;
  gateText = "";
  lesson = "";
  guide = [];
  branches = [];
  viewId = "live";
  cursor = 0;
  userPicked = false;
}

function takeStop(data) {
  if (!data || !data.stopped) return null;
  return {
    ply: data.stopped.ply,
    usi: data.stopped.usi || "",
    forecast: !!data.stopped.forecast,
  };
}

function showStop(data) {
  const next = takeStop(data);
  if (next) {
    viewId = "base";
    stopped = next;
    return;
  }
  stopped = null;
}

function selectSquare(sq) {
  const view = viewOf();
  const side = view.live ? state.side : view.side;
  const cell = (view.rows || state.rows).flat().find((item) => item.sq === sq);
  if (!cell || !cell.piece || cell.piece.color !== side || (view.live && state.result.over)) {
    clearSelection();
    render();
    return;
  }
  if (!mayMoveSide(side)) {
    clearSelection();
    render();
    return;
  }
  selected = { from: sq, drop: null, targets: new Set() };
  selected.targets = targetsForSelection();
  render();
}

function selectDrop(symbol) {
  const view = viewOf();
  if (thinking() || (view.live && state.result.over)) return;
  const side = view.live ? state.side : view.side;
  if (!mayMoveSide(side)) return;
  if (selected && selected.drop === symbol) {
    clearSelection();
    render();
    return;
  }
  selected = { from: null, drop: symbol, targets: new Set() };
  selected.targets = targetsForSelection();
  render();
}

async function fetchJson(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "失敗しました");
  return data;
}

function movesChanged(data) {
  if (!state || !data.moves) return true;
  if (data.moves.length !== state.moves.length) return true;
  if (data.moves.some((move, index) => move.usi !== state.moves[index].usi)) return true;
  const next = data.focus ? data.focus.ply + ":" + data.focus.sfen : "";
  const prev = state.focus ? state.focus.ply + ":" + state.focus.sfen : "";
  return next !== prev;
}

function applyPrefs(data) {
  if (typeof data.bookAlways === "boolean") bookAlways = data.bookAlways;
  if (typeof data.replyManual === "boolean") replyManual = data.replyManual;
  if (
    strengthEl &&
    !strengthPosting &&
    document.activeElement !== strengthEl &&
    (data.strength === "best" || data.strength === "mid" || data.strength === "weak")
  ) {
    strength = data.strength;
    strengthEl.value = data.strength;
  }
  if (data.bookLimit != null && document.activeElement !== bookLimitInput) {
    bookLimit = Number(data.bookLimit);
  }
}

function viewWaiting() {
  if (thinking() || explaining) return true;
  if (!state || state.llm === false || !state.reading) return false;
  const where = commentaryWhere();
  if (where.kind === "ply") return false;
  if (where.kind === "branch") return !currentBranch().fromModel;
  if (where.kind === "base") return !state.departure.lessonFromModel;
  return !state.comment;
}

function absorb(data) {
  if (!data || typeof data.rev !== "number") return;
  if (data.boot && bootId && data.boot !== bootId) {
    bootId = data.boot;
    latestRev = -1;
    state = null;
    holding = false;
  } else if (data.boot && !bootId) {
    bootId = data.boot;
  }
  if (data.rev < latestRev) return;
  showEngine(data);
  applyPrefs(data);
  applyAgentFromState(data);
  const newer = data.rev > latestRev;
  latestRev = data.rev;
  const locked = !!(data.busy || (data.study && data.study.thinking));
  if (locked) {
    const changed = movesChanged(data);
    const entered = !holding;
    state = data;
    if (changed) {
      const keep = gameCursor != null;
      const saved = gameCursor;
      clearSelection();
      resetBranches();
      if (keep) {
        gameCursor = saved;
        viewId = "ply";
      }
    }
    holding = true;
    if (newer || changed || entered) render();
    return;
  }
  if (!newer && state && !holding) return;
  const stopKey = data.stopped ? data.stopped.ply + ":" + data.stopped.usi : "";
  const hadKey = state && state.stopped ? state.stopped.ply + ":" + state.stopped.usi : "";
  const changed = !state
    || data.moves.length !== state.moves.length
    || data.moves.some((move, index) => move.usi !== state.moves[index].usi)
    || stopKey !== hadKey;
  holding = false;
  state = data;
  if (changed) {
    const keep = gameCursor != null;
    const saved = gameCursor;
    clearSelection();
    resetBranches();
    if (keep && saved <= data.moves.length) {
      const at = Math.min(saved, data.moves.length);
      if (data.stopped && at === data.stopped.ply) {
        gameCursor = null;
        viewId = "base";
        stopped = takeStop(data);
      } else if (at === data.moves.length) {
        gameCursor = null;
        viewId = "live";
        showStop(data);
        if (viewId === "base") {
          gameCursor = at;
          viewId = "ply";
        }
      } else {
        gameCursor = at;
        viewId = "ply";
        stopped = takeStop(data);
      }
    } else {
      gameCursor = null;
      showStop(data);
    }
  }
  render();
}

async function post(path, body) {
  if (posting || holding) return;
  if ((path === "/api/move" || path === "/api/play") && thinking()) return;
  posting = true;
  try {
    absorb(await fetchJson(path, body));
  } catch (err) {
    statusEl.textContent = err.message;
  } finally {
    posting = false;
  }
}

function face(text) {
  return String(text || "").replace(/\(\d+\)/g, "");
}

function applyGuide(items) {
  guide = items || [];
}

function showOpened(items, openId) {
  userPicked = true;
  viewId = "live";
  cursor = 0;
  if (!openId) return;
  const opened = (items || []).find((item) => item.id === openId);
  if (!opened) return;
  viewId = opened.id;
  cursor = Math.min(opened.fork + 1, opened.frames.length - 1);
}

function continueSame() {
  if (!stopped) return;
  viewId = "base";
  gateOrPlay(stopped.usi);
}

function viewedPrefix() {
  const branch = currentBranch();
  if (branch && branch.frames && branch.frames.length) {
    const at = Math.max(0, Math.min(cursor, branch.frames.length - 1));
    return branch.frames.slice(1, at + 1).map((frame) => frame.usi).filter(Boolean);
  }
  if (viewId === "base") {
    const ply = state && state.stopped ? state.stopped.ply : 0;
    return ((state && state.moves) || []).slice(0, ply).map((move) => move.usi);
  }
  if (viewId === "ply" && gameCursor != null) {
    return ((state && state.moves) || []).slice(0, gameCursor).map((move) => move.usi);
  }
  return null;
}

function gateOrPlay(usi) {
  if (posting || holding || thinking()) return;
  if (!viewOf().live) {
    const line = viewedPrefix();
    if (line) {
      gameCursor = null;
      post("/api/play", { ply: line.length, usi, line });
      return;
    }
  }
  gameCursor = null;
  post("/api/move", { usi });
}

function chooseMove(moves) {
  if (moves.length === 1) {
    gateOrPlay(moves[0].usi);
    return;
  }
  pending = moves;
  promoEl.hidden = false;
}

function onSquare(sq) {
  if (holding || !state || thinking()) return;
  const view = viewOf();
  if (view.live && state.result.over) return;
  userPicked = true;
  if (selected && !selected.drop && selected.from === sq) {
    clearSelection();
    render();
    return;
  }
  if (selected && selected.targets.has(sq)) {
    const moves = legalNow().filter((move) => {
      if (move.to !== sq) return false;
      if (selected.drop) return move.drop === selected.drop;
      return move.from === selected.from;
    });
    if (moves.length) {
      chooseMove(moves);
      return;
    }
  }
  selectSquare(sq);
}

function showBranch(id) {
  if (holding) return;
  userPicked = true;
  if (id === "live") {
    viewId = viewId === "base" || !forkFrame() ? "live" : "base";
    clearSelection();
    render();
    return;
  }
  const branch = shownBranches().find((item) => item.id === id);
  if (!branch) return;
  viewId = id;
  cursor = Math.min(branch.fork + 1, branch.frames.length - 1);
  clearSelection();
  render();
}

function step(delta) {
  if (holding) return;
  setTransport(transportValue() + delta);
}

window.addEventListener("mousedown", (event) => {
  const target = event.target;
  if (target instanceof Element && target.closest("[data-branch], [data-save]")) event.preventDefault();
}, true);

window.addEventListener("click", (event) => {
  const target = event.target;
  if (!(target instanceof Element)) return;
  if (target.closest(".hint")) {
    event.preventDefault();
    event.stopPropagation();
    return;
  }
  if (target.closest("#forecast")) {
    if (!state || holding || thinking()) return;
    const ply = forecastPly();
    if (ply == null) return;
    if (ply < (state.moves || []).length) {
      gameCursor = ply;
      viewId = "ply";
    }
    fetchJson("/api/forecast", { ply })
      .then((data) => {
        absorb(data);
      })
      .catch((err) => {
        statusEl.textContent = err.message;
      });
    return;
  }
  if (target.closest("#llm-ask")) {
    if (!state || holding || thinking()) return;
    const where = commentaryWhere();
    const body = { on: true };
    if (where.kind === "ply") body.ply = gameCursor;
    fetchJson("/api/llm", body)
      .then((data) => {
        absorb(data);
      })
      .catch((err) => {
        statusEl.textContent = err.message;
      });
    return;
  }
  if (target.closest("#ask-send")) {
    event.preventDefault();
    submitAsk();
    return;
  }
  if (holding) return;
  const square = target.closest("[data-sq]");
  if (square && boardEl.contains(square)) {
    onSquare(square.dataset.sq);
    return;
  }
  const hand = target.closest("[data-drop]");
  if (hand && hand.closest(".hand")) {
    if (!hand.disabled) selectDrop(hand.dataset.drop);
    return;
  }
  const drop = target.closest("[data-drop-save]");
  if (drop) {
    post("/api/drop-save", { id: drop.dataset.dropSave });
    return;
  }
  const thumb = target.closest("[data-branch]");
  if (thumb) {
    showBranch(thumb.dataset.branch);
    return;
  }
  const saved = target.closest("[data-save]");
  if (saved) {
    const id = saved.dataset.save;
    const current = state && typeof state.progress === "string" ? state.progress : null;
    const rows = (state && state.saves) || [];
    const targetSave = rows.find((row) => row.id === id);
    const targetProgress = targetSave && typeof targetSave.progress === "string" ? targetSave.progress : null;
    if (current !== null && targetProgress === current) return;
    if (current !== null && rows.some((row) => row.progress === current)) {
      gameCursor = null;
      post("/api/shelf", { id, keep: false });
      return;
    }
    pendingSave = id;
    document.getElementById("shelf-ask").hidden = false;
    return;
  }
  if (target.closest("#shelf-cancel") || target.id === "shelf-ask") {
    document.getElementById("shelf-ask").hidden = true;
    pendingSave = null;
    return;
  }
  if (target.closest("#shelf-keep") || target.closest("#shelf-drop")) {
    const id = pendingSave;
    const keep = !!target.closest("#shelf-keep");
    document.getElementById("shelf-ask").hidden = true;
    pendingSave = null;
    if (id) {
      gameCursor = null;
      post("/api/shelf", { id, keep });
    }
    return;
  }
  if (target.closest("#promo-yes")) {
    const move = pending && pending.find((item) => item.promo);
    if (move) gateOrPlay(move.usi);
    promoEl.hidden = true;
    pending = null;
    return;
  }
  if (target.closest("#promo-no")) {
    const move = pending && pending.find((item) => !item.promo);
    if (move) gateOrPlay(move.usi);
    promoEl.hidden = true;
    pending = null;
    return;
  }
  if (target === promoEl) {
    pending = null;
    promoEl.hidden = true;
    return;
  }
  if (target.closest("#gate-go")) {
    continueSame();
    return;
  }
  if (target.closest("#branch-play")) {
    playBranchMove();
    return;
  }
  if (target.closest("#back")) {
    step(-1);
    return;
  }
  if (target.closest("#forward")) {
    step(1);
    return;
  }
  if (target.closest("#new")) {
    freshEl.hidden = false;
    return;
  }
  if (target.closest("#fresh-sente")) {
    freshEl.hidden = true;
    post("/api/new", { side: "sente" });
    return;
  }
  if (target.closest("#fresh-gote")) {
    freshEl.hidden = true;
    post("/api/new", { side: "gote" });
    return;
  }
  if (target.closest("#fresh-cancel") || target === freshEl) {
    freshEl.hidden = true;
    return;
  }
  if (target.closest("#reply-mode")) {
    replyManual = !replyManual;
    render();
    fetchJson("/api/view", { replyManual })
      .then((data) => absorb(data))
      .catch((err) => {
        statusEl.textContent = err.message;
      });
    return;
  }
  if (target.closest("#book-mode")) {
    bookAlways = !bookAlways;
    render();
    fetchJson("/api/view", { bookAlways })
      .then((data) => absorb(data))
      .catch((err) => {
        statusEl.textContent = err.message;
      });
  }
}, true);

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function effortOf(model) {
  return model && model.effort && model.effort.values && model.effort.values.length ? model.effort : null;
}

function applyAgentFromState(data) {
  if (!data || !data.agent || agentPosting) return;
  if (document.activeElement === agentEl || document.activeElement === effortEl) return;
  const next = { id: data.agent.id || "", effort: data.agent.effort || "" };
  if (next.id === wantedAgent.id && next.effort === wantedAgent.effort) return;
  wantedAgent = next;
  fillAgentControls();
}

function fillEffort() {
  if (!effortEl) return;
  const model = modelCatalog.find((item) => item.id === (agentEl ? agentEl.value : wantedAgent.id));
  const effort = effortOf(model);
  effortEl.replaceChildren();
  if (!effort) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "なし";
    effortEl.appendChild(option);
    effortEl.value = "";
    effortEl.disabled = true;
    effortEl.title = "このモデルにエフォートはありません";
    return;
  }
  effort.values.forEach((item) => {
    const option = document.createElement("option");
    option.value = item.value;
    option.textContent = item.name || item.value;
    effortEl.appendChild(option);
  });
  const values = effort.values.map((item) => item.value);
  const pick = values.includes(wantedAgent.effort) ? wantedAgent.effort : (effort.default || values[0]);
  effortEl.value = pick;
  effortEl.disabled = false;
  effortEl.title = "エフォート";
}

function fillAgentControls() {
  if (!agentEl || !effortEl) return;
  const models = modelCatalog.slice();
  if (wantedAgent.id && !models.some((item) => item.id === wantedAgent.id)) {
    models.unshift({ id: wantedAgent.id, name: wantedAgent.id, effort: null });
  }
  agentEl.replaceChildren();
  if (!models.length) {
    const option = document.createElement("option");
    option.value = wantedAgent.id || "";
    option.textContent = modelReady ? (wantedAgent.id || "モデルなし") : "読み込み中";
    agentEl.appendChild(option);
  } else {
    models.forEach((model) => {
      const option = document.createElement("option");
      option.value = model.id;
      option.textContent = model.name || model.id;
      agentEl.appendChild(option);
    });
  }
  if (wantedAgent.id) agentEl.value = wantedAgent.id;
  agentEl.disabled = !modelReady;
  const selected = agentEl.selectedOptions && agentEl.selectedOptions[0];
  agentEl.title = modelReady ? ((selected && selected.textContent) || "エージェント") : "モデル一覧を取得しています";
  fillEffort();
  fitPage();
}

function postAgent() {
  if (!modelReady || agentPosting || !agentEl) return;
  const id = agentEl.value;
  const model = modelCatalog.find((item) => item.id === id);
  const effort = model && model.effort ? effortEl.value : "";
  agentPosting = true;
  fetchJson("/api/agent", { id, effort })
    .then((data) => {
      absorb(data);
      if (data.agent) {
        wantedAgent = { id: data.agent.id || id, effort: data.agent.effort || "" };
        fillAgentControls();
      }
    })
    .catch((err) => {
      statusEl.textContent = err.message;
    })
    .finally(() => {
      agentPosting = false;
    });
}

function restoreEngineButton() {
  if (enginePosting || !engineStartEl) return;
  engineStartEl.disabled = false;
  engineStartEl.textContent = "エンジンを起動";
}

function showEngine(data) {
  if (!engineNote || !engineProblem) return;
  const engine = data && data.engine;
  const problem = engine && !engine.ready ? engine.problem : "";
  if (!problem) {
    engineNote.hidden = true;
    restoreEngineButton();
    return;
  }
  engineProblem.textContent = problem;
  engineNote.hidden = false;
  restoreEngineButton();
}

if (engineStartEl) {
  engineStartEl.addEventListener("click", async () => {
    if (enginePosting) return;
    enginePosting = true;
    engineStartEl.disabled = true;
    engineStartEl.textContent = "起動しています";
    try {
      absorb(await fetchJson("/api/engine", {}));
    } catch (err) {
      const text = (err && err.message) || "エンジンを起動できませんでした。定跡の外では応手できません。";
      if (engineProblem) engineProblem.textContent = text;
      if (engineNote) engineNote.hidden = false;
      if (statusEl) statusEl.textContent = text;
    } finally {
      enginePosting = false;
      restoreEngineButton();
    }
  });
}
if (strengthEl) {
  strengthEl.addEventListener("change", () => {
    const prev = strength;
    const next = strengthEl.value;
    if (next !== "best" && next !== "mid" && next !== "weak") return;
    strength = next;
    strengthPosting = true;
    fetchJson("/api/view", { strength: next })
      .then((data) => absorb(data))
      .catch((err) => {
        strength = prev;
        strengthEl.value = prev;
        statusEl.textContent = err.message;
      })
      .finally(() => {
        strengthPosting = false;
      });
  });
}
if (agentEl) {
  agentEl.addEventListener("change", () => {
    const model = modelCatalog.find((item) => item.id === agentEl.value);
    const effort = effortOf(model);
    const values = effort ? effort.values.map((item) => item.value) : [];
    if (effort && values.length) {
      if (!values.includes(wantedAgent.effort)) wantedAgent.effort = effort.default || values[0];
    } else {
      wantedAgent.effort = "";
    }
    wantedAgent.id = agentEl.value;
    fillEffort();
    postAgent();
  });
}
if (effortEl) {
  effortEl.addEventListener("change", () => {
    wantedAgent.id = agentEl.value;
    wantedAgent.effort = effortEl.value;
    postAgent();
  });
}

async function loadModels() {
  let pause = 300;
  for (let attempt = 0; attempt < 12 && !modelReady; attempt += 1) {
    try {
      const response = await fetch("/api/models", { cache: "no-store" });
      if (!response.ok) throw new Error("models");
      const data = await response.json();
      if (data.current && !agentPosting) {
        wantedAgent = { id: data.current.id || wantedAgent.id, effort: data.current.effort || "" };
      }
      modelCatalog = data.models || [];
      modelReady = !!data.ready;
      fillAgentControls();
      if (modelReady) return;
    } catch (err) {
      if (agentEl) agentEl.title = "モデル一覧を取得できていません";
    }
    await sleep(pause);
    pause = Math.min(pause * 1.5, 5000);
  }
  if (!modelReady && agentEl) agentEl.title = "モデル一覧を取得できていません";
}

let pageGone = false;
let watchAbort = null;

async function watch() {
  let pause = 200;
  while (!pageGone) {
    const sent = state && Number.isFinite(latestRev) ? latestRev : -1;
    watchAbort = new AbortController();
    try {
      const response = await fetch(
        "/api/state?rev=" + encodeURIComponent(sent) + "&page=" + encodeURIComponent(pageId),
        { cache: "no-store", signal: watchAbort.signal }
      );
      if (pageGone) return;
      pause = 200;
      if (statusEl && statusEl.textContent === "盤に接続できません") statusEl.textContent = "";
      if (response.status === 204) continue;
      if (!response.ok) throw new Error("state");
      const data = await response.json();
      const before = latestRev;
      absorb(data);
      if (data && data.rev === sent && latestRev === before) await sleep(300);
    } catch (err) {
      if (pageGone || err.name === "AbortError") return;
      if (statusEl) statusEl.textContent = "盤に接続できません";
      await sleep(pause);
      pause = Math.min(pause * 2, 2000);
    }
  }
}

if (bookLimitInput) {
  bookLimitInput.addEventListener("input", () => {
    bookLimit = Number(bookLimitInput.value);
    if (bookLimitN) bookLimitN.textContent = bookLimitLabel(bookLimit);
    if (!holding) render();
  });
  bookLimitInput.addEventListener("change", () => {
    fetchJson("/api/view", { bookLimit: Number(bookLimitInput.value) })
      .then((data) => absorb(data))
      .catch((err) => {
        statusEl.textContent = err.message;
      });
  });
}
if (depthInput) {
  depthInput.addEventListener("input", () => {
    if (depthN) depthN.textContent = depthInput.value;
  });
  depthInput.addEventListener("change", () => {
    fetchJson("/api/depth", { value: Number(depthInput.value) })
      .then((data) => absorb(data))
      .catch((err) => {
        statusEl.textContent = err.message;
      });
  });
}
if (plyRange) {
  plyRange.addEventListener("input", () => {
    setTransport(Number(plyRange.value));
  });
}
let askPosting = false;

function chatOf(data, id) {
  if (!data) return [];
  if (id === "ply") return studyMatches(viewedUsis()) ? data.studyChat || [] : [];
  if (id === "base") return (data.departure && data.departure.chat) || [];
  if (id && id !== "live") {
    const branch = ((data.departure && data.departure.branches) || []).find((item) => item.id === id);
    return (branch && branch.chat) || [];
  }
  return data.commentChat || [];
}

function submitAsk() {
  if (askPosting || !askText || !state || !askForm || askForm.classList.contains("is-dim")) return;
  const text = askText.value.trim();
  const where = commentaryWhere();
  const view = where.id;
  if (!text || !view) return;
  const body = { view, text };
  if (where.kind === "ply") body.ply = gameCursor;
  askPosting = true;
  fetchJson("/api/ask", body)
    .then((data) => {
      absorb(data);
      if (chatOf(data, view).some((item) => item.role === "user" && item.text === text)) askText.value = "";
    })
    .catch((err) => {
      statusEl.textContent = err.message;
    })
    .finally(() => {
      askPosting = false;
    });
}

if (askForm) {
  askForm.addEventListener("submit", (event) => {
    event.preventDefault();
    submitAsk();
  });
}
if (askText) {
  askText.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submitAsk();
    }
  });
}

function armAutoHideBars() {
  const nodes = Array.from(document.querySelectorAll(".notice, .lesson, #moves, .strips, #ask-text"));
  const held = new Set();
  const timers = new WeakMap();
  const poke = (node) => {
    node.classList.add("bar-on");
    clearTimeout(timers.get(node));
    timers.set(node, window.setTimeout(() => {
      if (!held.has(node)) node.classList.remove("bar-on");
    }, 1200));
  };
  nodes.forEach((node) => {
    node.addEventListener("scroll", () => poke(node), { passive: true });
    node.addEventListener("wheel", () => poke(node), { passive: true });
    node.addEventListener("pointerdown", () => {
      held.add(node);
      poke(node);
    });
    node.addEventListener("pointermove", (event) => {
      const rect = node.getBoundingClientRect();
      if (rect.right - event.clientX <= 16 || rect.bottom - event.clientY <= 16) poke(node);
    });
  });
  const release = () => {
    held.forEach((node) => poke(node));
    held.clear();
  };
  window.addEventListener("pointerup", release);
  window.addEventListener("pointercancel", release);
}
armAutoHideBars();

window.addEventListener("resize", fitPage);
window.addEventListener("pagehide", () => {
  pageGone = true;
  if (watchAbort) watchAbort.abort();
  if (navigator.sendBeacon) navigator.sendBeacon("/api/bye?page=" + encodeURIComponent(pageId));
});
watch();
loadModels();
