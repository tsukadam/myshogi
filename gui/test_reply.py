# 応手の手動と、分岐・保存の形。エンジンは起動しない。セッションは書かない。

import shogi

import server
from candidates import latest_departure


def expect(name, ok):
    print(("ok " if ok else "FAIL ") + name)
    if not ok:
        raise SystemExit(1)


def main():
    server.PLAYER = "sente"
    server.REPLY_MANUAL = False
    expect("自分の手は指せる", server.mover_allowed("sente") is True)
    expect("自動では相手の手は指せない", server.mover_allowed("gote") is False)
    server.REPLY_MANUAL = True
    expect("手動では相手の手を指せる", server.mover_allowed("gote") is True)
    server.REPLY_MANUAL = True
    server.HISTORY = [{"usi": "9i9h", "side": "sente", "via": "player"}]
    server.LOG = [{"op": "new", "side": "sente"}]
    expect("手動では定跡外れの自動分岐を出さない", server.presenting_stop(server.HISTORY) is False)

    from candidates import read_candidates

    cands = read_candidates([])
    best = {item["usi"] for item in cands if item["best"]}
    other = next(item["usi"] for item in cands if item["usi"] not in best)
    opening = latest_departure([{"usi": other, "side": "gote", "via": "player"}], "sente")
    expect("相手の手は自分の定跡外れに数えない", opening is None)
    own = latest_departure([{"usi": other, "side": "sente", "via": "player"}], "sente")
    expect("自分の本筋以外は定跡外れ", own == 0)
    pawn = [
        {"usi": "2g2f", "side": "sente", "via": "player"},
        {"usi": "1a1b", "side": "gote", "via": "book"},
        {"usi": "2f2e", "side": "sente", "via": "player"},
    ]
    expect("表示1位の２五歩は定跡外れにしない", latest_departure(pawn, "sente") is None)
    kept_log = list(server.LOG)
    kept_history = list(server.HISTORY)
    kept_busy = server.BUSY
    kept_departure = server.DEPARTURE
    server.BUSY = False
    server.STUDY["thinking"] = False
    server.DEPARTURE = None
    server.LOG = [
        {"op": "new", "side": "sente"},
        {"op": "move", "usi": "2g2f", "kif": "２六歩", "side": "sente", "via": "player"},
        {"op": "move", "usi": "1a1b", "kif": "１二香", "side": "gote", "via": "book"},
        {"op": "move", "usi": "2f2e", "kif": "２五歩", "side": "sente", "via": "player"},
        {"op": "stop", "ply": 2, "usi": "2f2e"},
    ]
    server.HISTORY = server.fold_log(server.LOG)
    expect("記録に残った誤停止は出さない", server.stop_public() is None)
    server.LOG = kept_log
    server.HISTORY = kept_history
    server.BUSY = kept_busy
    server.DEPARTURE = kept_departure

    log = [
        {"op": "new", "side": "sente"},
        {"op": "move", "usi": "7g7f", "kif": "７六歩", "side": "sente", "via": "player"},
        {"op": "stop", "ply": 0, "usi": "7g7f"},
        {"op": "move", "usi": "3c3d", "kif": "３四歩", "side": "gote", "via": "player"},
    ]
    expect("相手の応手では停止を消さない", server.active_stop(log) is not None)
    finished = log + [{"op": "move", "usi": "2g2f", "kif": "２六歩", "side": "sente", "via": "player"}]
    expect("自分の次の手では停止を終える", server.active_stop(finished) is None)

    line = server.fold_log(log)
    frames = server.play_frames([item["usi"] for item in line])
    expect("分岐の手数は保存の手順と一致", len(frames) == len(line) + 1)
    expect("2手目の駒は後手", frames[2]["side"] == "gote")
    expect("指させる手は2手目", frames[2]["usi"] == "3c3d")
    board = server.replay_board(line)
    before = list(server.SAVES)
    seq = server.SAVE_SEQ
    server.snapshot(log[:4], "sente")
    saved = server.SAVES[-1]
    expect("保存盤面の局面が手順と一致", saved["sfen"] == board.sfen())
    expect("保存の進行は折った手と一致", server.progress_token(saved["log"], "sente").endswith("7g7f 3c3d"))
    again = server.fold_log(saved["log"])
    expect("保存を開き直しても手は変わらない", [item["usi"] for item in again] == [item["usi"] for item in line])
    server.SAVES[:] = before
    server.SAVE_SEQ = seq
    text = server.fork_opening({"past": ["7g7f"], "candidate": "", "forecast": True, "actual": [], "reads": []}, server.depth_limits(), [])
    expect("相手番の予想はプレイヤー目線", "目線は先手" in text and "候補は相手の手" in text)

    scored = [
        {"usi": "a", "cp": 50},
        {"usi": "b", "cp": -100},
        {"usi": "c", "cp": -900},
        {"usi": "d", "cp": -2000},
    ]
    expect("最善は一番高い手", server.pick_within(scored, 0) == "a")
    expect("中は200点以内の一番低い手", server.pick_within(scored, 200) == "b")
    expect("弱は1200点以内の一番低い手", server.pick_within(scored, 1200) == "c")
    expect("幅の外しか無ければ最上", server.pick_within(scored, 100) == "a")
    expect("手が無ければ選ばない", server.pick_within([], 1200) is None)
    book = [
        {"usi": "best", "value": 1, "depth": 1, "engineValue": 100, "engineDepth": 4},
        {"usi": "near", "value": 9, "depth": 1, "engineValue": -50, "engineDepth": 4},
        {"usi": "far", "value": 9, "depth": 1, "engineValue": -1000, "engineDepth": 4},
        {"usi": "file", "value": 9999, "depth": 99},
        {"usi": "miss", "value": 1, "depth": 1, "engineMiss": True},
    ]
    got = server.book_scored(book)
    expect("読み直しの無い手は幅に入れない", [item["usi"] for item in got] == ["best", "near", "far"])
    expect("弱は定跡でも幅の一番低い手", server.pick_within(got, 1200) == "far")
    expect("中は定跡でも2歩以内", server.pick_within(got, 200) == "near")
    expect("読み直していない点数は一位にしない", server.main_usis(book) == {"best"})
    files = [
        {"usi": "high", "value": 300, "depth": 10},
        {"usi": "low", "value": -700, "depth": 10},
    ]
    expect("読み直し前はファイルの値で選ぶ", server.pick_within(server.book_scored(files), 1200) == "low")
    expect("最善の探索は2秒1本", server.STRENGTH_LEVELS["best"] == {"gap": 0, "search": 0, "ms": 2000, "lines": 1})
    expect("中の定跡は200点、読みは300点", server.STRENGTH_LEVELS["mid"]["gap"] == 200 and server.STRENGTH_LEVELS["mid"]["search"] == 300)
    expect("弱の探索は1秒8本", server.STRENGTH_LEVELS["weak"]["ms"] == 1000 and server.STRENGTH_LEVELS["weak"]["lines"] == 8 and server.STRENGTH_LEVELS["weak"]["search"] == 1200)
    from engine import memory_problem
    text = memory_problem(1723)
    expect("メモリ不足の文言に空き容量がある", "1723MB" in text and "定跡の外" in text)
    server.ENGINE.ready = False
    server.ENGINE.problem = ""
    expect("起動前はモーダルを出さない", server.ENGINE.public()["problem"] == "" and server.ENGINE.public()["ready"] is False)
    server.ENGINE.problem = text
    shown = server.ENGINE.public()
    expect("失敗したら文言を出す", shown["ready"] is False and shown["problem"] == text)
    server.ENGINE.ready = True
    expect("起動できたら文言を消す", server.ENGINE.public() == {"ready": True, "problem": ""})
    board = shogi.Board()
    key = server.score_key(board)
    saved_cache = server.ARROW_CACHE.get(key)
    server.ARROW_CACHE[key] = [{"from": "9i", "to": "9a", "kif": "評価", "value": 1}]
    book_marks = server.marks_of(board, server.cached_moves(board))
    expect("定跡がある局面は定跡の矢印", bool(book_marks) and book_marks[0].get("kif") != "評価")
    expect("定跡が無い局面は評価の矢印", server.marks_of(board, [])[0]["kif"] == "評価")
    if saved_cache is None:
        server.ARROW_CACHE.pop(key, None)
    else:
        server.ARROW_CACHE[key] = saved_cache
    rows = [
        {"pv": ["7g7f"], "score": {"kind": "cp", "value": 40}},
        {"pv": ["9a9b"], "score": {"kind": "cp", "value": 10}},
    ]
    built = server.arrow_rows(board, rows)
    expect("評価の矢印は今指せる手", len(built) == 1 and built[0]["to"] == "7f")
    server.ENGINE.ready = False
    server.ENGINE.problem = ""
    print("reply ok")


if __name__ == "__main__":
    main()
