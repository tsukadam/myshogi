# 解説オンの文章は、commentary_prompt.txt と、モデルが呼ぶ道具で作る。
#
# 1. サーバーは局面を渡す。手順も評価も、ここでは決めない。
# 2. モデルが、判断に要る手順を自分で選び、server.py の道具で定跡とエンジンから取る。
# 3. モデルがその事実を解釈し、本文を返す。画面はその本文を出す。
# 4. 接続できないときは、本文の代わりに接続エラーを保存する。
#
# 方針と形式を変えるときは、同じフォルダの commentary_prompt.txt を直す。
# 道具の入出力を変えるときは server.py の tool_look などを直す。
# オフの「定跡は▲７六歩、△３二金です」は plain_line で、指示文は使わない。

import json
import threading
from pathlib import Path

PROMPT_PATH = Path(__file__).resolve().parent / "commentary_prompt.txt"


def load_prompt():
    """解説の指示文。編集のたびにファイルから読む。"""
    text = PROMPT_PATH.read_text(encoding="utf-8").strip()
    if not text:
        raise RuntimeError("%s が空です" % PROMPT_PATH.name)
    return text


def marked(side, kif):
    if not kif:
        return ""
    return ("▲" if side == "sente" else "△") + kif


def concept_of(steps, starter):
    """手順から、解説に使える概念だけを取る。有利不利はここでは決めない。"""
    for index, step in enumerate(steps):
        if step.get("capture_owner") != starter or step.get("side") == starter:
            continue
        if step.get("capture") not in ("角", "馬", "飛", "龍", "金", "銀", "玉"):
            continue
        nxt = steps[index + 1] if index + 1 < len(steps) else None
        recaptured = bool(nxt and nxt.get("capture") and nxt.get("to") == step.get("to"))
        if step.get("capture") in ("角", "馬") and recaptured:
            return "角交換"
        if not recaptured:
            return "駒損:" + step["capture"]
    return None


def sente_phrase(value):
    """先手から見た評価。先手+48。数字に「です」は付けない。"""
    return "先手%+d" % int(value)


def kif_parts(kif):
    """棋譜表記を、マス・駒・成に分ける。打ち駒は分けない。"""
    text = kif or ""
    suffix = ""
    if text.endswith("不成"):
        suffix = "不成"
        text = text[:-2]
    elif text.endswith("成"):
        suffix = "成"
        text = text[:-1]
    if text.endswith("打") or text.startswith("同") or not text:
        return None
    return text[:-1], text[-1:], suffix


def interrupted_kif(kif, previous):
    """間に文を挟むときの同表記。２四歩を取り返す手は２四同歩。"""
    current = kif_parts(kif)
    prior = kif_parts(previous)
    if not current or not prior or not current[0] or current[0] != prior[0]:
        return kif
    return current[0] + "同" + current[1] + current[2]


def sequence_kif(step, previous):
    """直前と同じマスへ取った手は、２四歩ではなく同歩と書く。"""
    kif = step.get("kif") or ""
    if not previous or step.get("to") is None or step.get("to") != previous.get("to"):
        return kif
    bare = kif.replace("不成", "")
    suffix = ""
    if "不成" in kif:
        suffix = "不成"
    elif bare.endswith("成"):
        suffix = "成"
        bare = bare[:-1]
    if bare.endswith("打") or not bare:
        return kif
    return "同" + bare[-1:] + suffix


def plain_line(steps, role):
    """分岐の機械文。あなたの手は初手と応手だけ。ほかは定跡手か候補手かで書き分ける。"""
    names = []
    previous = None
    for step in steps:
        names.append(marked(step["side"], sequence_kif(step, previous)))
        previous = step
    names = [name for name in names if name]
    if not names:
        return "続く手順はありません。"
    if role == "played":
        text = "あなたの手は%sです。" % names[0]
        if len(names) > 1:
            text += "%sと続きます。" % names[1]
        return text
    head = names[0]
    rest = "、".join(names[1:])
    if role == "read":
        if rest:
            return "%sのあと%sと続きます。" % (head, rest)
        return "%sは候補手です。" % head
    text = "%sは定跡の範囲。" % head
    if rest:
        text += "%sと続きます。" % rest
    return text


# 解説の往復は OpenAI 互換のチャットAPI。サービスごとの SDK は持たない。
EFFORT_KEYS = ("reasoning_effort", "effort", "reasoning")
AGENT_PATH = Path(__file__).resolve().parent / "agent.json"
OFFLINE = "解説に接続できませんでした。"
_AGENT_LOCK = threading.Lock()
_CHOICE = {"id": "", "effort": None, "effortId": ""}
_CATALOG = {"ready": False, "models": []}


