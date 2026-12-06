# 候補手は局面の進行IDごとに定跡から機械的に取る。
# 表示側は、今見ているIDの候補だけを出す。別の局面の手は混ぜない。

import hashlib

import shogi
from shogi.KIF import Exporter
from shogi.Move import SQUARE_NAMES

from book import Books

BOOK = Books()


def position_id(usis):
    return hashlib.sha1(" ".join(usis).encode("utf-8")).hexdigest()[:16]


def _board(usis):
    board = shogi.Board()
    for usi in usis:
        move = shogi.Move.from_usi(usi)
        if move not in board.legal_moves:
            break
        board.push(move)
    return board


def _face(kif):
    if not kif:
        return ""
    import re

    return re.sub(r"\(\d+\)", "", kif)


def read_candidates(usis):
    """この局面で今から指せる定跡手だけ。過去の局面の手は含めない。"""
    board = _board(usis)
    found = BOOK.moves_for(board)
    ranked = sorted(found, key=lambda move: (-move["value"], -move["depth"]))
    view = 1 if board.turn == shogi.BLACK else -1
    side = "sente" if board.turn == shogi.BLACK else "gote"
    best = ranked[0]["value"] * view if ranked else None
    candidates = []
    for move in ranked:
        value = move["value"] * view
        parsed = shogi.Move.from_usi(move["usi"])
        target = SQUARE_NAMES[parsed.to_square]
        origin = None if parsed.drop_piece_type else SQUARE_NAMES[parsed.from_square]
        candidates.append(
            {
                "usi": move["usi"],
                "kif": _face(Exporter.kif_move_from(move["usi"], board)),
                "side": side,
                "from": origin,
                "to": target,
                "value": value,
                "best": value == best,
            }
        )
    return candidates


def notice_for(candidates):
    from commentary import marked

    bests = [item for item in candidates if item["best"]][:2]
    if not bests:
        return ""
    return "定跡では%sです。" % "か".join(marked(item["side"], item["kif"]) for item in bests)


def latest_departure(history):
    """定跡の候補がある局面で、本筋以外を指した最後の自分の手。戻り値はその手の番号。"""
    usis = [item["usi"] for item in history]
    found = None
    for index, item in enumerate(history):
        if item.get("via") != "player":
            continue
        candidates = read_candidates(usis[:index])
        if not candidates:
            continue
        best = {cand["usi"] for cand in candidates if cand["best"]}
        if item["usi"] not in best:
            found = index
    return found
