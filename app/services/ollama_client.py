"""Local AI client — Ollama, LM Studio and llama.cpp.

Handles connection testing, model discovery, and prompt generation for the
three popular local runtimes. LM Studio and llama.cpp both expose an
OpenAI-compatible HTTP API, so one extra request shape covers both.

The backend is detected from the endpoint rather than configured: the user
enters an address and it works. ``/api/tags`` identifies Ollama, ``/v1/models``
identifies an OpenAI-compatible server.

Local only, and enforced: every request refuses an endpoint that is not
loopback or LAN, so "server" means this machine or a mini-PC on your own
network — never a cloud API.

(The module name is historical; it is no longer Ollama-specific.)
"""
from __future__ import annotations

import json
import ipaddress
import re
import select
import socket
import logging
import threading
import time
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler, HTTPHandler, HTTPSHandler
from http.client import HTTPConnection, HTTPSConnection
from urllib.error import URLError, HTTPError
from urllib.parse import urlparse
from typing import Tuple


# The built-in "Local" endpoint — Ollama's default on this machine.
LOCAL_ENDPOINT = "http://127.0.0.1:11434"

# Every local runtime picks its own port, so "Local" cannot mean one address.
# Hardcoding Ollama's 11434 meant a machine running LM Studio found nothing and
# had to be switched to "Server" mode and given an address by hand — for a
# server on the same machine, which is what Local is supposed to cover.
# Ordered by how likely each is to be the one in use.
LOCAL_CANDIDATE_ENDPOINTS = (
    "http://127.0.0.1:11434",   # Ollama
    "http://127.0.0.1:1234",    # LM Studio
    "http://127.0.0.1:8080",    # llama.cpp server
    "http://127.0.0.1:1337",    # Jan
    "http://127.0.0.1:5000",    # text-generation-webui
)

# Backends. OPENAI covers LM Studio and llama.cpp (and anything else serving
# the same routes) — they differ in packaging, not in protocol.
BACKEND_OLLAMA = "ollama"
BACKEND_OPENAI = "openai"

BACKEND_LABELS = {
    BACKEND_OLLAMA: "Ollama",
    BACKEND_OPENAI: "LM Studio / llama.cpp",
}

# endpoint → backend, so a scan does not re-probe on every single request.
_BACKEND_CACHE: dict[str, str] = {}
_BACKEND_ERRORS: dict[str, str] = {}
_MAX_BYTES = (1 << 63) - 1


class _NoAIRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "AI redirects are refused; configure the final local/LAN endpoint", headers, fp)


def _lan_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    host, port = address
    try:
        ipaddress.ip_address(host)
        resolved = host
    except ValueError:
        resolved = socket.gethostbyname(host)
    if not _LOCAL_PATTERNS.fullmatch(resolved):
        raise OSError("AI connection refused: host is not localhost or LAN")
    # Connect to this numeric IP; HTTP Host and TLS certificate/SNI validation
    # still use the configured hostname. No second hostname lookup can escape.
    # Connecting is bounded on its own: the request timeout covers waiting
    # for a model to answer, and an address that never accepts would
    # otherwise hold the caller for all of it.
    connect_timeout = timeout
    if isinstance(timeout, (int, float)) and timeout > _CONNECT_TIMEOUT_S:
        connect_timeout = _CONNECT_TIMEOUT_S
    sock = socket.create_connection((resolved, port), timeout=connect_timeout,
                                    source_address=source_address)
    if connect_timeout is not timeout:
        sock.settimeout(timeout)
    _register_socket(sock)
    return sock


# ── Stopping a request that is already on the wire ────────────────────
# A generate() call blocks until the server has written the whole answer.
# Setting its cancel flag only took effect after that, so Stop, a changed
# model and quitting all waited for answers nobody wanted. The calling thread
# names its cancel flag here; abort_requests() closes the matching sockets,
# the blocked read fails at once, and generate() returns "cancelled". Closing
# the connection is also how a client tells Ollama to stop generating.
_CONNECT_TIMEOUT_S = 10
_REQUEST_FLAG = threading.local()
_OPEN_SOCKETS: dict = {}          # id(socket) -> (cancel flag, socket)
_SOCKETS_LOCK = threading.Lock()


def _register_socket(sock) -> None:
    flag = getattr(_REQUEST_FLAG, "flag", None)
    if flag is None:
        return
    with _SOCKETS_LOCK:
        _OPEN_SOCKETS[id(sock)] = (flag, sock)
        _REQUEST_FLAG.sockets.append(id(sock))
    if flag.is_set():
        abort_requests(flag)


def abort_requests(flag) -> int:
    """Close the connections of generate() calls running with *flag*."""
    with _SOCKETS_LOCK:
        targets = [sock for owner, sock in _OPEN_SOCKETS.values() if owner is flag]
    for sock in targets:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    return len(targets)


