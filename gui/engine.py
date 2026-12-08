# やねうら王へ USI で短く読みに行く。定跡そのものは book.py が見る。

import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path


def load_local():
    """このPCだけのエンジンの場所。gui/local.json、無ければ環境変数。"""
    data = {}
    path = Path(__file__).resolve().parent / "local.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print("local.json が読めません: %s" % exc, flush=True)
    engine = str(data.get("engine") or os.environ.get("MYSHOGI_ENGINE") or "").strip()
    eval_dir = str(data.get("eval") or os.environ.get("MYSHOGI_EVAL") or "").strip()
    return engine, eval_dir


_ENGINE, _EVAL = load_local()
ENGINE = Path(_ENGINE) if _ENGINE else Path()
EVAL_DIR = Path(_EVAL) if _EVAL else Path()
CREATE_NO_WINDOW = 0x08000000
# 1プロセスあたりの上限。超えた割り当ては失敗させ、PC全体のメモリを食わせない。
PROCESS_LIMIT_MB = 2048
# エンジンを載せたあと、物理メモリとコミットのどちらもこれ以上残す。
RESERVE_MB = 4096
HASH_CAP_MB = 256
MAX_ENGINES = 2
MISSING_PROBLEM = "エンジンの場所が設定されていません。定跡の外では応手できません。"
START_PROBLEM = "エンジンを起動できませんでした。定跡の外では応手できません。"


def memory_problem(phys):
    """空きが足りないときの画面文言。パスは出さない。"""
    return "空きメモリが%dMBしかなく、エンジンを起動できません。定跡の外では応手できません。" % int(phys)


