#!/usr/bin/env python3
"""End-to-end integration test: 1:1 Raw Blob Sidecar + DigitalOcean Spaces / S3 SigV4 Presigned Chunks.

Verifies:
  1. Pure-stdlib AWS SigV4 presigned URLs (both virtual-hosted DO Spaces format & path-style)
     and SigV4-authenticated HEAD/PUT/GET/Range/ListObjectsV2 against a real verifying mock S3 server.
  2. Exact 1:1 storage efficiency (a 3.5 MiB file stores 3,670,016 bytes in S3/Spaces, NOT 5-6x TPK3).
  3. Multi-tenant isolation (`u/<user>/blobs/...` — zero cross-user existence oracle or blob leak).
  4. Full 2-laptop `pp-drive init` + `pp-drive sync` + 3-way merge + conflicted copy + `pp-drive rewind`
     backed by Spaces presigned PUT/GET URLs.
  5. Browser download redirect (`/api/drive/file` -> `302 /api/drive/blobs/download`), cross-chunk
     HTTP `Range` (`206 Partial Content`), and streaming browser upload (`POST /api/drive/blobs/upload-file`).
  6. Per-user quota enforcement (`413 quota_exceeded`) for multi-tenant SaaS mode.
  7. Sovereign graduation (`pp-sync graduate`) carrying verified 1:1 raw blobs + `pricklypear-blobs` compose service.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import http.client
import http.server
import importlib.machinery
import importlib.util
import json
import os
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "scripts" / "pricklypear-os"
PP_SYNC = ROOT / "scripts" / "pp-sync"
PP_DRIVE = ROOT / "scripts" / "pp-drive"
PP_BLOBD = ROOT / "deploy" / "pp-blobd"


def _load_blobd():
    loader = importlib.machinery.SourceFileLoader("pp_blobd_mod", str(PP_BLOBD))
    spec = importlib.util.spec_from_loader("pp_blobd_mod", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


blobd = _load_blobd()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def assert_eq(got: Any, want: Any, label: str, detail: str = "") -> None:
    if got != want:
        raise AssertionError(f"FAIL [{label}]: got={got!r}, want={want!r}" + (f" ({detail})" if detail else ""))
    print(f"  PASS {label}")


def assert_true(cond: bool, label: str, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL [{label}]: {detail}")
    print(f"  PASS {label}")


def http_req(port: int, method: str, path: str, body: bytes = b"", headers: dict[str, str] | None = None):
    hdrs = dict(headers or {})
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    conn.request(method, path, body=body if body else None, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read()
    rh = {k.lower(): v for k, v in resp.getheaders()}
    conn.close()
    return resp.status, rh, data


def run_cli(script: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, env=env)
    if proc.returncode != 0:
        raise AssertionError(
            f"{script.name} {' '.join(args)} failed ({proc.returncode}):\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
        )
    return proc


# ============================================================================
# 1. SigV4-Verifying Mock S3 / DigitalOcean Spaces Server
# ============================================================================

class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class MockS3State:
    def __init__(self, bucket: str, region: str, access_key: str, secret_key: str) -> None:
        self.bucket = bucket
        self.region = region
        self.access_key = access_key
        self.secret_key = secret_key
        self.lock = threading.Lock()
        self.objects: dict[str, bytes] = {}
        self.mtimes: dict[str, float] = {}
        self.presigned_puts = 0
        self.presigned_gets = 0
        self.deletes = 0

    def verify_sigv4(self, method: str, raw_path: str, headers: Any, body: bytes) -> tuple[bool, str, bool]:
        """Returns (ok, reason, is_presigned)."""
        split = urllib.parse.urlsplit(raw_path)
        uri = split.path
        qs = urllib.parse.parse_qs(split.query, keep_blank_values=True)

        if "X-Amz-Signature" in qs:
            # Query-string presigned URL verification
            got_sig = qs["X-Amz-Signature"][0]
            cred = (qs.get("X-Amz-Credential") or [""])[0]
            amz_date = (qs.get("X-Amz-Date") or [""])[0]
            signed_hdrs_s = (qs.get("X-Amz-SignedHeaders") or [""])[0]
            parts = cred.split("/")
            if len(parts) != 5 or parts[0] != self.access_key or parts[2] != self.region or parts[3] != "s3":
                return False, "bad_credential", True
            date_stamp = parts[1]
            scope = "/".join(parts[1:])

            # Rebuild canonical query string excluding X-Amz-Signature
            q_pairs: list[tuple[str, str]] = []
            for k, vs in qs.items():
                if k == "X-Amz-Signature":
                    continue
                for v in vs:
                    q_pairs.append((k, v))
            q_pairs.sort(key=lambda kv: (kv[0], kv[1]))
            canon_qs = "&".join(f"{blobd._rfc3986_quote(k)}={blobd._rfc3986_quote(v)}" for k, v in q_pairs)

            signed_hdrs = [h.strip().lower() for h in signed_hdrs_s.split(";") if h.strip()]
            canon_hdrs = "".join(f"{h}:{(headers.get(h) or '').strip()}\n" for h in signed_hdrs)
            canon_req = "\n".join([method.upper(), uri, canon_qs, canon_hdrs, ";".join(signed_hdrs), "UNSIGNED-PAYLOAD"])
            sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canon_req.encode("utf-8")).hexdigest()])
            want_sig = hmac.new(blobd._signing_key(self.secret_key, date_stamp, self.region), sts.encode("utf-8"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(got_sig, want_sig):
                return False, f"sig_mismatch", True
            return True, "ok", True

        # Header-based SigV4 verification
        auth = headers.get("Authorization") or ""
        if not auth.startswith("AWS4-HMAC-SHA256 "):
            return False, "missing_auth", False
        kv_map: dict[str, str] = {}
        for part in auth[len("AWS4-HMAC-SHA256 "):].split(","):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                kv_map[k.strip()] = v.strip()
        cred = kv_map.get("Credential", "")
        signed_hdrs_s = kv_map.get("SignedHeaders", "")
        got_sig = kv_map.get("Signature", "")
        amz_date = headers.get("X-Amz-Date") or ""
        payload_hash = headers.get("X-Amz-Content-Sha256") or ""
        if payload_hash != hashlib.sha256(body).hexdigest():
            return False, "payload_hash_mismatch", False
        parts = cred.split("/")
        if len(parts) != 5 or parts[0] != self.access_key or parts[2] != self.region or parts[3] != "s3":
            return False, "bad_credential", False
        date_stamp = parts[1]
        scope = "/".join(parts[1:])

        q_pairs = []
        for k, vs in qs.items():
            for v in vs:
                q_pairs.append((k, v))
        q_pairs.sort(key=lambda kv: (kv[0], kv[1]))
        canon_qs = "&".join(f"{blobd._rfc3986_quote(k)}={blobd._rfc3986_quote(v)}" for k, v in q_pairs)
        signed_hdrs = [h.strip().lower() for h in signed_hdrs_s.split(";") if h.strip()]
        canon_hdrs = "".join(f"{h}:{(headers.get(h) or '').strip()}\n" for h in signed_hdrs)
        canon_req = "\n".join([method.upper(), uri, canon_qs, canon_hdrs, ";".join(signed_hdrs), payload_hash])
        sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canon_req.encode("utf-8")).hexdigest()])
        want_sig = hmac.new(blobd._signing_key(self.secret_key, date_stamp, self.region), sts.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(got_sig, want_sig):
            return False, "sig_mismatch", False
        return True, "ok", False


def start_mock_s3(state: MockS3State) -> tuple[ThreadingServer, int]:
    port = free_port()

    class MockS3Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def _extract_key(self) -> tuple[str | None, dict[str, list[str]]]:
            split = urllib.parse.urlsplit(self.path)
            qs = urllib.parse.parse_qs(split.query, keep_blank_values=True)
            p = urllib.parse.unquote(split.path).lstrip("/")
            if p == state.bucket:
                return "", qs
            if p.startswith(state.bucket + "/"):
                return p[len(state.bucket) + 1:], qs
            return None, qs

        def _send(self, code: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)

        def do_HEAD(self) -> None:
            ok, reason, _ = state.verify_sigv4("HEAD", self.path, self.headers, b"")
            if not ok:
                self._send(403, reason.encode("utf-8"))
                return
            key, _ = self._extract_key()
            if key is None:
                self._send(404)
                return
            with state.lock:
                obj = state.objects.get(key)
            if obj is None:
                self._send(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(obj)))
            self.end_headers()

        def do_PUT(self) -> None:
            cl = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(cl) if cl > 0 else b""
            ok, reason, is_pre = state.verify_sigv4("PUT", self.path, self.headers, body)
            if not ok:
                self._send(403, reason.encode("utf-8"))
                return
            key, _ = self._extract_key()
            if not key:
                self._send(400)
                return
            with state.lock:
                state.objects[key] = body
                state.mtimes[key] = time.time()
                if is_pre:
                    state.presigned_puts += 1
            self._send(200, b"")

        def do_DELETE(self) -> None:
            ok, reason, _ = state.verify_sigv4("DELETE", self.path, self.headers, b"")
            if not ok:
                self._send(403, reason.encode("utf-8"))
                return
            key, _ = self._extract_key()
            if not key:
                self._send(404)
                return
            with state.lock:
                if key in state.objects:
                    del state.objects[key]
                    state.mtimes.pop(key, None)
                    state.deletes += 1
            self._send(204, b"")

        def do_GET(self) -> None:
            ok, reason, is_pre = state.verify_sigv4("GET", self.path, self.headers, b"")
            if not ok:
                self._send(403, reason.encode("utf-8"))
                return
            key, qs = self._extract_key()
            if key is None:
                self._send(404)
                return
            if key == "" and (qs.get("list-type") or [""])[0] == "2":
                pfx = (qs.get("prefix") or [""])[0]
                with state.lock:
                    items = [
                        (k, len(v), state.mtimes.get(k, time.time()))
                        for k, v in sorted(state.objects.items())
                        if k.startswith(pfx)
                    ]
                xml_parts = ['<?xml version="1.0" encoding="UTF-8"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><IsTruncated>false</IsTruncated>']
                for k, sz, mt in items:
                    lm = datetime.datetime.fromtimestamp(mt, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
                    xml_parts.append(f"<Contents><Key>{k}</Key><Size>{sz}</Size><LastModified>{lm}</LastModified></Contents>")
                xml_parts.append("</ListBucketResult>")
                self._send(200, "".join(xml_parts).encode("utf-8"), {"Content-Type": "application/xml"})
                return
            with state.lock:
                obj = state.objects.get(key)
                if obj is not None and is_pre:
                    state.presigned_gets += 1
            if obj is None:
                self._send(404)
                return
            rng_hdr = self.headers.get("Range") or ""
            if rng_hdr.startswith("bytes="):
                a_s, b_s = rng_hdr[6:].split("-", 1)
                a = int(a_s)
                b = int(b_s) if b_s else len(obj) - 1
                sliced = obj[a : b + 1]
                self._send(206, sliced, {"Content-Range": f"bytes {a}-{b}/{len(obj)}"})
                return
            self._send(200, obj, {"Content-Type": "application/octet-stream"})

    srv = ThreadingServer(("127.0.0.1", port), MockS3Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


# ============================================================================
# 2. Mini Caddy-Equivalent Reverse Proxy (`/api/drive/blobs/*` -> pp-blobd)
# ============================================================================

def start_proxy(core_port: int, blob_port: int) -> tuple[ThreadingServer, int]:
    port = free_port()

    class ProxyHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def _forward(self) -> None:
            target_port = blob_port if self.path.startswith("/api/drive/blobs/") else core_port
            cl = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(cl) if cl > 0 else b""
            fwd_hdrs = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection")}
            conn = http.client.HTTPConnection("127.0.0.1", target_port, timeout=30)
            try:
                conn.request(self.command, self.path, body=body if body else None, headers=fwd_hdrs)
                resp = conn.getresponse()
                data = resp.read()
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    if k.lower() in ("transfer-encoding", "connection", "content-length"):
                        continue
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
            finally:
                conn.close()

        do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = _forward

    srv = ThreadingServer(("127.0.0.1", port), ProxyHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


def start_core(store: Path, port: int) -> subprocess.Popen:
    proc = subprocess.Popen(
        [str(LAUNCHER), "serve", str(store), str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.time() + 15.0
    while time.time() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"tcvm serve exited early: {out}\n{err}")
        try:
            st, _, _ = http_req(port, "GET", "/api/health")
            if st == 200:
                return proc
        except Exception:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("Timed out waiting for tcvm serve")


def start_blobd(port: int, core_port: int, extra_env: dict[str, str]) -> subprocess.Popen:
    env = dict(os.environ)
    env.update({
        "PP_CORE_URL": f"http://127.0.0.1:{core_port}",
        "PP_BLOB_BIND": "127.0.0.1",
        "PP_BLOB_PORT": str(port),
    })
    env.update(extra_env)
    proc = subprocess.Popen(
        [sys.executable, str(PP_BLOBD)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    deadline = time.time() + 10.0
    while time.time() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"pp-blobd exited early: {out}\n{err}")
        try:
            st, _, _ = http_req(port, "GET", "/api/drive/blobs/health")
            if st == 200:
                return proc
        except Exception:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("Timed out waiting for pp-blobd")


def stop_proc(proc: subprocess.Popen | None) -> None:
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def main() -> int:
    print("=== Test 1: DigitalOcean Spaces Virtual-Hosted SigV4 Presigner Format ===")
    do_signer = blobd.S3Signer(
        endpoint="https://nyc3.digitaloceanspaces.com",
        region="nyc3",
        bucket="my-pp-drive",
        access_key="DO00TESTACCESSKEY",
        secret_key="DO00TESTSECRETKEY",
        prefix="prod/",
    )
    fixed_dt = datetime.datetime(2026, 12, 29, 4, 0, 0, tzinfo=datetime.timezone.utc)
    sample_h = hashlib.sha256(b"hello spaces").hexdigest()
    do_url = do_signer.presign_url("PUT", do_signer.object_key("alice", sample_h), expires=600, now_utc=fixed_dt)
    u = urllib.parse.urlsplit(do_url)
    qs = urllib.parse.parse_qs(u.query)
    assert_eq(u.scheme, "https", "DO Spaces scheme")
    assert_eq(u.netloc, "my-pp-drive.nyc3.digitaloceanspaces.com", "DO Spaces virtual-hosted bucket domain")
    assert_eq(u.path, f"/prod/u/alice/blobs/{sample_h[:2]}/{sample_h}", "DO Spaces per-user blob key path")
    assert_eq(qs["X-Amz-Algorithm"][0], "AWS4-HMAC-SHA256", "SigV4 algorithm")
    assert_eq(qs["X-Amz-Credential"][0], "DO00TESTACCESSKEY/20261229/nyc3/s3/aws4_request", "SigV4 scope")
    assert_eq(qs["X-Amz-SignedHeaders"][0], "host", "SigV4 signed headers")
    assert_eq(len(qs["X-Amz-Signature"][0]), 64, "SigV4 64-hex signature")

    with tempfile.TemporaryDirectory(prefix="pp-spaces-e2e-") as td:
        base = Path(td)
        cloud_store = base / "cloud-store"
        laptop1 = base / "laptop1"
        laptop2 = base / "laptop2"
        grad_out = base / "alice-sovereign"

        core_proc = None
        blob_proc = None
        quota_proc = None
        s3_srv = None
        proxy_srv = None

        try:
            print("\n=== Test 2: Boot Shared Cloud + SigV4 Mock Spaces + pp-blobd + Proxy ===")
            subprocess.run([str(LAUNCHER), "boot", str(cloud_store)], check=True, stdout=subprocess.DEVNULL)
            subprocess.run([str(LAUNCHER), "seed-admin", str(cloud_store), "admin", "adm-pass-1", "adm-tok-1"], check=True, stdout=subprocess.DEVNULL)
            core_port = free_port()
            core_proc = start_core(cloud_store, core_port)

            # Invite & redeem alice and bob (using /users/invite + /invites/redeem)
            def create_user(uname: str, pw: str) -> str:
                adm_hdrs = {"Authorization": "Bearer adm-tok-1", "Content-Type": "application/x-www-form-urlencoded"}
                st, _, body = http_req(core_port, "POST", "/users/invite", b"role=member", adm_hdrs)
                assert_eq(st, 200, f"mint invite for {uname}")
                text = body.decode("utf-8", "replace")
                marker = "/invites/redeem?token="
                idx = text.find(marker)
                assert_true(idx > 0, f"invite link present for {uname}")
                inv_tok = text[idx + len(marker):].split("<", 1)[0].split('"', 1)[0].strip()
                form = urllib.parse.urlencode({"token": inv_tok, "username": uname, "password": pw}).encode("utf-8")
                st2, rh2, b2 = http_req(core_port, "POST", "/invites/redeem", form, {"Content-Type": "application/x-www-form-urlencoded"})
                assert_true(st2 in (200, 302, 303), f"redeem invite for {uname}", b2.decode("utf-8", "replace"))
                cookie = rh2.get("set-cookie") or ""
                for part in cookie.split(";"):
                    p = part.strip()
                    if p.startswith("pp_sid="):
                        return p.split("=", 1)[1].strip()
                raise AssertionError(f"No pp_sid returned for {uname}: {rh2}")

            alice_tok = create_user("alice", "alice-pw-1234")
            bob_tok = create_user("bob", "bob-pw-12345")

            s3_state = MockS3State("pp-drive-bucket", "nyc3", "AKIA_TEST_DO", "SECRET_TEST_DO_KEY")
            s3_srv, s3_port = start_mock_s3(s3_state)

            blob_port = free_port()
            blob_proc = start_blobd(blob_port, core_port, {
                "PP_BLOB_BACKEND": "s3",
                "PP_BLOB_CHUNK_SIZE": "1048576",  # 1 MiB chunks for multi-chunk test
                "PP_S3_ENDPOINT": f"http://127.0.0.1:{s3_port}",
                "PP_S3_REGION": "nyc3",
                "PP_S3_BUCKET": "pp-drive-bucket",
                "PP_S3_ACCESS_KEY": "AKIA_TEST_DO",
                "PP_S3_SECRET_KEY": "SECRET_TEST_DO_KEY",
                "PP_S3_FORCE_PATH_STYLE": "1",
            })
            proxy_srv, proxy_port = start_proxy(core_port, blob_port)
            proxy_url = f"http://127.0.0.1:{proxy_port}"

            st, _, cfg_raw = http_req(proxy_port, "GET", "/api/drive/blobs/config", headers={"Authorization": f"Bearer {alice_tok}"})
            assert_eq(st, 200, "blob config endpoint authenticated")
            cfg = json.loads(cfg_raw)
            assert_eq(cfg["backend"], "s3", "blob backend is s3")
            assert_eq(cfg["direct_presign"], True, "direct presign enabled")

            st_unauth, _, _ = http_req(proxy_port, "GET", "/api/drive/blobs/config")
            assert_eq(st_unauth, 401, "blob config rejects unauthenticated caller")

            print("\n=== Test 3: 1:1 Storage Proof & Direct Spaces Presigned Uploads (3.5 MiB file) ===")
            run_cli(PP_DRIVE, "init", proxy_url, str(laptop1), "--user", "alice", "--token", alice_tok, "--device", "macbook", "--json")

            big_bytes = bytes((i * 131 + (i >> 20) * 19 + 17) & 0xFF for i in range(3_670_016))  # 3.5 MiB -> 4 distinct chunks (3x1MiB + 0.5MiB)
            big_sha = hashlib.sha256(big_bytes).hexdigest()
            (laptop1 / "Drive" / "media").mkdir(parents=True, exist_ok=True)
            (laptop1 / "Drive" / "media" / "clip.bin").write_bytes(big_bytes)
            (laptop1 / "Drive" / "docs").mkdir(parents=True, exist_ok=True)
            (laptop1 / "Drive" / "docs" / "plan.md").write_text("# v1 plan\n", encoding="utf-8")

            s1 = json.loads(run_cli(PP_DRIVE, "sync", str(laptop1), "--token", alice_tok, "--json").stdout)
            assert_eq(s1["action"], "pushed", "laptop1 pushed initial files")
            assert_eq(s1["blob_backend"], "s3", "laptop1 detected s3 blob backend")
            assert_eq(s1["uploaded_blobs"], 5, "uploaded 4 chunks (3.5 MiB) + 1 chunk (plan.md) = 5 raw blobs")
            assert_true(s3_state.presigned_puts >= 5, "blobs uploaded directly to Spaces via SigV4 presigned PUTs", f"puts={s3_state.presigned_puts}")

            # Verify EXACT 1:1 storage size in Spaces (NO 5-6x TPK3 bloat!)
            with s3_state.lock:
                alice_keys = {k: len(v) for k, v in s3_state.objects.items() if k.startswith("u/alice/blobs/")}
            want_total_bytes = len(big_bytes) + len(b"# v1 plan\n")
            assert_eq(sum(alice_keys.values()), want_total_bytes, "EXACT 1:1 byte storage in DO Spaces (zero TPK3 bloat)")

            # Verify dedup: copying the same 3.5 MiB file to a second path uploads 0 new blobs!
            (laptop1 / "Drive" / "media" / "clip-copy.bin").write_bytes(big_bytes)
            s1_dup = json.loads(run_cli(PP_DRIVE, "sync", str(laptop1), "--token", alice_tok, "--json").stdout)
            assert_eq(s1_dup["uploaded_blobs"], 0, "duplicate 3.5 MiB file uploads 0 new blobs (100% dedup)")

            print("\n=== Test 4: Multi-Tenant Blob Isolation (Zero Cross-User Existence Oracle) ===")
            alice_blob_hashes = [k.rsplit("/", 1)[-1] for k in alice_keys.keys()]
            st_m, _, m_body = http_req(
                proxy_port, "POST", "/api/drive/blobs/missing",
                json.dumps({"hashes": alice_blob_hashes}).encode(),
                {"Authorization": f"Bearer {bob_tok}", "Content-Type": "application/json"},
            )
            assert_eq(st_m, 200, "bob missing check succeeds")
            assert_eq(len(json.loads(m_body)["missing"]), len(alice_blob_hashes), "bob sees ALL of alice's hashes as missing (no dedup oracle)")

            st_raw, _, _ = http_req(proxy_port, "GET", f"/api/drive/blobs/raw/{alice_blob_hashes[0]}", headers={"Authorization": f"Bearer {bob_tok}"})
            assert_eq(st_raw, 404, "bob cannot read alice's raw blob")

            st_dl_bob, _, _ = http_req(proxy_port, "GET", "/api/drive/blobs/download?path=media/clip.bin", headers={"Authorization": f"Bearer {bob_tok}"})
            assert_eq(st_dl_bob, 404, "bob cannot download alice's Drive file")

            print("\n=== Test 5: Browser Redirect, Streaming Download, Cross-Chunk Range & Streaming Upload ===")
            st_redir, rh_redir, _ = http_req(proxy_port, "GET", "/api/drive/file?path=media/clip.bin", headers={"Authorization": f"Bearer {alice_tok}"})
            assert_eq(st_redir, 302, "/api/drive/file redirects blob-backed file")
            assert_eq(rh_redir.get("location"), "/api/drive/blobs/download?path=media/clip.bin", "redirect points to /api/drive/blobs/download")

            st_dl, rh_dl, dl_bytes = http_req(proxy_port, "GET", rh_redir["location"], headers={"Authorization": f"Bearer {alice_tok}"})
            assert_eq(st_dl, 200, "browser streaming download returns 200")
            assert_eq(hashlib.sha256(dl_bytes).hexdigest(), big_sha, "streamed 3.5 MiB file matches exact SHA-256")
            assert_eq(rh_dl.get("x-drive-sha256"), big_sha, "X-Drive-SHA256 header matches")

            # Cross-chunk Range request spanning chunk 0 -> chunk 1 -> chunk 2 (1048500..2097200)
            st_rng, rh_rng, rng_bytes = http_req(
                proxy_port, "GET", "/api/drive/blobs/download?path=media/clip.bin",
                headers={"Authorization": f"Bearer {alice_tok}", "Range": "bytes=1048500-2097200"},
            )
            assert_eq(st_rng, 206, "cross-chunk Range returns 206 Partial Content")
            assert_eq(rh_rng.get("content-range"), f"bytes 1048500-2097200/{len(big_bytes)}", "Content-Range exact")
            assert_eq(rng_bytes, big_bytes[1048500:2097201], "cross-chunk Range payload byte-identical")

            # Streaming browser upload (POST /api/drive/blobs/upload-file)
            web_bytes = bytes((i * 73 + 9) & 0xFF for i in range(2_300_000))
            st_up, _, up_body = http_req(
                proxy_port, "POST", "/api/drive/blobs/upload-file?path=web/streamed.bin&mime=application/octet-stream&device=web",
                body=web_bytes,
                headers={"Authorization": f"Bearer {alice_tok}", "Content-Type": "application/octet-stream"},
            )
            assert_eq(st_up, 200, "streaming web upload returns 200", up_body.decode("utf-8", "replace"))
            assert_eq(json.loads(up_body)["sha256"], hashlib.sha256(web_bytes).hexdigest(), "web upload manifest SHA-256 matches")

            st_dl2, _, dl2_bytes = http_req(proxy_port, "GET", "/api/drive/blobs/download?path=web/streamed.bin", headers={"Authorization": f"Bearer {alice_tok}"})
            assert_eq(st_dl2, 200, "download web-uploaded blob file")
            assert_eq(dl2_bytes, web_bytes, "web-uploaded 2.3 MiB file round-trips byte-identical")

            print("\n=== Test 6: 2-Laptop Sync, Offline 3-Way Merge, Conflicted Copy & Rewind over Spaces ===")
            init2 = json.loads(run_cli(PP_DRIVE, "init", proxy_url, str(laptop2), "--user", "alice", "--token", alice_tok, "--device", "thinkpad", "--json").stdout)
            assert_eq(init2["blob_backend"], "s3", "laptop2 uses s3 blob backend")
            assert_true(s3_state.presigned_gets >= 5, "laptop2 downloaded blobs directly from Spaces via presigned GETs", f"gets={s3_state.presigned_gets}")
            assert_eq((laptop2 / "Drive" / "media" / "clip.bin").read_bytes(), big_bytes, "laptop2 materialized exact 3.5 MiB file")
            assert_eq((laptop2 / "Drive" / "web" / "streamed.bin").read_bytes(), web_bytes, "laptop2 materialized web-uploaded file")

            # Sync laptop1 to pick up web/streamed.bin first
            run_cli(PP_DRIVE, "sync", str(laptop1), "--token", alice_tok, "--json")

            # Concurrent offline edits on laptop1 and laptop2
            (laptop1 / "Drive" / "docs" / "plan.md").write_text("# macbook edit\n", encoding="utf-8")
            (laptop1 / "Drive" / "docs" / "from-mac.txt").write_text("hello from macbook\n", encoding="utf-8")
            run_cli(PP_DRIVE, "sync", str(laptop1), "--token", alice_tok, "--json")

            (laptop2 / "Drive" / "docs" / "plan.md").write_text("# thinkpad edit\n", encoding="utf-8")
            (laptop2 / "Drive" / "docs" / "from-thinkpad.txt").write_text("hello from thinkpad\n", encoding="utf-8")
            m2 = json.loads(run_cli(PP_DRIVE, "sync", str(laptop2), "--token", alice_tok, "--json").stdout)
            assert_eq(m2["action"], "merged", "laptop2 3-way merged over blob-backed Drive")
            assert_eq(len(m2["conflicts"]), 1, "exactly 1 conflicted copy created")
            assert_eq((laptop2 / "Drive" / "docs" / "from-mac.txt").read_text(), "hello from macbook\n", "disjoint file merged cleanly")
            assert_eq((laptop2 / "Drive" / "docs" / "plan.md").read_text(), "# macbook edit\n", "remote version kept at canonical path")
            conflict_rel = m2["conflicts"][0]
            assert_eq((laptop2 / "Drive" / conflict_rel).read_text(), "# thinkpad edit\n", "local edit preserved in conflicted copy")

            # Dropbox Rewind to earlier commit before web upload & conflict
            hist = json.loads(run_cli(PP_DRIVE, "history", str(laptop2), "--limit", "20", "--json").stdout)["commits"]
            early_commit = hist[-1]["hash"]
            run_cli(PP_DRIVE, "rewind", str(laptop2), early_commit, "--sync", "--token", alice_tok, "--json")
            assert_eq((laptop2 / "Drive" / "docs" / "plan.md").read_text(), "# v1 plan\n", "rewind restored v1 plan.md from Spaces blobs")

            print("\n=== Test 7: Per-User Storage Quota Enforcement (413 quota_exceeded) ===")
            quota_port = free_port()
            quota_proc = start_blobd(quota_port, core_port, {
                "PP_BLOB_BACKEND": "local",
                "PP_BLOB_DIR": str(base / "quota-blobs"),
                "PP_BLOB_USER_QUOTA_BYTES": "1024",
            })
            big_chunk = b"X" * 2048
            big_chunk_h = hashlib.sha256(big_chunk).hexdigest()
            st_q, _, q_body = http_req(
                quota_port, "PUT", f"/api/drive/blobs/raw/{big_chunk_h}",
                body=big_chunk,
                headers={"Authorization": f"Bearer {bob_tok}"},
            )
            assert_eq(st_q, 413, "quota_exceeded rejects oversized blob PUT", q_body.decode("utf-8", "replace"))

            st_qp, _, qp_body = http_req(
                quota_port, "POST", "/api/drive/blobs/presign",
                body=json.dumps({"op": "put", "hashes": [big_chunk_h], "sizes": {big_chunk_h: 2048}}).encode(),
                headers={"Authorization": f"Bearer {bob_tok}", "Content-Type": "application/json"},
            )
            assert_eq(st_qp, 413, "quota_exceeded rejects oversized presign PUT", qp_body.decode("utf-8", "replace"))

            print("\n=== Test 8: Sovereign Graduation Carries Verified 1:1 Raw Blobs ===")
            grad_res = json.loads(run_cli(
                PP_SYNC, "graduate", str(laptop1 / ".ppstore"),
                "--out", str(grad_out), "--user", "alice", "--json",
            ).stdout)
            assert_true(grad_res["copied_blobs"] >= 5, "graduated bundle carries verified 1:1 raw blobs", f"copied={grad_res['copied_blobs']}")
            compose_txt = (grad_out / "docker-compose.yml").read_text(encoding="utf-8")
            assert_true("pricklypear-blobs:" in compose_txt, "graduated docker-compose.yml includes pricklypear-blobs")
            env_txt = (grad_out / ".env").read_text(encoding="utf-8")
            assert_true("PP_S3_ENDPOINT" in env_txt, "graduated .env includes ready-to-fill DO Spaces vars")

            print("\n=== Test 9: Retention-Aware Mark-and-Sweep GC, Grace Window & Empty Trash ===")
            # Sync laptop1 to latest (rewound v1 state) and delete media/clip.bin + media/clip-copy.bin
            run_cli(PP_DRIVE, "sync", str(laptop1), "--token", alice_tok, "--json")
            for p_del in (laptop1 / "Drive" / "media" / "clip.bin", laptop1 / "Drive" / "media" / "clip-copy.bin"):
                if p_del.exists():
                    p_del.unlink()
            run_cli(PP_DRIVE, "sync", str(laptop1), "--token", alice_tok, "--json")

            # Before empty-trash: deleted 3.5 MiB blobs remain reachable in history for Rewind -> 0 orphans
            gc_before = json.loads(run_cli(
                PP_DRIVE, "gc", str(laptop1), "--token", alice_tok, "--dry-run", "--grace-seconds", "0", "--json",
            ).stdout)
            assert_eq(gc_before["remote"]["orphan_blobs"], 0, "before prune, deleted file blobs remain protected for Rewind")

            # Empty trash WITH 24h grace window -> history squashed, but freshly-uploaded blobs skipped by grace!
            gc_grace = json.loads(run_cli(
                PP_DRIVE, "gc", str(laptop1), "--token", alice_tok, "--empty-trash", "--grace-seconds", "86400", "--json",
            ).stdout)
            assert_true(gc_grace["remote"]["prune"]["pruned_commits"] >= 1, "empty-trash pruned old commits")
            assert_eq(gc_grace["remote"]["prune"]["kept_commits"], 1, "empty-trash kept only live head commit")
            assert_eq(gc_grace["remote"]["deleted_blobs"], 0, "24h grace window protects recent blobs from premature deletion")
            assert_true(gc_grace["remote"]["skipped_grace_blobs"] >= 4, "grace window skipped >= 4 orphaned blobs")

            # Dry-run with grace=0 reports exact reclaimable space without deleting
            gc_dry = json.loads(run_cli(
                PP_DRIVE, "gc", str(laptop1), "--token", alice_tok, "--dry-run", "--grace-seconds", "0", "--json",
            ).stdout)
            assert_true(gc_dry["remote"]["orphan_blobs"] >= 4, "dry-run detects >= 4 orphaned blobs in Spaces")
            assert_true(gc_dry["remote"]["orphan_bytes"] >= len(big_bytes), "dry-run reports >= 3.5 MiB reclaimable")
            assert_eq(gc_dry["remote"]["deleted_blobs"], 0, "dry-run deletes 0 blobs")

            # Live sweep with grace=0 reclaims BOTH Spaces objects (SigV4 DELETE) AND local .ppstore/blobs
            gc_live = json.loads(run_cli(
                PP_DRIVE, "gc", str(laptop1), "--token", alice_tok, "--grace-seconds", "0", "--json",
            ).stdout)
            assert_true(gc_live["remote"]["deleted_blobs"] >= 4, "live GC deleted >= 4 orphaned blobs from DO Spaces")
            assert_true(gc_live["remote"]["freed_bytes"] >= len(big_bytes), "live GC freed >= 3.5 MiB in DO Spaces")
            assert_true(s3_state.deletes >= 4, "mock Spaces received SigV4 DELETE calls", f"deletes={s3_state.deletes}")
            assert_true(gc_live["local"]["deleted_blobs"] >= 4, "live GC also swept orphaned local .ppstore/blobs")

            # Live file (`docs/plan.md`) is STILL intact and downloadable after GC!
            st_live, _, live_body = http_req(
                proxy_port, "GET", "/api/drive/blobs/download?path=docs/plan.md",
                headers={"Authorization": f"Bearer {alice_tok}"},
            )
            assert_eq(st_live, 200, "live docs/plan.md still downloadable after GC")
            assert_eq(live_body, b"# v1 plan\n", "live docs/plan.md content intact after GC")

            # Verify `pp-blobd --gc --dry-run` operator CLI mode
            cli_gc_env = dict(os.environ)
            cli_gc_env.update({
                "PP_CORE_URL": f"http://127.0.0.1:{core_port}",
                "PP_BLOB_BACKEND": "s3",
                "PP_S3_ENDPOINT": f"http://127.0.0.1:{s3_port}",
                "PP_S3_REGION": "nyc3",
                "PP_S3_BUCKET": "pp-drive-bucket",
                "PP_S3_ACCESS_KEY": "AKIA_TEST_DO",
                "PP_S3_SECRET_KEY": "SECRET_TEST_DO_KEY",
                "PP_S3_FORCE_PATH_STYLE": "1",
            })
            op_gc = json.loads(run_cli(
                PP_BLOBD, "--gc", "--token", alice_tok, "--dry-run", "--grace-seconds", "0", "--json",
                env=cli_gc_env,
            ).stdout)
            assert_eq(op_gc["orphan_blobs"], 0, "pp-blobd --gc reports 0 remaining orphans in Spaces")
            assert_eq(op_gc["kept_blobs"], 1, "pp-blobd --gc kept the 1 live blob (docs/plan.md)")

            print("\n=== Test 10: pp-blobd Security Hardening (Download XSS/CRLF Neutralization & Session CSRF) ===")
            # Upload HTML & SVG files via streaming upload-file and verify strict download headers
            for fname, bad_mime, payload in (
                ('evil.html', 'text/html', b'<html><script>alert(1)</script></html>'),
                ('evil.svg', 'image/svg+xml', b'<svg onload="alert(1)"></svg>'),
                ('crlf.txt', 'text/plain\r\nX-Injected: yes', b'hello crlf'),
            ):
                up_q = urllib.parse.urlencode({"path": f"sec/{fname}", "mime": bad_mime, "device": "web"})
                st_u, _, ub = http_req(
                    proxy_port, "POST", f"/api/drive/blobs/upload-file?{up_q}",
                    body=payload,
                    headers={"Authorization": f"Bearer {alice_tok}", "Content-Type": "application/octet-stream"},
                )
                assert_eq(st_u, 200, f"upload {fname} ({bad_mime!r}) -> 200", ub.decode("utf-8", "replace"))
                st_d, rh_d, db = http_req(
                    proxy_port, "GET", f"/api/drive/blobs/download?path={urllib.parse.quote('sec/' + fname)}",
                    headers={"Authorization": f"Bearer {alice_tok}"},
                )
                assert_eq(st_d, 200, f"download sec/{fname} -> 200")
                assert_eq(db, payload, f"download sec/{fname} payload exact")
                ct_d = rh_d.get("content-type", "").lower()
                assert_true("text/html" not in ct_d and "image/svg+xml" not in ct_d, f"sec/{fname} Content-Type neutralized", ct_d)
                assert_eq(rh_d.get("x-content-type-options", "").lower(), "nosniff", f"sec/{fname} nosniff")
                assert_true("sandbox" in rh_d.get("content-security-policy", "").lower(), f"sec/{fname} sandbox CSP", str(rh_d))
                assert_true(rh_d.get("content-disposition", "").lower().startswith("attachment"), f"sec/{fname} Content-Disposition attachment", str(rh_d))
                assert_eq(rh_d.get("cache-control", "").lower(), "private, no-store", f"sec/{fname} Cache-Control private, no-store")
                assert_true("x-injected" not in rh_d, f"sec/{fname} zero injected headers", str(rh_d))

            # Cookie-authenticated mutating request with forged X-CSRF-Token must be rejected (403) before S3/disk writes
            st_csrf, _, csrf_b = http_req(
                proxy_port, "POST", "/api/drive/blobs/presign",
                body=json.dumps({"op": "put", "hashes": [sample_h]}).encode(),
                headers={
                    "Cookie": f"pp_sid={alice_tok}",
                    "X-CSRF-Token": "forged-csrf-token-value",
                    "Content-Type": "application/json",
                },
            )
            assert_eq(st_csrf, 403, "cookie POST /api/drive/blobs/presign with forged CSRF rejected (403)", csrf_b.decode("utf-8", "replace"))

            print("\nALL 1:1 RAW BLOB + DIGITALOCEAN SPACES / S3 + GC E2E TESTS PASSED!")
            return 0
        finally:
            stop_proc(quota_proc)
            stop_proc(blob_proc)
            stop_proc(core_proc)
            if proxy_srv is not None:
                proxy_srv.shutdown()
                proxy_srv.server_close()
            if s3_srv is not None:
                s3_srv.shutdown()
                s3_srv.server_close()


if __name__ == "__main__":
    sys.exit(main())
