const RANKS = ["一", "二", "三", "四", "五", "六", "七", "八", "九"];
const FILES = ["９", "８", "７", "６", "５", "４", "３", "２", "１"];

const boardEl = document.getElementById("board");
const fileEl = document.getElementById("file-labels");
const rankEl = document.getElementById("rank-labels");
const statusEl = document.getElementById("status");
const movesEl = document.getElementById("moves");
const promoEl = document.getElementById("promo");

let state = null;
let selected = null;
let pending = null;

fileEl.innerHTML = FILES.map((label) => `<span>${label}</span>`).join("");
rankEl.innerHTML = RANKS.map((label) => `<span>${label}</span>`).join("");

function squaresOf(usi) {
  if (!usi || usi.includes("*")) {
    return usi ? [usi.slice(2, 4)] : [];
  }
  return [usi.slice(0, 2), usi.slice(2, 4)];
}

function statusText() {
  if (!state) return "読み込み中";
  const result = state.result;
  if (result.over && result.kind === "checkmate") {
    return (result.winner === "sente" ? "先手" : "後手") + "の勝ち";
  }
  if (result.over && result.kind === "repetition") return "千日手";
  if (result.over && result.kind === "no-move") {
    return (result.winner === "sente" ? "先手" : "後手") + "の勝ち。指せる手がありません";
  }
  const who = state.side === "sente" ? "あなたの番（先手）" : "こちらの番（後手）";
  return state.inCheck ? who + "。王手" : who;
}

function renderHands() {
  for (const color of ["gote", "sente"]) {
    const el = document.getElementById("hand-" + color);
    const label = color === "gote" ? "後手の持駒" : "先手の持駒";
    const mine = state.side === color && !state.result.over;
    const pieces = state.hands[color]
      .map((piece) => {
        const on = selected && selected.drop === piece.symbol;
        return `<button type="button" class="hand-piece ${color}${on ? " selected" : ""}" data-drop="${piece.symbol}" ${mine ? "" : "disabled"}>${piece.ja}${piece.count > 1 ? piece.count : ""}</button>`;
      })
      .join("");
    el.innerHTML = `<span class="hand-label">${label}</span>${pieces || "<span></span>"}`;
  }
}

function renderBoard() {
  const last = new Set(squaresOf(state.lastUsi));
  boardEl.innerHTML = state.rows
    .flat()
    .map((cell) => {
      const classes = ["square"];
      if (last.has(cell.sq)) classes.push("last");
      if (selected && selected.from === cell.sq) classes.push("selected");
      if (selected && selected.targets.has(cell.sq)) {
        classes.push("target");
        if (cell.piece) classes.push("has-piece");
      }
      const glyph = cell.piece
        ? `<span class="glyph ${cell.piece.color}">${cell.piece.ja}</span>`
        : "";
      if (cell.piece) classes.push(cell.piece.color);
      return `<button type="button" class="${classes.join(" ")}" data-sq="${cell.sq}">${glyph}</button>`;
    })
    .join("");
}

function renderMoves() {
  movesEl.innerHTML = state.moves
    .map((move, index) => {
      const tag = move.via === "random" ? `<span class="tag">ランダム</span>` : "<span></span>";
      return `<li><span class="n">${index + 1}</span><span>${move.kif}</span>${tag}</li>`;
    })
    .join("");
  movesEl.scrollTop = movesEl.scrollHeight;
}

function render() {
  statusEl.textContent = statusText();
  renderHands();
  renderBoard();
  renderMoves();
}

function targetsForSelection() {
  if (!selected) return new Set();
  const matches = state.legal.filter((move) => {
    if (selected.drop) return move.drop === selected.drop;
    return move.from === selected.from;
  });
  return new Set(matches.map((move) => move.to));
}

function selectSquare(sq) {
  const cell = state.rows.flat().find((item) => item.sq === sq);
  if (!cell || !cell.piece || cell.piece.color !== state.side || state.result.over) {
    clearSelection();
    return;
  }
  selected = { from: sq, drop: null, targets: new Set() };
  selected.targets = targetsForSelection();
  render();
}

function selectDrop(symbol) {
  if (state.result.over) return;
  if (selected && selected.drop === symbol) {
    clearSelection();
    render();
    return;
  }
  selected = { from: null, drop: symbol, targets: new Set() };
  selected.targets = targetsForSelection();
  render();
}

function clearSelection() {
  selected = null;
  pending = null;
  promoEl.hidden = true;
}

async function post(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await response.json();
  if (!response.ok) {
    statusEl.textContent = data.error || "失敗しました";
    return;
  }
  state = data;
  clearSelection();
  render();
}

function chooseMove(moves) {
  if (moves.length === 1) {
    post("/api/move", { usi: moves[0].usi });
    return;
  }
  pending = moves;
  promoEl.hidden = false;
}

function onSquare(sq) {
  if (!state || state.result.over) return;
  if (selected && !selected.drop && selected.from === sq) {
    clearSelection();
    render();
    return;
  }
  if (selected && selected.targets.has(sq)) {
    const moves = state.legal.filter((move) => {
      if (move.to !== sq) return false;
      if (selected.drop) return move.drop === selected.drop;
      return move.from === selected.from;
    });
    chooseMove(moves);
    return;
  }
  selectSquare(sq);
}

function onHand(button) {
  if (button && !button.disabled) selectDrop(button.dataset.drop);
}

window.addEventListener("click", (event) => {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const square = target.closest("[data-sq]");
  if (square && boardEl.contains(square)) {
    onSquare(square.dataset.sq);
    return;
  }
  const hand = target.closest("[data-drop]");
  if (hand && (hand.closest("#hand-gote") || hand.closest("#hand-sente"))) {
    onHand(hand);
    return;
  }
  if (target.closest("#promo-yes")) {
    const move = pending && pending.find((item) => item.promo);
    if (move) post("/api/move", { usi: move.usi });
    return;
  }
  if (target.closest("#promo-no")) {
    const move = pending && pending.find((item) => !item.promo);
    if (move) post("/api/move", { usi: move.usi });
    return;
  }
  if (target === promoEl) {
    pending = null;
    promoEl.hidden = true;
    return;
  }
  if (target.closest("#undo")) {
    post("/api/undo");
    return;
  }
  if (target.closest("#new")) {
    if (state && state.moves.length && !window.confirm("最初の局面に戻します")) return;
    post("/api/new");
  }
}, true);

async function poll() {
  try {
    const response = await fetch("/api/state", { cache: "no-store" });
    const data = await response.json();
    if (!state || data.rev !== state.rev) {
      const changed = state && data.rev !== state.rev;
      state = data;
      if (changed) clearSelection();
      render();
    }
  } catch (err) {
    statusEl.textContent = "盤に接続できません";
  }
}

poll();
setInterval(poll, 400);