def memory_mb():
    """空きの物理メモリと、まだ使えるコミット容量。"""
    import ctypes
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(stat)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        return {"phys": 0, "commit": 0}
    mb = 1024 * 1024
    return {"phys": stat.ullAvailPhys // mb, "commit": stat.ullAvailPageFile // mb}


def eval_mb():
    if not EVAL_DIR.is_dir():
        return 128
    total = 0
    for path in EVAL_DIR.rglob("*"):
        if path.is_file():
            total += path.stat().st_size
    return max(64, total // (1024 * 1024) + 32)


def plan_engines(wanted=MAX_ENGINES):
    """残す空きを割らない範囲で、エンジン本数とハッシュを決める。"""
    mem = memory_mb()
    overhead = eval_mb() + 256
    wanted = max(0, min(int(wanted), MAX_ENGINES))

    def fits(count, hash_mb):
        if count <= 0:
            return True
        cost = count * (hash_mb + overhead)
        return mem["phys"] - cost >= RESERVE_MB and mem["commit"] - cost >= RESERVE_MB

    count = 0
    for number in range(1, wanted + 1):
        if fits(number, 64):
            count = number
    if count == 0:
        return {"count": 0, "hash": 0, "phys": mem["phys"], "commit": mem["commit"]}
    lo, hi = 64, HASH_CAP_MB
    best = 64
    while lo <= hi:
        mid = (lo + hi) // 2
        if fits(count, mid):
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return {"count": count, "hash": best, "phys": mem["phys"], "commit": mem["commit"]}


class EngineGuard:
    """エンジン子プロセスをジョブに入れる。親が落ちたら子も落ち、メモリ上限を超えたら割り当てが失敗する。"""

    def __init__(self, count):
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        self.job = ctypes.windll.kernel32.CreateJobObjectW(None, None)
        if not self.job:
            raise OSError("ジョブを作れなかった")
        limit = self._limits(max(1, count))
        ok = ctypes.windll.kernel32.SetInformationJobObject(
            self.job, 9, ctypes.byref(limit), ctypes.sizeof(limit)
        )
        if not ok:
            ctypes.windll.kernel32.CloseHandle(self.job)
            self.job = None
            raise OSError("ジョブの上限を設定できなかった")

    def _limits(self, count):
        ctypes = self._ctypes
        wintypes = self._wintypes

        class BASIC(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IO(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class EXTENDED(ctypes.Structure):
            _fields_ = [
                ("Basic", BASIC),
                ("Io", IO),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = EXTENDED()
        info.Basic.LimitFlags = 0x2000 | 0x0100 | 0x0200 | 0x0008
        info.Basic.ActiveProcessLimit = count
        info.ProcessMemoryLimit = PROCESS_LIMIT_MB * 1024 * 1024
        info.JobMemoryLimit = PROCESS_LIMIT_MB * count * 1024 * 1024
        return info

    def adopt(self, proc):
        """起動済みの子を上限付きジョブへ入れる。失敗したらその子は止める。"""
        ctypes = self._ctypes
        access = 0x0100 | 0x0001
        handle = ctypes.windll.kernel32.OpenProcess(access, False, proc.pid)
        if not handle:
            proc.kill()
            raise OSError("エンジンのハンドルを取れなかった")
        try:
            ok = ctypes.windll.kernel32.AssignProcessToJobObject(self.job, handle)
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
        if not ok:
            proc.kill()
            raise OSError("エンジンをジョブへ入れられなかった")

    def close(self):
        if not self.job:
            return
        self._ctypes.windll.kernel32.CloseHandle(self.job)
        self.job = None


class Engine:
    def __init__(self, slot=0):
        self.slot = slot
        self.proc = None
        self.lines = queue.Queue()
        self.lock = threading.Lock()
        self.ready = False
        self.searching = False
        self.halted = False

    def start(self, hash_mb=256, threads=8, guard=None):
        with self.lock:
            if self.ready:
                return
            if not ENGINE.is_file():
                raise FileNotFoundError("エンジンがありません。gui/local.json の engine を指定してください")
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
                creationflags=CREATE_NO_WINDOW,
            )
            if guard is not None:
                guard.adopt(self.proc)
            threading.Thread(target=self._read, daemon=True).start()
            self._send("usi")
            self._wait("usiok", 30)
            self._send("setoption name Threads value %d" % threads)
            self._send("setoption name USI_Hash value %d" % hash_mb)
            self._send("setoption name MinimumThinkingTime value 0")
            self._send("setoption name USI_Ponder value false")
            self._send("setoption name BookFile value no_book")
            self._send("setoption name EvalDir value %s" % EVAL_DIR)
            self._send("isready")
            self._wait("readyok", 120)
            self.ready = True

    def analyze(self, moves, movetime_ms=2000):
        with self.lock:
            if not self.ready:
                return None
            started = time.time()
            self._drain()
            position = "position startpos"
            if moves:
                position += " moves " + " ".join(moves)
            self._send(position)
            sent = time.time()
            self._send("go movetime %s" % movetime_ms)
            print("engine go slot=%d kind=one movetime=%d" % (self.slot, movetime_ms), flush=True)
            self.searching = True
            score = None
            pv = []
            best = None
            deadline_lines = 0
            try:
                while deadline_lines < 10000:
                    line = self._wait_line(movetime_ms / 1000 + 15)
                    if line is None:
                        break
                    deadline_lines += 1
                    if line.startswith("info ") and " score " in " " + line:
                        parsed = _parse_info(line)
                        if parsed:
                            _multi, score, new_pv = parsed
                            if new_pv:
                                pv = new_pv
                    if line.startswith("bestmove"):
                        parts = line.split()
                        best = parts[1] if len(parts) > 1 else None
                        break
            finally:
                self.searching = False
            if not best or best in ("resign", "win", "none", "(none)"):
                best = None
            print(
                "engine search slot=%d kind=one movetime=%d lines=%d setup=%.3fs wait=%.3fs"
                % (self.slot, movetime_ms, deadline_lines, sent - started, time.time() - sent),
                flush=True,
            )
            return {"best": best, "score": score, "pv": pv}

    def analyze_many(self, moves, count=1, movetime_ms=2000):
        """一つの局面を、上位 count 本まとめて読む。終わったら MultiPV は 1 に戻す。"""
        count = max(1, min(int(count), 8))
        with self.lock:
            if not self.ready:
                return []
            started = time.time()
            self._send("setoption name MultiPV value %d" % count)
            self._send("isready")
            self._wait("readyok", 30)
            ready = time.time()
            lines = 0
            sent = ready
            waited = 0.0
            try:
                self._drain()
                position = "position startpos"
                if moves:
                    position += " moves " + " ".join(moves)
                self._send(position)
                sent = time.time()
                self._send("go movetime %s" % movetime_ms)
                print(
                    "engine go slot=%d kind=many count=%d movetime=%d" % (self.slot, count, movetime_ms),
                    flush=True,
                )
                self.searching = True
                rows = {}
                while True:
                    line = self._wait_line(movetime_ms / 1000 + 15)
                    if line is None:
                        break
                    lines += 1
                    if line.startswith("info ") and " score " in " " + line:
                        parsed = _parse_info(line)
                        if not parsed:
                            continue
                        multi, score, new_pv = parsed
                        slot = rows.setdefault(multi, {"score": None, "pv": []})
                        slot["score"] = score
                        if new_pv:
                            slot["pv"] = new_pv
                    if line.startswith("bestmove"):
                        break
                waited = time.time() - sent
            finally:
                self.searching = False
                reset = time.time()
                self._send("setoption name MultiPV value 1")
                self._send("isready")
                self._wait("readyok", 30)
                print(
                    "engine search slot=%d kind=many count=%d movetime=%d lines=%d option=%.3fs setup=%.3fs wait=%.3fs reset=%.3fs"
                    % (
                        self.slot,
                        count,
                        movetime_ms,
                        lines,
                        ready - started,
                        sent - ready,
                        waited,
                        time.time() - reset,
                    ),
                    flush=True,
                )
            return [rows[key] for key in sorted(rows) if rows[key].get("pv")]

    def analyze_selected(self, moves, usis, movetime_ms):
        """指定した手だけを、一つの持ち時間で読む。点数は手番側。"""
        usis = list(dict.fromkeys(usi for usi in usis if usi))
        if not usis:
            return []
        with self.lock:
            if not self.ready or self.proc is None:
                return []
            count = max(1, min(len(usis), 8))
            chosen = usis[:count]
            self.halted = False
            rows = {}
            try:
                self._send("setoption name MultiPV value %d" % count)
                self._send("isready")
                self._wait("readyok", 30)
                self._drain()
                position = "position startpos"
                if moves:
                    position += " moves " + " ".join(moves)
                self._send(position)
                self._send("go movetime %d searchmoves %s" % (int(movetime_ms), " ".join(chosen)))
                print(
                    "engine go slot=%d kind=reply count=%d movetime=%d" % (self.slot, count, int(movetime_ms)),
                    flush=True,
                )
                self.searching = True
                while True:
                    line = self._wait_line(int(movetime_ms) / 1000 + 15)
                    if line is None:
                        break
                    if line.startswith("info ") and " score " in line:
                        parsed = _parse_info(line)
                        if not parsed:
                            continue
                        _multi, score, pv = parsed
                        if not pv or not score:
                            continue
                        rows[pv[0]] = {"score": score, "pv": pv}
                    if line.startswith("bestmove"):
                        break
            except Exception as exc:
                print("engine reply failed %s" % exc, flush=True)
            finally:
                self.searching = False
                try:
                    self._send("setoption name MultiPV value 1")
                    self._send("isready")
                    self._wait("readyok", 30)
                except Exception:
                    pass
            return [rows[usi] for usi in chosen if usi in rows]

    def _read(self):
        for line in self.proc.stdout:
            self.lines.put(line.rstrip("\r\n"))

    def _send(self, text):
        self.proc.stdin.write(text + "\n")
        self.proc.stdin.flush()

    def _wait_line(self, timeout):
        try:
            return self.lines.get(timeout=timeout)
        except queue.Empty:
            return None

    def _wait(self, prefix, timeout):
        while True:
            line = self._wait_line(timeout)
            if line is None:
                raise TimeoutError(prefix)
            if line.startswith(prefix):
                return line

    def _drain(self):
        while True:
            try:
                self.lines.get_nowait()
            except queue.Empty:
                return

    def score_moves(self, sfen, usis, per_ms=500):
        """指定した手だけを、1手あたり per_ms でまとめて読む。途中で止めたら完了にしない。"""
        usis = list(dict.fromkeys(usi for usi in usis if usi))
        with self.lock:
            if not self.ready or self.proc is None:
                return {}, False
            self.halted = False
            found = {}
            completed = True
            changed = False
            try:
                for start in range(0, len(usis), 8):
                    chunk = usis[start : start + 8]
                    part, done = self._score_chunk(sfen, chunk, max(1, int(per_ms)) * len(chunk))
                    found.update(part)
                    changed = True
                    if not done or self.halted:
                        completed = False
                        break
            except Exception as exc:
                completed = False
                print("engine score failed %s" % exc, flush=True)
            finally:
                if changed:
                    try:
                        self._send("setoption name MultiPV value 1")
                        self._send("isready")
                        self._wait("readyok", 30)
                    except Exception:
                        completed = False
            return found, completed

    def _score_chunk(self, sfen, usis, movetime_ms):
        self._send("setoption name MultiPV value %d" % len(usis))
        self._send("isready")
        self._wait("readyok", 30)
        self._drain()
        self._send("position sfen %s" % sfen)
        self._send("go movetime %d searchmoves %s" % (movetime_ms, " ".join(usis)))
        print(
            "engine go slot=%d kind=score count=%d movetime=%d" % (self.slot, len(usis), movetime_ms),
            flush=True,
        )
        self.searching = True
        rows = {}
        saw_best = False
        try:
            while True:
                line = self._wait_line(movetime_ms / 1000 + 20)
                if line is None:
                    break
                if line.startswith("info ") and " score " in line:
                    parsed = _parse_score_info(line)
                    if not parsed:
                        continue
                    _multi, score, pv, depth = parsed
                    if not pv or not score:
                        continue
                    slot = rows.setdefault(pv[0], {"score": score, "depth": depth})
                    slot["score"] = score
                    if depth > slot["depth"]:
                        slot["depth"] = depth
                if line.startswith("bestmove"):
                    saw_best = True
                    break
        finally:
            self.searching = False
        found = {}
        for usi, slot in rows.items():
            score = slot.get("score")
            if not score:
                continue
            found[usi] = {"value": _score_cp(score), "depth": max(1, slot.get("depth") or 1)}
        return found, saw_best and not self.halted

    def request_stop(self):
        """探索中なら stop を送る。読み取り側のロックは取らない。"""
        self.halted = True
        if not self.searching or self.proc is None:
            return False
        try:
            self.proc.stdin.write("stop\n")
            self.proc.stdin.flush()
            return True
        except Exception:
            return False

    def quit(self):
        self.ready = False
        self.searching = False
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        try:
            proc.stdin.write("quit\n")
            proc.stdin.flush()
        except Exception:
            pass
        try:
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _score_cp(score):
    if score["kind"] == "mate":
        ply = min(abs(score["value"]), 29999)
        magnitude = max(1, 30000 - ply)
        return magnitude if score["value"] > 0 else -magnitude
    return score["value"]


def _parse_score_info(line):
    parsed = _parse_info(line)
    if not parsed:
        return None
    multi, score, pv = parsed
    parts = line.split()
    depth = int(parts[parts.index("depth") + 1]) if "depth" in parts else 0
    return multi, score, pv, depth


def _parse_info(line):
    parts = line.split()
    if "score" not in parts or "lowerbound" in parts or "upperbound" in parts:
        return None
    index = parts.index("score")
    kind = parts[index + 1]
    value = int(parts[index + 2])
    pv = []
    if "pv" in parts:
        pv = parts[parts.index("pv") + 1 :]
    multi = 1
    if "multipv" in parts:
        multi = int(parts[parts.index("multipv") + 1])
    return multi, {"kind": kind, "value": value}, pv


class EnginePool:
    """空きメモリに収まる本数だけ常駐する。上限は2本で、それ以上には増やさない。"""

    def __init__(self, size=1, maximum=2):
        self.wanted = max(1, min(int(size), int(maximum), MAX_ENGINES))
        self.minimum = 0
        self.maximum = 0
        self.engines = []
        self.free = queue.Queue()
        self.ready = False
        self.problem = ""
        self.gate = threading.Lock()
        self.start_lock = threading.Lock()
        self._slot = 0
        self.guard = None
        self.hash_mb = 0

    def public(self):
        """画面へ出す起動状態。起動を試す前は文言を空にする。"""
        if self.ready:
            return {"ready": True, "problem": ""}
        return {"ready": False, "problem": self.problem or ""}

    def start(self):
        """未起動なら起動する。足りないときは文言だけ残し、繰り返し起動はしない。"""
        with self.start_lock:
            if self.ready:
                self.problem = ""
                return
            self.close()
            plan = plan_engines(self.wanted)
            self.hash_mb = plan["hash"]
            print(
                "engine memory phys=%dMB commit=%dMB engines=%d hash=%dMB"
                % (plan["phys"], plan["commit"], plan["count"], plan["hash"]),
                flush=True,
            )
            if plan["count"] <= 0:
                self.problem = memory_problem(plan["phys"])
                print("engine skipped: 空きメモリが %dMB を下回る" % RESERVE_MB, flush=True)
                self.ready = False
                return
            try:
                self.guard = EngineGuard(plan["count"])
            except OSError as exc:
                self.problem = START_PROBLEM
                print("engine guard failed: %s" % exc, flush=True)
                self.ready = False
                return
            self.minimum = plan["count"]
            self.maximum = plan["count"]
            self.engines = [Engine(slot=index) for index in range(plan["count"])]
            self._slot = plan["count"]
            threads = []
            for eng in self.engines:
                thread = threading.Thread(target=self._start_one, args=(eng, True), daemon=True)
                thread.start()
                threads.append(thread)
            for thread in threads:
                thread.join()
            self.ready = not self.free.empty()
            if self.ready:
                self.problem = ""
            else:
                if not self.problem:
                    self.problem = START_PROBLEM
                self.close()
            print("engine pool ready=%d" % self.free.qsize(), flush=True)

    def _start_one(self, eng, park):
        try:
            eng.start(self.hash_mb, 8, self.guard)
        except FileNotFoundError as exc:
            self.problem = MISSING_PROBLEM
            print("engine slot=%d failed: %s" % (eng.slot, exc), flush=True)
            return
        except Exception as exc:
            print("engine slot=%d failed: %s" % (eng.slot, exc), flush=True)
            return
        if eng.ready and park:
            self.free.put(eng)

    def _acquire(self):
        spawn = None
        with self.gate:
            try:
                return self.free.get_nowait()
            except queue.Empty:
                if len(self.engines) < self.maximum:
                    spawn = Engine(slot=self._slot)
                    self._slot += 1
                    self.engines.append(spawn)
        if spawn is not None:
            print("engine pool spawn slot=%d size=%d" % (spawn.slot, len(self.engines)), flush=True)
            self._start_one(spawn, False)
            if spawn.ready:
                return spawn
            with self.gate:
                if spawn in self.engines:
                    self.engines.remove(spawn)
        return self.free.get()

    def _release(self, eng):
        retire = False
        with self.gate:
            if len(self.engines) > self.minimum and self.free.qsize() >= self.minimum:
                if eng in self.engines:
                    self.engines.remove(eng)
                retire = True
            else:
                self.free.put(eng)
        if retire:
            print("engine pool retire slot=%d size=%d" % (eng.slot, len(self.engines)), flush=True)
            eng.quit()

    def close(self):
        """探索を止めてエンジンを終了する。親が落ちたときもジョブが子を連れていく。"""
        for eng in list(self.engines):
            try:
                eng.quit()
            except Exception:
                pass
        self.engines = []
        while True:
            try:
                self.free.get_nowait()
            except queue.Empty:
                break
        guard = self.guard
        self.guard = None
        if guard is not None:
            guard.close()
        self.ready = False

    def stop_searches(self):
        stopped = 0
        for eng in list(self.engines):
            if eng.request_stop():
                stopped += 1
        if stopped:
            print("engine stop %d" % stopped, flush=True)

    def analyze(self, moves, movetime_ms=2000):
        if not self.ready:
            return None
        eng = self._acquire()
        try:
            return eng.analyze(moves, movetime_ms)
        finally:
            self._release(eng)

    def analyze_many(self, moves, count=1, movetime_ms=2000):
        if not self.ready:
            return []
        eng = self._acquire()
        try:
            return eng.analyze_many(moves, count, movetime_ms)
        finally:
            self._release(eng)

    def analyze_selected(self, moves, usis, movetime_ms):
        if not self.ready:
            return []
        eng = self._acquire()
        try:
            return eng.analyze_selected(moves, usis, movetime_ms)
        finally:
            self._release(eng)

    def score_moves(self, sfen, usis, per_ms=500):
        if not self.ready:
            return {}, False
        eng = self._acquire()
        try:
            return eng.score_moves(sfen, usis, per_ms)
        finally:
            self._release(eng)
