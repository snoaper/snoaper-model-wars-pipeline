"""Local proxy between the sandboxed run and the engine.

It forwards only /v1/responses and /v1/models, and only for the job's model, so a run cannot load other models,
manage the engine, or call another model. It records each request: when it started and finished, the model and
effort actually sent, the tools offered, and the usage the engine reported.
"""
import hashlib
import http.server
import json
import re
import socketserver
import threading
import time
import urllib.error
import urllib.request

ALLOWED = {("POST", "/v1/responses"), ("GET", "/v1/models")}
# Tools an engine would run itself, outside the sandbox (Ollama can web-search when its cloud features are on).
ENGINE_SIDE_TOOLS = {"web_search", "web_search_preview", "web_fetch", "file_search", "code_interpreter",
                     "image_generation", "computer_use_preview", "mcp"}


def is_loopback(api):
    """Local trials require a direct connection to an engine listening on this Mac."""
    return bool(re.fullmatch(r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]+)?/?", api, re.I))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _usage_from_stream(raw):
    """Find the usage in a Responses API reply (streamed as server-sent events, or plain JSON)."""
    usage = None
    text = raw.decode("utf-8", "replace")
    for line in text.splitlines():
        if line.startswith("data:"):
            try:
                ev = json.loads(line[5:].strip())
            except ValueError:
                continue
            resp = ev.get("response") if isinstance(ev, dict) else None
            if isinstance(resp, dict) and resp.get("usage"):
                usage = resp["usage"]
    if usage is None:
        try:
            usage = json.loads(text).get("usage")
        except ValueError:
            pass
    return usage