def _await_response(sock) -> None:
    """Wait for the server's first byte, watching the caller's cancel flag.

    A non-streaming request is silent until the whole answer is ready, and a
    blocked read cannot be interrupted from another thread on Windows. So the
    wait happens here, in short slices, and a cancelled request stops waiting
    and closes its connection instead of holding the AI slot until the server
    is done.
    """
    flag = getattr(_REQUEST_FLAG, "flag", None)
    if flag is None or sock is None:
        return
    limit = sock.gettimeout()
    deadline = None if limit is None else time.monotonic() + limit
    while True:
        if flag.is_set():
            raise ConnectionAbortedError("cancelled")
        wait = 0.2 if deadline is None else min(0.2, max(0.0, deadline - time.monotonic()))
        readable, _, _ = select.select([sock], [], [], wait)
        if readable:
            return
        if deadline is not None and time.monotonic() >= deadline:
            raise socket.timeout("timed out")


class _LANHTTPConnection(HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _lan_connection

    def getresponse(self):
        _await_response(self.sock)
        return super().getresponse()


class _LANHTTPSConnection(HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _lan_connection

    def getresponse(self):
        _await_response(self.sock)
        return super().getresponse()


class _LANHTTPHandler(HTTPHandler):
    def http_open(self, req):
        return self.do_open(_LANHTTPConnection, req)


class _LANHTTPSHandler(HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_LANHTTPSConnection, req, context=self._context)


def urlopen(request, timeout=None):
    """AI requests bypass environment/system proxies and never follow redirects."""
    url = request.full_url if isinstance(request, Request) else request
    if not is_local_endpoint(url):
        raise URLError("endpoint is not localhost or LAN")
    return build_opener(ProxyHandler({}), _NoAIRedirects(), _LANHTTPHandler(), _LANHTTPSHandler()).open(request, timeout=timeout)


def _get_json(url: str, timeout: int):
    """GET *url* and parse JSON, or return None."""
    try:
        with urlopen(Request(url, method="GET"), timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def detect_backend(endpoint: str, timeout: int = 4,
                   force_refresh: bool = False) -> str | None:
    """Identify which local runtime is serving *endpoint*.

    Probes Ollama's native route first, then the OpenAI-compatible one, so the
    user never has to declare which server they run. Returns None when nothing
    answers.
    """
    if not is_local_endpoint(endpoint):
        return None
    base = endpoint.rstrip("/")
    if not force_refresh and base in _BACKEND_CACHE:
        return _BACKEND_CACHE[base]

    backend = None
    native = _get_json(f"{base}/api/tags", timeout)
    compatible = None
    if isinstance(native, dict) and isinstance(native.get("models"), list):
        backend = BACKEND_OLLAMA
    else:
        compatible = _get_json(f"{base}/v1/models", timeout)
        if isinstance(compatible, dict) and isinstance(compatible.get("data"), list):
            backend = BACKEND_OPENAI

    if backend:
        _BACKEND_CACHE[base] = backend
        _BACKEND_ERRORS.pop(base, None)
    else:
        _BACKEND_CACHE.pop(base, None)
        if native is not None or compatible is not None:
            _BACKEND_ERRORS[base] = "invalid model list response from server"
        else:
            _BACKEND_ERRORS.pop(base, None)
    return backend


def reset_backend_cache() -> None:
    _BACKEND_CACHE.clear()
    _BACKEND_ERRORS.clear()

# ── What state the local AI setup is actually in ─────────────────
# Each of these needs a different sentence and a different next action, and
# collapsing them into one "offline" message is what made this unusable: a
# machine with Ollama installed but not started was told "no Ollama, LM Studio
# or llama.cpp server found", which reads as "you don't have one".
STATUS_ONLINE = "online"                  # answering, and has models
STATUS_NO_MODELS = "no_models"            # answering, but nothing pulled yet
STATUS_NOT_RUNNING = "not_running"        # installed on this machine, not started
STATUS_NOT_INSTALLED = "not_installed"    # nothing local to talk to
STATUS_UNREACHABLE = "unreachable"        # a Server address that does not answer
STATUS_REFUSED = "refused"                # not a loopback/LAN address
STATUS_INVALID_RESPONSE = "invalid_response"

# Where Ollama puts itself on Windows. PATH is checked first — an install that
# registered itself is the one the user would start from a terminal.
_OLLAMA_EXE_NAMES = ("ollama.exe", "ollama")
_OLLAMA_INSTALL_DIRS = (
    r"%LOCALAPPDATA%\Programs\Ollama",
    r"%PROGRAMFILES%\Ollama",
    "/usr/local/bin",
    "/opt/ollama",
)

# Private / loopback / LAN ranges
_LOCAL_PATTERNS = re.compile(
    r"^(localhost|127\.\d+\.\d+\.\d+|10\.\d+\.\d+\.\d+|"
    r"172\.(1[6-9]|2\d|3[01])\.\d+\.\d+|192\.168\.\d+\.\d+|"
    r"\[?::1\]?|0\.0\.0\.0)$",
    re.IGNORECASE,
)


def is_local_endpoint(endpoint: str) -> bool:
    """Return True if the endpoint host is loopback or LAN."""
    try:
        parsed = urlparse(endpoint)
        if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
            return False
        host = (parsed.hostname or "").strip("[]")
        if not host:
            return False
        if _LOCAL_PATTERNS.match(host):
            return True
        # Resolve hostname — accept if it resolves to a private IP
        try:
            addr = socket.gethostbyname(host)
            return _LOCAL_PATTERNS.match(addr) is not None
        except socket.gaierror:
            return False
    except Exception:
        return False


def is_loopback_endpoint(endpoint: str) -> bool:
    """True when *endpoint* points at this machine rather than the network.

    Narrower than is_local_endpoint, which also accepts LAN addresses. Advice
    about starting a runtime only applies to the machine Podbye runs on.
    """
    try:
        host = (urlparse(endpoint).hostname or "").strip("[]").lower()
    except Exception:
        return False
    return host in ("localhost", "::1", "0.0.0.0") or host.startswith("127.")


def test_connection(endpoint: str, timeout: int = 4) -> Tuple[bool, str]:
    """Test connection to an Ollama-compatible endpoint.

    Returns (success, message).
    - On success: (True, "online · N models available")
    - On failure: (False, "offline · reason")
    """
    if not is_local_endpoint(endpoint):
        return False, "refused · endpoint is not localhost or LAN"

    backend = detect_backend(endpoint, timeout=timeout, force_refresh=True)
    if backend is None:
        error = _BACKEND_ERRORS.get(endpoint.rstrip("/"))
        if error:
            return False, error
        return False, "offline · no Ollama, LM Studio or llama.cpp server found"
    try:
        count = len(list_models(endpoint, timeout=timeout, strict=True))
    except ValueError as exc:
        return False, str(exc)
    label = BACKEND_LABELS.get(backend, backend)
    return True, f"online · {label} · {count} model{'s' if count != 1 else ''} available"


def validated_models(entries, name_key="name", *, strict=False) -> list:
    """Normalize model metadata without inventing names or trusting JSON types."""
    if not isinstance(entries, list):
        raise ValueError("invalid model list response from server")
    models = []
    seen = set()
    invalid = False
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get(name_key), str) or not entry[name_key].strip():
            logging.getLogger(__name__).warning("Ignoring malformed model entry")
            invalid = True
            continue
        # A runtime can list one model twice (Ollama has been seen to); a
        # model is chosen by name, so a second entry is the same choice and
        # would only repeat it in the dropdown and the count.
        if entry[name_key] in seen:
            continue
        seen.add(entry[name_key])
        size = entry.get("size", 0)
        models.append(dict(name=entry[name_key],
                           size=size if type(size) is int and 0 <= size <= _MAX_BYTES else 0,
                           modified=entry.get("modified_at", "") if isinstance(entry.get("modified_at", ""), str) else ""))
        if "generates" in entry:
            # probe()'s verdict on whether the model can write text.
            models[-1]["generates"] = entry["generates"] if entry["generates"] in (True, False) else None
    if (entries and not models) or (strict and invalid):
        raise ValueError("invalid model entries in server response")
    return models


def list_models(endpoint: str, timeout: int = 4, *, strict=False) -> list:
    """Fetch available models from Ollama /api/tags.

    Returns list of dicts: [{"name": "model:tag", "size": bytes, ...}]
    """
    if not is_local_endpoint(endpoint):
        return []
    base = endpoint.rstrip("/")
    backend = detect_backend(endpoint, timeout=timeout)

    if backend in (BACKEND_OLLAMA, BACKEND_OPENAI):
        native = backend == BACKEND_OLLAMA
        data = _get_json(f"{base}/api/tags" if native else f"{base}/v1/models", timeout)
        try:
            if not isinstance(data, dict):
                raise ValueError("invalid model list response from server")
            return validated_models(data.get("models" if native else "data"), "name" if native else "id", strict=strict)
        except ValueError as exc:
            if strict:
                raise
            logging.getLogger(__name__).warning("%s", exc)

    return []


def strip_reasoning(text: str) -> str:
    """Remove <think>…</think> reasoning blocks some models emit before the answer.

    Reasoning models (qwen3, deepseek-r1, …) prepend their chain-of-thought in a
    <think> block. That is not the explanation — left in, it dumps a wall of
    "let me consider…" into the UI. Strip the block and keep only the answer.
    A cheap, model-agnostic guard: no effect on models that never emit one.
    """
    lowered = text.lower()
    if "<think>" in lowered:
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
        # An unterminated block (truncated mid-thought) — keep only the text
        # before the dangling open tag so raw chain-of-thought never surfaces.
        if "<think>" in text.lower():
            text = re.split(r"<think>", text, maxsplit=1, flags=re.IGNORECASE)[0]
    return text.strip()


def _extract_text(body: dict, backend: str) -> str:
    """Pull the generated text out of whichever response shape came back.

    Ollama returns {"response": ...}; OpenAI-compatible servers return
    {"choices": [{"message": {"content": ...}}]}. Some llama.cpp builds answer
    the completions shape ({"choices": [{"text": ...}]}) even on the chat
    route, so both are accepted.
    """
    if not isinstance(body, dict):
        return ""
    if backend == BACKEND_OPENAI:
        choices = body.get("choices") or []
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            first = choices[0]
            message = first.get("message")
            text = message.get("content") if isinstance(message, dict) else None
            text = text if isinstance(text, str) and text else first.get("text", "")
            return text.strip() if isinstance(text, str) else ""
        return ""
    text = body.get("response", "")
    return text.strip() if isinstance(text, str) else ""


def generate(
    endpoint: str,
    model: str,
    prompt: str,
    timeout: int = 180,
    cancel_flag=None,
    options: dict | None = None,
    *,
    retry_connection: bool = True,
) -> Tuple[bool, str]:
    """Send a prompt to Ollama /api/generate (non-streaming).

    *timeout*: emergency safety timeout only. Normal operation waits for the
    model to finish. This only fires if the model completely stops responding.

    *cancel_flag*: an object with a boolean `is_set()` method (e.g. threading.Event).
    If set before or during the request, returns early.

    *options*: Ollama generation options (temperature, num_predict, …). A low
    temperature keeps factual explanations consistent; num_predict caps runaway
    output. Universally supported, so safe to always send.

    Returns (success, response_text_or_error).

    A refused connection can occur while an already-starting server becomes
    ready. Retry that request once after a short wait, on the same endpoint.
    Never replay HTTP errors or a request that timed out during generation.
    """
    if not is_local_endpoint(endpoint):
        return False, "refused · endpoint is not localhost or LAN"

    if cancel_flag and cancel_flag.is_set():
        return False, "cancelled"

    base = endpoint.rstrip("/")
    backend = detect_backend(endpoint, timeout=min(timeout, 5))
    if backend is None and not _port_opens_within(endpoint, 1.0, cancel_flag):
        # Nothing is listening. Sending the prompt, and retrying it, only
        # added seconds per item before the same answer: a batch of 24
        # startup entries took four minutes to fail. A server that is still
        # starting has its port open, and keeps the retry below.
        return False, f"server offline · nothing is answering at {base}"
    backend = backend or BACKEND_OLLAMA

    if backend == BACKEND_OPENAI:
        # LM Studio and llama.cpp: chat completions is the common denominator.
        url = f"{base}/v1/chat/completions"
        body_dict = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        }
        # These servers take generation settings at the top level, not nested
        # under "options" the way Ollama does.
        body_dict.update(options or {})
    else:
        url = f"{base}/api/generate"
        body_dict = {"model": model, "prompt": prompt, "stream": False}
        if options:
            body_dict["options"] = options
    payload = json.dumps(body_dict).encode("utf-8")

    import time as _time
    t0 = _time.time()
    previous = (getattr(_REQUEST_FLAG, "flag", None), getattr(_REQUEST_FLAG, "sockets", None))
    _REQUEST_FLAG.flag, _REQUEST_FLAG.sockets = cancel_flag, []
    try:
        req = Request(url, data=payload, method="POST")
        req.add_header("Content-Type", "application/json")
        with urlopen(req, timeout=timeout) as resp:
            if cancel_flag and cancel_flag.is_set():
                return False, "cancelled"
            body = json.loads(resp.read().decode("utf-8"))
            text = strip_reasoning(_extract_text(body, backend))
            if not text:
                return False, "empty response from model"
            return True, text
    except HTTPError as e:
        detail = _http_error_detail(e)
        if e.code == 404 and (not detail or "not found" in detail.lower()):
            return False, f"model not found: {model}"
        return False, f"HTTP {e.code} · {detail}" if detail else f"HTTP {e.code}"
    except URLError as e:
        if cancel_flag and cancel_flag.is_set():
            return False, "cancelled"
        if retry_connection and isinstance(e.reason, ConnectionRefusedError):
            # Refusal means no connection was established and no prompt was
            # accepted. No process launch or endpoint discovery is involved.
            import logging
            logging.getLogger(__name__).info("AI connection refused; retrying once")
            until = _time.monotonic() + 1.0
            while _time.monotonic() < until:
                if cancel_flag and cancel_flag.is_set():
                    return False, "cancelled"
                _time.sleep(min(.05, max(0, until - _time.monotonic())))
            _BACKEND_CACHE.pop(base, None)
            return generate(endpoint, model, prompt, timeout, cancel_flag,
                            options, retry_connection=False)
        reason = str(e.reason) if hasattr(e, 'reason') else str(e)
        return False, f"server offline · {reason}"
    except socket.timeout:
        if cancel_flag and cancel_flag.is_set():
            return False, "cancelled"
        elapsed = _time.time() - t0
        return False, f"emergency timeout after {elapsed:.1f}s (limit {timeout}s)"
    except OSError as e:
        if cancel_flag and cancel_flag.is_set():
            return False, "cancelled"
        return False, f"connection error · {e}"
    except Exception as e:
        if cancel_flag and cancel_flag.is_set():
            return False, "cancelled"
        return False, f"error · {e}"
    finally:
        with _SOCKETS_LOCK:
            for key in _REQUEST_FLAG.sockets:
                _OPEN_SOCKETS.pop(key, None)
        _REQUEST_FLAG.flag, _REQUEST_FLAG.sockets = previous


def _http_error_detail(error: HTTPError) -> str:
    """The server's own explanation from an error response, briefly.

    Ollama answers {"error": "..."}; OpenAI-compatible servers answer
    {"error": {"message": "..."}}. Anything else is shown as plain text.
    """
    try:
        raw = error.read(4096).decode("utf-8", "replace")
    except Exception:
        return ""
    text = raw.strip()
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            err = err.get("message")
        if not isinstance(err, str):
            err = body.get("message") if isinstance(body.get("message"), str) else ""
        text = err.strip()
    text = " ".join(text.split())
    return text[:200] + ("…" if len(text) > 200 else "")


# ── What a failed request means for the next one ────────────────────
# Callers stop a batch on OFFLINE (every later request would fail the same
# way) and tell the user to change the model on MODEL / INCOMPATIBLE.
AI_ERROR_OFFLINE = "offline"
AI_ERROR_MODEL_MISSING = "model_missing"
AI_ERROR_INCOMPATIBLE = "incompatible"
AI_ERROR_TIMEOUT = "timeout"
AI_ERROR_CANCELLED = "cancelled"
AI_ERROR_SERVER = "server"


def ai_error_kind(message: str) -> str:
    """Classify a generate() error string."""
    text = (message or "").lower()
    if text == "cancelled":
        return AI_ERROR_CANCELLED
    if (text.startswith("server offline") or text.startswith("connection error")
            or text.startswith("refused")):
        return AI_ERROR_OFFLINE
    if text.startswith("model not found"):
        return AI_ERROR_MODEL_MISSING
    if "emergency timeout" in text or "timed out" in text:
        return AI_ERROR_TIMEOUT
    if text.startswith("http 400") and any(marker in text for marker in (
            "does not support generate", "does not support chat", "embedding",
            "not a chat model", "completion")):
        return AI_ERROR_INCOMPATIBLE
    return AI_ERROR_SERVER


# Names that mark an embedding or reranking model. Used only when the server
# does not report capabilities; such a model can be listed but cannot answer.
_EMBEDDING_NAME_RE = re.compile(
    r"(embed|embedding|rerank|(^|[/_:.-])(bge|gte|e5|minilm)([/_:.-]|$))", re.IGNORECASE)


def looks_like_embedding_model(name: str) -> bool:
    return bool(_EMBEDDING_NAME_RE.search(name or ""))


def generation_support(endpoint: str, name: str, timeout: int = 4) -> bool | None:
    """True if *name* can write text, False if it cannot, None if unknown.

    Ollama reports capabilities ("completion", "embedding", …) through
    /api/show; other servers do not, so their models are judged by name and
    an ordinary name stays unknown rather than being promised.
    """
    capabilities = model_details(endpoint, name, timeout=timeout).get("capabilities")
    if capabilities:
        return "completion" in capabilities
    return False if looks_like_embedding_model(name) else None


def find_ollama_executable() -> str:
    """Path to an installed ollama binary, or "".

    Used to tell "you have no local AI" apart from "yours just isn't started",
    which are the same message today and want opposite advice.
    """
    import os
    import shutil

    found = shutil.which("ollama")
    if found:
        return found
    for raw in _OLLAMA_INSTALL_DIRS:
        directory = os.path.expandvars(raw)
        if "%" in directory or not os.path.isdir(directory):
            continue
        for name in _OLLAMA_EXE_NAMES:
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate):
                return candidate
    return ""


