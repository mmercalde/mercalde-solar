"""The model clients: llama-server (OpenAI-compatible), Claude, and the
failover between them. See "Claude, with the local model as the backup" below.

Verified against llama-server --jinja: tool calls come back in
message.tool_calls with JSON-string arguments, finish_reason "tool_calls".
Thinking is suppressed via chat_template_kwargs.enable_thinking so the
content field is the answer and nothing else.
"""

import json
import logging
import os
import re
import threading
import time

import requests

log = logging.getLogger(__name__)

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

THINK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


def strip_think(text):
    """Drop any <think> block that leaks through despite enable_thinking=False."""
    return THINK_RE.sub("", text or "").strip()


class LLMError(RuntimeError):
    pass


def _server_message(response):
    """The reason llama-server gave, from its {"error": {"message": ...}} body."""
    if response is None:
        return None
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return None
    if isinstance(error, dict):
        error = error.get("message")
    return str(error) if error else None


class LLM:
    def __init__(self, cfg, timeout=180):
        self.url = cfg["llm_url"]
        self.model = cfg["llm_model"]
        self.timeout = timeout

    def chat(self, messages, tools=None, temperature=0.2, max_tokens=1024):
        """One completion. Returns the assistant message dict."""
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if tools:
            payload["tools"] = tools
        try:
            r = requests.post(self.url, json=payload, timeout=self.timeout)
            r.raise_for_status()
            body = r.json()
        # Timeout first: a ConnectTimeout is a ConnectionError as well. ValueError
        # before RequestException: requests' own JSON error is both. On 2026-11-05
        # two 500s from a full context pool were logged as "unreachable".
        except requests.Timeout as e:
            raise LLMError(f"llama-server timed out after {self.timeout} s") from e
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else "?"
            said = _server_message(e.response)
            raise LLMError(f"llama-server returned HTTP {code}"
                           + (f": {said}" if said else "")) from e
        except requests.ConnectionError as e:
            raise LLMError(f"llama-server unreachable at {self.url}: {e}") from e
        except ValueError as e:
            raise LLMError(f"llama-server returned non-JSON: {e}") from e
        except requests.RequestException as e:
            raise LLMError(f"llama-server request failed: {e}") from e
        try:
            msg = body["choices"][0]["message"]
        except (KeyError, IndexError) as e:
            raise LLMError(f"unexpected completion shape: {body!r}") from e
        msg["content"] = strip_think(msg.get("content"))
        msg.setdefault("role", "assistant")
        return msg

    @staticmethod
    def tool_calls(msg):
        """Normalise message.tool_calls into [(id, name, args_dict), ...]."""
        out = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except json.JSONDecodeError:
                log.warning("tool call %s had unparseable arguments: %r", fn.get("name"), raw)
                args = {}
            out.append((tc.get("id", ""), fn.get("name", ""), args))
        return out


# --- Claude, with the local model as the backup ------------------------------
#
# Since 2026-12 the model that answers is Claude, over Anthropic's Messages
# API, and llama-server is the backup: stopped while Claude answers, started
# when it does not, stopped again when it is back. The rest of the agent still
# speaks the OpenAI message shape the local server speaks, so ClaudeLLM
# translates at the door, both ways, and a conversation that starts on one
# model can be finished by the other.

CLAUDE_URL = "https://api.anthropic.com/v1/messages"
CLAUDE_VERSION = "2023-06-01"
CLAUDE_MODEL = "claude-haiku-5-5"
TOOL_ID_RE = re.compile(r"[^a-zA-Z0-9_-]")


def _claude_tools(tools):
    return [{"name": t["function"]["name"],
             "description": t["function"].get("description", ""),
             "input_schema": t["function"].get("parameters")
             or {"type": "object", "properties": {}}}
            for t in tools or []]


def _claude_messages(messages):
    """OpenAI-shaped history -> (system text, Anthropic messages).

    Tool results become tool_result blocks in a user turn, and neighbouring
    turns of one role are merged: the API wants every result of a round in the
    single user turn that follows it. A tool-call id the local model made up
    (empty, or with characters Anthropic refuses) is rewritten the same way on
    the call and on its result.
    """
    system, out, ids = [], [], {}

    def add(role, blocks):
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    def clean(raw, n):
        new = TOOL_ID_RE.sub("_", raw or "") or f"call_{n}"
        ids[raw or ""] = new
        return new

    n = 0
    for m in messages:
        role, text = m.get("role"), m.get("content") or ""
        if role == "system":
            if text:
                system.append(text)
        elif role == "assistant":
            if m.get("_claude_content"):
                # Claude's own turn goes back exactly as it came.
                add("assistant", m["_claude_content"])
                continue
            blocks = [{"type": "text", "text": text}] if text else []
            for call_id, name, args in LLM.tool_calls(m):
                n += 1
                blocks.append({"type": "tool_use", "id": clean(call_id, n),
                               "name": name, "input": args})
            if blocks:
                add("assistant", blocks)
        elif role == "tool":
            raw = m.get("tool_call_id") or ""
            add("user", [{"type": "tool_result",
                          "tool_use_id": ids.get(raw, TOOL_ID_RE.sub("_", raw)),
                          "content": text}])
        elif text:
            add("user", [{"type": "text", "text": text}])
    return "\n\n".join(system), out


