# 定跡ファイルの評価値は残す。順位は、初めてその局面を比べたやねうら王の評価を使う。
# ペタブックだけ先手番・手数0に正規化してある。後手番は盤を回して引き、手を戻す。
# 出典名は、ファイルに書いてある評価値、次に深さが大きい方を先頭にする。出現回数は使わない。

import threading
from pathlib import Path

import shogi
from shogi.Move import SQUARE_NAMES

ROOT = Path(__file__).resolve().parent.parent
# 実ファイルは同梱しない。入手先と、下のパスへの置き場所は README の「自分で入手するもの」。
# ペタブックは先手番・手数0に正規化してある。ほかは手番と手数をそのまま入れている。
# 同じ手は、先に並んだ定跡を、評価値と深さが同じときの優先にする。
BOOKS = [
    (ROOT / "books" / "yaneura-petabook-20250505c" / "user_book1.db", True, "ペタ"),
    (ROOT / "books" / "yaneura-standard-2017" / "standard_book.db", False, "標準"),
    (ROOT / "books" / "yaneura-book1-2016" / "yaneura_book1.db", False, "大定跡"),
    (ROOT / "books" / "yaneura-book3-2016" / "yaneura_book3.db", False, "真定跡"),
    (ROOT / "books" / "gikou2-2017" / "gikou_opening.db", False, "技巧"),
    (ROOT / "books" / "gikou2-2017" / "戦型別" / "00_全戦型.db", False, "全戦型"),
    (ROOT / "books" / "gikou2-2017" / "戦型別" / "01_矢倉.db", False, "矢倉"),
    (ROOT / "books" / "gikou2-2017" / "戦型別" / "02_相掛かり.db", False, "相掛"),
    (ROOT / "books" / "gikou2-2017" / "戦型別" / "03_横歩取り.db", False, "横歩"),
    (ROOT / "books" / "gikou2-2017" / "戦型別" / "04_角換わり.db", False, "角換"),
    (ROOT / "books" / "gikou2-2017" / "戦型別" / "05_四間飛車.db", False, "四間"),
    (ROOT / "books" / "gikou2-2017" / "戦型別" / "06_中飛車.db", False, "中飛"),
    (ROOT / "books" / "gikou2-2017" / "戦型別" / "07_三間飛車.db", False, "三間"),
    (ROOT / "books" / "gikou2-2017" / "戦型別" / "08_向飛車.db", False, "向飛"),
    (ROOT / "books" / "gikou2-2017" / "戦型別" / "09_その他の戦型.db", False, "他戦"),
    (ROOT / "books" / "shogidb2-joseki" / "_converted" / "向かい飛車" / "direct" / "index.db", False, "記事向"),
    (
        ROOT / "books" / "shogidb2-joseki" / "_converted" / "横歩取り" / "横歩取り△3三角" / "△8五飛" / "index.db",
        False,
        "記事飛",
    ),
]
FILES = "123456789"
RANKS = "abcdefghi"
SCORE_PATH = ROOT / "books" / "engine_scores.db"


def score_key(board):
    """評価を残す局面。手数だけを 0 にそろえ、盤の向きは変えない。"""
    parts = board.sfen().split()
    parts[-1] = "0"
    return " ".join(parts)


def rank_key(move):
    """大きい方が上。読み直した評価がある手を、ファイルの値より先に並べる。"""
    if move.get("engineValue") is not None:
        return (1, int(move["engineValue"]), int(move.get("engineDepth") or 0))
    if move.get("engineMiss"):
        return (0, -10**9, 0)
    return (0, int(move["value"]), int(move["depth"]))


def shown_value(move):
    """手番側から見た点数。読み直しがあればそれを、無ければファイルの値を返す。"""
    if move.get("engineValue") is not None:
        return int(move["engineValue"])
    return int(move["value"])


def decision_moves(moves):
    """順位に使う手。最上に読み直しがあればそれだけ、無ければファイルの値。読めなかった手は除く。"""
    ranked = sorted(moves, key=rank_key, reverse=True)
    if not ranked:
        return []
    if ranked[0].get("engineValue") is not None:
        return [move for move in ranked if move.get("engineValue") is not None]
    return [
        move
        for move in ranked
        if move.get("engineValue") is None and not move.get("engineMiss")
    ]