def _port_is_open(endpoint: str, timeout: float = 0.25) -> bool:
    """Cheap TCP check before spending an HTTP timeout on a dead port.

    Scanning five candidate ports over HTTP would cost five full timeouts when
    nothing is running, which is the common case. A refused connection comes
    back in microseconds on loopback.
    """
    try:
        parsed = urlparse(endpoint)
        host = (parsed.hostname or "").strip("[]")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except Exception:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _port_opens_within(endpoint: str, seconds: float, cancel_flag=None) -> bool:
    """True once something accepts connections at *endpoint*, within *seconds*.

    A server that is still starting gets that long to open its port, so an
    Ask AI made right after starting one still reaches it.
    """
    until = time.monotonic() + seconds
    while True:
        if _port_is_open(endpoint, timeout=0.25):
            return True
        if (cancel_flag is not None and cancel_flag.is_set()) or time.monotonic() >= until:
            return False
        time.sleep(0.1)


def discover_local_endpoint(timeout: int = 2) -> str:
    """First well-known local endpoint that answers, or "".

    Prefers one that actually has models loaded: LM Studio answers /v1/models
    with an empty list when no model is loaded, and picking that over a running
    Ollama with models would be the wrong answer.
    """
    answering = ""
    for candidate in LOCAL_CANDIDATE_ENDPOINTS:
        if not _port_is_open(candidate):
            continue
        backend = detect_backend(candidate, timeout=timeout, force_refresh=True)
        if backend is None:
            continue
        if list_models(candidate, timeout=timeout):
            return candidate
        answering = answering or candidate
    return answering


