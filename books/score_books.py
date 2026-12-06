# 定跡ファイルの評価値は書き換えない。
# 順位に使う評価は、対局でその局面を初めて比べるときに books/engine_scores.db へ書く。
# このスクリプトを実行してもファイルは変えない。変換そのものはやねうら王を使わない。

import argparse
import sys
import time
from pathlib import Path

import shogi

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "gui"))
from engine import EVAL_DIR, ENGINE, EngineGuard, plan_engines  # noqa: E402


def book_paths():
    found = []
    converted = ROOT / "shogidb2-joseki" / "_converted"
    if converted.is_dir():
        found.extend(sorted(converted.rglob("*.db"), key=lambda path: path.stat().st_size))
    opening = ROOT / "gikou2-2017" / "gikou_opening.db"
    styles = ROOT / "gikou2-2017" / "戦型別"
    if opening.is_file():
        found.append(opening)
    if styles.is_dir():
        found.extend(sorted(styles.glob("*.db"), key=lambda path: path.stat().st_size))
    return found


def load_db(path):
    header = []
    positions = []
    current = None
    for line in path.read_text(encoding="ascii").splitlines():
        if line.startswith("sfen "):
            current = {"sfen": line[5:], "moves": []}
            positions.append(current)
            continue
        if current is None:
            header.append(line)
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        current["moves"].append(
            {
                "usi": parts[0],
                "ponder": parts[1],
                "value": int(parts[2]),
                "depth": int(parts[3]),
                "count": int(parts[4]),
            }
        )
    return header, positions


def dump_db(header, positions):
    lines = list(header)
    for pos in positions:
        lines.append("sfen %s" % pos["sfen"])
        for move in pos["moves"]:
            lines.append(
                "%s %s %d %d %d"
                % (move["usi"], move["ponder"] or "none", move["value"], move["depth"], move["count"])
            )
    return "\n".join(lines) + "\n"


def write_db(path, header, positions):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(dump_db(header, positions), encoding="ascii", newline="\n")
    temp.replace(path)


def book_value(kind, value):
    if kind == "mate":
        ply = min(abs(value), 29999)
        magnitude = max(1, 30000 - ply)
        return magnitude if value > 0 else -magnitude
    return value


# 一括で読み直す処理は、対局の初回評価に移した。ここからは起動しない。
class Reader:
    def __init__(self):
        import queue
        import subprocess
        import threading

        self.lines = queue.Queue()
        plan = plan_engines(1)
        if plan["count"] < 1:
            raise SystemExit(
                "空きメモリが足りないのでエンジンを起動しない phys=%dMB commit=%dMB" % (plan["phys"], plan["commit"])
            )
        self.guard = EngineGuard(1)
        self.proc = subprocess.Popen(
            [str(ENGINE)],
            cwd=str(ENGINE.parent),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=0x08000000,
        )
        self.guard.adopt(self.proc)
        threading.Thread(target=self._read, daemon=True).start()
        self._send("usi")
        self._wait("usiok", 30)
        self._send("setoption name Threads value 2")
        self._send("setoption name USI_Hash value %d" % min(128, plan["hash"]))
        self._send("setoption name MinimumThinkingTime value 0")
        self._send("setoption name USI_Ponder value false")
        self._send("setoption name BookFile value no_book")
        self._send("setoption name EvalDir value %s" % EVAL_DIR)
        self._send("isready")
        self._wait("readyok", 120)
        self.multipv = 1

    def close(self):
        try:
            self._send("quit")
            self.proc.wait(timeout=2)
        except Exception:
            self.proc.kill()
        guard = getattr(self, "guard", None)
        if guard is not None:
            guard.close()

    def _read(self):
        for line in self.proc.stdout:
            self.lines.put(line.rstrip("\r\n"))

    def _send(self, text):
        self.proc.stdin.write(text + "\n")
        self.proc.stdin.flush()

    def _wait(self, prefix, timeout):
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = self._line(max(0.1, deadline - time.time()))
            if line is None:
                break
            if line.startswith(prefix):
                return line
        raise TimeoutError(prefix)

    def _line(self, timeout):
        try:
            return self.lines.get(timeout=timeout)
        except Exception:
            return None

    def _drain(self):
        while True:
            try:
                self.lines.get_nowait()
            except Exception:
                return

    def _multipv(self, count):
        count = max(1, count)
        if count == self.multipv:
            return
        self._send("setoption name MultiPV value %d" % count)
        self._send("isready")
        self._wait("readyok", 30)
        self.multipv = count

    def _go(self, sfen, ms, searchmoves):
        self._drain()
        self._send("position sfen %s" % sfen)
        command = "go movetime %d" % ms
        if searchmoves:
            command += " searchmoves " + " ".join(searchmoves)
        self._send(command)
        rows = {}
        deadline_lines = 0
        while deadline_lines < 10000:
            line = self._line(ms / 1000 + 20)
            if line is None:
                break
            deadline_lines += 1
            if line.startswith("bestmove"):
                break
            parsed = _info(line)
            if not parsed:
                continue
            multi, score, pv, depth = parsed
            slot = rows.setdefault(multi, {"score": None, "pv": [], "depth": 0})
            slot["score"] = score
            slot["depth"] = depth
            if pv:
                slot["pv"] = pv
        found = {}
        for slot in rows.values():
            pv = slot["pv"]
            score = slot["score"]
            if not pv or not score:
                continue
            found[pv[0]] = (
                book_value(score["kind"], score["value"]),
                max(1, slot["depth"]),
                pv[1] if len(pv) > 1 else "none",
            )
        return found

    def score(self, sfen, usis, ms):
        self._multipv(len(usis))
        found = self._go(sfen, ms, usis)
        missing = [usi for usi in usis if usi not in found]
        if missing:
            self._multipv(1)
            for usi in missing:
                one = self._go(sfen, ms, [usi])
                if usi in one:
                    found[usi] = one[usi]
        return found


def _info(line):
    if not line.startswith("info ") or " score " not in line:
        return None
    parts = line.split()
    if "lowerbound" in parts or "upperbound" in parts or "score" not in parts:
        return None
    index = parts.index("score")
    kind = parts[index + 1]
    if kind not in ("cp", "mate"):
        return None
    value = int(parts[index + 2])
    depth = int(parts[parts.index("depth") + 1]) if "depth" in parts else 0
    multi = int(parts[parts.index("multipv") + 1]) if "multipv" in parts else 1
    pv = parts[parts.index("pv") + 1 :] if "pv" in parts else []
    return multi, {"kind": kind, "value": value}, pv, depth


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ms", type=int, default=500)
    parser.add_argument("--limit", type=int, default=0)
    parser.parse_args()
    print(
        "定跡ファイルの評価値は変更しない。比べる評価は、対局でその局面を初めて使うときに books/engine_scores.db へ書く。",
        flush=True,
    )


def _legal(board, usi):
    try:
        return shogi.Move.from_usi(usi) in board.legal_moves
    except ValueError:
        return False


def _flush(books):
    for book in books:
        if not book["dirty"]:
            continue
        write_db(book["path"], book["header"], book["positions"])
        book["dirty"] = False
        left = sum(
            1
            for pos in book["positions"]
            for move in pos["moves"]
            if move["depth"] <= 0
        )
        print("wrote %s left=%d" % (book["path"].name, left), flush=True)


if __name__ == "__main__":
    main()
