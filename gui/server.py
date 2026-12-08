# 対局サーバー。局面はここだけが持つ。
# ブラウザと、この会話からの操作は同じAPIを使う。
#
#   GET  /api/state?rev=N&page=ID   同じ rev なら変わるまで待つ。無ければ 204
#   GET  /api/models
#   POST /api/agent    {"id": "...", "effort": "low"}
#   POST /api/move     {"usi": "7g7f"}
#   POST /api/preview  {"usi": "7g7f"}  指す前の定跡判定。局面は変えない
#   POST /api/line     {"usi": "7g7f"}  定跡に無い手の評価だけを返す
#   POST /api/undo
#   POST /api/new      {"side": "sente" | "gote"}
#   POST /api/forecast 指す前の分岐。局面は変えない

import copy
import json
import re
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from pathlib import Path

import shogi
from shogi.KIF import Exporter
from shogi.Move import SQUARE_NAMES
from shogi.Piece import PIECE_JAPANESE_SYMBOLS, PIECE_SYMBOLS

from book import Books, decision_moves, main_usis, rank_key, score_key, shown_value
from candidates import latest_departure, position_id, read_candidates
from engine import EnginePool, _score_cp
import commentary

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
SESSION = ROOT / "session.json"
KEEP = ROOT / "commentary_keep.json"
HOST = "127.0.0.1"
PORT = 8765
# 画面を閉じたあとにサーバーを残さない。再読み込みの隙間では止めない。
IDLE_SECS = 8
LEAVE_SECS = 3
WAIT_SECS = 25
LAST_SEEN = None
STOPPING = False
HTTPD = None
# 盤の rev と、それを待っている接続。bump が rev を進めてから知らせる。
STATE_COND = threading.Condition()
HOLDS = {}
DROPPED = set()
SEEN = {}
WAIT_GEN = {}
BOOT = uuid.uuid4().hex
BOOK_GAP = 30

HAND_ORDER = [
    shogi.ROOK,
    shogi.BISHOP,
    shogi.GOLD,
    shogi.SILVER,
    shogi.KNIGHT,
    shogi.LANCE,
    shogi.PAWN,
]

REPLY_GEN = 0
FORECAST_GEN = 0
FORECASTING = False
# bump と state が取り直す。呼び出し側が既に持っているので再入する。
LOCK = threading.RLock()
BOARD = shogi.Board()
HISTORY = []
LOG = []
SAVES = []
SAVE_SEQ = 0
PLAYER = "sente"
REV = 1
BOOK = Books()
ENGINE = EnginePool(2, 2)


def cached_moves(board):
    return BOOK.apply_engine_scores(board, BOOK.moves_for(board))


def ranked_moves(board):
    """この局面の定跡手を、やねうら王の同じ尺度で一度だけ読む。ファイルの値は残す。"""
    moves = BOOK.moves_for(board)
    if not moves:
        return moves
    missing = BOOK.missing_scores(board, moves)
    if missing and ENGINE.ready:
        legal = []
        for usi in missing:
            try:
                move = shogi.Move.from_usi(usi)
            except ValueError:
                continue
            if move in board.legal_moves:
                legal.append(usi)
        if legal:
            found, complete = ENGINE.score_moves(board.sfen(), legal)
        else:
            found, complete = {}, True
        if complete:
            BOOK.remember_scores(board, missing, found, True)
        elif found:
            BOOK.remember_scores(board, list(found), found, True)
    return BOOK.apply_engine_scores(board, moves)
CACHE = {"node": None, "info": None}
STUDY = {
    "ready": False,
    "judge": "定跡と評価値を読んでいます",
    "reply": "",
    "evalText": "",
    "alts": [],
    "line": [],
}
DEPARTURE = None
DEPARTURE_KEY = None
SAVED_DEPARTURE = None
SAVED_KEY = None
FOCUS = None
LLM = False
READING = False
DEPTH = 2
BOOK_LIMIT = None
BOOK_ALWAYS = None
REPLY_MANUAL = False
# 強さ。gap は定跡、search は定跡が無い読みの幅。どちらも手番側の点数で、その中の一番低い手。
# 100点は歩1枚程度。最善は定跡の最上か、無ければ2秒・1本。弱は定跡も読みも1200点。
STRENGTH_LEVELS = {
    "best": {"gap": 0, "search": 0, "ms": 2000, "lines": 1},
    "mid": {"gap": 200, "search": 300, "ms": 1500, "lines": 4},
    "weak": {"gap": 1200, "search": 1200, "ms": 1000, "lines": 8},
}
STRENGTH = "best"
STUDY_GEN = 0
ASK_GEN = 0
ASKING = ""
STUDY_PLY = None
NOTE = {"key": (), "text": "", "chat": []}
DEPTHS = {
    1: {"plies": 4, "count": 2, "ms": 1000, "calls": 4},
    2: {"plies": 8, "count": 3, "ms": 1500, "calls": 6},
    3: {"plies": 12, "count": 4, "ms": 2000, "calls": 8},
    4: {"plies": 16, "count": 6, "ms": 3000, "calls": 10},
    5: {"plies": 16, "count": 8, "ms": 4000, "calls": 12},
}
BUSY = False


def side_name(color):
    return "sente" if color == shogi.BLACK else "gote"


def piece_payload(piece):
    return {
        "symbol": piece.symbol(),
        "ja": piece.japanese_symbol(),
        "color": side_name(piece.color),
    }


def hand_payload(color):
    counter = BOARD.pieces_in_hand[color]
    items = []
    for piece_type in HAND_ORDER:
        count = counter[piece_type]
        if not count:
            continue
        symbol = PIECE_SYMBOLS[piece_type].upper()
        items.append(
            {
                "symbol": symbol,
                "ja": PIECE_JAPANESE_SYMBOLS[piece_type],
                "count": count,
            }
        )
    return items


def legal_of(board):
    moves = []
    for move in board.legal_moves:
        item = {
            "usi": move.usi(),
            "to": SQUARE_NAMES[move.to_square],
            "promo": bool(move.promotion),
        }
        if move.drop_piece_type:
            item["from"] = None
            item["drop"] = PIECE_SYMBOLS[move.drop_piece_type].upper()
        else:
            item["from"] = SQUARE_NAMES[move.from_square]
            item["drop"] = None
        moves.append(item)
    return moves


def legal_payload():
    return legal_of(BOARD)


def outcome():
    legal = list(BOARD.legal_moves)
    if BOARD.is_checkmate() or (not legal and BOARD.is_check()):
        winner = "gote" if BOARD.turn == shogi.BLACK else "sente"
        return {"over": True, "kind": "checkmate", "winner": winner}
    if BOARD.is_fourfold_repetition():
        return {"over": True, "kind": "repetition", "winner": None}
    if not legal:
        loser = side_name(BOARD.turn)
        winner = "gote" if loser == "sente" else "sente"
        return {"over": True, "kind": "no-move", "winner": winner}
    return {"over": False, "kind": None, "winner": None}


def position_catalog():
    usis = [item["usi"] for item in HISTORY]
    found = {}
    for index in range(len(usis) + 1):
        prefix = usis[:index]
        ident = position_id(prefix)
        found[ident] = {
            "id": ident,
            "ply": index,
            "candidates": read_candidates(prefix),
        }
    return found


def timeline():
    """開始局面から、指された各手の直後まで。スライダーで戻るための盤。"""
    board = shogi.Board()
    frames = [{
        "sfen": board.sfen(),
        "usi": None,
        "ply": 0,
        "legal": legal_of(board),
        "marks": marks_of(board, ranked_moves(board)),
    }]
    for index, item in enumerate(HISTORY, start=1):
        board.push(shogi.Move.from_usi(item["usi"]))
        frames.append({
            "sfen": board.sfen(),
            "usi": item["usi"],
            "ply": index,
            "legal": legal_of(board),
            "marks": marks_of(board, ranked_moves(board)),
        })
    return frames


def public_moves():
    """棋譜の定跡タグに、その手が入っていた定跡の名前を足す。"""
    board = shogi.Board()
    rows = []
    for item in HISTORY:
        row = {**item, "kif": face(item["kif"])}
        match = None
        for move in BOOK.moves_for(board):
            if move["usi"] == item["usi"]:
                match = move
                break
        names = match.get("sources") if match else None
        if names:
            shown = names[:3]
            row["book"] = "・".join(shown) + ("ほか" if len(names) > 3 else "")
        rows.append(row)
        move = shogi.Move.from_usi(item["usi"])
        if move in board.legal_moves:
            board.push(move)
    return rows


_STATE_CACHE = {"rev": None, "body": None}


def state():
    with LOCK:
        if _STATE_CACHE["rev"] == REV and _STATE_CACHE["body"] is not None:
            return _STATE_CACHE["body"]
        rev = REV
        body = _state_body(rev)
        if REV == rev:
            _STATE_CACHE["rev"] = rev
            _STATE_CACHE["body"] = body
        return body


def _state_body(rev):
    rows = []
    for rank in "abcdefghi":
        row = []
        for file_no in "987654321":
            sq_name = file_no + rank
            piece = BOARD.piece_at(SQUARE_NAMES.index(sq_name))
            row.append(
                {
                    "sq": sq_name,
                    "piece": None if piece is None else piece_payload(piece),
                }
            )
        rows.append(row)
    last = HISTORY[-1]["usi"] if HISTORY else None
    result = outcome()
    body = {
        "rev": rev,
        "boot": BOOT,
        "sfen": BOARD.sfen(),
        "side": side_name(BOARD.turn),
        "inCheck": BOARD.is_check(),
        "result": result,
        "lastUsi": last,
        "moves": public_moves(),
        "frames": timeline(),
        "hands": {"sente": hand_payload(shogi.BLACK), "gote": hand_payload(shogi.WHITE)},
        "rows": rows,
        "legal": [] if result["over"] else legal_payload(),
        "marks": marks_of(BOARD),
        "player": PLAYER,
        "study": STUDY,
        "positionId": position_id([item["usi"] for item in HISTORY]),
        "departure": departure_public(),
        "focus": FOCUS if READING else None,
        "llm": LLM,
        "reading": READING,
        "depth": DEPTH,
        "bookLimit": BOOK_LIMIT,
        "bookAlways": BOOK_ALWAYS,
        "replyManual": REPLY_MANUAL,
        "strength": STRENGTH,
        "engine": ENGINE.public(),
        "studyMoves": list(NOTE["key"]) if LLM else [],
        "studyText": NOTE["text"] if LLM else "",
        "studyChat": public_turns(NOTE.get("chat")) if LLM else [],
        "agent": commentary.choice_public(),
        "comment": NOTE["text"] if LLM and NOTE.get("key") == tuple(item["usi"] for item in HISTORY) else "",
        "commentChat": public_turns(NOTE.get("chat")) if LLM and NOTE.get("key") == tuple(item["usi"] for item in HISTORY) else [],
        "asking": ASKING or "",
        "busy": BUSY or bool(STUDY.get("thinking")),
        "readingForecast": FORECASTING,
        "stopped": stop_public(),
        "record": LOG,
        "progress": progress_token(LOG, PLAYER),
        "saves": saves_public(),
    }
    return body