def probe(endpoint: str, timeout: int = 4, discover: bool = False) -> dict:
    """Diagnose a local AI endpoint.

    Returns a dict with:
      status        one of the STATUS_* constants
      models        list of {"name", "size", ...} — empty unless online
      backend       BACKEND_* when something answered, else ""
      runtime_path  path to an installed-but-not-started runtime, else ""

    One call, one answer, so the UI never has to guess why a list is empty.
    Nothing is invented: if no server answers, no models are reported. Offering
    a placeholder catalogue ("llama3.2:3b", "mistral", …) let the user pick a
    model they had never pulled, and every explanation then failed at run time
    with no hint that the choice itself was the problem.
    """
    if not is_local_endpoint(endpoint):
        return {"status": STATUS_REFUSED, "models": [], "backend": "",
                "runtime_path": "", "endpoint": endpoint}

    # On loopback a closed port refuses instantly, so waiting out the full HTTP
    # timeout there buys nothing — it just makes Settings look frozen for four
    # seconds before it can even start looking elsewhere. A LAN address still
    # gets the full timeout, where slow is not the same as absent.
    if is_loopback_endpoint(endpoint) and not _port_is_open(endpoint):
        backend = None
    else:
        backend = detect_backend(endpoint, timeout=timeout, force_refresh=True)

    # Nothing at the configured address: in Local mode, look at the other
    # well-known ports before giving up. A machine running LM Studio on 1234
    # used to report "nothing installed" because only Ollama's 11434 was tried.
    if backend is None and discover and is_loopback_endpoint(endpoint):
        found = discover_local_endpoint(timeout=timeout)
        if found:
            endpoint = found
            backend = detect_backend(found, timeout=timeout)

    if backend is None:
        # "Installed but not started" is a statement about THIS machine. For a
        # LAN address it would be advice about the wrong computer, so a remote
        # endpoint that stays silent is just unreachable.
        error = _BACKEND_ERRORS.get(endpoint.rstrip("/"))
        if error:
            return {"status": STATUS_INVALID_RESPONSE, "models": [], "backend": "",
                    "runtime_path": "", "endpoint": endpoint, "error": error}
        if not is_loopback_endpoint(endpoint):
            return {"status": STATUS_UNREACHABLE, "models": [], "backend": "",
                    "runtime_path": "", "endpoint": endpoint}
        runtime = find_ollama_executable()
        return {
            "status": STATUS_NOT_RUNNING if runtime else STATUS_NOT_INSTALLED,
            "models": [], "backend": "", "runtime_path": runtime,
            "endpoint": endpoint,
        }

    try:
        models = list_models(endpoint, timeout=timeout, strict=True)
    except ValueError as exc:
        return {"status": STATUS_INVALID_RESPONSE, "models": [], "backend": backend,
                "runtime_path": "", "endpoint": endpoint, "error": str(exc)}
    for index, entry in enumerate(models):
        # Asked of the first few dozen only; past that a name check stands in.
        entry["generates"] = (generation_support(endpoint, entry["name"], timeout=timeout)
                              if index < 40 else
                              (False if looks_like_embedding_model(entry["name"]) else None))
    return {
        "status": STATUS_ONLINE if models else STATUS_NO_MODELS,
        "models": models,
        "backend": backend,
        "runtime_path": "",
        "endpoint": endpoint,
    }