class ClaudeLLM:
    """The same chat() as LLM, answered by Claude."""

    def __init__(self, cfg, timeout=None):
        c = cfg.get("claude") or {}
        self.key = c.get("api_key") or ""
        self.model = c.get("model") or CLAUDE_MODEL
        self.url = c.get("url") or CLAUDE_URL
        # Connect and read apart: with the internet down the connect fails in
        # seconds, and the backup gets the rest of the caller's patience.
        self.timeout = timeout or (c.get("connect_timeout", 5),
                                   c.get("timeout", 45))

    def chat(self, messages, tools=None, temperature=None, max_tokens=1024):
        """One completion, returned in the OpenAI shape the agent reads.

        temperature is accepted and not sent: this model refuses sampling
        parameters. Thinking is off, as it is on the local model, so the
        content is the answer and nothing else.
        """
        system, turns = _claude_messages(messages)
        payload = {"model": self.model, "max_tokens": max_tokens,
                   "thinking": {"type": "disabled"}, "messages": turns}
        if system:
            # The mark caches the tools and the system text together, so the
            # later rounds of one tick or one question read them at a tenth.
            payload["system"] = [{"type": "text", "text": system,
                                  "cache_control": {"type": "ephemeral"}}]
        if tools:
            payload["tools"] = _claude_tools(tools)
        headers = {"x-api-key": self.key, "anthropic-version": CLAUDE_VERSION,
                   "content-type": "application/json"}
        try:
            r = requests.post(self.url, json=payload, headers=headers,
                              timeout=self.timeout)
            r.raise_for_status()
            body = r.json()
        except requests.Timeout as e:
            raise LLMError("Claude timed out") from e
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else "?"
            said = _server_message(e.response)
            raise LLMError(f"Claude returned HTTP {code}"
                           + (f": {said}" if said else "")) from e
        except requests.ConnectionError as e:
            raise LLMError(f"Claude unreachable: {e}") from e
        except ValueError as e:
            raise LLMError(f"Claude returned non-JSON: {e}") from e
        except requests.RequestException as e:
            raise LLMError(f"Claude request failed: {e}") from e
        if not isinstance(body, dict) or not isinstance(body.get("content"), list):
            raise LLMError(f"unexpected completion shape: {body!r}")
        if body.get("stop_reason") == "refusal":
            raise LLMError("Claude declined the request")
        blocks = body["content"]
        usage = body.get("usage") or {}
        log.info("claude: %s in (%s cached), %s out",
                 usage.get("input_tokens", 0)
                 + usage.get("cache_read_input_tokens", 0)
                 + usage.get("cache_creation_input_tokens", 0),
                 usage.get("cache_read_input_tokens", 0),
                 usage.get("output_tokens", 0))
        msg = {"role": "assistant",
               "content": "".join(b.get("text", "") for b in blocks
                                  if b.get("type") == "text").strip(),
               "_claude_content": blocks}
        calls = [{"id": b["id"], "type": "function",
                  "function": {"name": b["name"],
                               "arguments": json.dumps(b.get("input") or {})}}
                 for b in blocks if b.get("type") == "tool_use"]
        if calls:
            msg["tool_calls"] = calls
        return msg


def _for_local(messages):
    """Drop the keys only Claude understands before llama-server sees them."""
    return [{k: v for k, v in m.items() if not k.startswith("_")}
            for m in messages]


