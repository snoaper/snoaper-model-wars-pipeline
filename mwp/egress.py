"""The gate for runs on a provider's servers (ChatGPT, Claude, Google): an HTTPS proxy on localhost that lets the
run reach its provider's own hosts and nothing else.

The sandbox lets a run reach only this port on localhost, so everything the harness sends goes through here. It
answers CONNECT for an allowed host on port 443 and refuses everything else (other hosts, other ports, plain HTTP).
The traffic itself stays encrypted end to end: the gate sees which host a connection is for and how many bytes
passed, never what was in it. Every connection, allowed or refused, is logged for the run's record.
"""
import json
import select
import socket
import threading
import time


def allowed(host, hosts):
    """Whether host is one of hosts, or under one written as ".example.com"."""
    host = (host or "").lower().rstrip(".")
    for h in hosts:
        h = h.lower()
        if h.startswith("."):
            if host.endswith(h) or host == h[1:]:
                return True
        elif host == h:
            return True
    return False


class EgressGate:
    def __init__(self, port, hosts, log_path=None, connect=None):
        self.port, self.hosts, self.log_path = port, list(hosts), log_path
        self._connect = connect or (lambda host, port: socket.create_connection((host, port), timeout=30))
        self.connections, self.refused = [], []
        self.last_activity = 0.0
        self._lock = threading.Lock()
        self._sock = None
        self._stopping = threading.Event()

    # ---- running ----
    def start(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", self.port))
        s.listen(64)
        s.settimeout(0.5)
        self._sock = s
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def stop(self):
        self._stopping.set()
        try:
            self._sock.close()
        except Exception:
            pass
        if self.log_path:
            with self._lock:
                rows = list(self.connections)
            with open(self.log_path, "w") as f:
                for r in rows:
                    f.write(json.dumps(r) + "\n")

    def _accept(self):
        while not self._stopping.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _note(self, row):
        with self._lock:
            self.connections.append(row)
            if not row["allowed"]:
                self.refused.append(f"{row['host']}:{row['port']}")

    def _handle(self, conn):
        conn.settimeout(30)
        row = {"t": time.time(), "host": None, "port": None, "allowed": False, "bytes_up": 0, "bytes_down": 0}
        try:
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 16384:
                part = conn.recv(4096)
                if not part:
                    return
                head += part
            first = head.split(b"\r\n", 1)[0].decode("latin-1")
            method, target = (first.split(" ") + ["", ""])[:2]
            if method.upper() != "CONNECT":
                row.update(host=target[:200], port=None, why="only HTTPS (CONNECT) is allowed")
                self._note(row)
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            host, _, port = target.rpartition(":")
            host = host.strip("[]")
            port = int(port) if port.isdigit() else None
            row.update(host=host, port=port)
            if port != 443 or not allowed(host, self.hosts):
                row["why"] = "not one of this run's allowed hosts" if port == 443 else "only port 443 is allowed"
                self._note(row)
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            try:
                up = self._connect(host, port)
            except OSError as e:
                row.update(allowed=True, why=f"couldn't connect: {e}")
                self._note(row)
                conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            row["allowed"] = True
            self._note(row)
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            extra = head.split(b"\r\n\r\n", 1)[1]
            if extra:
                up.sendall(extra)
                row["bytes_up"] += len(extra)
            self._pipe(conn, up, row)
        except Exception as e:
            row.setdefault("why", f"{type(e).__name__}: {e}")
        finally:
            row["closed"] = time.time()
            try:
                conn.close()
            except Exception:
                pass

    def _pipe(self, a, b, row):
        a.settimeout(None)
        b.settimeout(None)
        try:
            while not self._stopping.is_set():
                r, _, _ = select.select([a, b], [], [], 1.0)
                for s in r:
                    data = s.recv(65536)
                    if not data:
                        return
                    (b if s is a else a).sendall(data)
                    with self._lock:
                        if s is a:
                            row["bytes_up"] += len(data)
                        else:
                            row["bytes_down"] += len(data)
                            self.last_activity = time.time()   # the provider sent something: the run is alive
        finally:
            try:
                b.close()
            except Exception:
                pass

    def summary(self):
        with self._lock:
            hosts = sorted({r["host"] for r in self.connections if r["allowed"] and r["host"]})
            return {"allowed_hosts": list(self.hosts), "hosts_used": hosts,
                    "connections": sum(1 for r in self.connections if r["allowed"]),
                    "refused": list(self.refused),
                    "bytes_up": sum(r["bytes_up"] for r in self.connections),
                    "bytes_down": sum(r["bytes_down"] for r in self.connections)}