def format_model_size(size_bytes: int) -> str:
    """Format model size for display."""
    if size_bytes >= 1024 ** 3:
        return f"{size_bytes / (1024 ** 3):.1f} GB"
    if size_bytes >= 1024 ** 2:
        return f"{size_bytes / (1024 ** 2):.0f} MB"
    return f"{size_bytes / 1024:.0f} KB" if size_bytes > 0 else ""


# ═══════════════════════════════════════════════════════════════════════════
# MODEL DOWNLOAD (Ollama /api/pull)
# ═══════════════════════════════════════════════════════════════════════════
#
# The HTTP API, not the CLI. Parsing "ollama pull" output means depending on
# progress text written for a terminal, re-parsing it whenever Ollama changes
# it, and spawning a process per download. /api/pull streams the same
# information as JSON, one object per line, and is what the CLI itself calls.

PULL_OK        = "ok"
PULL_FAILED    = "failed"       # the server answered, and said no
PULL_CANCELLED = "cancelled"    # the user stopped it
PULL_NO_SPACE  = "no_space"     # the download is bigger than the disk has left
PULL_BAD_ID    = "bad_id"       # never sent - rejected before any request
PULL_REFUSED   = "refused"      # endpoint is not loopback/LAN
PULL_OFFLINE   = "offline"      # nothing answered, or it stopped mid-download
PULL_UNSUPPORTED = "unsupported"