def _write_choice(payload):
    path = AGENT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_choice():
    """前回選んだモデル。ファイルがなければ空のまま。"""
    if not AGENT_PATH.is_file():
        return
    try:
        data = json.loads(AGENT_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    model_id = data.get("id")
    if not isinstance(model_id, str) or not model_id.strip():
        return
    effort = data.get("effort")
    if effort is not None and not isinstance(effort, str):
        effort = None
    effort_id = data.get("effortId") if isinstance(data.get("effortId"), str) else ""
    with _AGENT_LOCK:
        _CHOICE["id"] = model_id.strip()
        _CHOICE["effort"] = effort or None
        _CHOICE["effortId"] = effort_id


def choice_public():
    with _AGENT_LOCK:
        return {"id": _CHOICE["id"], "effort": _CHOICE["effort"]}


def effort_param(model):
    """エフォートに当たる項目。モデルによって id が違う。無ければ None。"""
    params = list(getattr(model, "parameters", ()) or ())
    for key in EFFORT_KEYS:
        for param in params:
            if getattr(param, "id", "") == key and list(getattr(param, "values", ()) or ()):
                return param
    for param in params:
        if not list(getattr(param, "values", ()) or ()):
            continue
        label = getattr(param, "display_name", "") or ""
        if "effort" in label.lower() or "エフォート" in label:
            return param
    return None


def _variant_defaults(model):
    variants = list(getattr(model, "variants", ()) or ())
    picked = None
    for variant in variants:
        if getattr(variant, "is_default", False):
            picked = variant
            break
    if picked is None and variants:
        picked = variants[0]
    found = {}
    if picked is None:
        return found
    for item in getattr(picked, "params", ()) or ():
        found[item.id] = item.value
    return found


def _effort_default(model, param):
    if param is None:
        return None
    allowed = [item.value for item in (param.values or ()) if getattr(item, "value", "")]
    chosen = _variant_defaults(model).get(param.id)
    if chosen in allowed:
        return chosen
    return allowed[0] if allowed else None


def build_params(choice, models, ready):
    """解説に渡す (モデルid, [(項目, 値), ...], エフォート)。エフォート以外は送らない。"""
    model_id = str((choice or {}).get("id") or "").strip()
    effort = (choice or {}).get("effort") or None
    if effort == "":
        effort = None
    stored_effort_id = str((choice or {}).get("effortId") or "")
    model = None
    for item in models or []:
        if getattr(item, "id", None) == model_id:
            model = item
            break
    if model is None:
        if effort and stored_effort_id:
            return model_id, [(stored_effort_id, effort)], effort
        return model_id, [], effort or ""
    param = effort_param(model)
    if param is None:
        return model_id, [], ""
    allowed = [item.value for item in (param.values or ())]
    chosen = effort if effort in allowed else _effort_default(model, param)
    if not chosen:
        return model_id, [], ""
    return model_id, [(param.id, chosen)], chosen


def selection_params():
    with _AGENT_LOCK:
        choice = dict(_CHOICE)
        models = list(_CATALOG["models"])
        ready = _CATALOG["ready"]
    return build_params(choice, models, ready)


def _normalize_locked():
    model = next((item for item in _CATALOG["models"] if item.id == _CHOICE["id"]), None)
    if model is None:
        if not _CATALOG["models"]:
            return False
        nxt = preferred_id(_CATALOG["models"])
        if not nxt or nxt == _CHOICE["id"]:
            return False
        _CHOICE["id"] = nxt
        _CHOICE["effort"] = None
        _CHOICE["effortId"] = ""
        return True
    param = effort_param(model)
    changed = False
    if param is None:
        if _CHOICE["effort"] is not None or _CHOICE["effortId"]:
            _CHOICE["effort"] = None
            _CHOICE["effortId"] = ""
            changed = True
        return changed
    allowed = [item.value for item in (param.values or ())]
    if _CHOICE["effort"] not in allowed:
        _CHOICE["effort"] = _effort_default(model, param)
        changed = True
    if _CHOICE["effortId"] != param.id:
        _CHOICE["effortId"] = param.id
        changed = True
    return changed


def set_catalog(models):
    with _AGENT_LOCK:
        _CATALOG["models"] = list(models or [])
        _CATALOG["ready"] = True
        changed = _normalize_locked()
        payload = dict(_CHOICE) if changed else None
    if payload:
        _write_choice(payload)


def set_choice(model_id, effort):
    """一覧にあるモデルだけを覚える。エフォートが無いモデルでは空にする。"""
    model_id = str(model_id or "").strip()
    if effort is not None:
        effort = str(effort).strip() or None
    if not model_id or len(model_id) > 200:
        raise ValueError("model")
    with _AGENT_LOCK:
        if not _CATALOG["ready"]:
            raise ValueError("pending")
        models = list(_CATALOG["models"])
    model = next((item for item in models if item.id == model_id), None)
    if model is None:
        raise ValueError("model")
    param = effort_param(model)
    if param is None:
        stored = None
        effort_id = ""
    else:
        allowed = [item.value for item in param.values]
        stored = effort if effort in allowed else _effort_default(model, param)
        effort_id = param.id
    with _AGENT_LOCK:
        _CHOICE["id"] = model_id
        _CHOICE["effort"] = stored
        _CHOICE["effortId"] = effort_id
        payload = dict(_CHOICE)
    _write_choice(payload)
    return {"id": model_id, "effort": stored}


def catalog_public():
    with _AGENT_LOCK:
        ready = _CATALOG["ready"]
        models = list(_CATALOG["models"])
        current = {"id": _CHOICE["id"], "effort": _CHOICE["effort"]}
    items = []
    for model in models:
        param = effort_param(model)
        if param is None:
            effort = None
        else:
            effort = {
                "id": param.id,
                "values": [
                    {"value": item.value, "name": getattr(item, "display_name", "") or item.value}
                    for item in param.values
                    if getattr(item, "value", "")
                ],
                "default": _effort_default(model, param) or "",
            }
        items.append({
            "id": model.id,
            "name": getattr(model, "display_name", "") or model.id,
            "effort": effort,
        })
    return {"ready": ready, "current": current, "models": items}


class ListedModel:
    def __init__(self, mid, name="", parameters=(), variants=()):
        self.id = mid
        self.display_name = name or mid
        self.parameters = parameters
        self.variants = variants


def key_file():
    return Path(__file__).resolve().parent / ".env"


def read_env():
    """gui/.env の名前と値。値はログに出さない。"""
    found = {}
    path = key_file()
    if not path.is_file():
        return found
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        name, value = text.split("=", 1)
        found[name.strip()] = value.strip().strip('"').strip("'")
    return found


def local_config():
    """このPCだけのパスとモデル。鍵は入れない。"""
    path = Path(__file__).resolve().parent / "local.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _llm_pick():
    """環境変数、local.json、プロセス環境の順。鍵の値は呼び出し側がログへ出さない。"""
    import os

    file_env = read_env()
    local = local_config()

    def pick(env_name, local_name=""):
        if file_env.get(env_name):
            return file_env[env_name]
        if local_name and str(local.get(local_name) or "").strip():
            return str(local[local_name]).strip()
        return os.environ.get(env_name, "").strip()

    return pick, file_env


def llm_settings():
    """接続先、キー、モデル、エフォート。公開用の見本は空で、値はこのPCのファイルだけ。"""
    import os

    pick, file_env = _llm_pick()
    key = pick("LLM_API_KEY") or file_env.get("CURSOR_API_KEY") or os.environ.get("CURSOR_API_KEY", "").strip()
    return (
        pick("LLM_BASE_URL", "llmBase").rstrip("/"),
        key,
        pick("LLM_MODEL", "llmModel"),
        pick("LLM_EFFORT", "llmEffort"),
        pick("LLM_EFFORT_ID", "llmEffortId") or "reasoning_effort",
    )


def llm_route():
    """cursor / http / 空。空の llmBase は Cursor にしない。"""
    pick, _file_env = _llm_pick()
    provider = pick("LLM_PROVIDER", "llmProvider").strip().lower()
    base = pick("LLM_BASE_URL", "llmBase").rstrip("/")
    if provider == "cursor":
        return "cursor"
    if provider in ("openai", "http"):
        return "http"
    if base:
        return "http"
    return ""


def api_root(base):
    root = str(base or "").strip().rstrip("/")
    if not root:
        raise RuntimeError("LLM_BASE_URL missing")
    if root.endswith("/v1"):
        return root
    return root + "/v1"


def preferred_id(models):
    _base, _key, env_model, _effort, _effort_id = llm_settings()
    ids = [item.id for item in models or []]
    if env_model and env_model in ids:
        return env_model
    return ids[0] if ids else ""


def parse_models(payload):
    rows = None
    if isinstance(payload, dict):
        rows = payload.get("data")
        if rows is None:
            rows = payload.get("models")
    models = []
    seen = set()
    for item in rows or []:
        if isinstance(item, str):
            mid, name = item, item
        elif isinstance(item, dict):
            mid = str(item.get("id") or item.get("name") or "").strip()
            name = str(item.get("name") or item.get("id") or "").strip()
        else:
            continue
        if not mid or mid in seen:
            continue
        seen.add(mid)
        models.append(ListedModel(mid, name))
    return models


def chat_payload(messages, model_id, pairs):
    body = {"model": model_id, "messages": list(messages), "stream": True}
    for key, value in pairs or []:
        if value:
            body[key] = value
    return body


def _windows_pipe_selector():
    """Windows の select はパイプを待てない。ブリッジの起動待ちだけ、読めなければ少し寝る。"""
    import selectors
    import time

    if getattr(selectors.SelectSelector, "_myshogi_pipe", False):
        return
    original = selectors.SelectSelector.select

    def select(self, timeout=None):
        try:
            return original(self, timeout)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 10038:
                raise
            time.sleep(0.05 if timeout is None else min(0.05, max(timeout, 0)))
            return []

    selectors.SelectSelector.select = select
    selectors.SelectSelector._myshogi_pipe = True


_CURSOR_TOOLS_OFF = (
    "adopt", "aiAttribution", "applyAgentDiff", "askQuestion", "await",
    "blameByFilePath", "communicateUpdate", "computerUse", "connectScm",
    "createAgent", "createGoal", "createPlan", "delete", "edit", "editPrLabels",
    "fetch", "fetchCloudAgentData", "generateImage", "getAgentStatus",
    "getMcpTools", "getPrCodeTour", "glob", "grep", "listMcpResources", "ls",
    "mcp", "mcpAuth", "piBash", "piEdit", "piFind", "piGrep", "piLs", "piRead",
    "piWrite", "prManagement", "read", "readAgentTranscript", "readCanvas",
    "readLints", "readMcpResource", "readTodos", "recordCiInvestigationFindings",
    "recordScreen", "reflect", "replaceEnv", "reportBug", "reportBugfixResults",
    "searchConversations", "semSearch", "sendFinalSummary", "sendMessage",
    "sendToAgent", "sendToUser", "setActiveBranch", "setupVmEnvironment",
    "shell", "startGrindExecution", "startGrindPlanning", "stopAgent",
    "switchMode", "task", "truncated", "updateGoal", "updatePrCodeTour",
    "updateTodos", "webFetch", "webSearch", "writeCanvas", "writeShellStdin",
)


def require_cursor_sdk():
    """cursor を選んだ人だけが入れる。未導入なら、ここで分かるエラーにする。"""
    try:
        import cursor_sdk
    except ImportError:
        raise RuntimeError("cursor sdk missing") from None
    return cursor_sdk


def cursor_models(key):
    _windows_pipe_selector()
    sdk = require_cursor_sdk()
    return sdk.Cursor.models.list(api_key=key or None)


def close_bridge():
    try:
        from cursor_sdk import close_default_client

        close_default_client()
    except Exception:
        pass


def release_bridge():
    """解説が動いていなければ、橋のプロセスを終わらせる。"""
    with _LIVE_LOCK:
        thread = _LIVE.get("thread")
        if thread is not None and thread.is_alive():
            return
    close_bridge()


class CursorChat:
    """キーのサービスへ、今までと同じ窓口で文を送る。"""

    def __init__(self, agent):
        self.agent = agent
        self.model_id = ""
        self.effort_name = ""
        self.turns = 0
        self.usage = {}
        self.billing = {}
        self.billing_error = ""

    def complete(self, prompt, on_text, call):
        run = self.agent.send(prompt)
        call.response = run
        for event in run.events():
            if call.cancelled:
                raise Stopped()
            update = getattr(event, "interaction_update", None)
            if update is not None and getattr(update, "type", "") == "text-delta":
                chunk = getattr(update, "text", "") or ""
                if chunk and on_text:
                    on_text(len(chunk))
        self.turns += 1
        counted = _counts_from_token_usage(getattr(run, "usage", None))
        if counted:
            self.usage = _merge_counts(self.usage, counted)
        self._take_billing()
        text = (getattr(run, "result", None) or "").strip()
        if getattr(run, "status", "") != "finished" or not text:
            raise RuntimeError("status %s" % getattr(run, "status", ""))
        return text

    def _take_billing(self):
        """請求 API の累計。返答に付くトークンとは混ぜない。使えないアカウントでは一度だけ試す。"""
        if self.billing_error == "feature_unavailable":
            return
        try:
            report = self.agent.get_usage()
        except Exception as exc:
            if not self.billing:
                self.billing_error = _short_usage_error(exc)
            return
        counts = _counts_from_token_usage(getattr(report, "usage", None))
        cost = getattr(report, "cost", None)
        if cost is not None:
            counts["raw_cost_cents"] = getattr(cost, "raw_cost_cents", 0) or 0
            counts["charged_cents"] = getattr(cost, "charged_cents", 0) or 0
        if counts:
            self.billing = counts
            self.billing_error = ""


def open_cursor(model_id, pairs, key):
    import os
    import tempfile

    sdk = require_cursor_sdk()
    _windows_pipe_selector()
    folder = os.path.join(tempfile.gettempdir(), "myshogi-commentary")
    os.makedirs(folder, exist_ok=True)
    agent = sdk.Agent.create(
        sdk.AgentOptions(
            model=sdk.ModelSelection(
                id=model_id,
                params=tuple(sdk.ModelParameterValue(id=name, value=value) for name, value in pairs),
            ),
            api_key=key or None,
            disallowed_tools=list(_CURSOR_TOOLS_OFF),
            local=sdk.LocalAgentOptions(cwd=folder),
        )
    )
    chat = CursorChat(agent)
    chat.model_id = model_id
    return chat


def load_catalog():
    """接続先のモデル一覧。http はその URL の /models、cursor は Cursor の一覧。"""
    import time

    try:
        route = llm_route()
        base, key, _model, _effort, _effort_id = llm_settings()
        if route == "http" and not base:
            print("models failed: settings missing", flush=True)
            set_catalog([])
            return
        if route == "cursor" and not key:
            print("models failed: settings missing", flush=True)
            set_catalog([])
            return
        if route == "cursor":
            try:
                require_cursor_sdk()
            except RuntimeError:
                print("models failed: cursor sdk missing", flush=True)
                set_catalog([])
                return
        if route not in ("http", "cursor"):
            print("models failed: settings missing", flush=True)
            set_catalog([])
            return
        delay = 1.0
        for _attempt in range(6):
            try:
                if route == "http":
                    payload = http_json("GET", api_root(base) + "/models", None, key, 30)
                    models = parse_models(payload)
                else:
                    models = cursor_models(key)
                set_catalog(models)
                print("models %d" % len(models), flush=True)
                return
            except Exception as exc:
                print("models failed: %s" % type(exc).__name__, flush=True)
                time.sleep(delay)
                delay = min(delay * 2, 8)
        set_catalog([])
    finally:
        release_bridge()


load_choice()


def offline_text(exc):
    """モデルに届かなかったとき。解説の文には見せない。"""
    detail = str(exc)
    if "llm provider missing" in detail:
        return OFFLINE + "gui/local.json の llmProvider がありません。"
    if "llm key missing" in detail:
        return OFFLINE + "gui/.env の LLM_API_KEY がありません。"
    if "cursor sdk missing" in detail:
        return OFFLINE + "cursor のときは python -m pip install cursor-sdk==1.0.32 を入れる。"
    if "llm settings missing" in detail or "LLM_BASE_URL" in detail:
        return OFFLINE + "gui/local.json の llmBase がありません。"
    if "LLM_MODEL" in detail:
        return OFFLINE + "モデルが選ばれていません。"
    if "HTTP 401" in detail or "HTTP 403" in detail:
        return OFFLINE + "%s の LLM_API_KEY が通りません。" % key_file().name
    return OFFLINE


def is_offline(text):
    return str(text or "").startswith(OFFLINE)


def http_json(method, url, payload, key, timeout):
    """JSON を送って JSON を受け取る。本文に鍵が出ても、ここから先へは渡さない。"""
    import json as json_lib
    import urllib.error
    import urllib.request

    data = None if payload is None else json_lib.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = "Bearer " + key
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError("HTTP %s" % exc.code) from None
    return json_lib.loads(raw.decode("utf-8"))


class HttpCall:
    def __init__(self):
        self.response = None
        self.cancelled = False

    def cancel(self):
        self.cancelled = True
        response = self.response
        if response is None:
            return
        cancel = getattr(response, "cancel", None)
        if callable(cancel):
            try:
                cancel()
            except Exception:
                pass
            return
        close = getattr(response, "close", None)
        if not callable(close):
            return
        try:
            close()
        except Exception:
            pass


class Chat:
    """一つの解説でやり取りする文の列。"""

    def __init__(self, model_id, pairs):
        self.model_id = model_id
        self.effort_name = ""
        self.pairs = list(pairs or [])
        self.messages = []
        self.turns = 0
        self.usage = {}

    def complete(self, prompt, on_text, call):
        self.messages.append({"role": "user", "content": prompt})
        text, usage = complete_chat(self.messages, self.model_id, self.pairs, call, on_text)
        self.turns += 1
        if usage:
            self.usage = _merge_counts(self.usage, usage)
        self.messages.append({"role": "assistant", "content": text})
        return text


def _message_text(payload):
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if not choices:
        raise RuntimeError("empty choices")
    first = choices[0] or {}
    message = first.get("message") or {}
    content = message.get("content")
    if content is None:
        content = first.get("text") or ""
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    return str(content or "")


def _usage_of(payload):
    usage = payload.get("usage") if isinstance(payload, dict) else None
    return dict(usage) if isinstance(usage, dict) else {}


def _take_delta(payload, parts, usage_box):
    usage = _usage_of(payload)
    if usage:
        usage_box.clear()
        usage_box.update(usage)
    choices = payload.get("choices") or []
    if not choices:
        return
    delta = (choices[0] or {}).get("delta") or {}
    piece = delta.get("content") or ""
    if isinstance(piece, list):
        piece = "".join(part.get("text", "") for part in piece if isinstance(part, dict))
    if piece:
        parts.append(piece)


def open_http(method, url, payload, key, timeout):
    import json as json_lib
    import urllib.error
    import urllib.request

    data = None if payload is None else json_lib.dumps(payload).encode("utf-8")
    headers = {"Accept": "text/event-stream, application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = "Bearer " + key
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise RuntimeError("HTTP %s" % exc.code) from None


def read_reply(response, on_text, call):
    import json as json_lib

    parts = []
    usage = {}

    def absorb(payload):
        before = "".join(parts)
        _take_delta(payload, parts, usage)
        if not parts and payload.get("choices"):
            text = _message_text(payload)
            if text:
                parts.append(text)
        grown = "".join(parts)[len(before):]
        if grown and on_text:
            on_text(len(grown))

    first = response.readline()
    if not first:
        raise RuntimeError("empty reply")
    if first.lstrip().startswith(b"data:"):
        pending = [first]
        while True:
            if call.cancelled:
                raise Stopped()
            line = pending.pop(0) if pending else response.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped or stripped.startswith(b":"):
                continue
            if not stripped.startswith(b"data:"):
                continue
            data = stripped[5:].strip()
            if data == b"[DONE]":
                break
            absorb(json_lib.loads(data.decode("utf-8")))
    else:
        raw = first + response.read()
        if call.cancelled:
            raise Stopped()
        absorb(json_lib.loads(raw.decode("utf-8")))
    text = "".join(parts).strip()
    if not text:
        raise RuntimeError("empty reply")
    return text, usage


def complete_chat(messages, model_id, pairs, call, on_text):
    if call.cancelled:
        raise Stopped()
    base, key, _model, _effort, _effort_id = llm_settings()
    if not base:
        raise RuntimeError("llm settings missing")
    if not model_id:
        raise RuntimeError("LLM_MODEL missing")
    url = api_root(base) + "/chat/completions"
    response = open_http("POST", url, chat_payload(messages, model_id, pairs), key, 600)
    call.response = response
    try:
        if call.cancelled:
            raise Stopped()
        return read_reply(response, on_text, call)
    except Exception:
        if call.cancelled:
            raise Stopped()
        raise
    finally:
        try:
            response.close()
        except Exception:
            pass


_FILE_OUT = "１２３４５６７８９"
_RANK_OUT = "一二三四五六七八九"
_DIGIT = {ch: (index % 9) + 1 for index, ch in enumerate("123456789１２３４５６７８９")}
_NUMBER = set("0123456789０１２３４５６７８９")
_SQUARE_NEXT = set("のへにをはがでと、。．！？ \n\t）」』】歩香桂銀金角飛王玉と杏圭全馬龍竜右左上引寄直成打")
_SIGN = set("+-＋－")


def fix_squares(text):
    """７７のように段まで数字のマスを、７七に直す。"""
    body = text or ""
    out = []
    index = 0
    while index < len(body) - 1:
        file_no = _DIGIT.get(body[index])
        rank_no = _DIGIT.get(body[index + 1])
        nxt = body[index + 2] if index + 2 < len(body) else ""
        prev = body[index - 1] if index else ""
        if (
            file_no
            and rank_no
            and prev not in _NUMBER
            and prev not in _SIGN
            and (not nxt or nxt in _SQUARE_NEXT)
        ):
            out.append(_FILE_OUT[file_no - 1])
            out.append(_RANK_OUT[rank_no - 1])
            index += 2
            continue
        out.append(body[index])
        index += 1
    if index < len(body):
        out.append(body[index])
    return "".join(out)


def close_sentence(text):
    """足りない文末だけ「。」を足す。「です」は足さない。"""
    body = fix_squares((text or "").strip())
    if not body or is_offline(body) or body.endswith("。"):
        return body
    return body + "。"


class Stopped(Exception):
    pass


def _safe_cancel(run):
    try:
        run.cancel()
    except Exception:
        pass


import threading

_LIVE_LOCK = threading.Lock()
_LIVE = {"thread": None, "run": None}


def halt_study():
    """今の返事に中断を送る。戻るのは待たない。"""
    import threading

    with _LIVE_LOCK:
        run = _LIVE.get("run")
        thread = _LIVE.get("thread")
    if run is None and (thread is None or not thread.is_alive()):
        return
    print("study halt", flush=True)
    if run is not None:
        threading.Thread(target=_safe_cancel, args=(run,), daemon=True).start()


def wait_study(seconds=2.0):
    """前の返事が残っていたら、短いあいだだけ待つ。残るなら橋を切って次へ進む。"""
    import time

    with _LIVE_LOCK:
        thread = _LIVE.get("thread")
    if thread is None or not thread.is_alive():
        return
    deadline = time.time() + seconds
    while thread.is_alive() and time.time() < deadline:
        thread.join(0.2)
    if not thread.is_alive():
        return
    print("study halt request", flush=True)
    halt_study()
    close_bridge()
    thread.join(3.0)


def _bounded(fn, seconds, stopped=None):
    """呼んだ先が戻らなくても、待ちだけは打ち切る。中断の連絡が戻るのを待たない。"""
    import threading
    import time

    box = {}

    def work():
        try:
            box["result"] = fn()
        except Exception as exc:
            box["error"] = exc

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    deadline = time.time() + seconds
    while thread.is_alive():
        if stopped and stopped():
            raise Stopped()
        if time.time() >= deadline:
            raise TimeoutError("model timeout")
        thread.join(0.4)
    if box.get("error"):
        raise box["error"]
    return box.get("result")


def _tool_label(call):
    if not isinstance(call, dict):
        return ""
    for key in ("name", "toolName", "tool"):
        value = call.get(key)
        if isinstance(value, str) and value:
            return value[:40]
    return ",".join(list(call)[:4])[:40]


def _event_part(event):
    """流れの1件を、思考・本文・道具・その他に分ける。"""
    update = getattr(event, "interaction_update", None)
    if update is not None and not isinstance(update, dict):
        kind = getattr(update, "type", "") or ""
        if kind == "thinking-delta":
            return "thinking", len(getattr(update, "text", "") or ""), ""
        if kind == "text-delta":
            return "text", len(getattr(update, "text", "") or ""), ""
        if kind == "thinking-completed":
            return "thinking", 0, "think_ms=%s" % getattr(update, "thinking_duration_ms", 0)
        if kind in ("tool-call-started", "partial-tool-call", "tool-call-completed"):
            return "tool", 0, _tool_label(getattr(update, "tool_call", None))
        return "other", 0, kind or "update"
    message = getattr(event, "sdk_message", None)
    if message is not None:
        kind = getattr(message, "type", "") or ""
        if kind == "thinking":
            return "thinking", len(getattr(message, "text", "") or ""), ""
        if kind == "assistant":
            chars = 0
            content = getattr(getattr(message, "message", None), "content", ()) or ()
            for block in content:
                chars += len(getattr(block, "text", "") or "")
            return "text", chars, ""
        if kind == "tool_call":
            return "tool", 0, str(getattr(message, "name", "") or "")[:40]
        return "other", 0, kind or "message"
    return "other", 0, getattr(event, "kind", "") or "event"


def _format_parts(parts):
    if not parts:
        return "parts=none"
    bits = ["wait=%.1fs" % parts["wait"]]
    for name in ("thinking", "text", "tool", "other"):
        slot = parts["buckets"][name]
        if slot["n"] or slot["s"] >= 0.05:
            bits.append("%s=%.1fs/%dev/%dc" % (name, slot["s"], slot["n"], slot["c"]))
    if parts["notes"]:
        bits.append("note=" + ",".join(parts["notes"]))
    return " ".join(bits)


def _send(agent, prompt, stopped=None):
    """返事の流れを見る。届いているあいだは待つ。止まったときだけ打ち切る。"""
    import threading
    import time

    silent_s = 240
    limit_s = 600
    box = {
        "events": 0,
        "touch": time.time(),
        "done": False,
        "parts": {"wait": 0.0, "buckets": {}, "notes": []},
    }
    for name in ("thinking", "text", "tool", "other"):
        box["parts"]["buckets"][name] = {"n": 0, "s": 0.0, "c": 0}

    call = HttpCall()
    box["run"] = call

    def work():
        try:
            begun = time.time()

            def on_text(chars):
                now = time.time()
                box["events"] += 1
                box["touch"] = now
                slot = box["parts"]["buckets"]["text"]
                slot["n"] += 1
                slot["s"] += now - box.get("prev", begun)
                slot["c"] += chars
                box["prev"] = now

            box["prev"] = begun
            text = agent.complete(prompt, on_text, call)
            box["parts"]["wait"] = time.time() - begun
            if not text:
                raise RuntimeError("empty reply")
            box["result"] = text
        except Exception as exc:
            box["error"] = exc
        finally:
            with _LIVE_LOCK:
                if _LIVE.get("thread") is threading.current_thread():
                    _LIVE["thread"] = None
                    _LIVE["run"] = None
            box["done"] = True

    thread = threading.Thread(target=work, daemon=True)
    with _LIVE_LOCK:
        _LIVE["thread"] = thread
        _LIVE["run"] = call
    thread.start()
    started = time.time()
    while not box["done"]:
        if stopped and stopped():
            run = box.get("run")
            if run is not None:
                threading.Thread(target=_safe_cancel, args=(run,), daemon=True).start()
            raise Stopped()
        now = time.time()
        silent = now - box["touch"]
        total = now - started
        quiet_limit = silent_s if box["events"] else limit_s
        if silent >= quiet_limit or total >= limit_s:
            run = box.get("run")
            if run is not None:
                threading.Thread(target=_safe_cancel, args=(run,), daemon=True).start()
            print(
                "study reply stalled events=%s silent=%.0f total=%.0f %s"
                % (box["events"], silent, total, _format_parts(box.get("parts"))),
                flush=True,
            )
            raise TimeoutError("model timeout")
        thread.join(0.4)
    if box.get("error"):
        raise box["error"]
    head = " ".join((box["result"] or "").split())[:120]
    print(
        "study reply done events=%s total=%.0f %s" % (box["events"], time.time() - started, _format_parts(box.get("parts"))),
        flush=True,
    )
    print("study reply head %s" % head, flush=True)
    return box["result"]


def _tool_lines(text):
    found = []
    for raw in text.splitlines():
        line = raw.strip().strip("`").strip()
        if line.startswith("TOOL "):
            found.append(line)
    return found


def _parse_tool(line):
    parts = line.split()
    if len(parts) < 2:
        return "", {}
    args = {"line": []}
    index = 2
    while index < len(parts):
        key = parts[index]
        if key in ("plies", "count", "move") and index + 1 < len(parts):
            args[key] = parts[index + 1]
            index += 2
        else:
            args["line"].append(key)
            index += 1
    return parts[1], args


def _run_tools(jobs, dispatch, names, stopped):
    """一つの返事に並んだ道具は、同時に叩く。"""
    import threading
    import time

    results = [None] * len(jobs)
    threads = []

    def run_job(index, name, args, line):
        started_tool = time.time()
        try:
            if name not in names:
                results[index] = "%s は使えない。look moves read candidates play だけ。" % (name or line)
                return
            try:
                results[index] = "%s の結果。%s" % (name, dispatch(name, args))
            except Exception as exc:
                results[index] = "%s は取れなかった。%s" % (name, exc)
        finally:
            print("study time tool %s %.3fs" % (name, time.time() - started_tool), flush=True)

    for index, (name, args, line) in enumerate(jobs):
        if name is None:
            results[index] = args
            continue
        thread = threading.Thread(target=run_job, args=(index, name, args, line), daemon=True)
        thread.start()
        threads.append(thread)
    while any(thread.is_alive() for thread in threads):
        if stopped and stopped():
            raise Stopped()
        for thread in threads:
            thread.join(0.2)
    return [item for item in results if item]


def _collect(agent, prompt, dispatch, names, used, budget, stopped, nudge):
    import time

    text = _send(agent, prompt, stopped)
    nudges = 0
    rounds = 0
    while rounds < budget + 4:
        rounds += 1
        if stopped and stopped():
            raise Stopped()
        calls = _tool_lines(text)
        if not calls:
            if nudge and used == 0 and nudges < 2:
                nudges += 1
                text = _send(agent, "TOOL の行が無い。先に TOOL look だけを1行返す。", stopped)
                continue
            return text, used
        jobs = []
        for line in calls:
            if stopped and stopped():
                raise Stopped()
            if used >= budget:
                jobs.append((None, "呼び出しは%d回まで。ここまでの事実で解説を書く。" % budget, line))
                break
            name, args = _parse_tool(line)
            used += 1
            print("study tool %s" % name, flush=True)
            jobs.append((name, args, line))
        chunks = _run_tools(jobs, dispatch, names, stopped)
        text = _send(
            agent,
            "\n".join(chunks)
            + "\nまだ要るなら TOOL の行だけを返す。足りたら解説の本文だけを返す。評価の数字は書かない。",
            stopped,
        )
    kept = [line for line in text.splitlines() if not line.strip().startswith("TOOL")]
    text = "\n".join(kept).strip() or "ここまでの事実では、いいのか悪いのかは分かりませんでした。"
    return text, used


def question_brief(base, essay, chat):
    """同じ局面と探索を土台に、これまでの文へ質問の答えを頼む。"""
    prior = list(chat or [])
    question = ""
    if prior and prior[-1].get("role") == "user":
        question = prior[-1].get("text") or ""
        prior = prior[:-1]
    if (essay or "").strip():
        lines = ["解説: %s" % fix_squares(essay)]
    else:
        lines = ["解説: まだ無い。質問には、局面の事実で答える。"]
    for item in prior:
        who = "質問" if item.get("role") == "user" else "答え"
        said = item.get("text") or ""
        if who == "答え":
            said = fix_squares(said)
        lines.append("%s: %s" % (who, said))
    return (
        (base or "")
        + "\n\n頼まれ方: 質問\n"
        + "上は、この解説を作ったときと同じ局面と探索の上限である。道具も同じものを使ってよい。\n"
        + "いま書くのは、下の質問への答えである。比較や候補の文章を書き直さない。\n"
        + "評価の数字は書かない。答えの本文だけを返す。\n"
        + "これまでの文:\n"
        + "\n".join(lines)
        + "\n質問: %s\n" % question
    )


def _usage_kind(brief):
    body = brief or ""
    for name in ("質問", "比較", "候補", "局面"):
        if "頼まれ方: %s" % name in body:
            return name
    return "解説"


_BASIS = {
    "cursor-run-usage": (
        "Cursor の返答に付く TokenUsage。send ごとの数を、この解説の中で足す。"
        "input_tokens、output_tokens、cache_read_tokens、cache_write_tokens は別枠。"
        "total_tokens はその4つの合計。reasoning_tokens は output_tokens の内数で、total には足さない。"
        "費用は含まない。請求 API の数とは別の数え方。"
    ),
    "cursor-get-usage": (
        "Cursor の GetUsage。エージェント全体の累計。"
        "input_tokens、output_tokens、cache_read_tokens、cache_write_tokens は別枠。"
        "total_tokens はその4つの合計。reasoning_tokens は output_tokens の内数で、total には足さない。"
        "raw_cost_cents は割引前で、リクエスト課金のときは 0。"
        "charged_cents は割引と Cursor Token Fee 込みの請求。"
        "プラン内、BYOK、クレジットでは 0 になり得る。費用は直後には未着のことがある。"
    ),
    "chat-completions-usage": (
        "その接続先が chat/completions の usage に返した項目を、呼び出しごとに足す。"
        "項目名と、キャッシュや思考が内数か別枠かは、その会社の定義のまま。"
        "OpenAI 互換では prompt_tokens と completion_tokens の和が total_tokens で、"
        "cached_tokens と reasoning_tokens は内数であることが多い。"
    ),
}


def _merge_counts(base, extra):
    """数値は足し、入れ子の usage も同じように足す。会社ごとの項目名はそのまま残す。"""
    merged = dict(base or {})
    for key, value in (extra or {}).items():
        if isinstance(value, bool):
            merged[key] = value
        elif isinstance(value, (int, float)):
            previous = merged.get(key, 0)
            if isinstance(previous, bool) or not isinstance(previous, (int, float)):
                merged[key] = value
            else:
                merged[key] = previous + value
        elif isinstance(value, dict):
            nested = merged.get(key)
            merged[key] = _merge_counts(nested if isinstance(nested, dict) else {}, value)
        else:
            merged[key] = value
    return merged


def _counts_from_token_usage(usage):
    if usage is None or not hasattr(usage, "input_tokens"):
        return {}
    counts = {
        "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
        "cache_read_tokens": int(getattr(usage, "cache_read_tokens", 0) or 0),
        "cache_write_tokens": int(getattr(usage, "cache_write_tokens", 0) or 0),
        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
    }
    reasoning = getattr(usage, "reasoning_tokens", None)
    if reasoning is not None:
        counts["reasoning_tokens"] = int(reasoning)
    return counts


def _has_amount(usage):
    for value in (usage or {}).values():
        if isinstance(value, dict) and _has_amount(value):
            return True
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and value != 0:
            return True
    return False


def _short_usage_error(exc):
    text = str(exc)
    if "feature_unavailable" in text:
        return "feature_unavailable"
    return type(exc).__name__


def _service_host(base):
    from urllib.parse import urlsplit

    raw = base if "://" in base else "https://" + base
    parts = urlsplit(raw)
    host = parts.hostname or ""
    if parts.port:
        host = "%s:%s" % (host, parts.port)
    return host or base


def _usage_report(basis, scope, usage, error=""):
    item = {
        "basis": basis,
        "basisNote": _BASIS[basis],
        "scope": scope,
        "usage": usage or {},
    }
    if error:
        item["error"] = error
    if usage and not _has_amount(usage):
        item["pending"] = True
    return item


def _brief_usage(usage):
    bits = []
    seen = set()
    for key in (
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "reasoning_tokens",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "raw_cost_cents",
        "charged_cents",
    ):
        if key in seen or key not in (usage or {}):
            continue
        value = usage[key]
        if isinstance(value, dict):
            continue
        seen.add(key)
        bits.append("%s=%s" % (key, value))
    return " ".join(bits) or "empty"


def _record_usage(agent, brief, path=None):
    """この解説の消費を1行で残す。数え方は接続先ごとに分け、過去分は残っていない。"""
    import json
    from datetime import datetime, timezone
    from pathlib import Path

    base, _key, file_model, file_effort, _effort_id = llm_settings()
    model = getattr(agent, "model_id", "") or file_model or ""
    effort = getattr(agent, "effort_name", "") or file_effort or ""
    reports = []
    route = llm_route()
    if route == "http":
        service = _service_host(base)
        usage = getattr(agent, "usage", None) or {}
        if usage:
            reports.append(_usage_report("chat-completions-usage", "sum", usage))
    elif route == "cursor":
        service = "cursor"
        stream = getattr(agent, "usage", None) or {}
        if stream:
            reports.append(_usage_report("cursor-run-usage", "sum", stream))
        billing = getattr(agent, "billing", None) or {}
        billing_error = getattr(agent, "billing_error", "") or ""
        if billing or billing_error:
            reports.append(_usage_report("cursor-get-usage", "agent", billing, billing_error))
    else:
        service = ""
    row = {
        "at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "kind": _usage_kind(brief),
        "service": service,
        "model": model,
        "effort": effort,
        "turns": int(getattr(agent, "turns", 0) or 0),
        "reports": reports,
    }
    if not any(item.get("usage") for item in reports):
        row["reported"] = False
    dest = Path(path) if path else Path(__file__).resolve().parent / "llm_tokens.jsonl"
    with dest.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    parts = []
    for item in reports:
        if item.get("pending"):
            flag = "pending"
        elif item.get("error"):
            flag = "miss"
        else:
            flag = "ok"
        parts.append("%s %s %s" % (item["basis"], item.get("error") or _brief_usage(item.get("usage")), flag))
    print(
        "study usage kind=%s service=%s %s"
        % (row["kind"], service, " | ".join(parts) or "unavailable"),
        flush=True,
    )


def _gather_body(agent, brief, dispatch, names, budget, stopped, nudge, followups, on_text):
    try:
        text, used = _collect(
            agent, load_prompt() + "\n\n" + brief, dispatch, names, 0, budget, stopped, nudge
        )
    except Stopped:
        raise
    except Exception as exc:
        print("commentary model failed: %s" % exc, flush=True)
        if on_text:
            on_text("live", offline_text(exc))
            return ""
        raise
    if on_text:
        on_text("live", close_sentence(text))
    for key, extra in followups or []:
        if stopped and stopped():
            raise Stopped()
        prompt = (
            extra
            + "\nまだ事実が要るなら TOOL の行だけを返す。足りたら解説の本文だけを返す。評価の数字は書かない。"
        )
        try:
            text, used = _collect(agent, prompt, dispatch, names, used, budget, stopped, False)
        except Stopped:
            raise
        except Exception as exc:
            print("commentary model failed: %s" % exc, flush=True)
            if on_text:
                on_text(key, offline_text(exc))
            return text
        if on_text:
            on_text(key, close_sentence(text))
    return text


def _gather(brief, dispatch, stopped=None, limits=None, followups=None, on_text=None, nudge=True):
    """モデルが TOOL 行で事実を取り、足りたら本文を返す。"""
    wait_study()
    names = ("look", "moves", "read", "candidates", "play")

    def open_agent():
        model_id, pairs, effort = selection_params()
        route = llm_route()
        base, key, file_model, file_effort, file_effort_id = llm_settings()
        if not model_id:
            model_id = file_model
        if route == "cursor" and not pairs and file_effort:
            pairs = [(file_effort_id or "reasoning_effort", file_effort)]
            effort = effort or file_effort
        print("study model %s %s" % (model_id, " ".join("%s=%s" % item for item in pairs)), flush=True)
        if not model_id:
            raise RuntimeError("LLM_MODEL missing")
        if route == "http":
            if not base:
                raise RuntimeError("LLM_BASE_URL missing")
            agent = Chat(model_id, pairs)
        elif route == "cursor":
            if not key:
                raise RuntimeError("llm key missing")
            agent = open_cursor(model_id, pairs, key)
        else:
            raise RuntimeError("llm provider missing")
        agent.effort_name = effort or ""
        return agent

    agent = _bounded(open_agent, 30, stopped)
    if callable(brief):
        brief = brief()
    budget = int((limits or {}).get("calls") or 6)
    try:
        return _gather_body(
            agent, brief, dispatch, names, budget, stopped, nudge, followups, on_text
        )
    finally:
        if isinstance(brief, str):
            _record_usage(agent, brief)


def investigate(brief, dispatch, stopped=None, limits=None, nudge=True):
    """モデルが道具で事実を集め、その解釈として本文を書く。止めたら None。"""
    import time

    started = time.time()
    try:
        return close_sentence(_gather(brief, dispatch, stopped, limits, nudge=nudge))
    except Stopped:
        return None
    except Exception as exc:
        print("commentary model failed: %s" % exc, flush=True)
        return offline_text(exc)
    finally:
        print("study time gather %.3fs" % (time.time() - started), flush=True)


def investigate_views(opening, followups, dispatch, stopped=None, limits=None, on_text=None):
    """比較を先に書き、同じ会話で各候補を書く。止めたら None。"""
    import time

    started = time.time()
    try:
        _gather(opening, dispatch, stopped, limits, followups, on_text, nudge=False)
        return True
    except Stopped:
        return None
    except Exception as exc:
        print("commentary model failed: %s" % exc, flush=True)
        if on_text:
            on_text("live", offline_text(exc))
        return False
    finally:
        print("study time gather %.3fs" % (time.time() - started), flush=True)
