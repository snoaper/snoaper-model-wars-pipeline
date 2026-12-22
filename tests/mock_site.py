"""A stand-in for snoaper.uk's model-wars-runs Worker (site-worker/worker.js), used by the pipeline's tests.

    python3 tests/mock_site.py --port 8787 --store /path/to/empty/folder [--catalog tests/site-catalog-sample.json]
The bearer token is read from the MOCK_SITE_TOKEN environment variable. Point the pipeline at it with
    MWP_UPLOAD_ENDPOINT=http://127.0.0.1:8787/api/model-wars/runs
    MWP_UPLOAD_CATALOG=http://127.0.0.1:8787/model-wars/catalog.json
It serves the same paths as the Worker: the upload API, the merged catalog, and each run's build under /play/.
"""
import argparse
import hashlib
import http.server
import json
import os
import socketserver
from pathlib import Path
from urllib.parse import unquote, urlsplit, parse_qs

PREFIX = "/api/model-wars/runs"
HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--store", required=True)
    ap.add_argument("--catalog", default=str(HERE / "site-catalog-sample.json"), help="the site's own catalog")
    ap.add_argument("--corrupt", action="store_true", help="store source.zip wrongly, to test the read-back check")
    ap.add_argument("--hide-listings", action="store_true", help="accept cards but leave them out of the catalog")
    a = ap.parse_args()
    token = os.environ["MOCK_SITE_TOKEN"]
    store = Path(a.store)
    store.mkdir(parents=True, exist_ok=True)
    host = f"http://127.0.0.1:{a.port}"

    def site_catalog():
        return json.loads(Path(a.catalog).read_text())

    def normalise(text):
        return str(text or "").replace("\r\n", "\n").strip()

    def prompt_sha(text):
        return hashlib.sha256(normalise(text).encode()).hexdigest()

    def task_sha(text):
        # As the Worker's taskOf: the prompt without the boundary paragraph.
        task = "\n\n".join(p for p in normalise(text).split("\n\n")
                           if not p.startswith("This is an independent Model Wars run.")).strip()
        return hashlib.sha256(task.encode()).hexdigest()

    def listings():
        out = []
        for f in sorted(store.glob("*/listing.json")):
            x = json.loads(f.read_text())
            if not x.get("unpublished"):
                out.append(x)
        return out

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, code, body, ctype="application/json", headers=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("content-type", ctype)
            self.send_header("content-length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _auth(self):
            if self.headers.get("authorization") != f"Bearer {token}":
                self._reply(401, {"error": "unauthorised"})
                return False
            return True

        def _route(self):
            u = urlsplit(self.path)
            path = unquote(u.path)
            if path == "/model-wars/catalog.json":
                return ("catalog",)
            if path.startswith("/play/"):
                rest = path[len("/play/"):].split("/")
                name = "/".join(rest[1:]) or "index.html"
                return ("play", rest[0], name + ("index.html" if name.endswith("/") else ""))
            if path == PREFIX or path == PREFIX + "/":
                return ("list",)
            if not path.startswith(PREFIX + "/"):
                return (None,)
            rest = path[len(PREFIX) + 1:].split("/")
            if ".." in rest or "" in rest:
                return (None,)
            if len(rest) == 1:
                return ("record", rest[0])
            if len(rest) == 3 and rest[1] == "files":
                return ("file", rest[0], rest[2])
            if len(rest) >= 3 and rest[1] == "build":
                return ("build", rest[0], "/".join(rest[2:]))
            if len(rest) == 2 and rest[1] == "listing":
                return ("listing", rest[0], parse_qs(u.query).get("dry_run") == ["1"])
            return (None,)

        def do_PUT(self):
            if not self._auth():
                return
            r = self._route()
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            if r[0] == "listing":
                return self._listing(r[1], body)
            sha = hashlib.sha256(body).hexdigest()
            if self.headers.get("x-content-sha256") != sha:
                return self._reply(400, {"error": "sha256 mismatch"})
            if r[0] not in ("file", "build", "record"):
                return self._reply(404, {"error": "unknown path"})
            d = store / r[1]
            d.mkdir(exist_ok=True)
            if r[0] in ("file", "build"):
                f = d / ("files" if r[0] == "file" else "build") / r[2]
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(body + (b"x" if a.corrupt and r[2] == "source.zip" else b""))
                return self._reply(200, {"name": r[2], "sha256": sha, "bytes": len(body)})
            (d / "record.json").write_bytes(body)
            play = f"{host}/play/{r[1]}/"
            return self._reply(200, {"run_id": r[1], "url": f"{host}/model-wars/", "play_url": play,
                                     "preview_url": play})

        def _listing(self, run_id, body):
            rec_f = store / run_id / "record.json"
            if not rec_f.exists():
                return self._reply(404, {"error": "upload the run's record before its listing"})
            x = json.loads(body)
            rec = json.loads(rec_f.read_text())
            rnd = next((r for r in site_catalog()["rounds"] if r["id"] == x.get("round")), None)
            if not rnd:
                return self._reply(409, {"error": "no such round"})
            p = rec.get("prompt") or {}
            stored = p.get("task_sha256") or p.get("sha256")
            if stored not in (task_sha(rnd["prompt"]), prompt_sha(rnd["prompt"])):
                return self._reply(409, {"error": "this run's task isn't exactly the round's task"})
            res = x.get("result") or {}
            if not str(res.get("url", "")).startswith(f"{host}/play/{run_id}/"):
                return self._reply(400, {"error": "the result's link must point at this run's build"})
            for k in ("id", "model", "title", "kind", "url"):
                if not isinstance(res.get(k), str) or not res[k].strip():
                    return self._reply(422, {"error": f"{k} is required"})
            (store / run_id / "listing.json").write_text(json.dumps({"round": x["round"], "result": res}))
            return self._reply(200, {"run_id": run_id, "round": x["round"], "result_id": res["id"]})

        def do_DELETE(self):
            if not self._auth():
                return
            r = self._route()
            f = store / r[1] / "listing.json" if r[0] == "listing" else None
            if not f or not f.exists():
                return self._reply(404, {"error": "this run has no listing"})
            x = json.loads(f.read_text())
            x["unpublished"] = True
            f.write_text(json.dumps(x))
            return self._reply(200, {"run_id": r[1], "unpublished_at": "now"})

        def do_GET(self):
            r = self._route()
            if r[0] == "catalog":
                data = site_catalog()
                added = 0
                for x in [] if a.hide_listings else listings():
                    rnd = next((q for q in data["rounds"] if q["id"] == x["round"]), None)
                    if rnd and not any(y.get("id") == x["result"]["id"] for y in rnd["results"]):
                        rnd["results"].append(x["result"])
                        added += 1
                return self._reply(200, data, headers={"x-model-wars-runs": f"merged {added}"})
            if r[0] == "play":
                f = store / r[1] / "build" / r[2]
                if not f.is_file():
                    return self._reply(404, b"Not found\n", "text/plain")
                return self._reply(200, f.read_bytes(), "text/html" if r[2].endswith(".html") else "application/octet-stream")
            if not self._auth():
                return
            if r[0] == "list":
                return self._reply(200, {"runs": [{"run_id": d.name} for d in sorted(store.iterdir()) if d.is_dir()]})
            if r[0] == "listing" and (store / r[1] / "listing.json").exists():
                return self._reply(200, (store / r[1] / "listing.json").read_bytes())
            if r[0] == "record" and (store / r[1] / "record.json").exists():
                return self._reply(200, (store / r[1] / "record.json").read_bytes())
            if r[0] in ("file", "build"):
                f = store / r[1] / ("files" if r[0] == "file" else "build") / r[2]
                if f.is_file():
                    return self._reply(200, f.read_bytes(), "application/octet-stream")
            self._reply(404, {"error": "not found"})

    class S(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    S(("127.0.0.1", a.port), H).serve_forever()


if __name__ == "__main__":
    main()