# name[:tag], the shape Ollama accepts: an optional registry/namespace prefix,
# then the model, then an optional tag. Checked before anything is sent, so a
# typo is a message in the panel rather than a request and a server error.
_MODEL_ID_RE = re.compile(
    r"^[a-z0-9][a-z0-9._-]*"            # model, or the first path segment
    r"(?:/[a-z0-9][a-z0-9._-]*){0,2}"   # optional namespace / registry parts
    r"(?::[a-z0-9][a-z0-9._-]*)?$",     # optional :tag
    re.IGNORECASE,
)


def is_valid_model_id(text: str) -> bool:
    """True for something Ollama could plausibly resolve.

    Deliberately a shape check, not a catalogue: any valid id must stay usable,
    including ones published after this build. What it rejects is input that
    cannot be a model at all - a URL, a Windows path, a sentence - so those
    fail immediately instead of after a round trip.
    """
    if not isinstance(text, str):
        return False
    t = text.strip()
    if not t or len(t) > 200 or "://" in t or "\\" in t or " " in t:
        return False
    return bool(_MODEL_ID_RE.match(t))


def models_dir() -> str:
    """Where Ollama keeps its blobs on this machine.

    OLLAMA_MODELS wins when set - people move the store off C: precisely
    because models are large, and checking free space on the wrong drive would
    be worse than not checking at all.
    """
    import os
    override = os.environ.get("OLLAMA_MODELS", "").strip()
    if override:
        return override
    return os.path.join(os.path.expanduser("~"), ".ollama", "models")


