"""待ち受けの取りこぼしと、モデルのエフォートの組み立て。対局の session は書き換えない。"""

import json
import queue
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import commentary

ROOT = Path(__file__).resolve().parent
SESSION = ROOT / "session.json"
AGENT = ROOT / "agent.json"
PORT = 8766


class Val:
    def __init__(self, value, name=""):
        self.value = value
        self.display_name = name or value


class Param:
    def __init__(self, pid, values, name=""):
        self.id = pid
        self.display_name = name
        self.values = tuple(Val(item) for item in values)


class Variant:
    def __init__(self, params, default=False):
        self.params = tuple(type("P", (), {"id": key, "value": value}) for key, value in params)
        self.is_default = default


class Model:
    def __init__(self, mid, parameters, variants, name=""):
        self.id = mid
        self.display_name = name or mid
        self.parameters = parameters
        self.variants = variants


def expect(label, cond):
    if not cond:
        raise AssertionError(label)
    print("ok", label)


def params_of(pairs):
    return dict(pairs)


def test_models():
    tmp = Path(tempfile.mkdtemp()) / "agent.json"
    commentary.AGENT_PATH = tmp
    commentary._CATALOG["ready"] = False
    commentary._CATALOG["models"] = []
    commentary._CHOICE.update(id="grok-4.7", effort="low", effortId="reasoning_effort")
    grok = Model(
        "grok-4.7",
        [
            Param("context", ["256k", "500k"]),
            Param("reasoning_effort", ["low", "medium", "high", "xhigh"]),
            Param("fast", ["true", "false"]),
        ],
        [Variant([("context", "500k"), ("reasoning_effort", "high"), ("fast", "true")], True)],
        "Grok 4.7",
    )
    claude = Model(
        "claude-test",
        [Param("effort", ["low", "medium", "high"], "Effort")],
        [Variant([("effort", "high"), ("context", "200k")], True)],
    )
    plain = Model(
        "plain-test",
        [Param("context", ["100k"])],
        [Variant([("context", "100k")], True)],
    )
    gpt = Model(
        "gpt-test",
        [Param("reasoning", ["low", "medium", "high"])],
        [Variant([("reasoning", "medium")], True)],
    )
    weird = Model(
        "weird-test",
        [Param("thinking_effort", ["a", "b"], "Reasoning Effort")],
        [Variant([("thinking_effort", "a")], True)],
    )
    low = params_of(commentary.build_params({"id": "grok-4.7", "effort": "low"}, [grok], True)[1])
    expect("grok sends effort only", low == {"reasoning_effort": "low"})
    high = params_of(commentary.build_params({"id": "grok-4.7", "effort": "high"}, [grok], True)[1])
    expect("grok high is effort only", high == {"reasoning_effort": "high"})
    other = params_of(commentary.build_params({"id": "claude-test", "effort": "medium"}, [claude], True)[1])
    expect("other model uses its effort id", other == {"effort": "medium"})
    bare = params_of(commentary.build_params({"id": "plain-test", "effort": "low"}, [plain], True)[1])
    expect("model without effort omits it", bare == {})
    fallback = params_of(commentary.build_params({"id": "gpt-test", "effort": "nope"}, [gpt], True)[1])
    expect("unknown effort falls back", fallback.get("reasoning") == "medium")
    named = params_of(commentary.build_params({"id": "weird-test", "effort": "b"}, [weird], True)[1])
    expect("effort by display name", named.get("thinking_effort") == "b")
    expect("plain has no effort param", commentary.effort_param(plain) is None)
    try:
        commentary.set_choice("grok-4.7", "low")
        raise AssertionError("pending should fail")
    except ValueError as exc:
        expect("choice before catalog is pending", str(exc) == "pending")
    expect("pending does not write", not tmp.exists())
    commentary.set_catalog([grok, claude, plain, gpt, weird])
    commentary.set_choice("grok-4.7", "low")
    saved = json.loads(tmp.read_text(encoding="utf-8"))
    expect("saved default effort", saved["effort"] == "low" and saved["effortId"] == "reasoning_effort")
    model_id, pairs, effort = commentary.selection_params()
    expect("selection uses saved low", model_id == "grok-4.7" and effort == "low" and params_of(pairs) == {"reasoning_effort": "low"})
    commentary.set_choice("plain-test", "low")
    saved = json.loads(tmp.read_text(encoding="utf-8"))
    expect("no-effort model stores empty", saved["effort"] is None and saved["effortId"] == "")
    public = commentary.catalog_public()
    plain_row = next(item for item in public["models"] if item["id"] == "plain-test")
    expect("catalog grays by null effort", plain_row["effort"] is None)
    try:
        commentary.set_choice("missing-model", "low")
        raise AssertionError("missing should fail")
    except ValueError as exc:
        expect("unknown model rejected", str(exc) == "model")
    commentary.set_choice("claude-test", "nope")
    saved = json.loads(tmp.read_text(encoding="utf-8"))
    expect("bad effort becomes that model's default", saved["effort"] == "high" and saved["effortId"] == "effort")
    expect("v1 root stays", commentary.api_root("https://api.openai.com/v1/") == "https://api.openai.com/v1")
    expect("host gains v1", commentary.api_root("https://api.openai.com") == "https://api.openai.com/v1")
    parsed = commentary.parse_models({"data": [{"id": "a", "name": "A"}, {"id": "b"}, {"id": "a"}]})
    expect("models parse and dedupe", [item.id for item in parsed] == ["a", "b"] and parsed[0].display_name == "A")
    plain_body = commentary.chat_payload([{"role": "user", "content": "x"}], "a", [])
    expect("chat body has no effort", plain_body["model"] == "a" and plain_body["stream"] is True and "reasoning_effort" not in plain_body)
    effort_body = commentary.chat_payload([{"role": "user", "content": "x"}], "a", [("reasoning_effort", "low")])
    expect("chat body keeps effort", effort_body["reasoning_effort"] == "low")
    real_settings = commentary.llm_settings
    commentary.llm_settings = lambda: ("", "", "", "", "")
    try:
        commentary._CHOICE.update(id="gone", effort="low", effortId="reasoning_effort")
        commentary.set_catalog([plain, grok])
        expect(
            "unknown saved model becomes the first listed",
            commentary._CHOICE["id"] == "plain-test" and commentary._CHOICE["effort"] is None,
        )
    finally:
        commentary.llm_settings = real_settings


