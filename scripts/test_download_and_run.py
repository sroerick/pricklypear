#!/usr/bin/env python3
"""End-to-end integration test for BOTH "Download & Run" workflows:

  Flow 1 (Fresh Download):
    - GET /download/pricklypear-linux-x86_64 -> single self-contained Linux x86-64 executable.
    - Execute binary locally -> auto-unpacks, boots base OS, mints local X25519 vault.key
      in pure Tuna (zero Python dependency), starts server on 127.0.0.1, mints 60s single-use
      /auth/local?token=... URL.
    - Verifies proxy-header / non-loopback rejection (403), one-time redemption (302 -> /
      with HttpOnly pp_sid cookie), replay rejection (403), and live Studio access (200).

  Flow 2 (Cloud -> Download My Pricklypear -> Run Locally):
    - Shared cloud with admin, alice, and bob.
    - Alice creates Drive file + compiles live app /live/alice/my_widget; bob creates secret file.
    - Alice POSTs /api/export/download (CSRF-protected) -> downloads pricklypear-alice-linux-x86_64.
    - Execute pricklypear-alice-linux-x86_64 locally -> opens straight into Studio as alice (admin),
      with alice's Drive file + live app intact, fresh local vault.key, and ZERO trace of bob!
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "scripts" / "pricklypear-os"
BLOBD = ROOT / "deploy" / "pp-blobd"
BASE_BIN = ROOT / "dist" / "pricklypear-linux-x86_64"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def req(port: int, method: str, path: str, body: bytes | str = b"", headers: dict[str, str] | None = None):
    hdrs = dict(headers or {})
    if isinstance(body, str):
        body = body.encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request(method, path, body=body, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, dict(resp.getheaders()), data


def extract_cookie(hdrs: dict[str, str]) -> str:
    for k, v in hdrs.items():
        if k.lower() == "set-cookie" and "pp_sid=" in v:
            return v.split(";", 1)[0]
    return ""


def extract_csrf(html: str) -> str:
    m = re.search(r'<meta\s+name="pp-csrf"\s+content="([^"]+)"', html)
    return m.group(1) if m else ""


def assert_eq(got, want, label: str, detail: str = "") -> None:
    if got != want:
        raise AssertionError(f"FAIL [{label}]: got={got!r}, want={want!r}" + (f" ({detail})" if detail else ""))
    print(f"  PASS {label}")


def assert_true(cond: bool, label: str, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL [{label}]: {detail}")
    print(f"  PASS {label}")


def wait_http(port: int, path: str, proc: subprocess.Popen, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"Process exited early ({proc.returncode}):\nSTDOUT:\n{out}\nSTDERR:\n{err}")
        try:
            st, _, _ = req(port, "GET", path)
            if st == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for http://127.0.0.1:{port}{path}")


def wait_file(path: Path, proc: subprocess.Popen, timeout: float = 25.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"Executable exited early ({proc.returncode}):\nSTDOUT:\n{out}\nSTDERR:\n{err}")
        if path.is_file() and path.stat().st_size > 0:
            return path.read_text(encoding="utf-8").strip()
        time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {path}")


def stop_proc(proc: subprocess.Popen | None) -> None:
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def login(port: int, username: str, password: str) -> tuple[str, str]:
    body = urllib.parse.urlencode({"username": username, "password": password})
    st, hdrs, _ = req(port, "POST", "/login", body, {"Content-Type": "application/x-www-form-urlencoded"})
    assert_true(st in (200, 302, 303), f"login {username} ok", f"status={st}")
    cookie = extract_cookie(hdrs)
    st2, _, raw = req(port, "GET", "/profile", headers={"Cookie": cookie})
    assert_eq(st2, 200, f"GET /profile as {username}")
    csrf = extract_csrf(raw.decode("utf-8", errors="replace"))
    return cookie, csrf


def main() -> int:
    assert_true(BASE_BIN.is_file(), "prebuilt dist/pricklypear-linux-x86_64 exists")
    tmp = Path(tempfile.mkdtemp(prefix="pp-dl-run-"))
    procs: list[subprocess.Popen] = []
    try:
        # 0. Start shared cloud (tcvm serve + pp-blobd)
        cloud_store = tmp / "cloud-store"
        cloud_blobs = tmp / "cloud-blobs"
        subprocess.run([str(LAUNCHER), "boot", str(cloud_store)], check=True)
        subprocess.run([str(LAUNCHER), "seed-admin", str(cloud_store), "admin", "admin-cloud-pass", "tok-cloud-admin"], check=True)
        subprocess.run([str(LAUNCHER), "init-vault", str(cloud_store), str(tmp / "cloud-vault.key")], check=True)

        cloud_port = free_port()
        cloud_proc = subprocess.Popen(
            [str(LAUNCHER), "serve", str(cloud_store), str(cloud_port)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        procs.append(cloud_proc)
        wait_http(cloud_port, "/api/health", cloud_proc)

        blob_port = free_port()
        blob_env = dict(os.environ)
        blob_env["PP_CORE_URL"] = f"http://127.0.0.1:{cloud_port}"
        blob_env["PP_BLOB_DIR"] = str(cloud_blobs)
        blob_env["PP_BLOB_BACKEND"] = "local"
        blob_env["PP_EXPORT_BASE_BIN"] = str(BASE_BIN)
        blob_proc = subprocess.Popen(
            [sys.executable, str(BLOBD), "--bind", "127.0.0.1", "--port", str(blob_port)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=blob_env,
        )
        procs.append(blob_proc)
        wait_http(blob_port, "/api/drive/blobs/health", blob_proc)

        # =====================================================================
        # FLOW 1: Fresh public download -> run binary -> auto loopback login
        # =====================================================================
        print("\n=== FLOW 1: Fresh Download & Run Locally ===")
        st, hdrs, fresh_bytes = req(blob_port, "GET", "/download/pricklypear-linux-x86_64")
        assert_eq(st, 200, "GET /download/pricklypear-linux-x86_64 -> 200")
        assert_true(len(fresh_bytes) > 500_000, f"downloaded executable is non-trivial ({len(fresh_bytes)} bytes)")
        fresh_exe = tmp / "pricklypear-fresh"
        fresh_exe.write_bytes(fresh_bytes)
        os.chmod(fresh_exe, 0o755)

        fresh_dir = tmp / "fresh-data"
        fresh_url_file = tmp / "fresh-url.txt"
        fresh_port = free_port()
        fresh_proc = subprocess.Popen(
            [str(fresh_exe), "--port", str(fresh_port), "--dir", str(fresh_dir), "--no-browser", "--write-url", str(fresh_url_file)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        procs.append(fresh_proc)
        login_url = wait_file(fresh_url_file, fresh_proc)
        print(f"  Minted local bootstrap URL: {login_url[:52]}...")
        assert_true(f"http://127.0.0.1:{fresh_port}/auth/local?token=" in login_url, "launcher minted loopback /auth/local URL")
        auth_path = urllib.parse.urlsplit(login_url).path + "?" + urllib.parse.urlsplit(login_url).query

        # Security checks on /auth/local
        st, _, _ = req(fresh_port, "GET", auth_path, headers={"X-Forwarded-For": "203.0.113.9"})
        assert_eq(st, 403, "/auth/local rejects X-Forwarded-For proxy header (403)")

        st, _, _ = req(fresh_port, "GET", auth_path, headers={"Host": "evil.example.com"})
        assert_eq(st, 403, "/auth/local rejects non-loopback Host header (403)")

        # Legitimate direct loopback redemption -> 302 to / with HttpOnly cookie
        st, hdrs, _ = req(fresh_port, "GET", auth_path)
        assert_eq(st, 302, "/auth/local direct loopback redeems cleanly (302)")
        fresh_cookie = extract_cookie(hdrs)
        assert_true(bool(fresh_cookie), "/auth/local sets pp_sid session cookie")

        # Replay MUST fail (single-use burned atomically!)
        st, _, _ = req(fresh_port, "GET", auth_path)
        assert_eq(st, 403, "/auth/local rejects single-use token replay (403)")

        # Session opens authenticated Pricklypear Filmstrip shell immediately!
        st, _, studio_b = req(fresh_port, "GET", "/", headers={"Cookie": fresh_cookie})
        assert_eq(st, 200, "Flow 1 session lands directly on authenticated / (200)")
        home_html = studio_b.decode("utf-8", errors="replace")
        assert_true("Pricklypear" in home_html and 'name="pp-csrf"' in home_html, "Authenticated Filmstrip shell rendered (with pp-csrf)")

        vkey = fresh_dir / "secrets" / "vault.key"
        assert_true(vkey.is_file() and len(vkey.read_text().strip()) == 64, "pure-Tuna local X25519 vault.key minted (64-hex)")
        assert_eq(os.stat(vkey).st_mode & 0o777, 0o600, "local vault.key has mode 0600")
        stop_proc(fresh_proc)

        # =====================================================================
        # FLOW 2: Cloud signup -> create notes/drive/live app -> Download My Pricklypear -> Run Locally
        # =====================================================================
        print("\n=== FLOW 2: Cloud -> Download My Pricklypear -> Forked Local Run ===")
        admin_cookie, admin_csrf = login(cloud_port, "admin", "admin-cloud-pass")
        st, _, _ = req(
            cloud_port, "POST", "/users/signups",
            urllib.parse.urlencode({"csrf": admin_csrf, "enabled": "on", "max_per_hour": "20", "max_users": "50"}),
            {"Cookie": admin_cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 200, "enabled signups on shared cloud")

        for uname, upass in [("alice", "alice-cloud-pass"), ("bob", "bob-cloud-pass1")]:
            st, _, _ = req(
                cloud_port, "POST", "/signup",
                urllib.parse.urlencode({"username": uname, "password": upass}),
                {"Content-Type": "application/x-www-form-urlencoded"},
            )
            assert_eq(st, 201, f"signed up {uname} on shared cloud")

        alice_cookie, alice_csrf = login(cloud_port, "alice", "alice-cloud-pass")
        bob_cookie, bob_csrf = login(cloud_port, "bob", "bob-cloud-pass1")

        # Alice creates Drive file + live app; Bob creates secret Drive file
        st, _, _ = req(
            cloud_port, "POST", "/api/drive/file",
            json.dumps({
                "path": "notes/hello.txt",
                "content_b64": base64.b64encode(b"Alice's cloud brain!").decode("ascii"),
                "device": "cloud-web",
            }),
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "alice uploaded notes/hello.txt on cloud")

        st, _, _ = req(
            cloud_port, "POST", "/api/compile",
            json.dumps({"src": 'export def my_widget req = "<h1>Alice Widget Works!</h1>"'}),
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "alice compiled /live/alice/my_widget on cloud")

        st, _, _ = req(
            cloud_port, "POST", "/api/drive/file",
            json.dumps({
                "path": "secret/bob.txt",
                "content_b64": base64.b64encode(b"TOP SECRET BOB").decode("ascii"),
                "device": "cloud-web",
            }),
            {"Cookie": bob_cookie, "X-CSRF-Token": bob_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "bob uploaded secret/bob.txt on cloud")

        # Export security checks: unauthenticated -> 401; missing CSRF -> 403
        st, _, _ = req(blob_port, "POST", "/api/export/download", b"")
        assert_eq(st, 401, "unauthenticated POST /api/export/download rejected (401)")

        st, _, _ = req(blob_port, "POST", "/api/export/download", b"", {"Cookie": alice_cookie})
        assert_eq(st, 403, "POST /api/export/download without CSRF rejected (403)")

        # Alice clicks "Download My Pricklypear" form button (POST with hidden csrf field!)
        st, hdrs, alice_bin_bytes = req(
            blob_port, "POST", "/api/export/download",
            urllib.parse.urlencode({"csrf": alice_csrf}),
            {"Cookie": alice_cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 200, "alice POST /api/export/download -> 200")
        cd = hdrs.get("Content-Disposition") or hdrs.get("content-disposition") or ""
        assert_true("pricklypear-alice-linux-x86_64" in cd, f"Content-Disposition names alice's binary ({cd})")

        # Save & run alice's downloaded executable locally!
        alice_exe = tmp / "pricklypear-alice-linux-x86_64"
        alice_exe.write_bytes(alice_bin_bytes)
        os.chmod(alice_exe, 0o755)

        alice_dir = tmp / "alice-local"
        alice_url_file = tmp / "alice-url.txt"
        alice_port = free_port()
        alice_proc = subprocess.Popen(
            [str(alice_exe), "--port", str(alice_port), "--dir", str(alice_dir), "--no-browser", "--write-url", str(alice_url_file)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        procs.append(alice_proc)
        alice_login_url = wait_file(alice_url_file, alice_proc)
        alice_auth_path = urllib.parse.urlsplit(alice_login_url).path + "?" + urllib.parse.urlsplit(alice_login_url).query

        st, hdrs, _ = req(alice_port, "GET", alice_auth_path)
        assert_eq(st, 302, "alice's local executable auto-logs in via /auth/local (302)")
        local_cookie = extract_cookie(hdrs)
        assert_true(bool(local_cookie), "alice received local pp_sid cookie")

        # Alice is now local sovereign ADMIN with ONLY her account (zero bob / zero cloud admin!)
        st, _, users_b = req(alice_port, "GET", "/users", headers={"Cookie": local_cookie})
        assert_eq(st, 200, "alice is ADMIN on her local forked instance (/users -> 200)")
        users_html = users_b.decode("utf-8", errors="replace")
        assert_true("alice" in users_html and "bob" not in users_html, "local /users contains alice and ZERO trace of bob")

        # Alice's cloud Drive file & compiled live app are live locally!
        st, _, fdata = req(alice_port, "GET", "/api/drive/file?path=notes/hello.txt", headers={"Cookie": local_cookie})
        assert_eq(st, 200, "alice's cloud Drive file notes/hello.txt present locally (200)")
        assert_eq(fdata, b"Alice's cloud brain!", "alice's Drive file content matches byte-for-byte")

        st, _, wdata = req(alice_port, "GET", "/live/alice/my_widget", headers={"Cookie": local_cookie})
        assert_eq(st, 200, "alice's cloud live app /live/alice/my_widget runs locally (200)")
        assert_true("Alice Widget Works!" in wdata.decode("utf-8", errors="replace"), "live app output matches")

        # Fresh local vault key distinct from cloud!
        cloud_vk = (tmp / "cloud-vault.key").read_text().strip()
        local_vk = (alice_dir / "secrets" / "vault.key").read_text().strip()
        assert_true(len(local_vk) == 64 and local_vk != cloud_vk, "local forked instance minted brand-new vault.key distinct from cloud")

        print("\nALL FLOW 1 (FRESH DOWNLOAD) & FLOW 2 (CLOUD -> DOWNLOAD MY PRICKLYPEAR) E2E TESTS PASSED!")
        return 0
    finally:
        for p in reversed(procs):
            stop_proc(p)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