def main_usis(moves):
    """一位の点数と一致する手。読み直した点数とファイルの値は混ぜない。"""
    pool = decision_moves(moves)
    if not pool:
        return set()
    top = shown_value(pool[0])
    return {move["usi"] for move in pool if shown_value(move) == top}


def flip_sq(sq):
    return FILES[8 - FILES.index(sq[0])] + RANKS[8 - RANKS.index(sq[1])]


def flip_usi(usi):
    promo = ""
    body = usi
    if body.endswith("+"):
        promo = "+"
        body = body[:-1]
    if "*" in body:
        piece, sq = body.split("*")
        return piece + "*" + flip_sq(sq) + promo
    return flip_sq(body[0:2]) + flip_sq(body[2:4]) + promo


def _empty_board():
    board = shogi.Board()
    for sq in range(81):
        if board.piece_at(sq):
            board.remove_piece_at(sq)
    board.pieces_in_hand[shogi.BLACK].clear()
    board.pieces_in_hand[shogi.WHITE].clear()
    return board


def flip_board(board):
    flipped = _empty_board()
    for sq in range(81):
        piece = board.piece_at(sq)
        if not piece:
            continue
        dest = SQUARE_NAMES.index(flip_sq(SQUARE_NAMES[sq]))
        flipped.set_piece_at(dest, shogi.Piece.from_symbol(piece.symbol().swapcase()))
    for color in (shogi.BLACK, shogi.WHITE):
        other = shogi.WHITE if color == shogi.BLACK else shogi.BLACK
        for piece_type, count in board.pieces_in_hand[color].items():
            flipped.pieces_in_hand[other][piece_type] += count
    flipped.turn = shogi.WHITE if board.turn == shogi.BLACK else shogi.BLACK
    return flipped


def sfen_key(board):
    """定跡が引ける先手番の SFEN。後手番なら反転し、手数目は 0 にする。"""
    flipped = board.turn == shogi.WHITE
    target = flip_board(board) if flipped else board
    parts = target.sfen().split()
    parts[-1] = "0"
    return " ".join(parts), flipped


BOOK_LABELS = {
    "user_book1.db": "ペタ",
    "standard_book.db": "標準",
    "yaneura_book1.db": "大定跡",
    "yaneura_book3.db": "真定跡",
}


class Book:
    def __init__(self, path, normalized=False, label=None):
        self.path = Path(path)
        self.normalized = normalized
        self.label = label or BOOK_LABELS.get(self.path.name, self.path.stem)
        self.size = self.path.stat().st_size
        self.file = self.path.open("rb")
        self.lock = threading.Lock()

    def moves_for(self, board):
        if self.normalized:
            key, flipped = sfen_key(board)
        else:
            key, flipped = board.sfen(), False
        found = self._find(key)
        moves = []
        for item in found:
            usi = flip_usi(item["usi"]) if flipped else item["usi"]
            move = shogi.Move.from_usi(usi)
            if move not in board.legal_moves:
                continue
            moves.append(
                {
                    "usi": usi,
                    "value": item["value"],
                    "depth": item["depth"],
                    "count": item["count"],
                    "source": self.label,
                    "sources": [self.label],
                }
            )
        return moves

    def best(self, moves):
        if not moves:
            return None
        return max(
            enumerate(moves),
            key=lambda pair: (rank_key(pair[1]), -pair[0]),
        )[1]

    def _find(self, key):
        target = ("sfen " + key).encode("ascii")
        with self.lock:
            lo = 0
            hi = self.size
            while lo < hi:
                mid = (lo + hi) // 2
                self.file.seek(mid)
                self.file.readline()
                pos = self.file.tell()
                line = b""
                while True:
                    pos = self.file.tell()
                    line = self.file.readline()
                    if not line:
                        break
                    if line.startswith(b"sfen "):
                        break
                if not line:
                    hi = mid
                    if lo >= hi:
                        break
                    continue
                got = line.strip()
                if got == target:
                    return self._read_moves()
                if got < target:
                    nxt = self.file.tell()
                    if nxt <= lo:
                        lo = mid + 1
                    else:
                        lo = nxt
                else:
                    if pos >= hi:
                        break
                    hi = pos
            return []

    def _read_moves(self):
        moves = []
        while True:
            line = self.file.readline()
            if not line or line.startswith(b"sfen ") or line.startswith(b"#"):
                break
            parts = line.decode("ascii", "replace").split()
            if len(parts) < 5 or parts[0] == "none":
                continue
            try:
                moves.append(
                    {
                        "usi": parts[0],
                        "value": int(parts[2]),
                        "depth": int(parts[3]),
                        "count": int(parts[4]),
                    }
                )
            except ValueError:
                continue
        return moves