def free_space_bytes(path: str = "") -> int:
    """Bytes free on the volume holding *path*, or 0 when it cannot be read.

    0 means "unknown", and every caller treats unknown as "do not warn": a
    failed check must not become a scary message about a disk that is fine.
    """
    import os
    import shutil
    target = path or models_dir()
    # The models directory does not exist until the first pull, so walk up to
    # the nearest parent that does - the free space is the volume's either way.
    while target and not os.path.isdir(target):
        parent = os.path.dirname(target)
        if parent == target:
            return 0
        target = parent
    if not target:
        return 0
    try:
        return int(shutil.disk_usage(target).free)
    except (OSError, ValueError):
        return 0


def uses_local_model_storage(endpoint: str) -> bool:
    """Only explicit loopback targets justify checking this client's store.

    LAN addresses, hostnames and wildcard addresses do not establish where
    the server stores its models; its own disk errors remain authoritative.
    """
    try:
        host = urlparse(endpoint).hostname or ""
        return host.lower() == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _pull_error_text(payload: dict) -> str:
    """Ollama reports a refusal as {"error": "..."} inside a 200 stream."""
    err = payload.get("error")
    return str(err).strip() if err else ""


def pull_model(endpoint: str, model: str, on_progress=None,
               should_cancel=None, timeout: int = 30,
               free_space: int = -1) -> Tuple[str, str]:
    """Download *model* into the Ollama at *endpoint*. Blocking; call off the UI thread.

    Streams /api/pull and reports every line through
    ``on_progress(status, completed, total)``. completed/total stay 0 until the
    server starts sending layer sizes, which is the only point a real size is
    known - nothing is estimated before that.

    ``should_cancel()`` is polled between lines. Returning True closes the
    connection: Ollama stops receiving from us, though a blob already in flight
    on the server may still finish. The caller says "stopped", never "deleted".

    Returns (PULL_* code, human-readable detail).
    """
    if not is_local_endpoint(endpoint):
        return PULL_REFUSED, ""
    if not is_valid_model_id(model):
        return PULL_BAD_ID, model
    if should_cancel is not None and should_cancel():
        return PULL_CANCELLED, ""
    backend = detect_backend(endpoint, timeout=min(timeout, 4), force_refresh=True)
    if should_cancel is not None and should_cancel():
        return PULL_CANCELLED, ""
    if backend != BACKEND_OLLAMA:
        return (PULL_UNSUPPORTED, "Ollama model management is not supported by this runtime") if backend else (PULL_OFFLINE, "No Ollama server answered")
    base = endpoint.rstrip("/")
    body = json.dumps({"model": model.strip(), "stream": True}).encode("utf-8")
    req = Request(f"{base}/api/pull", data=body, method="POST",
                  headers={"Content-Type": "application/json"})

    checked_space = not uses_local_model_storage(endpoint)
    last_status = ""
    try:
        with urlopen(req, timeout=timeout) as resp:
            for raw in resp:
                if should_cancel is not None and should_cancel():
                    return PULL_CANCELLED, last_status
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue          # a partial line; the next read completes it
                if not isinstance(payload, dict):
                    continue
                err = _pull_error_text(payload)
                if err:
                    return PULL_FAILED, err
                status = payload.get("status", "")
                total, completed = payload.get("total", 0), payload.get("completed", 0)
                total, completed = (0 if total is None else total), (0 if completed is None else completed)
                if (not isinstance(status, str) or type(total) is not int or type(completed) is not int
                        or not 0 <= total <= _MAX_BYTES or not 0 <= completed <= _MAX_BYTES):
                    return PULL_FAILED, "invalid download progress from server"
                last_status = status or last_status
                # The first line carrying a real total is the first moment the
                # download size is known. Check the disk once and then never
                # again - re-checking every line would fire on a transient dip.
                if total > 0 and not checked_space:
                    checked_space = True
                    space = free_space if free_space >= 0 else free_space_bytes()
                    if space and total > space:
                        return PULL_NO_SPACE, f"{total}/{space}"
                if on_progress is not None:
                    on_progress(last_status, completed, total)
                if last_status == "success":
                    return PULL_OK, model
    except HTTPError as exc:
        # 404 is what an unknown model id looks like once the server has looked.
        detail = f"HTTP {exc.code}"
        try:
            detail = _pull_error_text(
                json.loads(exc.read().decode("utf-8"))) or detail
        except Exception:
            pass
        return PULL_FAILED, detail
    except (URLError, socket.timeout, ConnectionError, OSError) as exc:
        if should_cancel is not None and should_cancel():
            return PULL_CANCELLED, last_status
        # A lost connection cannot prove whether the server retained data.
        return PULL_OFFLINE, str(getattr(exc, "reason", "") or exc)

    # The stream ended without saying "success" - treated as failure, never as
    # a completed download, so the model list is not refreshed on a half-pull.
    if should_cancel is not None and should_cancel():
        return PULL_CANCELLED, last_status
    return PULL_FAILED, last_status