class EngineProxy:
    def __init__(self, upstream, port, model_id, log_path, first_body_path, max_reply_tokens=None, local_only=False):
        """max_reply_tokens: the run's context window. A reply that grows past it can no longer see the start of its
        own instructions (Ollama drops the oldest part and keeps going, so it can run for ever): it's cut off there,
        and runaway says so, for the runner to stop the run."""
        self.upstream = upstream.rstrip("/")
        if local_only and not is_loopback(upstream):
            raise ValueError("The intelligence wrapper requires a loopback engine address")
        # A system-wide HTTP proxy or a redirect must not receive the trial's prompts or files.
        self._direct = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect()) if local_only else None
        self.max_reply_tokens = max_reply_tokens
        self.runaway = None
        self.port = port
        self.model_id = model_id
        self.log_path = log_path
        self.first_body_path = first_body_path
        self.records = []
        self.rejected = []
        self._first_saved = False
        self.last_activity = time.time()  # last request or streamed byte, for the runner's no-activity stop
        self._active = []  # requests streaming now, for the dashboard's live token count and speed
        self._lock = threading.Lock()
        self._server = None
        self._thread = None

    def start(self):
        proxy = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _reject(self, code, why):
                body = json.dumps({"error": {"message": why, "code": code}}).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                with proxy._lock:
                    proxy.rejected.append({"t": time.time(), "method": self.command, "path": self.path, "why": why})

            def _handle(self):
                path = self.path.split("?")[0]
                n = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(n) if n else b""
                if (self.command, path) not in ALLOWED:
                    return self._reject(403, f"{self.command} {path} is not allowed in a Model Wars run")
                parsed = None
                if body:
                    try:
                        parsed = json.loads(body)
                    except ValueError:
                        return self._reject(400, "request body is not JSON")
                    if parsed.get("model") != proxy.model_id:
                        return self._reject(403, f"only {proxy.model_id} may be used in this run")
                    engine_side = sorted({t.get("type") for t in parsed.get("tools") or []
                                          if isinstance(t, dict) and t.get("type") in ENGINE_SIDE_TOOLS})
                    if engine_side:
                        return self._reject(403, f"tools the engine would run outside the sandbox aren't allowed: {engine_side}")
                rec = {"t_start": time.time(), "method": self.command, "path": path}
                proxy.last_activity = rec["t_start"]
                if parsed is not None:
                    rec.update({
                        "model": parsed.get("model"),
                        "effort": (parsed.get("reasoning") or {}).get("effort"),
                        "tools": sorted(t.get("name") or t.get("type") or "?" for t in parsed.get("tools") or []),
                        "input_items": len(parsed.get("input") or []) if isinstance(parsed.get("input"), list) else 1,
                        "body_sha256": hashlib.sha256(body).hexdigest(),
                    })
                    with proxy._lock:
                        if path == "/v1/responses" and not proxy._first_saved and proxy.first_body_path:
                            # Keep the first model request whole: the system prompt and tool list Codex sent.
                            with open(proxy.first_body_path, "wb") as f:
                                f.write(body)
                            proxy._first_saved = True
                headers = {k: v for k, v in self.headers.items()
                           if k.lower() not in ("host", "content-length", "accept-encoding", "connection")}
                req = urllib.request.Request(proxy.upstream + self.path, data=body or None, method=self.command,
                                             headers=headers)
                try:
                    open_request = proxy._direct.open if proxy._direct else urllib.request.urlopen
                    up = open_request(req, timeout=7200)
                    status, up_headers = up.status, up.getheaders()
                except urllib.error.HTTPError as e:
                    up, status, up_headers = e, e.code, list(e.headers.items())
                except Exception as e:  # engine down
                    rec.update({"status": 502, "error": str(e), "t_end": time.time()})
                    proxy._save(rec)
                    return self._reject(502, f"engine unreachable: {e}")
                if proxy._direct and 300 <= status < 400:
                    up.close()
                    return self._reject(502, "local trials cannot follow an engine redirect")
                self.send_response(status)
                for k, v in up_headers:
                    if k.lower() not in ("transfer-encoding", "content-length", "connection"):
                        self.send_header(k, v)
                self.send_header("transfer-encoding", "chunked")
                self.end_headers()
                chunks = []
                rec["deltas"] = 0
                with proxy._lock:
                    proxy._active.append(rec)
                try:
                    while True:
                        c = up.read1(65536) if hasattr(up, "read1") else up.read(65536)
                        if not c:
                            break
                        chunks.append(c)
                        now = proxy.last_activity = time.time()
                        n = c.count(b'.delta"')  # one streamed piece of text, reasoning or tool arguments
                        if n:
                            rec["deltas"] += n
                            rec.setdefault("t_first_delta", now)
                            rec["t_last_delta"] = now
                        if proxy.max_reply_tokens and rec["deltas"] > proxy.max_reply_tokens:
                            rec["cut_off"] = (f"the reply passed the run's {proxy.max_reply_tokens:,}-token context "
                                              "window")
                            proxy.runaway = {"tokens": rec["deltas"], "limit": proxy.max_reply_tokens, "at": now}
                            break
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(c), c))
                        self.wfile.flush()
                    if rec.get("cut_off"):
                        up.close()                 # the engine stops generating when its client goes
                        self.close_connection = True
                    else:
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    rec["client_disconnected"] = True
                raw = b"".join(chunks)
                rec.update({"status": status, "t_end": time.time(), "response_bytes": len(raw),
                            "usage": _usage_from_stream(raw) if path == "/v1/responses" else None})
                # Generation speed: the engine's output tokens over the time from the first streamed piece to the end
                # of the reply. Not to the last piece: an engine may send some of a reply at once (a tool call's
                # arguments, say), and counting those tokens over the streaming time alone overstated speeds (until
                # 20 December 2026 a few replies showed over 1,000 tokens a second).
                out = (rec.get("usage") or {}).get("output_tokens") or 0
                span = rec["t_end"] - rec.get("t_first_delta", rec["t_end"])
                if out >= 20 and span >= 1:
                    rec["generation_tokens_per_s"] = round(out / span, 1)
                with proxy._lock:
                    if rec in proxy._active:
                        proxy._active.remove(rec)
                if status >= 400:
                    rec["error_body"] = raw[:2000].decode("utf-8", "replace")
                proxy._save(rec)

            do_GET = _handle
            do_POST = _handle

            def do_DELETE(self):
                self._reject(403, "DELETE is not allowed in a Model Wars run")

            do_PUT = do_PATCH = do_DELETE

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = Server(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def _save(self, rec):
        with self._lock:
            self.records.append(rec)
            with open(self.log_path, "a") as f:
                f.write(json.dumps(rec) + "\n")

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    def live(self):
        """Tokens so far and generation speeds, for the dashboard. Finished requests count what the engine reported;
        a request still streaming counts one token for each streamed piece (scaling it by another reply's tokens per
        piece made the live speed ten times too high), and the engine's own count replaces that when it ends."""
        with self._lock:
            done = [r for r in self.records if r.get("path") == "/v1/responses" and r.get("usage")]
            active = [dict(r) for r in self._active]
        inp = sum(r["usage"].get("input_tokens") or 0 for r in done)
        out = sum(r["usage"].get("output_tokens") or 0 for r in done)
        out += sum((r.get("deltas") or 0) for r in active)
        rates = [r["generation_tokens_per_s"] for r in done if r.get("generation_tokens_per_s")]
        now = None
        for r in active:
            span = r.get("t_last_delta", 0) - r.get("t_first_delta", 0)
            if (r.get("deltas") or 0) >= 20 and span >= 1:
                now = round(r["deltas"] / span, 1)
        seen = rates + ([now] if now else [])
        return {"input": inp, "output": out, "total": inp + out,
                "cached_input": sum((r["usage"].get("input_tokens_details") or {}).get("cached_tokens") or 0 for r in done),
                "speed_now": now if now is not None else (rates[-1] if rates else None),
                "speed_lowest": min(seen) if seen else None, "speed_highest": max(seen) if seen else None,
                "streaming": bool(active), "requests": len(done)}

    def summary(self, start=0):
        """Totals over successful /v1/responses calls, optionally from one pass's first record."""
        tot = {"requests": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0,
               "reasoning_output_tokens": 0, "failed_requests": 0}
        efforts, models, tools = set(), set(), set()
        for r in self.records[start:]:
            if r.get("path") != "/v1/responses":
                continue
            efforts.add(r.get("effort"))
            models.add(r.get("model"))
            tools.update(r.get("tools") or [])
            u = r.get("usage")
            if r.get("status") != 200 or not u:
                tot["failed_requests"] += 1
                continue
            tot["requests"] += 1
            tot["input_tokens"] += u.get("input_tokens") or 0
            tot["cached_input_tokens"] += (u.get("input_tokens_details") or {}).get("cached_tokens") or 0
            tot["output_tokens"] += u.get("output_tokens") or 0
            tot["reasoning_output_tokens"] += (u.get("output_tokens_details") or {}).get("reasoning_tokens") or 0
        tot["efforts_sent"] = sorted(e for e in efforts if e is not None) + ([None] if None in efforts else [])
        tot["models_sent"] = sorted(m for m in models if m)
        tot["tools_offered"] = sorted(tools)
        tot["rejected"] = list(self.rejected)
        return tot