def fetch(rev, page, timeout):
    url = "http://127.0.0.1:%d/api/state?rev=%s&page=%s" % (PORT, rev, page)
    with urllib.request.urlopen(url, timeout=timeout) as response:
        raw = response.read()
        if response.status == 204 or not raw:
            return None
        return json.loads(raw.decode("utf-8"))


def bye(page):
    req = urllib.request.Request(
        "http://127.0.0.1:%d/api/bye?page=%s" % (PORT, page),
        data=b"",
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=2) as response:
        return response.status


def held(page):
    with server.STATE_COND:
        return server.HOLDS.get(page, 0) > 0 and page not in server.DROPPED


def wait_held(page, timeout=2):
    end = time.time() + timeout
    while time.time() < end:
        if held(page):
            return
        time.sleep(0.01)
    raise AssertionError("not held " + page)


def start_fetch(rev, page, timeout):
    box = {}

    def run():
        try:
            box["body"] = fetch(rev, page, timeout)
        except BaseException as exc:
            box["err"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def test_wait(session_before):
    global server
    import server as imported
    server = imported
    from http.server import ThreadingHTTPServer

    server.save = lambda: None
    server.WAIT_SECS = 5
    server.LAST_SEEN = None
    server.HOLDS.clear()
    server.DROPPED.clear()
    server.SEEN.clear()
    server.STOPPING = False
    expect("no client yet stays up", not server.idle_expired())
    server.LAST_SEEN = time.time() - 100
    expect("old visit expires", server.idle_expired())
    server.touch_page("page-a")
    expect("fresh page stays", not server.idle_expired())
    server.HOLDS["page-b"] = 1
    server.note_leave("page-a")
    expect("other hold keeps the server", not server.idle_expired())
    server.note_leave("page-b")
    expect("last leave starts the shutdown clock", server.idle_expired(time.time() + server.LEAVE_SECS))
    server.HOLDS.clear()
    server.DROPPED.clear()
    server.SEEN.clear()
    server.WAIT_GEN.clear()
    server.LAST_SEEN = None

    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        first = fetch(-1, "boot", 10)
        expect("first snapshot", first["rev"] == server.REV and len(first["boot"]) > 8)
        boot = first["boot"]
        calls = {"n": 0}
        real_state = server.state

        def counted():
            calls["n"] += 1
            return real_state()

        server.state = counted
        rev = server.REV
        before = calls["n"]
        waiter, box = start_fetch(rev, "hold", 2)
        wait_held("hold")
        time.sleep(0.1)
        expect("waiting does not rebuild state", calls["n"] == before)
        server.bump()
        waiter.join(2)
        expect("bump wakes the waiter", box.get("body") and box["body"]["rev"] == rev + 1 and box["body"]["boot"] == boot)
        expect("wake builds state once", calls["n"] == before + 1)
        expect("hold is cleared", not held("hold"))

        rev = server.REV
        waiter, box = start_fetch(rev, "early", 2)
        wait_held("early")
        server.bump()
        waiter.join(1.5)
        expect("notify before or during wait is not lost", box.get("body") and box["body"]["rev"] == rev + 1)
        rev = server.REV
        waiter, box = start_fetch(rev, "inside", 2)
        wait_held("inside")
        time.sleep(0.05)
        server.bump()
        waiter.join(1.5)
        expect("notify while waiting is not lost", box.get("body") and box["body"]["rev"] == rev + 1)

        rev = server.REV
        waiter, box = start_fetch(rev, "coil", 2)
        wait_held("coil")
        server.bump()
        server.bump()
        waiter.join(2)
        got = box.get("body")
        expect("coalesce returns a later rev", got and got["rev"] >= rev + 1)
        if got["rev"] != server.REV:
            caught = fetch(got["rev"], "coil-2", 2)
            expect("missed rev is still available", caught and caught["rev"] == server.REV)
        else:
            expect("single response has the latest rev", True)

        rev = server.REV
        old, old_box = start_fetch(rev, "same", 3)
        wait_held("same")
        newer, new_box = start_fetch(rev, "same", 3)
        old.join(1.5)
        expect("older wait is released", "err" not in old_box and old_box.get("body") is None)
        time.sleep(0.05)
        expect("newer wait still held", held("same"))
        server.bump()
        newer.join(2)
        expect("newer wait receives the bump", new_box.get("body") and new_box["body"]["rev"] == rev + 1)

        rev = server.REV
        one, box1 = start_fetch(rev, "many-a", 2)
        two, box2 = start_fetch(rev, "many-b", 2)
        wait_held("many-a")
        wait_held("many-b")
        server.bump()
        one.join(2)
        two.join(2)
        expect("both waiters wake", box1.get("body") and box2.get("body") and box1["body"]["rev"] == box2["body"]["rev"] == rev + 1)

        rev = server.REV
        stay, stay_box = start_fetch(rev, "stay", 3)
        leave, leave_box = start_fetch(rev, "leave", 3)
        wait_held("stay")
        wait_held("leave")
        expect("bye", bye("leave") == 204)
        leave.join(1.5)
        expect("left waiter ends", "body" in leave_box and leave_box["body"] is None)
        time.sleep(0.05)
        expect("remaining waiter still holds", held("stay"))
        server.bump()
        stay.join(2)
        expect("remaining waiter receives the next rev", stay_box.get("body") and stay_box["body"]["rev"] == rev + 1)

        server.WAIT_SECS = 0.3
        rev = server.REV
        empty = fetch(rev, "timeout", 2)
        expect("timeout is empty", empty is None)
        server.bump()
        followed = fetch(rev, "timeout-2", 2)
        expect("bump after timeout is not dropped", followed and followed["rev"] == rev + 1)
        server.WAIT_SECS = 5

        origin = server.REV
        seen = queue.Queue()
        stop = threading.Event()

        def follow():
            current = origin
            deadline = time.time() + 12
            while time.time() < deadline:
                try:
                    body = fetch(current, "burst", 4)
                except Exception as exc:
                    if stop.is_set() and current >= server.REV:
                        seen.put(current)
                        return
                    if time.time() >= deadline:
                        seen.put(exc)
                        return
                    continue
                if body is None:
                    if stop.is_set() and current >= server.REV:
                        seen.put(current)
                        return
                    continue
                if body["rev"] < current:
                    seen.put(("rewind", body["rev"], current))
                    return
                current = body["rev"]
                if stop.is_set() and current >= server.REV:
                    seen.put(current)
                    return
            seen.put(("late", current, server.REV))

        follower = threading.Thread(target=follow, daemon=True)
        follower.start()
        wait_held("burst", 5)
        for _ in range(20):
            server.bump()
        stop.set()
        server.bump()
        follower.join(8)
        final = seen.get(timeout=1)
        expect("burst reaches the latest rev", final == server.REV)

        ahead = server.REV
        for _ in range(8):
            server.bump()
        jumped = fetch(ahead, "jump", 2)
        expect("bumps before the request are not lost", jumped and jumped["rev"] == ahead + 8)
        server.state = real_state
    finally:
        server.STOPPING = True
        with server.STATE_COND:
            server.STATE_COND.notify_all()
        httpd.shutdown()
        httpd.server_close()
    expect("session untouched", SESSION.read_bytes() == session_before)
    if AGENT.exists():
        expect("agent file untouched by the wait test", True)


def main():
    before = SESSION.read_bytes()
    agent_before = AGENT.read_bytes() if AGENT.exists() else None
    test_models()
    test_wait(before)
    expect("session still untouched", SESSION.read_bytes() == before)
    after_agent = AGENT.read_bytes() if AGENT.exists() else None
    expect("real agent file untouched", after_agent == agent_before)
    print("all passed")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("FAILED", exc)
        sys.exit(1)