def model_details(endpoint: str, model: str, timeout: int = 4) -> dict:
    """What Ollama knows about one model, via /api/show.

    Only what the server actually returns is reported. Ollama publishes each
    model's own licence text, which is NOT Ollama's software licence and is not
    the same across models - presenting one blanket statement would be wrong
    about most of them.
    """
    if not is_local_endpoint(endpoint) or not is_valid_model_id(model):
        return {}
    if detect_backend(endpoint, timeout=timeout) != BACKEND_OLLAMA:
        return {}
    base = endpoint.rstrip("/")
    body = json.dumps({"model": model.strip()}).encode("utf-8")
    req = Request(f"{base}/api/show", data=body, method="POST",
                  headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    details = data.get("details")
    details = details if isinstance(details, dict) else {}
    def text(value):
        return value.strip() if isinstance(value, str) else ""
    out = {
        "parameter_size": text(details.get("parameter_size")),
        "quantization": text(details.get("quantization_level")),
        "family": text(details.get("family")),
        "license": text(data.get("license")),
        "capabilities": [c for c in (data.get("capabilities") if isinstance(data.get("capabilities"), list) else [])
                         if isinstance(c, str)],
    }
    return {k: v for k, v in out.items() if v}


# ═══════════════════════════════════════════════════════════════════════════
# MODEL REMOVAL (Ollama /api/delete)
# ═══════════════════════════════════════════════════════════════════════════
#
# The API, not the filesystem. Ollama keeps models as content-addressed blobs
# shared between tags: two models that share a layer share the file, and
# deleting a directory by hand removes layers another model still needs. The
# server owns that bookkeeping, so removal goes through it.

DELETE_OK            = "ok"
DELETE_NOT_INSTALLED = "not_installed"   # not in the server's own list
DELETE_NOT_FOUND     = "not_found"       # the server looked, and had nothing
DELETE_REFUSED       = "refused"         # endpoint is not loopback/LAN
DELETE_OFFLINE       = "offline"         # nothing answered
DELETE_FAILED        = "failed"          # answered, and said no
DELETE_UNSUPPORTED   = "unsupported"


def installed_model(endpoint: str, model: str, timeout: int = 4, *, strict=False) -> dict:
    """The server's own record for *model*, or {} when it does not have it.

    Asked before removing anything. Deleting by a name the user typed would
    let a typo reach the server as a real request; this makes the list Ollama
    reports the only thing Podbye will act on, and it carries the size the
    confirmation needs.
    """
    wanted = (model or "").strip().lower()
    if not wanted:
        return {}
    for entry in list_models(endpoint, timeout=timeout, strict=strict):
        if str(entry.get("name", "")).strip().lower() == wanted:
            return entry
    return {}


def delete_model(endpoint: str, model: str, timeout: int = 30) -> Tuple[str, str]:
    """Remove *model* from the Ollama at *endpoint*. Blocking; call off the UI thread.

    Returns (DELETE_* code, detail). Refuses anything the server does not
    report as installed, so this can only ever remove something the user was
    just looking at in their own library.
    """
    if not is_local_endpoint(endpoint):
        return DELETE_REFUSED, ""
    if not is_valid_model_id(model):
        return DELETE_NOT_INSTALLED, model
    backend = detect_backend(endpoint, timeout=min(timeout, 4), force_refresh=True)
    if backend != BACKEND_OLLAMA:
        return (DELETE_UNSUPPORTED, "Ollama model management is not supported by this runtime") if backend else (DELETE_OFFLINE, "No Ollama server answered")

    try:
        record = installed_model(endpoint, model, timeout=timeout, strict=True)
    except ValueError as exc:
        return DELETE_FAILED, str(exc)
    if not record:
        return DELETE_NOT_INSTALLED, model

    # The library's own spelling, not the caller's. Matching is case
    # insensitive so "GEMMA3:4B" finds the model, but the request has to carry
    # the name Ollama knows it by or the server looks for something else and
    # reports success over a model that is still there.
    canonical = str(record.get("name") or model).strip()

    base = endpoint.rstrip("/")
    body = json.dumps({"model": canonical}).encode("utf-8")
    req = Request(f"{base}/api/delete", data=body, method="DELETE",
                  headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            resp.read()
    except HTTPError as exc:
        if exc.code == 404:
            return DELETE_NOT_FOUND, model
        detail = f"HTTP {exc.code}"
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            detail = str(payload.get("error") or detail).strip() or detail
        except Exception:
            pass
        return DELETE_FAILED, detail
    except (URLError, socket.timeout, ConnectionError, OSError) as exc:
        return DELETE_OFFLINE, str(getattr(exc, "reason", "") or exc)

    # Confirmed against the library rather than trusting the status code: a
    # model still listed afterwards has not been removed, whatever was
    # returned, and the UI must not tell the user space was reclaimed.
    try:
        if installed_model(endpoint, canonical, timeout=timeout, strict=True):
            return DELETE_FAILED, "the model is still installed"
    except ValueError as exc:
        return DELETE_FAILED, str(exc)
    return DELETE_OK, canonical
