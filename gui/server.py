# 対局サーバー。局面はここだけが持つ。
# ブラウザと、この会話からの操作は同じAPIを使う。
#
#   GET  /api/state
#   POST /api/move   {"usi": "7g7f"}
#   POST /api/undo
#   POST /api/new

import json
import random
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import shogi
from shogi.KIF import Exporter
from shogi.Move import SQUARE_NAMES
from shogi.Piece import PIECE_JAPANESE_SYMBOLS, PIECE_SYMBOLS

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
SESSION = ROOT / "session.json"
HOST = "127.0.0.1"
PORT = 8765

HAND_ORDER = [
    shogi.ROOK,
    shogi.BISHOP,
    shogi.GOLD,
    shogi.SILVER,
    shogi.KNIGHT,
    shogi.LANCE,
    shogi.PAWN,
]

LOCK = threading.Lock()
BOARD = shogi.Board()
HISTORY = []
REV = 1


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


def legal_payload():
    moves = []
    for move in BOARD.legal_moves:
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


def outcome():
    if BOARD.is_checkmate():
        winner = "gote" if BOARD.turn == shogi.BLACK else "sente"
        return {"over": True, "kind": "checkmate", "winner": winner}
    if BOARD.is_fourfold_repetition():
        return {"over": True, "kind": "repetition", "winner": None}
    if not any(True for _ in BOARD.legal_moves):
        loser = side_name(BOARD.turn)
        winner = "gote" if loser == "sente" else "sente"
        return {"over": True, "kind": "no-move", "winner": winner}
    return {"over": False, "kind": None, "winner": None}


def state():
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
    return {
        "rev": REV,
        "sfen": BOARD.sfen(),
        "side": side_name(BOARD.turn),
        "inCheck": BOARD.is_check(),
        "result": result,
        "lastUsi": last,
        "moves": list(HISTORY),
        "hands": {"sente": hand_payload(shogi.BLACK), "gote": hand_payload(shogi.WHITE)},
        "rows": rows,
        "legal": [] if result["over"] else legal_payload(),
    }


def save():
    SESSION.write_text(
        json.dumps(
            {
                "moves": [
                    {"usi": item["usi"], "via": item.get("via", "player")}
                    for item in HISTORY
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def load():
    global BOARD, HISTORY, REV
    BOARD = shogi.Board()
    HISTORY = []
    REV = 1
    if not SESSION.exists():
        return
    try:
        saved = json.loads(SESSION.read_text(encoding="utf-8"))
        for item in saved.get("moves", []):
            if isinstance(item, str):
                apply_move(item, "player")
            else:
                apply_move(item["usi"], item.get("via", "player"))
    except (OSError, json.JSONDecodeError, ValueError, KeyError):
        BOARD = shogi.Board()
        HISTORY = []
        REV = 1


def bump():
    global REV
    REV += 1
    save()


def kif_of(move):
    text = Exporter.kif_move_from(move.usi(), BOARD)
    if move.promotion or move.drop_piece_type or "不成" in text:
        return text
    can_promote = any(
        other.from_square == move.from_square
        and other.to_square == move.to_square
        and other.promotion
        for other in BOARD.legal_moves
    )
    if not can_promote:
        return text
    head, sep, tail = text.partition("(")
    if not sep:
        return text + "不成"
    return head + "不成" + sep + tail


def apply_move(usi, via):
    move = shogi.Move.from_usi(usi)
    if move not in BOARD.legal_moves:
        raise ValueError("illegal")
    mover = BOARD.turn
    kif = kif_of(move)
    BOARD.push(move)
    HISTORY.append(
        {"usi": move.usi(), "kif": kif, "side": side_name(mover), "via": via}
    )


def do_move(usi):
    if outcome()["over"]:
        raise ValueError("over")
    apply_move(usi, "player")
    if BOARD.turn == shogi.WHITE and not outcome()["over"]:
        reply = random.choice(list(BOARD.legal_moves))
        apply_move(reply.usi(), "random")
    bump()


def do_undo():
    if not HISTORY:
        raise ValueError("empty")
    last = HISTORY[-1]
    BOARD.pop()
    HISTORY.pop()
    if last.get("via") == "random" and HISTORY:
        BOARD.pop()
        HISTORY.pop()
    bump()


def do_new():
    global BOARD, HISTORY
    BOARD = shogi.Board()
    HISTORY = []
    bump()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print("%s %s" % (self.address_string(), fmt % args))

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/state":
            with LOCK:
                body = state()
            self.send_json(body)
            return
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
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except json.JSONDecodeError:
            self.send_json({"error": "jsonが読めません"}, 400)
            return
        try:
            with LOCK:
                if path == "/api/move":
                    usi = str(payload.get("usi", "")).strip()
                    if not usi:
                        raise ValueError("no-usi")
                    do_move(usi)
                elif path == "/api/undo":
                    do_undo()
                elif path == "/api/new":
                    do_new()
                else:
                    self.send_error(404)
                    return
                body = state()
            self.send_json(body)
        except ValueError as exc:
            code = {
                "illegal": "その手は指せません",
                "over": "対局は終わっています",
                "empty": "戻せる手がありません",
                "no-usi": "手が指定されていません",
            }.get(str(exc), "その操作はできません")
            self.send_json({"error": code}, 400)

    def send_json(self, body, status=200):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def main():
    load()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print("board http://%s:%s/" % (HOST, PORT))
    server.serve_forever()


if __name__ == "__main__":
    main()
