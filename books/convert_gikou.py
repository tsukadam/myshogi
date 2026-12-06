# 技巧の book.bin を、やねうら王のテキスト定跡へ書き出す。
# 局面キーは技巧独自のハッシュなので、開始局面から定跡手を辿って SFEN に戻す。

import argparse
import struct
from pathlib import Path

import shogi

ROOT = Path(__file__).resolve().parent / "gikou2-2017"
SOURCE = ROOT / "book.bin"
SEED_BYTES = 32 * 81 * 8 + 2 * 16 * 8
ENTRY_BYTES = 32
SCORE_NONE = 32601
PIECE = {
    "P": 1, "L": 2, "N": 3, "S": 4, "G": 5, "B": 6, "R": 7, "K": 8,
    "+P": 9, "+L": 10, "+N": 11, "+S": 12, "+B": 14, "+R": 15,
    "p": 17, "l": 18, "n": 19, "s": 20, "g": 21, "b": 22, "r": 23, "k": 24,
    "+p": 25, "+l": 26, "+n": 27, "+s": 28, "+b": 30, "+r": 31,
}
USI_PIECE = {
    1: "P", 2: "L", 3: "N", 4: "S", 5: "G", 6: "B", 7: "R", 8: "K",
    9: "P", 10: "L", 11: "N", 12: "S", 14: "B", 15: "R",
    17: "P", 18: "L", 19: "N", 20: "S", 21: "G", 22: "B", 23: "R", 24: "K",
    25: "P", 26: "L", 27: "N", 28: "S", 30: "B", 31: "R",
}


def signed(value):
    value &= (1 << 64) - 1
    if value >= (1 << 63):
        value -= 1 << 64
    return value


def load(path):
    data = Path(path).read_bytes()
    if (len(data) - SEED_BYTES) % ENTRY_BYTES:
        raise SystemExit("entry size does not divide %s" % path)
    seeds = data[:SEED_BYTES]
    psq = [struct.unpack_from("<q", seeds, index * 8)[0] for index in range(32 * 81)]
    hands = [struct.unpack_from("<q", seeds, (32 * 81 + index) * 8)[0] for index in range(2 * 16)]
    entries = {}
    scored = 0
    total = 0
    for offset in range(SEED_BYTES, len(data), ENTRY_BYTES):
        key, move, freq, _wins, _opening, score = struct.unpack_from("<qIIIII", data, offset)
        entries.setdefault(key, []).append((move, freq, score))
        total += 1
        if score != SCORE_NONE:
            scored += 1
    return psq, hands, entries, total, scored


def square_index(file_no, rank_no):
    """file_no は 1 筋が 0。rank_no は a が 0。"""
    return file_no * 9 + rank_no


def piece_at(board, sq):
    piece = board.piece_at(sq)
    if not piece:
        return 0
    return PIECE[piece.symbol()]


def key_of(board, psq, hands):
    target = board
    flipped = board.turn == shogi.WHITE
    if flipped:
        from book import flip_board

        target = flip_board(board)
    total = 0
    for sq in range(81):
        name = shogi.Move.SQUARE_NAMES[sq] if hasattr(shogi.Move, "SQUARE_NAMES") else None
        file_no, rank_no = divmod_square(sq)
        total = signed(total + psq[piece_at(target, sq) * 81 + square_index(file_no, rank_no)])
    for color in (shogi.BLACK, shogi.WHITE):
        for pt, symbol in ((shogi.PAWN, 1), (shogi.LANCE, 2), (shogi.KNIGHT, 3), (shogi.SILVER, 4), (shogi.GOLD, 5), (shogi.BISHOP, 6), (shogi.ROOK, 7)):
            count = target.pieces_in_hand[color][pt]
            gi = 0 if color == shogi.BLACK else 1
            for _ in range(count):
                total = signed(total + hands[gi * 16 + symbol])
    return total, flipped


def divmod_square(sq):
    """python-shogi のマス番号を、１筋=0・a=0 に直す。"""
    from shogi.Move import SQUARE_NAMES

    name = SQUARE_NAMES[sq]
    return ord(name[0]) - ord("1"), ord(name[1]) - ord("a")


def usi_of(move, flipped):
    dest = move & 0x7F
    promo = (move >> 7) & 1
    src = (move >> 8) & 0x7F
    drop = (move >> 15) & 1
    piece = (move >> 16) & 0x1F
    dest_sq = square_name(dest)
    if drop:
        text = "%s*%s" % (USI_PIECE.get(piece, "P"), dest_sq)
    else:
        text = square_name(src) + dest_sq + ("+" if promo else "")
    if flipped:
        from book import flip_usi

        text = flip_usi(text)
    return text


def square_name(index):
    file_no, rank_no = divmod(index, 9)
    return chr(ord("1") + file_no) + chr(ord("a") + rank_no)


def export(source, out, plies):
    """開始局面から定跡手を辿り、届いた局面だけテキスト定跡にする。"""
    psq, hands, entries, total, scored = load(source)
    print("file", Path(source).name, "entries", total, "scored", scored)
    board = shogi.Board()
    key, _flipped = key_of(board, psq, hands)
    hit = entries.get(key) or entries.get(key - (1 << 64)) or []
    print("start moves", len(hit))
    if not hit:
        print("start key miss")
        return 0
    seen = {}
    stack = [(shogi.Board(), 0)]
    while stack:
        current, ply = stack.pop()
        sfen = current.sfen()
        if sfen in seen or ply >= plies:
            continue
        key, flipped = key_of(current, psq, hands)
        moves = entries.get(key) or []
        lines = {}
        for move, freq, score in moves:
            usi = usi_of(move, flipped)
            try:
                parsed = shogi.Move.from_usi(usi)
            except ValueError:
                continue
            if parsed not in current.legal_moves:
                continue
            value = 0 if score == SCORE_NONE else score
            prev = lines.get(usi)
            if prev is None or freq > prev[0]:
                lines[usi] = (freq, value, parsed)
        if lines:
            seen[sfen] = [(usi, freq, value) for usi, (freq, value, _parsed) in lines.items()]
            for _usi, (_freq, _value, parsed) in lines.items():
                nxt = shogi.Board(current.sfen())
                nxt.push(parsed)
                stack.append((nxt, ply + 1))
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="ascii", newline="\n") as handle:
        handle.write("#YANEURAOU-DB2016 1.00\n")
        for sfen, lines in seen.items():
            handle.write("sfen %s\n" % sfen)
            for usi, freq, value in lines:
                handle.write("%s none %d 0 %d\n" % (usi, value, freq))
    print("positions", len(seen), "wrote", out)
    return len(seen)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default=str(SOURCE))
    parser.add_argument("--out", default=str(ROOT / "gikou_opening.db"))
    parser.add_argument("--plies", type=int, default=80)
    parser.add_argument("--styles", action="store_true")
    args = parser.parse_args()
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gui"))
    if args.styles:
        folder = ROOT / "戦型別定跡ファイル"
        dest = ROOT / "戦型別"
        for path in sorted(folder.glob("*.bin")):
            export(path, dest / (path.stem + ".db"), args.plies)
        return
    export(args.source, args.out, args.plies)


if __name__ == "__main__":
    main()