class Books:
    """同じ形式の定跡をまとめて引く。"""

    def __init__(self, books=None):
        chosen = list(BOOKS if books is None else books)
        self.books = []
        self.score_path = SCORE_PATH
        self.score_lock = threading.Lock()
        self.engine_scores = {}
        for item in chosen:
            path, normalized = item[0], item[1]
            label = item[2] if len(item) > 2 else None
            path = Path(path)
            if not path.is_file():
                try:
                    shown = path.relative_to(ROOT)
                except ValueError:
                    shown = path.name
                print("book missing %s" % shown, flush=True)
                continue
            self.books.append(Book(path, normalized, label))
        if not self.books:
            print("books none", flush=True)
            return
        print("books %s" % ", ".join(book.path.name for book in self.books), flush=True)
        self._load_engine_scores()

    def _load_engine_scores(self):
        path = self.score_path
        if not path.is_file():
            return
        key = None
        for line in path.read_text(encoding="ascii", errors="replace").splitlines():
            if line.startswith("#") or not line.strip():
                continue
            if line.startswith("sfen "):
                key = line[5:]
                self.engine_scores.setdefault(key, {})
                continue
            if key is None:
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            usi = parts[0]
            if parts[1] == ".":
                self.engine_scores[key][usi] = None
                continue
            if len(parts) < 3:
                continue
            try:
                self.engine_scores[key][usi] = {"value": int(parts[1]), "depth": int(parts[2])}
            except ValueError:
                continue

    def missing_scores(self, board, moves):
        slot = self.engine_scores.get(score_key(board), {})
        return [move["usi"] for move in moves if move["usi"] not in slot]

    def remember_scores(self, board, requested, found, complete):
        """読んだ評価を追記する。定跡ファイル側の value は変えない。"""
        targets = list(requested) if complete else [usi for usi in requested if usi in found]
        if not targets:
            return
        key = score_key(board)
        with self.score_lock:
            slot = self.engine_scores.setdefault(key, {})
            lines = ["sfen " + key]
            for usi in targets:
                got = found.get(usi)
                if got:
                    value = int(got["value"])
                    depth = int(got["depth"])
                    slot[usi] = {"value": value, "depth": depth}
                    lines.append("%s %d %d" % (usi, value, depth))
                else:
                    slot[usi] = None
                    lines.append(usi + " .")
            self.score_path.parent.mkdir(parents=True, exist_ok=True)
            new = not self.score_path.exists()
            with self.score_path.open("a", encoding="ascii", newline="\n") as handle:
                if new:
                    handle.write("# engine scores. book values stay in the .db\n")
                handle.write("\n".join(lines) + "\n")

    def apply_engine_scores(self, board, moves):
        slot = self.engine_scores.get(score_key(board))
        if not slot:
            return moves
        for move in moves:
            got = slot.get(move["usi"], "absent")
            if got == "absent":
                continue
            if got is None:
                move["engineMiss"] = True
            else:
                move["engineValue"] = got["value"]
                move["engineDepth"] = got["depth"]
        return moves

    def moves_for(self, board):
        merged = {}
        order = []
        for book in self.books:
            for move in book.moves_for(board):
                key = move["usi"]
                prev = merged.get(key)
                if prev is None:
                    kept = dict(move)
                    kept["sources"] = [book.label]
                    kept["source"] = book.label
                    merged[key] = kept
                    order.append(key)
                    continue
                if book.label not in prev["sources"]:
                    prev["sources"].append(book.label)
                if (move["value"], move["depth"]) > (prev["value"], prev["depth"]):
                    sources = [book.label] + [name for name in prev["sources"] if name != book.label]
                    kept = dict(move)
                    kept["sources"] = sources
                    kept["source"] = book.label
                    merged[key] = kept
        return [merged[key] for key in order]

    def best(self, moves):
        if not moves:
            return None
        return max(
            enumerate(moves),
            key=lambda pair: (rank_key(pair[1]), -pair[0]),
        )[1]