def save():
    SESSION.write_text(
        json.dumps(
            {
                "player": PLAYER,
                "llm": LLM,
                "depth": DEPTH,
                "bookLimit": BOOK_LIMIT,
                "bookAlways": BOOK_ALWAYS,
                "replyManual": REPLY_MANUAL,
                "strength": STRENGTH,
                "log": LOG,
                "saves": SAVES,
                "saveSeq": SAVE_SEQ,
                "moves": [
                    {"usi": item["usi"], "via": item.get("via", "player")}
                    for item in HISTORY
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def load():
    global PLAYER, REV, LLM, DEPTH, BOOK_LIMIT, BOOK_ALWAYS, REPLY_MANUAL, STRENGTH, LOG, SAVES, SAVE_SEQ
    PLAYER = "sente"
    STRENGTH = "best"
    REV = 1
    LOG = []
    SAVES = []
    SAVE_SEQ = 0
    if not SESSION.exists():
        rebuild()
        return
    try:
        saved = json.loads(SESSION.read_text(encoding="utf-8"))
        if saved.get("player") in ("sente", "gote"):
            PLAYER = saved["player"]
        if saved.get("depth"):
            try:
                DEPTH = min(5, max(1, int(saved["depth"])))
            except (TypeError, ValueError):
                DEPTH = 2
        if saved.get("bookLimit") is not None:
            try:
                BOOK_LIMIT = min(5, max(1, int(saved["bookLimit"])))
            except (TypeError, ValueError):
                BOOK_LIMIT = None
        if isinstance(saved.get("bookAlways"), bool):
            BOOK_ALWAYS = saved["bookAlways"]
        if isinstance(saved.get("replyManual"), bool):
            REPLY_MANUAL = saved["replyManual"]
        if saved.get("strength") in STRENGTH_LEVELS:
            STRENGTH = saved["strength"]
        if isinstance(saved.get("saves"), list):
            SAVES = saved["saves"]
        if saved.get("saveSeq"):
            SAVE_SEQ = int(saved["saveSeq"])
        elif SAVES:
            SAVE_SEQ = len(SAVES)
        if isinstance(saved.get("log"), list):
            LOG = saved["log"]
            rebuild()
        else:
            for item in saved.get("moves", []):
                if isinstance(item, str):
                    apply_move(item, "player")
                else:
                    apply_move(item["usi"], item.get("via", "player"))
    except (OSError, json.JSONDecodeError, ValueError, KeyError):
        PLAYER = "sente"
        REV = 1
        LOG = []
        rebuild()


def bump():
    """rev を進めてから待つ接続を起こす。待っている側は同じ錠で rev を見る。"""
    global REV
    with LOCK:
        REV += 1
        _STATE_CACHE["rev"] = None
        save()
        with STATE_COND:
            STATE_COND.notify_all()


def clean_page(value):
    text = str(value or "")[:80]
    return "".join(ch for ch in text if ch.isalnum() or ch in "-_")


def query_map(url):
    found = parse_qs(urlsplit(url).query, keep_blank_values=True)
    return {key: values[-1] for key, values in found.items()}


def touch_page(page):
    global LAST_SEEN
    now = time.time()
    with STATE_COND:
        LAST_SEEN = now
        if page:
            SEEN[page] = now


def wait_revision(client_rev, page, timeout):
    """client_rev と REV が違う状態になるまで待つ。

    rev の更新と wait は同じ STATE_COND の中で行う。bump が先に走っても、
    入った時点の比較で気づく。盤の錠は待っているあいだ持たない。
    """
    global LAST_SEEN
    page = clean_page(page)
    deadline = time.monotonic() + max(0, timeout)
    status = "changed"
    generation = None
    with STATE_COND:
        entered = False
        try:
            HOLDS[page] = HOLDS.get(page, 0) + 1
            entered = True
            generation = WAIT_GEN.get(page, 0) + 1
            WAIT_GEN[page] = generation
            STATE_COND.notify_all()
            timed_out = False
            while (
                client_rev == REV
                and not STOPPING
                and page not in DROPPED
                and WAIT_GEN.get(page) == generation
            ):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                STATE_COND.wait(remaining)
            if page in DROPPED:
                status = "leave"
            elif STOPPING:
                status = "stop"
            elif WAIT_GEN.get(page) != generation:
                status = "replaced"
            elif timed_out and client_rev == REV:
                status = "timeout"
            else:
                status = "changed"
        finally:
            if not entered:
                pass
            else:
                if status not in ("leave", "stop") and page not in DROPPED and not STOPPING:
                    LAST_SEEN = time.time()
                    if page:
                        SEEN[page] = LAST_SEEN
                count = HOLDS.get(page, 1) - 1
                if count <= 0:
                    HOLDS.pop(page, None)
                    if generation is not None and WAIT_GEN.get(page) == generation:
                        DROPPED.discard(page)
                        WAIT_GEN.pop(page, None)
                else:
                    HOLDS[page] = count
    return status


def idle_expired(now=None):
    """開いたままの待ちが無く、最後の画面からも IDLE_SECS 離れていたら止める。"""
    now = time.time() if now is None else now
    with STATE_COND:
        stale = [key for key, seen in SEEN.items() if key not in HOLDS and now - seen >= IDLE_SECS]
        for key in stale:
            SEEN.pop(key, None)
        if any(count > 0 and key not in DROPPED for key, count in HOLDS.items()):
            return False
        if any(now - seen < IDLE_SECS for seen in SEEN.values()):
            return False
        if LAST_SEEN is None:
            return False
        return now - LAST_SEEN >= IDLE_SECS


def engine_turn():
    return side_name(BOARD.turn) != PLAYER and not outcome()["over"]


def mover_allowed(side):
    """自動は自分の手番だけ。手動は相手の駒も指せる。"""
    return side == PLAYER or REPLY_MANUAL


def eye_sentence():
    """解説は、手番が相手でもプレイヤー側から書く。"""
    name = "先手" if PLAYER == "sente" else "後手"
    return "目線は%s。手番が相手でも、%sから見てどっちがなぜいいかを書く。" % (name, name)


def kif_on(board, move):
    text = Exporter.kif_move_from(move.usi(), board)
    if move.promotion or move.drop_piece_type or "不成" in text:
        return text
    can_promote = any(
        other.from_square == move.from_square
        and other.to_square == move.to_square
        and other.promotion
        for other in board.legal_moves
    )
    if not can_promote:
        return text
    head, sep, tail = text.partition("(")
    if not sep:
        return text + "不成"
    return head + "不成" + sep + tail


def kif_of(move):
    return kif_on(BOARD, move)


def fold_log(log):
    """裏の進行記録を、いま指されている手順へ畳む。待ったも停止も、表示上は手だけが残る。"""
    line = []
    for event in log:
        op = event.get("op")
        if op == "new":
            line = []
        elif op == "undo":
            line = line[: int(event.get("ply") or 0)]
        elif op == "move":
            if event.get("at") is not None:
                line = line[: int(event["at"])]
            line.append(
                {
                    "usi": event["usi"],
                    "kif": event.get("kif") or event["usi"],
                    "side": event.get("side") or "",
                    "via": event.get("via") or "player",
                }
            )
    return line


def replay_board(line):
    board = shogi.Board()
    for item in line:
        board.push(shogi.Move.from_usi(item["usi"]))
    return board


def rebuild():
    """盤と表示用の手順は、裏の記録から作り直す。記録そのものは消さない。"""
    global BOARD, HISTORY
    HISTORY = fold_log(LOG)
    BOARD = replay_board(HISTORY)


def seal_forecast_play(ply, usi):
    """分岐予想を出した局面で今指した手は、その手ではもう分岐で止めない。"""
    if DEPARTURE is None or not DEPARTURE.get("forecast"):
        return
    try:
        judged = int(DEPARTURE.get("ply"))
        played = int(ply)
    except (TypeError, ValueError):
        return
    if judged != played:
        return
    LOG.append({"op": "stop", "ply": judged, "usi": usi})


def followed_stop(log):
    """最後の自分の手の直前の記録が停止なら、その手ではもう止めない。"""
    for index in range(len(log) - 1, -1, -1):
        event = log[index]
        if event.get("op") == "move" and event.get("via") == "player" and event.get("side") == PLAYER:
            return index > 0 and log[index - 1].get("op") == "stop"
    return False


def active_stop(log):
    """停止を出していて、まだその後に自分の手が記録されていないとき。"""
    last = None
    for event in log:
        if event.get("op") == "stop":
            last = event
        elif (
            event.get("op") == "move"
            and event.get("via") == "player"
            and event.get("side") == PLAYER
            and last is not None
        ):
            last = None
    if last is None:
        return None
    line = fold_log(log)
    ply = last.get("ply")
    if ply is None or ply < 0 or ply >= len(line):
        return None
    if line[ply]["usi"] != last.get("usi"):
        return None
    return last


def leaving_index(history):
    if not history:
        return None
    if history[-1].get("side") == PLAYER:
        return len(history) - 1
    return len(history) - 2


def presenting_stop(history):
    """分岐を出すのは、止めた手がいまの最後の自分の手で、その手が停止の直後ではないとき。"""
    if REPLY_MANUAL:
        return False
    if followed_stop(LOG):
        return False
    fork = latest_departure(history, PLAYER)
    return fork is not None and fork == leaving_index(history)


def remember_stop(history):
    fork = latest_departure(history, PLAYER)
    if fork is None:
        return
    usi = history[fork]["usi"]
    current = active_stop(LOG)
    if current and current.get("ply") == fork and current.get("usi") == usi:
        return
    LOG.append({"op": "stop", "ply": fork, "usi": usi})


def focus_of(history):
    """止めると分かっているとき、解説を待たずに出す直前の盤。"""
    if not history or not presenting_stop(history):
        return None
    fork = latest_departure(history, PLAYER)
    if fork is None:
        return None
    board = replay_board(history[:fork])
    return {
        "sfen": board.sfen(),
        "ply": fork,
        "lastUsi": history[fork - 1]["usi"] if fork else None,
        "marks": marks_of(board),
    }


def stop_public():
    if BUSY or STUDY.get("thinking"):
        return None
    if (
        DEPARTURE is not None
        and DEPARTURE.get("forecast")
        and DEPARTURE_KEY == tuple(item["usi"] for item in HISTORY)
    ):
        return {"ply": DEPARTURE.get("ply", len(HISTORY)), "usi": "", "forecast": True}
    stop = active_stop(LOG)
    if not stop:
        return None
    history = fold_log(LOG)
    fork = latest_departure(history, PLAYER)
    if fork is None or fork != stop.get("ply"):
        return None
    if not history or history[fork]["usi"] != stop.get("usi"):
        return None
    return {"ply": stop["ply"], "usi": stop["usi"]}


def apply_move(usi, via, at=None):
    line = fold_log(LOG)
    index = len(line) if at is None else int(at)
    if index < 0 or index > len(line):
        raise ValueError("illegal")
    board = replay_board(line[:index])
    move = shogi.Move.from_usi(usi)
    if move not in board.legal_moves:
        raise ValueError("illegal")
    event = {
        "op": "move",
        "usi": move.usi(),
        "kif": kif_on(board, move),
        "side": side_name(board.turn),
        "via": via,
    }
    if at is not None:
        event["at"] = index
    LOG.append(event)
    rebuild()


def fmt_cp(value):
    return "%+d" % value


def annotate(board, moves):
    ranked = sorted(moves, key=rank_key, reverse=True)
    view = 1 if board.turn == shogi.BLACK else -1
    return [
        {
            "usi": move["usi"],
            "kif": Exporter.kif_move_from(move["usi"], board),
            "value": shown_value(move) * view,
            "scored": move.get("engineValue") is not None,
            "miss": bool(move.get("engineMiss")),
        }
        for move in ranked
    ]


def book_line(board, plies):
    current = shogi.Board(board.sfen())
    line = []
    for _ in range(plies):
        chosen = BOOK.best(ranked_moves(current))
        if not chosen:
            break
        line.append(Exporter.kif_move_from(chosen["usi"], current))
        current.push(shogi.Move.from_usi(chosen["usi"]))
    return line


def node_moves():
    items = HISTORY[:-1] if HISTORY and HISTORY[-1]["via"] != "player" else HISTORY
    return tuple(item["usi"] for item in items)


def analyze_node(node):
    if CACHE["node"] == node and CACHE["info"] is not None:
        return CACHE["info"]
    if not ENGINE.ready:
        return None
    info = ENGINE.analyze(list(node))
    CACHE["node"] = node
    CACHE["info"] = info
    return info


def same_scale(a, b):
    """点数を比べてよいのは、読み直し同士か、ファイルの値同士だけ。"""
    if not a or not b:
        return False
    if a.get("miss") or b.get("miss"):
        return False
    return bool(a.get("scored")) == bool(b.get("scored"))


def same_mark(sample, kif):
    mark = sample[:1]
    if mark in ("▲", "△"):
        return mark + face(kif)
    return face(kif)


def judge_text(kif, usi, alts):
    if not alts:
        return "%sを指した局面は、定跡の外です。" % kif
    mine = next((item for item in alts if item["usi"] == usi), None)
    best = alts[0]
    best_kif = same_mark(kif, best["kif"])
    if mine is None:
        return "%sは定跡に無い。本筋は%s（%s）。" % (
            kif,
            best_kif,
            commentary.sente_phrase(best["value"]),
        )
    if not same_scale(mine, best):
        return "%sは定跡にある。本筋は%s。" % (kif, best_kif)
    if mine["value"] == best["value"]:
        return "%sは定跡の本筋。%s。" % (kif, commentary.sente_phrase(mine["value"]))
    if mine["value"] >= best["value"] - BOOK_GAP:
        return "%sは定跡の範囲。本筋は%s（%s）、この手は%s。" % (
            kif,
            best_kif,
            commentary.sente_phrase(best["value"]),
            commentary.sente_phrase(mine["value"]),
        )
    return "%sは定跡にあるが、本筋の%s（%s）より低い（%s）。" % (
        kif,
        best_kif,
        commentary.sente_phrase(best["value"]),
        commentary.sente_phrase(mine["value"]),
    )


def plain_judge(kif, usi, alts):
    if not alts:
        return "%sを指した局面は、定跡の外です。" % kif
    mine = next((item for item in alts if item["usi"] == usi), None)
    best = alts[0]
    best_kif = same_mark(kif, best["kif"])
    if mine is None:
        return "%sは定跡に無い。本筋は%s。" % (kif, best_kif)
    if not same_scale(mine, best):
        return "%sは定跡にある。本筋は%s。" % (kif, best_kif)
    if mine["value"] == best["value"]:
        return "%sは定跡の本筋。" % kif
    if mine["value"] >= best["value"] - BOOK_GAP:
        return "%sは定跡の範囲。本筋は%s。" % (kif, best_kif)
    return "%sは定跡にあるが、本筋の%sより低い。" % (kif, best_kif)


def eval_text(info, board, moment=""):
    if not info or not info.get("score"):
        return ""
    when = ("%s後の" % moment) if moment else "開始局面の"
    score = info["score"]
    if score["kind"] == "cp":
        sente = score["value"] if board.turn == shogi.BLACK else -score["value"]
        text = "%s%s。" % (when, commentary.sente_phrase(sente))
    else:
        mate = score["value"]
        if board.turn == shogi.WHITE:
            mate = -mate
        if mate > 0:
            text = "%s評価は先手の%d手詰。" % (when, mate)
        else:
            text = "%s評価は後手の%d手詰。" % (when, -mate)
    return text


def make_study(info, node):
    board = shogi.Board()
    for usi in node:
        board.push(shogi.Move.from_usi(usi))
    moment = ""
    if node:
        parent = shogi.Board()
        for usi in node[:-1]:
            parent.push(shogi.Move.from_usi(usi))
        ranked = annotate(parent, ranked_moves(parent))
        alts = ranked[:6]
        kif = commentary.marked(side_name(parent.turn), face(Exporter.kif_move_from(node[-1], parent)))
        moment = kif
        judge = judge_text(kif, node[-1], ranked)
        plain = plain_judge(kif, node[-1], ranked)
    else:
        alts = annotate(board, ranked_moves(board))[:6]
        judge = "まだ指していません。"
        plain = judge
    shown = shogi.Board()
    for item in HISTORY:
        shown.push(shogi.Move.from_usi(item["usi"]))
    line = book_line(shown, 7)
    reply = ""
    labels = {"book": "定跡", "random": "ランダム"}
    if node and len(HISTORY) == len(node) + 1:
        last = HISTORY[-1]
        who = "先手" if last["side"] == "sente" else "後手"
        reply_kif = face(last["kif"])
        if moment:
            played = moment[1:] if moment[:1] in ("▲", "△") else moment
            reply_kif = commentary.interrupted_kif(reply_kif, played)
        reply_move = commentary.marked(last["side"], reply_kif)
        reply = "%sは%s。" % (who, reply_move)
        if last.get("via") == "eval":
            reply += eval_text(info, board, moment)
        else:
            label = labels.get(last.get("via"), "")
            if label:
                reply += label + "。"
    lesson = face(plain)
    if reply:
        lesson += reply
    done = outcome()
    if done.get("kind") == "checkmate":
        who = "先手" if done.get("winner") == "sente" else "後手"
        lesson += "詰みです。%sの勝ちです。" % who
    return {
        "ready": True,
        "judge": judge,
        "plain": lesson,
        "reply": reply,
        "evalText": eval_text(info, board, moment),
        "alts": alts,
        "line": line,
    }


def pick_within(scored, gap):
    """点数の高い順から、gap 以内で一番低い手を返す。gap が 0 なら最上。"""
    best_first = []
    seen = set()
    for item in sorted(scored, key=lambda item: item["cp"], reverse=True):
        if item["usi"] in seen:
            continue
        seen.add(item["usi"])
        best_first.append(item)
    if not best_first:
        return None
    if gap <= 0:
        return best_first[0]["usi"]
    floor = best_first[0]["cp"] - int(gap)
    window = [item for item in best_first if item["cp"] >= floor]
    return window[-1]["usi"]


def book_scored(moves):
    """定跡手を手番側の点数にする。最上と尺度が違う手は含めない。"""
    return [{"usi": move["usi"], "cp": shown_value(move)} for move in decision_moves(moves)]


def legal_usi(usi):
    try:
        return shogi.Move.from_usi(usi) in BOARD.legal_moves
    except ValueError:
        return False


def search_move(level):
    """定跡が無いときの応手。最善は2秒・1本。それ以外は読みの幅の中の一番低い手。"""
    node = [item["usi"] for item in HISTORY]
    if level["search"] <= 0 or level["lines"] <= 1:
        info = analyze_node(tuple(node))
        best = info.get("best") if info else None
        return best if best and legal_usi(best) else None
    rows = ENGINE.analyze_many(node, level["lines"], level["ms"]) if ENGINE.ready else []
    scored = []
    for row in rows:
        pv = row.get("pv") or []
        score = row.get("score")
        if not pv or not score:
            continue
        usi = pv[0]
        if not legal_usi(usi):
            continue
        scored.append({"usi": usi, "cp": _score_cp(score)})
    chosen = pick_within(scored, level["search"])
    if chosen:
        return chosen
    info = analyze_node(tuple(node))
    best = info.get("best") if info else None
    return best if best and legal_usi(best) else None


def reply_due():
    """自動の応手を今指すとき。相手番で、分岐の停止中ではない。"""
    return (
        engine_turn()
        and not REPLY_MANUAL
        and (not HISTORY or HISTORY[-1].get("via") == "player")
        and not presenting_stop(HISTORY)
    )


def respond():
    level = STRENGTH_LEVELS.get(STRENGTH, STRENGTH_LEVELS["best"])
    moves = ranked_moves(BOARD)
    if level["gap"] <= 0:
        chosen = BOOK.best(moves)
        usi = chosen["usi"] if chosen else None
    else:
        usi = pick_within(book_scored(moves), level["gap"])
    if usi:
        apply_move(usi, "book")
        return
    usi = search_move(level)
    if usi:
        apply_move(usi, "eval")


def fast_study():
    global STUDY
    STUDY = make_study(None, node_moves())
    if engine_turn() and not REPLY_MANUAL:
        STUDY["thinking"] = True
        who = "先手" if BOARD.turn == shogi.BLACK else "後手"
        STUDY["reply"] = who + "を読んでいます"
        STUDY["evalText"] = ""


def kick(notify=True):
    """局面が変わった直後。盤は先に出し、解説と分岐は文が揃ってから出す。"""
    global REPLY_GEN, FORECAST_GEN, FORECASTING, BUSY, READING, DEPARTURE, DEPARTURE_KEY, SAVED_DEPARTURE, SAVED_KEY, FOCUS, STUDY_GEN, LLM, ASK_GEN, ASKING, STUDY_PLY
    LLM = False
    REPLY_GEN += 1
    FORECAST_GEN += 1
    FORECASTING = False
    SAVED_DEPARTURE = None
    SAVED_KEY = None
    STUDY_GEN += 1
    ASK_GEN += 1
    ASKING = ""
    STUDY_PLY = None
    generation = REPLY_GEN
    commentary.halt_study()
    cancel_arrows()
    ENGINE.stop_searches()
    BUSY = True
    READING = True
    DEPARTURE = None
    DEPARTURE_KEY = None
    FOCUS = focus_of(HISTORY)
    fast_study()
    bump()
    threading.Thread(target=resolve, args=(generation, notify), daemon=True).start()


def resolve(generation, notify=True):
    """応手で盤を確定してから、解説の事実を集めて文を作る。"""
    global STUDY, DEPARTURE, DEPARTURE_KEY, BUSY, READING, FOCUS
    try:
        with LOCK:
            if generation != REPLY_GEN:
                return
            if reply_due():
                respond()
            if generation != REPLY_GEN:
                return
            if STUDY.get("thinking"):
                STUDY["thinking"] = False
            node = node_moves()
            history = [dict(item) for item in HISTORY]
            present = presenting_stop(history)
            over = outcome()["over"]
            FOCUS = focus_of(history)
            bump()
        info = None if over and not node else analyze_node(node)
        view = departure_view(history) if present else None
        with LOCK:
            if generation != REPLY_GEN:
                return
            STUDY = make_study(info, node)
            if present and view:
                remember_stop(history)
                DEPARTURE = view
                DEPARTURE_KEY = tuple(item["usi"] for item in HISTORY)
            else:
                DEPARTURE = None
                DEPARTURE_KEY = None
            FOCUS = None
            BUSY = False
            if LLM and generation == REPLY_GEN:
                begin_study(False)
            else:
                apply_kept_commentary()
                READING = False
                bump()
        schedule_arrows()
    except Exception as exc:
        print("resolve failed: %s" % exc)
        with LOCK:
            if generation == REPLY_GEN:
                FOCUS = None
                BUSY = False
                READING = False
                if STUDY.get("thinking"):
                    STUDY["thinking"] = False
                bump()
        schedule_arrows()


def apply_kept_commentary():
    """再起動で消える直前の解説本文を、同じ局面へ一度だけ戻す。"""
    global LLM
    if not KEEP.is_file():
        return
    try:
        kept = json.loads(KEEP.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    usis = tuple(item["usi"] for item in HISTORY)
    note = str(kept.get("note") or "").strip()
    if note and tuple(kept.get("moves") or []) == usis:
        NOTE["key"] = usis
        NOTE["text"] = note
        LLM = True
    if DEPARTURE is not None and kept.get("id") == DEPARTURE.get("id"):
        texts = {}
        live = str(kept.get("live") or "").strip()
        if live:
            texts["live"] = live
        for key, text in (kept.get("branches") or {}).items():
            body = str(text or "").strip()
            if body:
                texts[str(key)] = body
        if texts:
            DEPARTURE["texts"] = texts
            LLM = True
    try:
        KEEP.unlink()
    except OSError:
        pass


def begin_engine():
    """ボタンから起動する。応手が止まっていたら、起動できたあとでその手を指す。"""
    already = ENGINE.ready
    if not already:
        ENGINE.start()
    kicked = False
    with LOCK:
        if ENGINE.ready and not already and not BUSY and reply_due():
            kick(notify=False)
            kicked = True
        elif not kicked:
            bump()
    if not kicked:
        schedule_arrows()
    return kicked


def refresh_study():
    global STUDY
    if reply_due():
        respond()
    node = node_moves()
    info = None if outcome()["over"] and not node else analyze_node(node)
    STUDY = make_study(info, node)


def save_name(line):
    if not line:
        return "開始局面"
    last = line[-1]
    mark = "▲" if last.get("side") == "sente" else "△"
    return "%d手目\n%s%s" % (len(line), mark, face(last.get("kif") or ""))


def progress_token(log, player):
    """先後と、畳んだ指し手の列。同じ進行かどうかはこれで見る。"""
    who = player if player in ("sente", "gote") else "sente"
    usis = [item["usi"] for item in fold_log(log or [])]
    return who + " " + " ".join(usis)


def same_progress(log, player, other_log, other_player):
    return progress_token(log, player) == progress_token(other_log, other_player)


def progress_is_saved(log=None, player=None):
    log = LOG if log is None else log
    player = PLAYER if player is None else player
    return any(
        same_progress(log, player, item.get("log") or [], item.get("player") or "sente")
        for item in SAVES
    )


def snapshot(log, player):
    """この進行記録を、表示名とは別の番号で保存盤面に残す。"""
    global SAVE_SEQ
    line = fold_log(log)
    board = replay_board(line)
    last = line[-1] if line else None
    SAVE_SEQ += 1
    SAVES.append(
        {
            "id": "save-%d" % SAVE_SEQ,
            "name": save_name(line),
            "player": player,
            "log": copy.deepcopy(log),
            "sfen": board.sfen(),
            "lastUsi": last["usi"] if last else None,
        }
    )


def saves_public():
    return [
        {
            "id": item["id"],
            "name": item["name"],
            "sfen": item.get("sfen"),
            "lastUsi": item.get("lastUsi"),
            "player": item.get("player") or "sente",
            "progress": progress_token(item.get("log") or [], item.get("player") or "sente"),
        }
        for item in SAVES
    ]


def remember_latest(ply):
    """過去の局面から指し直す前に、いまの最新だけを保存する。定跡の分岐では保存しない。"""
    line = fold_log(LOG)
    if ply >= len(line):
        return
    stop = active_stop(LOG)
    if stop and stop.get("ply") == ply:
        return
    snapshot(LOG, PLAYER)


def do_drop_save(save_id):
    global SAVES
    reject_if_busy()
    if not any(item.get("id") == save_id for item in SAVES):
        raise ValueError("missing")
    SAVES = [item for item in SAVES if item.get("id") != save_id]
    bump()


def do_load(save_id, keep):
    global PLAYER, LOG
    reject_if_busy()
    found = next((item for item in SAVES if item.get("id") == save_id), None)
    if found is None:
        raise ValueError("missing")
    if same_progress(LOG, PLAYER, found.get("log") or [], found.get("player") or "sente"):
        return
    if keep and not progress_is_saved():
        snapshot(LOG, PLAYER)
    PLAYER = found["player"] if found.get("player") in ("sente", "gote") else "sente"
    LOG = copy.deepcopy(found["log"])
    rebuild()
    kick(notify=False)


def adopt_diverged(prefix, usi):
    """本線と違う過去から指したとき、最新を保存して、その手順を新しい本線にする。"""
    global LOG
    board = shogi.Board()
    moves = []
    sequence = list(prefix) + [usi]
    for index, item in enumerate(sequence):
        move = shogi.Move.from_usi(item)
        if move not in board.legal_moves:
            raise ValueError("illegal")
        side = side_name(board.turn)
        if index == len(sequence) - 1 and not mover_allowed(side):
            raise ValueError("turn")
        kif = face(kif_on(board, move))
        board.push(move)
        moves.append({"usi": item, "kif": kif, "side": side})
    snapshot(LOG, PLAYER)
    judged = None
    if DEPARTURE is not None and DEPARTURE.get("forecast"):
        try:
            judged = int(DEPARTURE.get("ply"))
        except (TypeError, ValueError):
            judged = None
    LOG = [{"op": "new", "side": PLAYER}]
    for index, item in enumerate(moves):
        if judged is not None and index == len(moves) - 1 and judged == len(prefix):
            LOG.append({"op": "stop", "ply": judged, "usi": item["usi"]})
        LOG.append(
            {
                "op": "move",
                "usi": item["usi"],
                "kif": item["kif"],
                "side": item["side"],
                "via": "player" if index == len(moves) - 1 else "line",
            }
        )
    rebuild()
    kick()


def do_play_at(ply, usi, prefix=None):
    """見ている局面から指す。過去から指し直すときは、最新の盤だけ保存する。"""
    reject_if_busy()
    line = fold_log(LOG)
    if prefix is not None:
        prefix = [str(item) for item in prefix]
        main = [item["usi"] for item in line]
        if prefix != main[: len(prefix)]:
            adopt_diverged(prefix, usi)
            return
        ply = len(prefix)
    else:
        ply = int(ply)
    if ply < 0 or ply > len(line):
        raise ValueError("illegal")
    board = replay_board(line[:ply])
    move = shogi.Move.from_usi(usi)
    if move not in board.legal_moves:
        raise ValueError("illegal")
    if not mover_allowed(side_name(board.turn)):
        raise ValueError("turn")
    remember_latest(ply)
    stop = active_stop(LOG)
    if stop and stop.get("ply") == ply:
        seal_forecast_play(ply, usi)
        apply_move(usi, "player", ply)
    else:
        if ply < len(line):
            LOG.append({"op": "undo", "ply": ply})
        seal_forecast_play(ply, usi)
        apply_move(usi, "player")
    kick()


def reject_if_busy():
    if BUSY or STUDY.get("thinking"):
        raise ValueError("thinking")


def do_move(usi):
    if outcome()["over"]:
        raise ValueError("over")
    reject_if_busy()
    if not mover_allowed(side_name(BOARD.turn)):
        raise ValueError("turn")
    seal_forecast_play(len(HISTORY), usi)
    apply_move(usi, "player")
    kick()


def do_undo():
    reject_if_busy()
    line = fold_log(LOG)
    if not line:
        raise ValueError("empty")
    ply = len(line) - 1
    if line[-1].get("via") != "player" and len(line) >= 2:
        ply = len(line) - 2
    LOG.append({"op": "undo", "ply": ply})
    rebuild()
    kick(notify=False)


def do_new(side="sente"):
    global PLAYER, SAVES
    reject_if_busy()
    SAVES = []
    PLAYER = side if side in ("sente", "gote") else "sente"
    LOG.append({"op": "new", "side": PLAYER})
    rebuild()
    kick(notify=engine_turn())


def play_frames(usis):
    board = shogi.Board()
    played = []
    frames = [
        {
            "sfen": board.sfen(),
            "kif": None,
            "side": None,
            "usi": None,
            "ply": 0,
            "legal": legal_of(board),
            "marks": marks_of(board),
            "positionId": position_id(played),
        }
    ]
    if not BOOK.moves_for(board):
        note_arrow_line(played)
    for usi in usis:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            break
        frame = {
            "kif": face(kif_on(board, move)),
            "side": side_name(board.turn),
            "usi": move.usi(),
        }
        board.push(move)
        played.append(move.usi())
        frame["sfen"] = board.sfen()
        frame["ply"] = len(played)
        frame["legal"] = legal_of(board)
        frame["marks"] = marks_of(board)
        frame["positionId"] = position_id(played)
        frames.append(frame)
        if not BOOK.moves_for(board):
            note_arrow_line(played)
    return frames


ARROW_LINES = 5
ARROW_MS = 2000
ARROW_CACHE = {}
ARROW_LOCK = threading.Lock()
ARROW_GEN = 0
ARROW_RUNNING = False
ARROW_PENDING = False
ARROW_EXTRA = []


def marks_of(board, moves=None):
    """矢印の手。定跡があればそれだけ、無ければ読みの上位。表示数は画面側で切る。"""
    if moves is None:
        moves = cached_moves(board)
    if moves:
        found = []
        for item in annotate(board, moves):
            mark = mark_of(item["usi"])
            mark["kif"] = face(item["kif"])
            mark["value"] = item["value"]
            found.append(mark)
        return found
    key = score_key(board)
    with ARROW_LOCK:
        cached = ARROW_CACHE.get(key)
    return list(cached) if cached else []


def arrow_rows(board, rows):
    """読みの上位を、定跡の矢印と同じ形にする。点数は先手から見た値。"""
    view = 1 if board.turn == shogi.BLACK else -1
    found = []
    seen = set()
    for row in rows or []:
        pv = row.get("pv") or []
        score = row.get("score")
        if not pv or not score:
            continue
        usi = pv[0]
        if usi in seen:
            continue
        try:
            move = shogi.Move.from_usi(usi)
        except ValueError:
            continue
        if move not in board.legal_moves:
            continue
        seen.add(usi)
        mark = mark_of(usi)
        mark["kif"] = face(kif_on(board, move))
        mark["value"] = _score_cp(score) * view
        found.append(mark)
        if len(found) >= ARROW_LINES:
            break
    return found


def arrow_target():
    """定跡が無く、まだ矢印を読んでいない局面。いまの局面を先にする。"""
    with LOCK:
        line = [item["usi"] for item in HISTORY]
    for index in range(len(line), -1, -1):
        usis = line[:index]
        board = shogi.Board()
        broken = False
        for usi in usis:
            move = shogi.Move.from_usi(usi)
            if move not in board.legal_moves:
                broken = True
                break
            board.push(move)
        if broken or BOOK.moves_for(board):
            continue
        key = score_key(board)
        with ARROW_LOCK:
            if key in ARROW_CACHE:
                continue
        return key, usis
    with ARROW_LOCK:
        extras = list(ARROW_EXTRA)
    for usis in reversed(extras):
        board = shogi.Board()
        broken = False
        for usi in usis:
            move = shogi.Move.from_usi(usi)
            if move not in board.legal_moves:
                broken = True
                break
            board.push(move)
        if broken or BOOK.moves_for(board):
            continue
        key = score_key(board)
        with ARROW_LOCK:
            if key in ARROW_CACHE:
                continue
        return key, list(usis)
    return None


def note_arrow_line(usis):
    """分岐の手順で、定跡が無い局面を矢印の待ち行列へ足す。"""
    item = tuple(usis)
    with ARROW_LOCK:
        if item in ARROW_EXTRA:
            return
        ARROW_EXTRA.append(item)
        if len(ARROW_EXTRA) > 40:
            del ARROW_EXTRA[:-40]


def cancel_arrows():
    """指し手で読みを止めた結果は矢印に残さない。"""
    global ARROW_GEN
    with ARROW_LOCK:
        ARROW_GEN += 1
        ARROW_EXTRA.clear()


def schedule_arrows():
    """定跡の無い局面の矢印を、応手のあとで一本ずつ読む。"""
    global ARROW_RUNNING, ARROW_PENDING
    with ARROW_LOCK:
        if ARROW_RUNNING:
            ARROW_PENDING = True
            return
        ARROW_RUNNING = True
        ARROW_PENDING = False
    threading.Thread(target=fill_arrows, daemon=True).start()


def fill_arrows():
    global ARROW_RUNNING, ARROW_PENDING
    try:
        while True:
            with ARROW_LOCK:
                generation = ARROW_GEN
            with LOCK:
                busy = BUSY
            if busy or not ENGINE.ready:
                return
            target = arrow_target()
            if target is None:
                return
            key, usis = target
            board = shogi.Board()
            for usi in usis:
                board.push(shogi.Move.from_usi(usi))
            try:
                rows = ENGINE.analyze_many(usis, ARROW_LINES, ARROW_MS)
                marks = arrow_rows(board, rows)
            except Exception as exc:
                print("arrow search failed: %s" % exc, flush=True)
                return
            with ARROW_LOCK:
                if generation != ARROW_GEN:
                    return
                ARROW_CACHE[key] = marks
            if marks:
                bump()
    finally:
        with ARROW_LOCK:
            ARROW_RUNNING = False
            pending = ARROW_PENDING and ENGINE.ready
            ARROW_PENDING = False
        if pending:
            schedule_arrows()


def face(kif):
    if not kif:
        return ""
    return re.sub(r"\(\d+\)", "", kif)


def stem_of(kif):
    head = face(kif)
    if head.endswith("打"):
        head = head[:-1]
    return head


def gate_sentence(alts, side):
    best = alts[0]
    named = [item for item in alts if item["value"] == best["value"] and same_scale(item, best)][:2]
    return "定跡では%sです。" % "か".join(
        commentary.marked(side, face(item["kif"])) for item in named
    )


NOTE_PIECE = {
    shogi.SILVER: "銀",
    shogi.GOLD: "金",
    shogi.BISHOP: "角",
    shogi.ROOK: "飛",
    shogi.KING: "玉",
    shogi.PROM_BISHOP: "馬",
    shogi.PROM_ROOK: "龍",
}


def notable_phrase(board, move, kif):
    name = kif.split("(")[0]
    captured = None if move.drop_piece_type else board.piece_at(move.to_square)
    label = NOTE_PIECE.get(captured.piece_type) if captured else None
    if move.promotion and label:
        return "%sで%sを取る" % (name, label)
    if move.promotion:
        return "%sと成る" % name
    if not label:
        return None
    return "%sで%sを取る" % (name, label)


def walk_line(past, future):
    board = shogi.Board()
    for usi in past:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return [], []
        board.push(move)
    kifs = []
    notes = []
    for usi in future:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            break
        kif = kif_on(board, move)
        phrase = notable_phrase(board, move, kif)
        if phrase:
            notes.append(phrase)
        kifs.append(kif)
        board.push(move)
    return kifs, notes


def line_facts(past, future):
    board = shogi.Board()
    for usi in past:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return []
        board.push(move)
    facts = []
    for usi in future:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            break
        mover = None if move.drop_piece_type else board.piece_at(move.from_square)
        captured = None if move.drop_piece_type else board.piece_at(move.to_square)
        capture = NOTE_PIECE.get(captured.piece_type) if captured else None
        facts.append({
            "side": "先手" if board.turn == shogi.BLACK else "後手",
            "kif": face(kif_on(board, move)),
            "from": None if move.drop_piece_type else move.from_square,
            "to": move.to_square,
            "pawn": bool(mover and mover.piece_type == shogi.PAWN),
            "slider": bool(mover and mover.piece_type in (shogi.BISHOP, shogi.ROOK)),
            "promote": bool(move.promotion),
            "capture": capture,
            "capture_owner": (
                ("先手" if captured.color == shogi.BLACK else "後手") if capture else None
            ),
        })
        board.push(move)
    return facts


def squares_between(origin, target):
    file_delta = (target % 9) - (origin % 9)
    rank_delta = (target // 9) - (origin // 9)
    if file_delta == 0 and rank_delta == 0:
        return []
    if file_delta != 0 and rank_delta != 0 and abs(file_delta) != abs(rank_delta):
        return []
    if not (file_delta == 0 or rank_delta == 0 or abs(file_delta) == abs(rank_delta)):
        return []
    step_file = 0 if file_delta == 0 else (1 if file_delta > 0 else -1)
    step_rank = 0 if rank_delta == 0 else (1 if rank_delta > 0 else -1)
    found = []
    file_index = origin % 9
    rank_index = origin // 9
    while True:
        file_index += step_file
        rank_index += step_rank
        if not (0 <= file_index < 9 and 0 <= rank_index < 9):
            return []
        square = rank_index * 9 + file_index
        if square == target:
            return found
        found.append(square)


def piece_of(fact):
    kif = fact["kif"].replace("不成", "")
    if kif.endswith("打"):
        return kif[-2:-1]
    if kif.endswith("成"):
        return kif[:-1][-1:]
    return kif[-1:]


def move_words(kif):
    if kif.endswith("打"):
        body = kif[:-1]
        return "%sに%sを打つ" % (body[:-1], body[-1:])
    bare = kif.replace("不成", "")
    promote = bare.endswith("成")
    if promote:
        bare = bare[:-1]
    piece = bare[-1:]
    square = bare[:-1]
    if square.startswith("同"):
        return "同じマスの駒を取って成る" if promote else "同じマスへ%sを進める" % piece
    if promote:
        return "%sへ%sを進めて成る" % (square, piece)
    return "%sへ%sを進める" % (square, piece)


def exchange_of(facts):
    if not facts:
        return None
    starter = facts[0]["side"]
    for index, fact in enumerate(facts[:-1]):
        nxt = facts[index + 1]
        if not fact["capture"] or fact["capture_owner"] != starter:
            continue
        if nxt["to"] != fact["to"] or not nxt["capture"]:
            continue
        opened = False
        if fact["slider"] and fact["from"] is not None:
            path = squares_between(fact["from"], fact["to"])
            opened = any(earlier["from"] in path and earlier["pawn"] for earlier in facts[:index])
        return fact, nxt, opened
    return None


def exchange_clause(fact, nxt, opened):
    verb = "取って成り" if fact["promote"] else "取り"
    opener = ""
    if opened and fact["capture"] == "角":
        opener = "%sの歩が角の通り道を開け、" % fact["side"]
    return "%s%sの%sが%sの%sを%s、%sの%sが取り返します" % (
        opener,
        fact["side"],
        piece_of(fact),
        fact["capture_owner"],
        fact["capture"],
        verb,
        nxt["side"],
        piece_of(nxt),
    )


def outcome_clause(fact, opened):
    verb = "取って成ります" if fact["promote"] else "取ります"
    mover = piece_of(fact)
    if opened and fact["capture"] == "角":
        return "%sの歩が角の通り道を開け、%sの%sが%sの角を%s" % (
            fact["side"],
            fact["side"],
            mover,
            fact["capture_owner"],
            verb,
        )
    if opened:
        return "通り道の歩がどいたあと、%sの%sが%sの%sを%s" % (
            fact["side"],
            mover,
            fact["capture_owner"],
            fact["capture"],
            verb,
        )
    return "%sの%sが%sの%sを%s" % (
        fact["side"],
        mover,
        fact["capture_owner"],
        fact["capture"],
        verb,
    )


def story(title, facts, role):
    if not facts:
        return "%sは、ここから先に続く手順がありません。" % title
    head = facts[0]["kif"]
    words = move_words(head)
    trade = exchange_of(facts)
    bad = None if trade else suffered(facts)
    if role == "main":
        if trade:
            return "定跡の本筋は%sです。進めると、%s。取られた駒はすぐ戻る交換なので、駒を渡したままにはなりません。" % (
                head,
                exchange_clause(*trade),
            )
        if bad:
            fact, opened = bad
            return "定跡の本筋は%sです。進めると、%s。" % (head, outcome_clause(fact, opened))
        return "定跡の本筋は%sです。%s手で、この順では金や角や飛を取られる展開になりません。" % (head, words)
    if role == "yours":
        lead = "あなたの手は、%s手です。" % words
    else:
        lead = "%sは、%s手です。" % (title, words)
    if trade:
        return "%s進めると、%s。定跡の本筋より先に、この交換へ入る手です。" % (lead, exchange_clause(*trade))
    if bad:
        fact, opened = bad
        return "%s進めると、%s。%sを渡したままなので、この手は損です。" % (
            lead,
            outcome_clause(fact, opened),
            fact["capture"],
        )
    if role == "yours":
        return "%s進めても金や角や飛の取りはなく、定跡の本筋とは別の順です。" % lead
    return "%s本筋ではなく、進めても金や角や飛の取りはありません。" % lead


def suffered(facts):
    """この筋の最初の手番が、相手に金・角・飛・銀・玉を取られる最初の場面。"""
    if not facts:
        return None
    starter = facts[0]["side"]
    for index, fact in enumerate(facts):
        if fact["capture_owner"] != starter or fact["side"] == starter:
            continue
        opened = False
        if fact["slider"] and fact["from"] is not None:
            path = squares_between(fact["from"], fact["to"])
            opened = any(earlier["from"] in path and earlier["pawn"] for earlier in facts[:index])
        return fact, opened
    return None


def same_arrival(main_facts, other_facts):
    if not main_facts or not other_facts or other_facts[0]["from"] is None:
        return None
    first = other_facts[0]
    piece = first["kif"][-1:]
    for fact in main_facts[1:]:
        if fact["side"] == first["side"] and fact["to"] == first["to"] and fact["kif"].endswith(piece):
            return fact
    return None


def book_forward(past, future, limit):
    board = shogi.Board()
    for usi in list(past) + list(future):
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return list(future)
        board.push(move)
    return list(future) + book_usis(board, max(0, limit - len(future)))


def sente_score_of(info, usis):
    if not info or not info.get("score"):
        return None
    board = shogi.Board()
    for usi in usis:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return None
        board.push(move)
    sign = -1 if board.turn == shogi.WHITE else 1
    kind = info["score"]["kind"]
    value = info["score"]["value"] * sign
    if kind == "mate":
        return ("mate", value)
    if kind == "cp":
        return value
    return None


def engine_forward(prefix, already, min_future, max_future):
    if not ENGINE.ready or already >= max_future:
        return [], None
    info = ENGINE.analyze(prefix)
    score = sente_score_of(info, prefix)
    if not info:
        return [], score
    pv = list(info.get("pv") or [])
    best = info.get("best")
    if best and (not pv or pv[0] != best):
        pv = [best] + [item for item in pv if item != best]
    board = shogi.Board()
    for usi in prefix:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return [], score
        board.push(move)
    extra = []
    hold = False
    for usi in pv:
        if already + len(extra) >= max_future:
            break
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            break
        phrase = notable_phrase(board, move, kif_on(board, move))
        extra.append(usi)
        board.push(move)
        if hold:
            break
        if phrase and already + len(extra) >= min_future:
            hold = True
    return extra, score


def left_book(past, first):
    """この手のあと、定跡が4手未満で尽きる。"""
    if not first:
        return True
    return len(book_forward(past, [first], 14)) < 4


def take_pv(info):
    pv = list((info or {}).get("pv") or [])
    best = (info or {}).get("best")
    if best and (not pv or pv[0] != best):
        pv = [best] + [item for item in pv if item != best]
    return pv


def quiet_move(board, move):
    """取りでも成りでも、指したあとの王手でもない。"""
    if move.promotion:
        return False
    if not move.drop_piece_type and board.piece_at(move.to_square):
        return False
    board.push(move)
    try:
        return not board.is_check()
    finally:
        board.pop()


def append_pv(past, future, pv, cap):
    board = shogi.Board()
    for usi in list(past) + list(future):
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return list(future), False
        board.push(move)
    quiet = False
    kept = list(future)
    for usi in pv:
        if len(kept) >= cap:
            break
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            break
        quiet = quiet_move(board, move)
        kept.append(move.usi())
        board.push(move)
    return kept, quiet


def eval_extend(past, future, cap=14):
    """定跡が尽きたあと、評価の読み筋を静かなところか14手まで足す。追加探索は1回。"""
    score = None
    kept = list(future)
    prefix = list(past) + kept
    quiet = False
    for attempt in range(2):
        if len(kept) >= cap:
            break
        if attempt and quiet and len(kept) >= 8:
            break
        info = ENGINE.analyze(prefix)
        if score is None:
            score = sente_score_of(info, prefix)
        if not info:
            break
        pv = take_pv(info)
        if not pv:
            break
        before = len(kept)
        kept, quiet = append_pv(past, kept, pv, cap)
        if len(kept) == before:
            break
        if (info.get("score") or {}).get("kind") == "mate":
            break
        prefix = list(past) + kept
    return kept[:cap], score


def future_line(past, first, deep):
    future = book_forward(past, [first], 14)
    offbook = len(future) < 4
    if deep and ENGINE.ready and offbook:
        extended, score = eval_extend(past, future, 14)
        return extended, score, True
    score = None
    if deep and ENGINE.ready:
        root = list(past) + [first]
        booked = len(future)
        if booked < 14:
            extra, later = engine_forward(list(past) + future, booked, 4, 14)
            future = (future + extra)[:14]
            score = later if booked == 1 else sente_score_of(ENGINE.analyze(root), root)
        else:
            score = sente_score_of(ENGINE.analyze(root), root)
    return clip_future(past, future, 4), score, False


def clip_future(past, future, minimum):
    board = shogi.Board()
    for usi in past:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return list(future)
        board.push(move)
    kept = []
    hold = False
    for usi in future:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            break
        phrase = notable_phrase(board, move, kif_on(board, move))
        kept.append(usi)
        board.push(move)
        if hold:
            break
        if phrase and len(kept) >= minimum:
            hold = True
    return kept


def side_key(label):
    return "sente" if label in ("sente", "先手") else "gote"


def line_packet(facts, role, best_move, score, earlier):
    side = side_key(facts[0]["side"]) if facts else "sente"
    kif = facts[0]["kif"] if facts else ""
    concept = commentary.concept_of(facts, facts[0]["side"]) if facts else None
    loss = None
    number = score
    if concept and concept.startswith("駒損:"):
        loss = concept.split(":", 1)[1]
        concept = None
    if isinstance(score, tuple) and score and score[0] == "mate":
        concept = "詰み"
        number = score[1]
        loss = None
    return {
        "side": side,
        "kif": kif,
        "role": role,
        "concept": concept,
        "best": best_move,
        "earlier": earlier,
        "loss": loss,
        "score": number if isinstance(number, int) else None,
        "score_move": commentary.marked(side_key(facts[0]["side"]), facts[0]["kif"]) if facts else "",
        "score_final": len(facts) <= 1,
    }


JA_FILE = "９８７６５４３２１"
JA_RANK = "一二三四五六七八九"


def ja_sq(index):
    name = SQUARE_NAMES[index]
    return JA_FILE["987654321".index(name[0])] + JA_RANK["abcdefghi".index(name[1])]


def hand_phrase(board):
    def one(color):
        names = []
        for piece_type in HAND_ORDER:
            count = board.pieces_in_hand[color][piece_type]
            if not count:
                continue
            label = PIECE_JAPANESE_SYMBOLS[piece_type]
            names.append(label if count == 1 else "%s%d" % (label, count))
        return "、".join(names) if names else "なし"

    return "先手は%s、後手は%s" % (one(shogi.BLACK), one(shogi.WHITE))


def score_words(score):
    if score is None:
        return "評価なし"
    if isinstance(score, tuple) and score[0] == "mate":
        value = score[1]
        if value > 0:
            return "先手の%d手詰" % value
        if value < 0:
            return "後手の%d手詰" % -value
        return "詰み"
    return commentary.sente_phrase(score)


def tokens_of(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        found = []
        for item in value:
            found.extend(tokens_of(item))
        return found
    text = str(value).strip()
    if not text:
        return []
    found = []
    for chunk in re.split(r"(?=[▲△])", text):
        for part in re.split(r"[\s,、]+", chunk.strip()):
            if part:
                found.append(part)
    return found


def move_names(board, move, previous):
    kif = face(kif_on(board, move))
    names = {kif}
    if kif.startswith("同") and previous is not None:
        names.add(ja_sq(previous.to_square) + kif[1:])
    return names


def match_one(board, token, previous):
    raw = str(token or "").strip().lstrip("▲△")
    raw = re.sub(r"[（(]\d+[)）]", "", raw)
    if re.fullmatch(r"[1-9][a-i][1-9][a-i]\+?", raw) or re.fullmatch(r"[A-Z]\*[1-9][a-i]", raw):
        try:
            move = shogi.Move.from_usi(raw)
        except (ValueError, IndexError):
            return None, "手の形が読めない。"
        if move not in board.legal_moves:
            return None, "合法手ではない。"
        return move, ""
    origin = ""
    if "から" in raw:
        origin, raw = raw.split("から", 1)
        origin = origin.strip()
        raw = raw.strip().lstrip("▲△")
    if raw.startswith("同"):
        if previous is None:
            return None, "同と書く直前の手がない。"
        raw = ja_sq(previous.to_square) + raw[1:]
    options = []
    for move in board.legal_moves:
        if raw not in move_names(board, move, previous):
            continue
        if origin and not move.drop_piece_type and ja_sq(move.from_square) != origin:
            continue
        options.append(move)
    if not options:
        return None, "合法手ではない。"
    if len(options) == 1:
        return options[0], ""
    listed = []
    for move in options:
        src = "打ち" if move.drop_piece_type else ja_sq(move.from_square) + "から"
        listed.append(src + face(kif_on(board, move)))
    return None, "複数ある。%s" % "、".join(listed)


def apply_tokens(past, tokens):
    if len(tokens) > 32:
        return None, None, "手順は32手まで。"
    board = shogi.Board()
    for usi in past:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return None, None, "分岐までの手が指せない。"
        board.push(move)
    previous = None
    played = []
    for index, token in enumerate(tokens, start=1):
        move, err = match_one(board, token, previous)
        if err:
            return None, None, "%d手目の%sは、%s" % (index, token, err)
        played.append(move)
        previous = move
        board.push(move)
    return board, played, ""


def pv_words(board, pv, limit):
    current = shogi.Board(board.sfen())
    names = []
    previous = None
    for usi in list(pv)[:limit]:
        try:
            move = shogi.Move.from_usi(usi)
        except (ValueError, IndexError):
            break
        if move not in current.legal_moves:
            break
        kif = face(kif_on(current, move))
        step = {"kif": kif, "to": move.to_square}
        prior = {"to": previous.to_square} if previous is not None else None
        kif = commentary.sequence_kif(step, prior)
        names.append(commentary.marked(side_name(current.turn), kif))
        previous = move
        current.push(move)
    return names


def position_words(past, tokens):
    board, played, err = apply_tokens(past, tokens)
    if err:
        return err
    side = "先手" if board.turn == shogi.BLACK else "後手"
    alts = annotate(board, decision_moves(ranked_moves(board)))
    if alts:
        book = "定跡の手は" + "、".join(
            "%sが%s" % (
                commentary.marked(side_name(board.turn), face(item["kif"])),
                commentary.sente_phrase(item["value"]),
            )
            for item in alts
        )
    else:
        book = "定跡の手はない"
    reached = "進めた手はない" if not played else "進めた手は" + "、".join(pv_words_played(past, played))
    return "%s。手番は%s。持ち駒、%s。%s。合法手は%d。" % (
        reached,
        side,
        hand_phrase(board),
        book,
        len(list(board.legal_moves)),
    )


def pv_words_played(past, played):
    board = shogi.Board()
    for usi in past:
        board.push(shogi.Move.from_usi(usi))
    names = []
    previous = None
    for move in played:
        kif = face(kif_on(board, move))
        step = {"kif": kif, "to": move.to_square}
        prior = {"to": previous.to_square} if previous is not None else None
        names.append(commentary.marked(side_name(board.turn), commentary.sequence_kif(step, prior)))
        previous = move
        board.push(move)
    return names


def tool_look(past, args):
    return position_words(past, tokens_of(args.get("line")))


def tool_moves(past, args):
    board, _played, err = apply_tokens(past, tokens_of(args.get("line")))
    if err:
        return err
    names = [
        commentary.marked(side_name(board.turn), face(kif_on(board, move)))
        for move in board.legal_moves
    ]
    return "合法手は%d。%s。" % (len(names), "、".join(names))


def tool_read(past, args, limits):
    tokens = tokens_of(args.get("line"))
    board, played, err = apply_tokens(past, tokens)
    if err:
        return err
    cap = limits["plies"]
    limit, note = ply_limit(args.get("plies"), min(8, cap), cap)
    if limit is None:
        return note
    if not ENGINE.ready:
        return "エンジンがまだ読めない。"
    usis = list(past) + [move.usi() for move in played]
    info = ENGINE.analyze(usis, movetime_ms=limits["ms"])
    score = sente_score_of(info, usis)
    names = pv_words(board, (info or {}).get("pv") or [], limit)
    line = "読み筋はない" if not names else "読み筋は" + "、".join(names)
    where = "この局面" if not played else "、".join(pv_words_played(past, played)) + "のあと"
    body = "%s。評価は%s。%s。%s。" % (where, score_words(score), read_phrase(limits), line)
    return body if not note else body + note


def tool_candidates(past, args, limits):
    tokens = tokens_of(args.get("line"))
    board, played, err = apply_tokens(past, tokens)
    if err:
        return err
    cap = limits["count"]
    ply_cap = limits["plies"]
    count, count_note = count_limit(args.get("count"), min(4, cap), cap)
    if count is None:
        return count_note
    limit, ply_note = ply_limit(args.get("plies"), min(6, ply_cap), ply_cap)
    if limit is None:
        return ply_note
    if not ENGINE.ready:
        return "エンジンがまだ読めない。"
    usis = list(past) + [move.usi() for move in played]
    rows = ENGINE.analyze_many(usis, count, movetime_ms=limits["ms"])
    where = "この局面" if not played else "、".join(pv_words_played(past, played)) + "のあと"
    body = format_candidate_text(board, usis, rows, limit, limits["ms"], where)
    if not body:
        return "エンジンが候補を返さなかった。"
    return body + count_note + ply_note


def tool_play(past, args):
    board, played, err = apply_tokens(past, tokens_of(args.get("line")))
    if err:
        return err
    token = args.get("move")
    if not token:
        return "手を指定する。"
    previous = played[-1] if played else None
    move, err = match_one(board, token, previous)
    if err:
        return err
    captured = None if move.drop_piece_type else board.piece_at(move.to_square)
    kif = face(kif_on(board, move))
    step = {"kif": kif, "to": move.to_square}
    prior = {"to": previous.to_square} if previous is not None else None
    label = commentary.marked(side_name(board.turn), commentary.sequence_kif(step, prior))
    parts = [label]
    if captured:
        parts.append("%sを取る" % PIECE_JAPANESE_SYMBOLS[captured.piece_type])
    else:
        parts.append("駒は取らない")
    if move.promotion:
        parts.append("成る")
    elif "不成" in kif:
        parts.append("不成")
    nxt = "後手" if board.turn == shogi.BLACK else "先手"
    parts.append("指したあとの手番は%s" % nxt)
    return "。".join(parts) + "。"


def ply_limit(value, default, cap):
    if value is None or value == "":
        return default, ""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None, "plies は手数で指定する。"
    if number < 1:
        return None, "plies は1以上。"
    if number > cap:
        return cap, "指定は%d手。返した読み筋は%d手まで。" % (number, cap)
    return number, ""


def count_limit(value, default, cap):
    if value is None or value == "":
        return default, ""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None, "count は本数で指定する。"
    if number < 1:
        return None, "count は1以上。"
    if number > cap:
        return cap, "指定は%d本。返したのは%d本まで。" % (number, cap)
    return number, ""


def study_dispatch(past, limits):
    def dispatch(name, args):
        args = args or {}
        if name == "look":
            return tool_look(past, args)
        if name == "moves":
            return tool_moves(past, args)
        if name == "read":
            return tool_read(past, args, limits)
        if name == "candidates":
            return tool_candidates(past, args, limits)
        if name == "play":
            return tool_play(past, args)
        raise KeyError(name)

    return dispatch


def depth_limits():
    return dict(DEPTHS.get(DEPTH, DEPTHS[2]))


def second_count(ms):
    """1000ミリ秒を1秒として書く。1500ミリ秒は1.5秒。"""
    ms = int(ms)
    if ms % 1000 == 0:
        return "%d" % (ms // 1000)
    return "%.1f" % (ms / 1000.0)


def read_phrase(limits):
    return "%s秒の読み" % second_count(limits["ms"])


def limit_sentence(limits):
    return "探索の上限。読み筋は%d手まで。候補は%d本まで。エンジンは%s秒。道具は%d回まで。" % (
        limits["plies"],
        limits["count"],
        second_count(limits["ms"]),
        limits["calls"],
    )


REPLY_SLOT_MS = 500
REPLY_LOOK_MS = 100
REPLY_CONFIRM_MS = 400
REPLY_GAP = 150


def format_candidate_text(board, usis, rows, limit, ms, where):
    lines = []
    for index, row in enumerate(rows or [], start=1):
        names = pv_words(board, row.get("pv") or [], limit)
        if not names:
            continue
        score = sente_score_of({"score": row.get("score")}, usis)
        follow = "、".join(names[1:]) if len(names) > 1 else "なし"
        lines.append("%d。%s。評価は%s。続きは%s" % (index, names[0], score_words(score), follow))
    if not lines:
        return ""
    return "%s。%s秒の読み。%s。" % (where, second_count(ms), "。".join(lines))


def mover_value(score):
    """手番側の点数。大きい方が手番側に良い。詰みは歩の点数より外に置く。"""
    if not score:
        return None
    kind = score.get("kind")
    value = score.get("value")
    if kind == "mate":
        if value > 0:
            return 100000 - value
        if value < 0:
            return -100000 - value
        return 0
    if kind == "cp":
        return value
    return None


def reply_position(board):
    """王手、直前の成り、同じ駒を二通り以上で取れる局面。"""
    if board.is_check():
        return True
    if board.move_stack and board.move_stack[-1].promotion:
        return True
    captures = {}
    for move in board.legal_moves:
        if move.drop_piece_type or not board.piece_at(move.to_square):
            continue
        captures[move.to_square] = captures.get(move.to_square, 0) + 1
    return any(count >= 2 for count in captures.values())


def reply_spot(past, pv, ply_cap):
    """本線で、こちらが受けに回る最初の局面と、その本線の受け。"""
    board = shogi.Board()
    for usi in past:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return None
        board.push(move)
    prefix = list(past)
    for usi in list(pv)[: max(0, int(ply_cap))]:
        try:
            move = shogi.Move.from_usi(usi)
        except ValueError:
            return None
        if move not in board.legal_moves:
            return None
        if reply_position(board):
            return {"prefix": list(prefix), "answer": usi, "sfen": board.sfen()}
        board.push(move)
        prefix.append(usi)
    return None


def pick_suspect(rows, answer):
    """短く見て本線の受けに近く、本線の手ではないものを一つ。すでに大きく悪い手は捨てる。"""
    ranked = []
    for row in rows or []:
        line = row.get("pv") or []
        score = row.get("score")
        if not line or mover_value(score) is None:
            continue
        ranked.append((line[0], score))
    if not ranked:
        return None
    ref = next((score for usi, score in ranked if usi == answer), ranked[0][1])
    ref_value = mover_value(ref)
    chosen = None
    chosen_gap = None
    for usi, score in ranked:
        if usi == answer:
            continue
        value = mover_value(score)
        if value is None or value <= ref_value - REPLY_GAP:
            continue
        gap = max(0, ref_value - value)
        if chosen is None or gap < chosen_gap:
            chosen = usi
            chosen_gap = gap
    return chosen


def move_label(board, usi):
    try:
        move = shogi.Move.from_usi(usi)
    except ValueError:
        return ""
    if move not in board.legal_moves:
        return ""
    previous = board.move_stack[-1] if board.move_stack else None
    kif = face(kif_on(board, move))
    step = {"kif": kif, "to": move.to_square}
    prior = {"to": previous.to_square} if previous is not None else None
    return commentary.marked(side_name(board.turn), commentary.sequence_kif(step, prior))


def root_label(past, pv):
    board = shogi.Board()
    for usi in past:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return ""
        board.push(move)
    if not pv:
        return ""
    return move_label(board, pv[0])


def threat_label(past, prefix):
    if len(prefix) <= len(past):
        return ""
    board = shogi.Board()
    for usi in prefix[:-1]:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return ""
        board.push(move)
    return move_label(board, prefix[-1])


def reply_sentence(past, rows, plies):
    """None は受けの局面がない。空は分かれなし。文は受け違い。"""
    if not rows or not ENGINE.ready:
        return None
    pv = list(rows[0].get("pv") or [])
    spot = reply_spot(past, pv, plies)
    if not spot:
        return None
    short = ENGINE.analyze_many(spot["prefix"], 4, movetime_ms=REPLY_LOOK_MS)
    suspect = pick_suspect(short, spot["answer"])
    if not suspect:
        return ""
    confirmed = ENGINE.analyze_selected(
        spot["prefix"], [spot["answer"], suspect], REPLY_CONFIRM_MS
    )
    by_usi = {}
    for row in confirmed:
        line = row.get("pv") or []
        if line:
            by_usi[line[0]] = row
    correct = by_usi.get(spot["answer"])
    wrong = by_usi.get(suspect)
    if not correct or not wrong:
        return ""
    correct_value = mover_value(correct.get("score"))
    wrong_value = mover_value(wrong.get("score"))
    if correct_value is None or wrong_value is None or wrong_value > correct_value - REPLY_GAP:
        return ""
    board = shogi.Board(spot["sfen"])
    correct_name = move_label(board, spot["answer"])
    wrong_name = move_label(board, suspect)
    root = root_label(past, pv)
    threat = threat_label(past, spot["prefix"])
    if not correct_name or not wrong_name or not root:
        return ""
    follow_board = shogi.Board(spot["sfen"])
    follow_move = shogi.Move.from_usi(suspect)
    if follow_move not in follow_board.legal_moves:
        return ""
    follow_board.push(follow_move)
    follow_names = pv_words(follow_board, list((wrong.get("pv") or [])[1:]), 6)
    follow = "、".join(follow_names)
    if threat:
        head = "%sでは、%sには%sと受ける。%sは" % (root, threat, correct_name, wrong_name)
    else:
        head = "%sと受ける。%sは" % (correct_name, wrong_name)
    if follow:
        body = head + "%sとされて悪くなる。" % follow
    else:
        body = head + "悪くなる。"
    return (
        "受けの分かれ。%sこれは%sの段落の中に書く。独立した候補にはしない。評価の数字は書かない。"
        % (body, root)
    )


def restore_candidate(past, rows, count):
    """受けの局面が無いとき、余った0.5秒で本線の候補を一本足す。"""
    more = ENGINE.analyze_many(list(past), count, movetime_ms=REPLY_SLOT_MS)
    have = set()
    for row in rows or []:
        line = row.get("pv") or []
        if line:
            have.add(line[0])
    for row in more or []:
        line = row.get("pv") or []
        if line and line[0] not in have:
            return row
    return None


def open_board(past):
    board = shogi.Board()
    for usi in past:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return None
        board.push(move)
    return board


def depth_plan(limits):
    """深度2以上は、候補一本分を受けの確認に分けておく。"""
    count = int(limits["count"])
    ms = int(limits["ms"])
    if count >= 3 and ms >= REPLY_SLOT_MS + 500:
        return count - 1, ms - REPLY_SLOT_MS, True
    return count, ms, False


def depth_facts(past, limits):
    """深度の本数・手数・秒で、この局面の候補を読む。モデルが頼む前に渡す。"""
    import time

    started = time.time()
    past = list(past)
    plies = int(limits["plies"])
    main_count, main_ms, reserve = depth_plan(limits)
    shown_count = main_count
    shown_ms = main_ms
    reply = ""
    if not ENGINE.ready:
        text = "エンジンがまだ読めない。"
    else:
        board = open_board(past)
        rows = ENGINE.analyze_many(past, main_count, movetime_ms=main_ms) if board is not None else []
        if reserve and board is not None:
            found = reply_sentence(past, rows, plies)
            if found is None:
                extra = restore_candidate(past, rows, int(limits["count"]))
                if extra:
                    rows = list(rows or []) + [extra]
                    shown_count = int(limits["count"])
                    shown_ms = int(limits["ms"])
            elif found:
                reply = found
        text = ""
        if board is not None:
            text = format_candidate_text(board, past, rows, plies, shown_ms, "この局面")
        if not text:
            text = "エンジンが候補を返さなかった。"
        if reply:
            text += "\n" + reply
    looked = position_words(past, [])
    head = " ".join(text.split())[:80]
    print(
        "study depth packet count=%d plies=%d %.3fs %s"
        % (shown_count, plies, time.time() - started, head),
        flush=True,
    )
    return (
        "深度の設定で、今の局面は先に読んである。候補%d本、読み筋%d手、%s秒。\n%s\n%s\n"
        "同じ局面を同じ本数・同じ手数で candidates し直さなくていい。この局面の look も取り直さなくていい。別の手順が要るときだけ道具を使う。"
        % (shown_count, plies, second_count(shown_ms), text, looked)
    )


def attach_depth(base, past, limits, stopped):
    """候補の探索を、モデルへ接続しているあいだに終わらせる。"""
    box = {}

    def load():
        try:
            box["text"] = depth_facts(past, limits)
        except Exception as exc:
            box["text"] = "深度の候補は取れなかった。%s" % exc
            print("study depth packet failed: %s" % exc, flush=True)

    thread = threading.Thread(target=load, daemon=True)
    thread.start()

    def opening():
        while thread.is_alive():
            if stopped():
                raise commentary.Stopped()
            thread.join(0.2)
        return base + "\n" + box.get("text", "")

    return opening


def study_brief(past, candidate, actual):
    """モデルに渡すのは、どの局面のどの手を見ているかだけ。評価も続きも渡さない。"""
    board = shogi.Board()
    for usi in past:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            break
        board.push(move)
    turn = "先手" if board.turn == shogi.BLACK else "後手"
    future = []
    if candidate:
        future.append(candidate)
    future.extend(actual or [])
    facts = line_facts(past, future)
    names = []
    previous = None
    for fact in facts:
        kif = commentary.sequence_kif(
            {"kif": fact["kif"], "to": fact.get("to")},
            {"to": previous.get("to")} if previous else None,
        )
        names.append(commentary.marked(side_key(fact["side"]), kif))
        previous = fact
    if not candidate:
        return (
            "分岐の局面。手番は%s。\n"
            "まだ指していない。\n"
            "道具の手順は、この局面を起点にする。空の手順がこの局面。"
            % turn
        )
    yours = names[0] if names else "なし"
    rest = "、".join(names[1:]) if len(names) > 1 else "なし"
    return (
        "分岐の局面。手番は%s。\n"
        "指された手は%s。\n"
        "そのあと実際に進んだ手は%s。これは実戦の一本で、続きの候補ではない。\n"
        "道具の手順は、この局面を起点にする。空の手順がこの局面。"
        % (turn, yours, rest)
    )


def fork_opening(query, limits, others=None):
    past = list(query.get("past") or [])
    body = study_brief(past, query.get("candidate") or "", query.get("actual") or "")
    listed = "、".join(item for item in (others or []) if item) or "なし"
    reads = [item for item in (query.get("reads") or []) if item]
    read_block = ""
    if reads:
        read_block = (
            "機械の読みは渡してある。ここに書いた手順を、同じ手数で read し直さなくていい。\n"
            "この点数は判断用で、解説の本文には書かない。\n"
            + "\n".join(reads)
            + "\n"
        )
    side_now = "sente"
    board = shogi.Board()
    for usi in past:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            break
        board.push(move)
        side_now = side_name(board.turn)
    opponent = side_now != PLAYER
    eye = eye_sentence() + "\n"
    if opponent:
        eye += "今の手番は相手である。候補は相手の手である。相手が得をする順は、プレイヤーの損として書く。\n"
    if query.get("forecast"):
        head = (
            "頼まれ方: 比較\n"
            "まだ指していない。この局面の候補を、点数の高い順に一手ずつ書く。手と手のあいだは改行する。\n"
            "どちらが上かを言うだけの文は書かない。順に並べることで優劣を示す。\n"
            "各手では、盤上で何が起きるかを書く。\n"
            "受けの分かれが渡されたときは、その本線の段落の中に書く。独立した候補にしない。\n"
            "主題にしてよいのは、下に挙げる候補手だけ。\n"
            "読み筋の途中に出てくるだけの手を主題にしない。\n"
            "一つの手順をなぞらない。\n"
            + eye
        )
    else:
        head = (
            "頼まれ方: 比較\n"
            "この分岐の候補を、点数の高い順に一手ずつ書く。指された手も、その順位の位置に置く。手と手のあいだは改行する。\n"
            "どちらが上かを言うだけの文は書かない。順に並べることで優劣を示す。\n"
            "あなたの手がなぜ悪いのか、または悪くないのかは、その手の段落に書く。\n"
            "受けの分かれが渡されたときは、その本線の段落の中に書く。独立した候補にしない。\n"
            "主題にしてよいのは、指された手と、下に挙げる他の候補手だけ。\n"
            "指されていない手や、読み筋の途中に出てくるだけの手を主題にしない。\n"
            "一つの手順をなぞらない。\n"
            + eye
        )
    return head + body + "\n" + read_block + ("他の候補手は%s。\n" % listed) + limit_sentence(limits)


def fork_follow(title):
    return (
        "次は「%s」だけを書く。分岐同士の比較は書かない。"
        "この手に着目して、今ある事実で、比較より詳しく書く。"
    ) % title


def position_brief(usis, limits):
    board = shogi.Board()
    names = []
    for usi in usis:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            break
        names.append(commentary.marked(side_name(board.turn), face(kif_on(board, move))))
        board.push(move)
    played = "、".join(names) if names else "まだ指していない"
    turn = "先手" if board.turn == shogi.BLACK else "後手"
    return (
        "頼まれ方: 局面\n"
        "最後の手と今の局面について、どっちがなぜいいかを書く。手順はなぞらない。\n"
        "%s\n"
        "開始局面から%s。今の手番は%s。\n"
        "道具の起点は開始局面。空の look が開始局面。指した手を後ろに並べると、その局面。\n%s"
    ) % (eye_sentence(), played, turn, limit_sentence(limits))


def public_turns(items):
    turns = []
    for item in items or []:
        role = item.get("role")
        text = item.get("text") or ""
        if role in ("user", "model") and text:
            turns.append({"role": role, "text": text})
    return turns


def store_note(token, usis, text):
    if token != STUDY_GEN or not LLM or not text:
        return False
    key = tuple(usis)
    if NOTE.get("key") != key:
        NOTE["chat"] = []
    NOTE["key"] = key
    NOTE["text"] = text
    bump()
    return True


def store_branch_text(token, key, text):
    if token != STUDY_GEN or not LLM or DEPARTURE is None or not text:
        return False
    DEPARTURE.setdefault("texts", {})[key] = text
    bump()
    return True


def release_reading(token):
    """この生成がまだ現役なら、読み込み表示を下ろす。"""
    global READING, FOCUS
    if token != STUDY_GEN:
        return
    READING = False
    FOCUS = None
    bump()


def watch_study(token, seconds):
    """生成スレッドが戻らなくても、読み込みを残さない。"""
    import time

    global STUDY_GEN, READING, FOCUS
    time.sleep(seconds)
    with LOCK:
        if token != STUDY_GEN or not READING:
            return
        STUDY_GEN += 1
        usis = tuple(item["usi"] for item in HISTORY)
        if not (NOTE.get("key") == usis and NOTE.get("text")):
            NOTE["key"] = usis
            NOTE["text"] = commentary.OFFLINE
        if DEPARTURE is not None and DEPARTURE_KEY == usis:
            DEPARTURE.setdefault("texts", {})["live"] = commentary.OFFLINE
        READING = False
        FOCUS = None
        bump()


def fill_position(token, usis, limits):
    text = None
    stopped = lambda: token != STUDY_GEN or not LLM
    try:
        text = commentary.investigate(
            attach_depth(position_brief(usis, limits), list(usis), limits, stopped),
            study_dispatch([], limits),
            stopped,
            limits,
            nudge=False,
        )
    except Exception as exc:
        print("llm text failed: %s" % exc, flush=True)
        text = commentary.offline_text(exc)
    try:
        with LOCK:
            if token != STUDY_GEN or not LLM:
                return
            if text:
                store_note(token, usis, text)
            release_reading(token)
    finally:
        commentary.release_bridge()


def fill_fork(token, query, jobs, limits):
    def on_text(key, text):
        with LOCK:
            store_branch_text(token, key, text)

    stopped = lambda: token != STUDY_GEN or not LLM
    try:
        commentary.investigate_views(
            attach_depth(
                fork_opening(
                    query,
                    limits,
                    [title for key, title in jobs if key != "yours"],
                ),
                list(query.get("past") or []),
                limits,
                stopped,
            ),
            [(key, fork_follow(title)) for key, title in jobs],
            study_dispatch(list(query.get("past") or []), limits),
            stopped,
            limits,
            on_text,
        )
    except Exception as exc:
        print("llm text failed: %s" % exc, flush=True)
        with LOCK:
            store_branch_text(token, "live", commentary.offline_text(exc))
    try:
        with LOCK:
            if token != STUDY_GEN:
                return
            release_reading(token)
    finally:
        commentary.release_bridge()


def commentary_out():
    """今の局面に、出ている解説か、作りかけがある。"""
    if not LLM:
        return False
    if READING:
        return True
    usis = tuple(line_at(STUDY_PLY))
    if NOTE.get("key") == usis and NOTE.get("text"):
        return True
    texts = (DEPARTURE or {}).get("texts") or {}
    return showing_departure() and any(texts.values())


def line_at(ply):
    """見た手数までの指し手。ply が無ければ、いまの局面。"""
    usis = [item["usi"] for item in HISTORY]
    if ply is None:
        return usis
    try:
        ply = int(ply)
    except (TypeError, ValueError):
        return usis
    if ply < 0 or ply > len(usis):
        return usis
    return usis[:ply]


def begin_study(force=False, ply="keep"):
    """オンのあいだ、今の局面の解説を作る。定跡の中でも、外れたあとでも。"""
    global READING, STUDY_GEN, FOCUS, ASK_GEN, ASKING, STUDY_PLY
    if ply != "keep":
        STUDY_PLY = ply
    STUDY_GEN += 1
    ASK_GEN += 1
    ASKING = ""
    token = STUDY_GEN
    usis = line_at(None if STUDY_PLY is None else STUDY_PLY)
    query = None
    jobs = []
    ready = False
    if STUDY_PLY is None and showing_departure() and DEPARTURE.get("query"):
        query = fork_query()
        for item in DEPARTURE.get("branches") or []:
            jobs.append((item["id"], str(item.get("title") or "").replace("\n", "")))
        texts = DEPARTURE.get("texts") or {}
        keys = ["live"] + [key for key, _title in jobs]
        ready = all(texts.get(key) and not commentary.is_offline(texts.get(key)) for key in keys)
        if force:
            DEPARTURE["texts"] = {}
            DEPARTURE["chats"] = {}
    else:
        ready = bool(
            NOTE.get("key") == tuple(usis) and NOTE.get("text") and not commentary.is_offline(NOTE.get("text"))
        )
        if force:
            NOTE["key"] = ()
            NOTE["text"] = ""
            NOTE["chat"] = []
    if ready and not force:
        READING = False
        FOCUS = None
        bump()
        return False
    READING = True
    FOCUS = None
    limits = depth_limits()
    bump()
    threading.Thread(
        target=watch_study,
        args=(token, 300 + limits["calls"] * 150),
        daemon=True,
    ).start()
    if query:
        threading.Thread(target=fill_fork, args=(token, query, jobs, limits), daemon=True).start()
    else:
        threading.Thread(target=fill_position, args=(token, list(usis), limits), daemon=True).start()
    return True


def fork_query():
    raw = (DEPARTURE or {}).get("query") or {}
    return {
        "past": list(raw.get("past") or []),
        "candidate": raw.get("candidate") or "",
        "actual": list(raw.get("actual") or []),
        "forecast": bool(raw.get("forecast")),
        "reads": list(raw.get("reads") or []),
    }


def showing_departure():
    """定跡外れの停止か、指す前の分岐予想。"""
    if BUSY or DEPARTURE is None or DEPARTURE_KEY != tuple(item["usi"] for item in HISTORY):
        return False
    if DEPARTURE.get("forecast"):
        return True
    return active_stop(LOG) is not None


def departure_open():
    return showing_departure() and bool(DEPARTURE.get("query"))


def ask_job(view, question, ply=None):
    """質問を会話へ足し、解説と同じ土台を返す。無ければ None。"""
    limits = depth_limits()
    if view in ("live", "ply"):
        usis = line_at(ply if view == "ply" else None)
        key = tuple(usis)
        if NOTE.get("key") != key:
            NOTE["key"] = key
            NOTE["text"] = ""
            NOTE["chat"] = []
        essay = NOTE.get("text") or ""
        chat = NOTE.setdefault("chat", [])
        chat.append({"role": "user", "text": question})
        base = position_brief(usis, limits)
        if not essay:
            base += "まだ解説本文はない。送られた質問に、この局面の事実で答える。新しい比較は書かない。\n"
        return {
            "chat": chat,
            "essay": essay,
            "base": base,
            "past": [],
            "depth": list(usis),
            "limits": limits,
        }
    if departure_open():
        query = fork_query()
        jobs = [
            (item["id"], str(item.get("title") or "").replace("\n", ""))
            for item in DEPARTURE.get("branches") or []
        ]
        texts = DEPARTURE.get("texts") or {}
        if view == "base":
            essay = texts.get("live") or ""
            key = "live"
        else:
            essay = texts.get(view) or ""
            key = view
            if not any(item_id == view for item_id, _title in jobs):
                return None
        chat = DEPARTURE.setdefault("chats", {}).setdefault(key, [])
        chat.append({"role": "user", "text": question})
        base = fork_opening(query, limits, [title for item_id, title in jobs if item_id != "yours"])
        if not essay:
            base += "まだ解説本文はない。送られた質問に、この分岐の事実で答える。新しい比較は書かない。\n"
        if view != "base":
            title = next((title for item_id, title in jobs if item_id == view), view)
            base += "\n今の質問は「%s」の解説についてである。\n" % title
        past = list(query.get("past") or [])
        return {"chat": chat, "essay": essay, "base": base, "past": past, "depth": past, "limits": limits}
    return None


def run_ask(token, job):
    global ASKING
    stopped = lambda: token != ASK_GEN
    situation = attach_depth(job["base"], job["depth"], job["limits"], stopped)

    def opening():
        return commentary.question_brief(situation(), job["essay"], job["chat"])

    text = None
    try:
        text = commentary.investigate(
            opening,
            study_dispatch(job["past"], job["limits"]),
            stopped,
            job["limits"],
            nudge=False,
        )
    except Exception as exc:
        print("ask failed: %s" % exc, flush=True)
        text = commentary.offline_text(exc)
    try:
        with LOCK:
            if token != ASK_GEN:
                return
            if text:
                job["chat"].append({"role": "model", "text": text})
            ASKING = ""
            bump()
    finally:
        commentary.release_bridge()


def begin_ask(view, question, ply=None):
    """今の解説へ質問を足す。生成中や応手中は受けない。解説が無くても、事実を取ってから答える。"""
    global ASKING, ASK_GEN, LLM, STUDY_PLY
    if ASKING or READING or BUSY or STUDY.get("thinking"):
        return False
    question = str(question or "").strip()
    if not question:
        return False
    if len(question) > 4000:
        question = question[:4000]
    if view == "ply":
        STUDY_PLY = ply
    elif view == "live":
        STUDY_PLY = None
    job = ask_job(view, question, ply)
    if not job:
        return False
    LLM = True
    ASK_GEN += 1
    ASKING = view
    token = ASK_GEN
    bump()
    threading.Thread(target=run_ask, args=(token, job), daemon=True).start()
    return True


def start_llm_text(ply=None):
    """解説をオンにしたとき、今の局面から作り直す。エンジンの応手中は、応手が終わってから。"""
    if BUSY or STUDY.get("thinking"):
        return False
    return begin_study(True, ply)


def stop_llm():
    """動いている生成を打ち切り、画面の解説を機械文へ戻す。"""
    global LLM, READING, STUDY_GEN, FOCUS
    LLM = False
    STUDY_GEN += 1
    commentary.halt_study()
    cancel_arrows()
    ENGINE.stop_searches()
    READING = False
    FOCUS = None
    bump()
    schedule_arrows()


def write_branch_text(branch):
    """画面に出す一本の手順の機械文。解説本文はここでは作らない。"""
    steps = branch.get("steps") or []
    role = branch.get("role") or "other"
    branch["text_plain"] = commentary.plain_line(steps, role)
    branch["text"] = branch["text_plain"]
    return branch


def present_branch(item, texts=None):
    """表示は保存済みの文面だけ。ここで解説を作り直さない。"""
    shown = {key: item[key] for key in ("id", "title", "fork", "frames")}
    shown["steps"] = item.get("steps") or []
    got = (texts or {}).get(item["id"]) if LLM else ""
    shown["text"] = got or ""
    shown["plain"] = item.get("text_plain") or ""
    shown["fromModel"] = bool(got)
    chats = (DEPARTURE or {}).get("chats") or {} if LLM and DEPARTURE is not None else {}
    shown["chat"] = public_turns(chats.get(item["id"])) if got else []
    return shown


def lesson_of(branches, study=""):
    if study:
        return study
    book = next((item for item in branches if item["id"] == "book"), None)
    yours = next((item for item in branches if item["id"] == "yours"), None)
    parts = []
    if book:
        parts.append(book["text"])
    if yours:
        parts.append(yours["text"])
    if parts and all(commentary.is_offline(part) for part in parts):
        return parts[0]
    body = ""
    for part in parts:
        text = part or ""
        if body and text and not body.endswith("。"):
            body += "。"
        body += text
    return body


def mechanical_line(stored):
    """定跡の手順と、指した手の定型。予想で本筋が無いときは、各候補の定型を続ける。"""
    plain = []
    for item in stored:
        copy = dict(item)
        copy["text"] = item.get("text_plain") or ""
        plain.append(copy)
    text = lesson_of(plain)
    if text:
        return text
    body = ""
    for item in plain:
        part = item.get("text") or ""
        if body and part and not body.endswith("。"):
            body += "。"
        body += part
    return body


def lesson_now(stored, texts):
    if LLM and (texts or {}).get("live"):
        return texts["live"]
    return mechanical_line(stored)


def present_stop(packed):
    if not packed.get("branches"):
        return packed
    branches = [present_branch(item, {}) for item in packed["branches"]]
    shown = dict(packed)
    shown["branches"] = branches
    shown["lesson"] = ""
    shown["lessonFromModel"] = False
    shown["lessonPlain"] = mechanical_line(packed["branches"])
    return shown


def departure_public():
    if not showing_departure():
        return None
    stored = DEPARTURE.get("branches") or []
    texts = DEPARTURE.get("texts") or {} if LLM else {}
    branches = [present_branch(item, texts) for item in stored]
    return {
        "id": DEPARTURE["id"],
        "notice": DEPARTURE["notice"],
        "forecast": bool(DEPARTURE.get("forecast")),
        "lesson": texts.get("live") or "",
        "lessonFromModel": bool(texts.get("live")),
        "lessonPlain": mechanical_line(stored),
        "chat": public_turns((DEPARTURE.get("chats") or {}).get("live")) if texts.get("live") else [],
        "branches": branches,
    }


def branch_of(ident, past, future, fork, score, best_move, earlier, facts=None):
    if facts is None:
        facts = line_facts(past, future)
    if ident == "yours":
        role = "played"
        move = ""
        if facts:
            move = commentary.marked(side_key(facts[0]["side"]), facts[0]["kif"])
        title = "あなたの手\n%s" % move if move else "あなたの手"
    elif str(ident).startswith("read"):
        role = "read"
        title = commentary.marked(side_key(facts[0]["side"]), facts[0]["kif"]) if facts else ident
    else:
        role = "best" if ident == "book" else "other"
        title = commentary.marked(side_key(facts[0]["side"]), facts[0]["kif"]) if facts else ident
    steps = [
        {"side": side_key(fact["side"]), "kif": fact["kif"], "to": fact.get("to")}
        for fact in facts
    ]
    branch = {
        "id": ident,
        "title": title,
        "role": role,
        "steps": steps,
        "packet": line_packet(facts, role, best_move, score, earlier),
        "facts": facts,
        "fork": fork,
        "frames": play_frames(list(past) + list(future)),
    }
    return write_branch_text(branch)


def compare_lesson(branches):
    return lesson_of(branches)


def public_branch(item):
    return {key: item[key] for key in ("id", "title", "text", "fork", "frames")}


def last_book_ply(past):
    last = None
    board = shogi.Board()
    if BOOK.moves_for(board):
        last = 0
    for index, usi in enumerate(past, start=1):
        board.push(shogi.Move.from_usi(usi))
        if BOOK.moves_for(board):
            last = index
    return last


def root_score(past, first):
    if not ENGINE.ready:
        return None
    node = list(past) + [first]
    return sente_score_of(ENGINE.analyze(node), node)


def gather_stop(past, candidate, actual=None):
    """解説に必要な事実の集め方。文章は write_branch_text が別に作る。

    条件:
    - past: 考える局面までの USI
    - candidate: その局面で考える手
    - actual: その手のあと実際に進んだ USI。無ければ定跡とエンジンで先を読む
    定跡の候補、candidate の手順、本筋の手順を、定跡とエンジンから集める。
    """
    return stop_package(past, candidate, True, actual)


def read_line(branch):
    """分岐の手順と点数。解説本文には出さず、モデルの材料にする。"""
    names = []
    previous = None
    for step in branch.get("steps") or []:
        kif = commentary.sequence_kif(
            {"kif": step.get("kif"), "to": step.get("to")},
            {"to": previous.get("to")} if previous else None,
        )
        names.append(commentary.marked(step.get("side"), kif))
        previous = step
    packet = branch.get("packet") or {}
    number = packet.get("score")
    if packet.get("concept") == "詰み" and isinstance(number, int):
        point = score_words(("mate", number))
    elif isinstance(number, int):
        point = score_words(number)
    else:
        point = "まだ無い"
    title = str(branch.get("title") or "").replace("\n", "") or "候補"
    kind = "定跡を離れた読み" if branch.get("offbook") else "定跡の手順"
    line = "、".join(name for name in names if name) or "なし"
    return "%s。%s。%s。点数は%s。" % (title, kind, line, point)


def book_branches(alts, candidate):
    """分岐に出す定跡手。ファイルの評価値順で、最大4つ。"""
    if not alts:
        return []
    return [item for item in alts if item["usi"] != candidate][:4]


def eval_fill(past, chosen, need):
    """定跡で4つに足りない枠を、評価値の上位から足す。既に選んだ手は除く。"""
    if need <= 0 or not ENGINE.ready:
        return []
    count = min(8, len(chosen) + need)
    rows = ENGINE.analyze_many(list(past), count, movetime_ms=2000)
    filled = []
    seen = set(chosen)
    for row in rows:
        pv = list(row.get("pv") or [])
        if not pv or pv[0] in seen:
            continue
        filled.append(row)
        seen.add(pv[0])
        if len(filled) >= need:
            break
    return filled


def book_candidate_line(past, first, score_long):
    """定跡の続きが4手未満なら、評価値で先を足す。長い定跡はそのまま切る。"""
    future = book_forward(past, [first], 14)
    if len(future) < 4 and ENGINE.ready:
        extended, score = eval_extend(past, future, 14)
        return extended, score, True
    if score_long:
        return future_line(past, first, True)
    return clip_future(past, future, 4), None, False


def eval_candidate_line(past, pv, root_score):
    """評価値の候補。読み筋が4手未満なら、もう一度読んで続きを足す。"""
    future = list(pv)[:14]
    score = sente_score_of({"score": root_score}, list(past))
    if len(future) < 4 and ENGINE.ready:
        extended, later = eval_extend(past, future, 14)
        return extended, later if later is not None else score, True
    return future, score, True


def candidate_rows(past, alts, skip):
    """定跡の評価値順を先に、足りなければ評価値の読みで4つにする。"""
    picked = book_branches(alts, skip)
    rows = []
    for index, alt in enumerate(picked):
        future, score, offbook = book_candidate_line(past, alt["usi"], index == 0)
        rows.append(
            {
                "id": "book" if index == 0 else "alt%d" % (index + 1),
                "future": future,
                "score": score,
                "offbook": offbook,
            }
        )
    chosen = {item["usi"] for item in picked}
    if skip:
        chosen.add(skip)
    for index, row in enumerate(eval_fill(past, chosen, 4 - len(picked))):
        future, score, offbook = eval_candidate_line(past, row.get("pv") or [], row.get("score"))
        if not future:
            continue
        rows.append(
            {
                "id": "read%d" % (index + 1),
                "future": future,
                "score": score,
                "offbook": offbook,
            }
        )
    return rows


def stop_package(past, candidate, deep, actual=None):
    """候補は past の局面だけ。後ろの局面に、前の局面の手を候補として載せない。"""
    board = shogi.Board()
    for usi in past:
        board.push(shogi.Move.from_usi(usi))
    alts = annotate(board, ranked_moves(board))
    if not alts:
        return {"leave": False}
    side = side_name(board.turn)
    best_move = {"side": side, "kif": face(alts[0]["kif"])}
    yours_off = False
    if actual:
        yours_future = list(actual)
        yours_off = left_book(past, candidate)
        if deep and yours_off and ENGINE.ready:
            yours_future, yours_score = eval_extend(past, yours_future, 14)
        else:
            yours_score = root_score(past, candidate) if deep else None
            yours_off = False
    else:
        yours_future, yours_score, yours_off = future_line(past, candidate, deep)
    yours_facts = line_facts(past, yours_future)
    picked_rows = candidate_rows(list(past), alts, candidate) if deep else [
        {
            "id": "book" if index == 0 else "alt%d" % (index + 1),
            "future": future,
            "score": score,
            "offbook": offbook,
        }
        for index, alt in enumerate(book_branches(alts, candidate))
        for future, score, offbook in [future_line(list(past), alt["usi"], False)]
    ]
    book_facts = []
    for item in picked_rows:
        facts = line_facts(past, item["future"])
        item["facts"] = facts
        if item["id"] == "book":
            book_facts = facts
    main_facts = book_facts
    yours_concept = commentary.concept_of(yours_facts, yours_facts[0]["side"]) if yours_facts else None
    main_concept = commentary.concept_of(main_facts, main_facts[0]["side"]) if main_facts else None
    earlier = bool(
        yours_concept
        and yours_concept == main_concept
        and not str(yours_concept).startswith("駒損")
    )
    yours = branch_of("yours", past, yours_future, len(past), yours_score, best_move, earlier, yours_facts)
    yours["offbook"] = yours_off
    branches = [yours]
    for item in picked_rows:
        branch = branch_of(
            item["id"],
            past,
            item["future"],
            len(past),
            item["score"],
            best_move,
            False,
            item["facts"],
        )
        branch["offbook"] = item["offbook"]
        branches.append(branch)
    return {
        "leave": True,
        "gate": gate_sentence(alts, side),
        "needExplain": not deep,
        "marks": marks_of(board),
        "open": None,
        "lesson": compare_lesson(branches),
        "branches": branches,
        "reads": [read_line(item) for item in branches],
    }


def departure_view(history):
    """この手順の分岐。途中の世代では呼ばれても、公開は resolve が世代を見てから行う。"""
    try:
        index = latest_departure(history, PLAYER)
        if index is None:
            return None
        past = [item["usi"] for item in history[:index]]
        played = [item["usi"] for item in history[index:]]
        packed = stop_package(past, history[index]["usi"], True, played)
    except Exception as exc:
        print("departure failed: %s" % exc)
        return None
    if not packed.get("leave"):
        return None
    query = {
        "past": list(past),
        "candidate": history[index]["usi"],
        "actual": list(played),
        "reads": packed.get("reads") or [],
    }
    return {
        "id": position_id(past),
        "notice": packed["gate"],
        "query": query,
        "study": "",
        "texts": {},
        "branches": packed["branches"],
    }


def forecast_package(past):
    """指す前の分岐。あなたの手は作らない。定跡を先に、足りない枠は評価値で埋める。"""
    board = shogi.Board()
    for usi in past:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return {"leave": False}
        board.push(move)
    alts = annotate(board, ranked_moves(board))
    side = side_name(board.turn)
    best_move = {"side": side, "kif": face(alts[0]["kif"])} if alts else None
    branches = []
    for item in candidate_rows(list(past), alts, ""):
        facts = line_facts(past, item["future"])
        if not facts:
            continue
        branch = branch_of(
            item["id"],
            past,
            item["future"],
            len(past),
            item["score"],
            best_move,
            False,
            facts,
        )
        branch["offbook"] = item["offbook"]
        branches.append(branch)
    gate = gate_sentence(alts, side) if alts else "定跡の手はありません。"
    if not branches:
        return {"leave": False}
    return {
        "leave": True,
        "forecast": True,
        "gate": gate,
        "branches": branches,
        "reads": [read_line(item) for item in branches],
    }


def restore_saved_departure():
    global DEPARTURE, DEPARTURE_KEY, SAVED_DEPARTURE, SAVED_KEY
    key = tuple(item["usi"] for item in HISTORY)
    if SAVED_DEPARTURE is not None and SAVED_KEY == key:
        DEPARTURE = SAVED_DEPARTURE
        DEPARTURE_KEY = SAVED_KEY
    elif DEPARTURE is not None and DEPARTURE.get("forecast"):
        DEPARTURE = None
        DEPARTURE_KEY = None
    SAVED_DEPARTURE = None
    SAVED_KEY = None


def begin_forecast(ply=None):
    """自分の手番の分岐を、指さずに出す。過去の手番でも同じ。"""
    global BUSY, FORECAST_GEN, FORECASTING, SAVED_DEPARTURE, SAVED_KEY
    if BUSY or STUDY.get("thinking"):
        return False
    line = [item["usi"] for item in HISTORY]
    if ply is None or ply == "":
        ply = len(line)
    else:
        try:
            ply = int(ply)
        except (TypeError, ValueError):
            return False
    if ply < 0 or ply > len(line):
        return False
    board = shogi.Board()
    for usi in line[:ply]:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            return False
        board.push(move)
    if not mover_allowed(side_name(board.turn)) or not any(True for _move in board.legal_moves):
        return False
    if DEPARTURE is not None and not DEPARTURE.get("forecast"):
        SAVED_DEPARTURE = DEPARTURE
        SAVED_KEY = DEPARTURE_KEY
    FORECAST_GEN += 1
    token = FORECAST_GEN
    generation = REPLY_GEN
    BUSY = True
    FORECASTING = True
    bump()
    threading.Thread(
        target=run_forecast,
        args=(token, generation, line[:ply], tuple(line)),
        daemon=True,
    ).start()
    return True


def clear_forecast():
    """予想だけを下ろす。定跡外れの分岐が残っていれば戻す。"""
    global FORECAST_GEN, FORECASTING
    if BUSY:
        return False
    FORECAST_GEN += 1
    FORECASTING = False
    restore_saved_departure()
    bump()
    return True


def run_forecast(token, generation, past, key):
    global BUSY, FORECASTING, DEPARTURE, DEPARTURE_KEY
    packed = None
    try:
        packed = forecast_package(past)
    except Exception as exc:
        print("forecast failed: %s" % exc, flush=True)
    with LOCK:
        if token != FORECAST_GEN or generation != REPLY_GEN:
            return
        BUSY = False
        FORECASTING = False
        if packed and packed.get("leave") and key == tuple(item["usi"] for item in HISTORY):
            DEPARTURE = {
                "id": position_id(list(past)),
                "notice": packed["gate"],
                "forecast": True,
                "ply": len(past),
                "query": {
                    "past": list(past),
                    "candidate": "",
                    "actual": [],
                    "forecast": True,
                    "reads": packed.get("reads") or [],
                },
                "study": "",
                "texts": {},
                "branches": packed["branches"],
            }
            DEPARTURE_KEY = key
        else:
            restore_saved_departure()
        bump()


def preview_move(usi):
    move = shogi.Move.from_usi(usi)
    if move not in BOARD.legal_moves:
        raise ValueError("illegal")
    moves = ranked_moves(BOARD)
    if usi in main_usis(moves):
        return {"leave": False}
    return present_stop(stop_package([item["usi"] for item in HISTORY], usi, False))


def explain_move(past, candidate):
    return present_stop(stop_package(past, candidate, True))


def book_usis(board, plies):
    current = shogi.Board(board.sfen())
    found = []
    for _ in range(plies):
        chosen = BOOK.best(ranked_moves(current))
        if not chosen:
            break
        found.append(chosen["usi"])
        current.push(shogi.Move.from_usi(chosen["usi"]))
    return found


def mark_of(usi):
    move = shogi.Move.from_usi(usi)
    target = SQUARE_NAMES[move.to_square]
    if move.drop_piece_type:
        return {"from": None, "to": target}
    return {"from": SQUARE_NAMES[move.from_square], "to": target}


def begin_line(usi):
    move = shogi.Move.from_usi(usi)
    if move not in BOARD.legal_moves:
        raise ValueError("illegal")
    return [item["usi"] for item in HISTORY], usi, kif_on(BOARD, move)


def finish_line(past, usi, kif, info):
    board = shogi.Board()
    for item in past:
        board.push(shogi.Move.from_usi(item))
    board.push(shogi.Move.from_usi(usi))
    future = [usi]
    if info:
        text = "%sは定跡にありません。%s" % (kif, eval_text(info, board))
        pv = list(info.get("pv") or [])
        best = info.get("best")
        if best and (not pv or pv[0] != best):
            pv = [best] + [item for item in pv if item != best]
        current = shogi.Board(board.sfen())
        for item in pv[:6]:
            move = shogi.Move.from_usi(item)
            if move not in current.legal_moves:
                break
            future.append(item)
            current.push(move)
    else:
        text = "%sは定跡にありません。評価値はまだ出ていません。" % kif
    return {
        "usi": usi,
        "text": text,
        "gate": "定跡の手は青いマスです。%s続けますか" % text,
        "fork": len(past),
        "frames": play_frames(past + future),
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        if args and str(args[0]).startswith("GET /api/state"):
            return
        print("%s %s" % (self.address_string(), fmt % args))

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/state":
            self._state_wait()
            return
        if path == "/api/models":
            note_client()
            self.send_json(commentary.catalog_public())
            return
        note_client()
        if path == "/":
            path = "/index.html"
        file_path = (STATIC / path.lstrip("/")).resolve()
        if not str(file_path).startswith(str(STATIC.resolve())) or not file_path.is_file():
            self.send_error(404)
            return
        data = file_path.read_bytes()
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
        }.get(file_path.suffix, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/bye":
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length:
                self.rfile.read(length)
            note_leave(query_map(self.path).get("page", ""))
            self.send_empty(204)
            return
        note_client()
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except json.JSONDecodeError:
            self.send_json({"error": "jsonが読めません"}, 400)
            return
        try:
            if path == "/api/engine":
                begin_engine()
                self.send_json(state())
                return
            if path == "/api/explain":
                usi = str(payload.get("usi", "")).strip()
                if not usi:
                    raise ValueError("no-usi")
                with LOCK:
                    past, usi, kif = begin_line(usi)
                self.send_json(explain_move(past, usi))
                return
            if path == "/api/preview":
                usi = str(payload.get("usi", "")).strip()
                if not usi:
                    raise ValueError("no-usi")
                with LOCK:
                    if outcome()["over"]:
                        raise ValueError("over")
                    move = shogi.Move.from_usi(usi)
                    if move not in BOARD.legal_moves:
                        raise ValueError("illegal")
                    past = [item["usi"] for item in HISTORY]
                    moves = ranked_moves(BOARD)
                if usi in main_usis(moves):
                    self.send_json({"leave": False})
                    return
                self.send_json(present_stop(stop_package(past, usi, False)))
                return
            if path == "/api/line":
                usi = str(payload.get("usi", "")).strip()
                if not usi:
                    raise ValueError("no-usi")
                with LOCK:
                    past, usi, kif = begin_line(usi)
                info = ENGINE.analyze(past + [usi]) if ENGINE.ready else None
                self.send_json(finish_line(past, usi, kif, info))
                return
            if path == "/api/agent":
                commentary.set_choice(payload.get("id"), payload.get("effort"))
                with LOCK:
                    bump()
                    body = state()
                self.send_json(body)
                return
            with LOCK:
                if path == "/api/ask":
                    begin_ask(
                        str(payload.get("view") or ""),
                        payload.get("text") or "",
                        payload.get("ply"),
                    )
                    self.send_json(state())
                    return
                if path == "/api/forecast":
                    if payload.get("clear"):
                        clear_forecast()
                    else:
                        begin_forecast(payload.get("ply"))
                    self.send_json(state())
                    return
                if path == "/api/llm":
                    global LLM
                    if bool(payload.get("on", True)):
                        LLM = True
                        if not start_llm_text(payload.get("ply")):
                            bump()
                    else:
                        stop_llm()
                    self.send_json(state())
                    return
                if path == "/api/view":
                    global BOOK_LIMIT, BOOK_ALWAYS, REPLY_MANUAL, STRENGTH
                    if payload.get("bookLimit") is not None:
                        try:
                            BOOK_LIMIT = min(5, max(1, int(payload.get("bookLimit"))))
                        except (TypeError, ValueError):
                            pass
                    if isinstance(payload.get("bookAlways"), bool):
                        BOOK_ALWAYS = payload.get("bookAlways")
                    if isinstance(payload.get("replyManual"), bool):
                        REPLY_MANUAL = payload.get("replyManual")
                    if payload.get("strength") in STRENGTH_LEVELS:
                        STRENGTH = payload.get("strength")
                    bump()
                    self.send_json(state())
                    return
                if path == "/api/depth":
                    global DEPTH
                    previous = DEPTH
                    try:
                        DEPTH = min(5, max(1, int(payload.get("value", DEPTH))))
                    except (TypeError, ValueError):
                        DEPTH = 2
                    if (
                        DEPTH > previous
                        and commentary_out()
                        and not BUSY
                        and not STUDY.get("thinking")
                    ):
                        begin_study(True)
                    else:
                        bump()
                    self.send_json(state())
                    return
                if path == "/api/play":
                    usi = str(payload.get("usi", "")).strip()
                    if not usi or payload.get("ply") is None:
                        raise ValueError("no-usi")
                    raw_line = payload.get("line")
                    prefix = raw_line if isinstance(raw_line, list) else None
                    do_play_at(payload.get("ply"), usi, prefix)
                    body = state()
                elif path == "/api/move":
                    usi = str(payload.get("usi", "")).strip()
                    if not usi:
                        raise ValueError("no-usi")
                    do_move(usi)
                    body = state()
                elif path == "/api/undo":
                    do_undo()
                    body = state()
                elif path == "/api/new":
                    do_new(str(payload.get("side", "sente")))
                    body = state()
                elif path == "/api/shelf":
                    do_load(str(payload.get("id", "")), bool(payload.get("keep")))
                    body = state()
                elif path == "/api/drop-save":
                    do_drop_save(str(payload.get("id", "")))
                    body = state()
                else:
                    self.send_error(404)
                    return
            self.send_json(body)
        except ValueError as exc:
            code = {
                "illegal": "その手は指せません",
                "over": "対局は終わっています",
                "empty": "戻せる手がありません",
                "thinking": "応手を読んでいます",
                "turn": "いまはあなたの番ではありません",
                "no-usi": "手が指定されていません",
                "missing": "その保存盤面はありません",
                "pending": "モデル一覧をまだ取得しています",
                "model": "そのモデルは選べません",
            }.get(str(exc), "その操作はできません")
            self.send_json({"error": code}, 400)

    def send_empty(self, status=204):
        try:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, TimeoutError):
            pass

    def send_json(self, body, status=200):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, TimeoutError):
            pass

    def _state_wait(self):
        query = query_map(self.path)
        page = clean_page(query.get("page", ""))
        touch_page(page)
        client_rev = None
        if "rev" in query:
            try:
                client_rev = int(query["rev"])
            except ValueError:
                client_rev = None
        if client_rev is None:
            self.send_json(state())
            return
        status = wait_revision(client_rev, page, WAIT_SECS)
        if status in ("leave", "stop", "replaced"):
            self.send_empty(204)
            return
        if status == "timeout":
            with LOCK:
                changed = client_rev != REV
            if not changed:
                self.send_empty(204)
                return
        self.send_json(state())


def note_client():
    global LAST_SEEN
    with STATE_COND:
        LAST_SEEN = time.time()


def note_leave(page=""):
    """その画面の待ちだけを外す。ほかの画面が待っていればサーバーは残す。"""
    global LAST_SEEN
    page = clean_page(page)
    now = time.time()
    with STATE_COND:
        DROPPED.add(page)
        SEEN.pop(page, None)
        live_hold = any(count > 0 and key not in DROPPED for key, count in HOLDS.items())
        live_seen = any(now - seen < IDLE_SECS for seen in SEEN.values())
        STATE_COND.notify_all()
        if not live_hold and not live_seen:
            LAST_SEEN = now - (IDLE_SECS - LEAVE_SECS)


def cleanup():
    """エンジンと解説のプロセスを止める。"""
    try:
        commentary.halt_study()
    except Exception:
        pass
    try:
        commentary.close_bridge()
    except Exception:
        pass
    try:
        ENGINE.stop_searches()
    except Exception:
        pass
    try:
        ENGINE.close()
    except Exception:
        pass


def shutdown_server():
    global STOPPING
    if STOPPING:
        return
    STOPPING = True
    with STATE_COND:
        STATE_COND.notify_all()
    print("client left, stopping", flush=True)
    cleanup()
    if HTTPD is not None:
        HTTPD.shutdown()


def watch_clients():
    while not STOPPING:
        time.sleep(1)
        if idle_expired():
            shutdown_server()
            return


def boot():
    try:
        ENGINE.start()
    except Exception as exc:
        print("engine failed: %s" % exc)
    with LOCK:
        kick(notify=False)


class BoardServer(ThreadingHTTPServer):
    """同じポートの二重起動を受け付けない。再利用を許すと Windows では排他と衝突して起動できない。"""

    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main():
    global BUSY, READING, HTTPD
    load()
    try:
        server = BoardServer((HOST, PORT), Handler)
    except OSError:
        print("board already open http://%s:%s/" % (HOST, PORT), flush=True)
        return
    HTTPD = server
    BUSY = True
    READING = True
    threading.Thread(target=commentary.load_catalog, daemon=True).start()
    threading.Thread(target=boot, daemon=True).start()
    threading.Thread(target=watch_clients, daemon=True).start()
    print("board http://%s:%s/" % (HOST, PORT), flush=True)
    try:
        server.serve_forever()
    finally:
        cleanup()
        server.server_close()


if __name__ == "__main__":
    main()