class Backup:
    """llama-server as a thing that is started and stopped.

    The unit is root's and the agent is not, so the agent asks: it writes
    "start" or "stop" to data/llama_backup.request, which is the one directory
    its own unit lets it write, and llama-backup.path (root's) sees the file
    and runs llama-backup.service, which does it. Nothing is granted to the
    agent's user, and it works under NoNewPrivileges. `manage: false` leaves
    the unit alone entirely, for a box where it is kept running.
    """

    REQUEST = "llama_backup.request"

    def __init__(self, cfg, directory=None, sleep=None):
        b = cfg.get("llm_backup") or {}
        self.manage = b.get("manage", True)
        self.start_wait = b.get("start_wait_seconds", 90)
        self.health = cfg["llm_url"].split("/v1/")[0] + "/health"
        self.path = os.path.join(directory or DATA_DIR, self.REQUEST)
        self._sleep = sleep or time.sleep

    def ready(self):
        try:
            return requests.get(self.health, timeout=3).status_code == 200
        except requests.RequestException:
            return False

    def _ask(self, verb):
        """Whole or not at all: the reader must never see half a word."""
        try:
            with open(self.path + ".tmp", "w") as f:
                f.write(verb + "\n")
            os.replace(self.path + ".tmp", self.path)
        except OSError as e:
            log.error("could not ask for llama-server to %s: %s", verb, e)
            return False
        return True

    def start(self):
        """Up and answering /health, or an LLMError saying why not."""
        if self.ready():
            return
        if not self.manage:
            raise LLMError("the local model is not running")
        log.warning("asking for llama-server as the backup model")
        if not self._ask("start"):
            raise LLMError("could not ask for llama-server to be started")
        waited = 0
        while waited < self.start_wait:
            if self.ready():
                log.info("llama-server ready after %s s", waited)
                return
            self._sleep(2)
            waited += 2
        raise LLMError(f"llama-server was asked for but is not answering "
                       f"after {self.start_wait} s (is llama-backup.path "
                       f"enabled?)")

    def stop(self):
        if self.manage:
            log.info("asking for llama-server to stop: Claude is answering")
            self._ask("stop")


class FailoverLLM:
    """Claude first; the local model only while Claude is not answering.

    Any failure on Claude's side counts - no internet, an outage, a refused
    key, no credit - because the owner's question is the same in each case.
    After one, Claude is left alone for `retry_seconds` so that every question
    during an outage does not pay the connect timeout again, and the backup
    is stopped by the first call Claude answers afterwards. That first call
    includes the first one after the agent starts: a backup left running by
    an agent that was restarted mid-outage is stopped then.

    `notify` is called with one sentence when the agent goes onto the backup
    and one when it comes off it.
    """

    def __init__(self, cfg, primary=None, local=None, backup=None, notify=None,
                 clock=None):
        self.primary = primary or ClaudeLLM(cfg)
        self.local = local or LLM(cfg)
        self.backup = backup or Backup(cfg)
        self.retry = (cfg.get("claude") or {}).get("retry_seconds", 300)
        self.notify = notify
        self._clock = clock or time.monotonic
        self.down_until = None
        self.on_backup = False
        self.backup_may_run = True          # not known until Claude answers

    def _tell(self, text):
        log.warning(text)
        if self.notify:
            # Its own thread: with the internet down the notice waits out its
            # own timeout, and the question must not wait with it.
            threading.Thread(target=self._notify, args=(text,),
                             name="llm-notice", daemon=True).start()

    def _notify(self, text):
        try:
            self.notify(text)
        except Exception as e:                       # noqa: BLE001
            log.warning("could not send the notice: %s", e)

    def chat(self, messages, tools=None, temperature=0.2, max_tokens=1024):
        if self.down_until is None or self._clock() >= self.down_until:
            try:
                msg = self.primary.chat(messages, tools=tools,
                                        max_tokens=max_tokens)
            except LLMError as e:
                self.down_until = self._clock() + self.retry
                if not self.on_backup:
                    self.on_backup = True
                    self._tell(f"Claude is not answering ({e}). The local "
                               f"model is answering until it is back.")
                else:
                    log.warning("Claude still not answering: %s", e)
            else:
                self.down_until = None
                if self.on_backup:
                    self.on_backup = False
                    self._tell("Claude is answering again. The local model "
                               "has been stopped.")
                if self.backup_may_run:
                    self.backup_may_run = False
                    threading.Thread(target=self._stop_backup, name="llm-stop",
                                     daemon=True).start()
                return msg
        self.backup_may_run = True
        self.backup.start()
        return self.local.chat(_for_local(messages), tools=tools,
                               temperature=temperature, max_tokens=max_tokens)

    def _stop_backup(self):
        if self.backup.manage and self.backup.ready():
            self.backup.stop()


def build(cfg, notify=None):
    """The model the agent talks to: Claude with the local backup when a key
    is configured, the local model alone when it is not."""
    if (cfg.get("claude") or {}).get("api_key"):
        return FailoverLLM(cfg, notify=notify)
    return LLM(cfg)
