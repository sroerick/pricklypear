#!/usr/bin/env python3
"""Integration tests for Pricklypear public signup guardrails, admin moderation,
Profile 'Fork Your Own' card, and cross-tenant /live/<owner>/* isolation.
"""

from __future__ import annotations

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


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def req(port: int, method: str, path: str, body: bytes | str = b"", headers: dict[str, str] | None = None):
    hdrs = dict(headers or {})
    if isinstance(body, str):
        body = body.encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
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


def start_server(store: Path, port: int) -> subprocess.Popen:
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
            raise RuntimeError(f"tcvm serve exited early ({proc.returncode}):\n{out}\n{err}")
        try:
            st, _, _ = req(port, "GET", "/api/health")
            if st == 200:
                return proc
        except Exception:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("Timed out waiting for tcvm serve")


def login(port: int, username: str, password: str) -> tuple[str, str]:
    body = urllib.parse.urlencode({"username": username, "password": password})
    st, hdrs, raw = req(port, "POST", "/login", body, {"Content-Type": "application/x-www-form-urlencoded"})
    assert_true(st in (200, 302, 303), f"login {username} succeeded", f"status={st}")
    cookie = extract_cookie(hdrs)
    assert_true(bool(cookie), f"login {username} returned session cookie")
    st2, _, html_b = req(port, "GET", "/profile", headers={"Cookie": cookie})
    assert_eq(st2, 200, f"GET /profile as {username}")
    csrf = extract_csrf(html_b.decode("utf-8", errors="replace"))
    return cookie, csrf


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="pp-signups-test-"))
    proc: subprocess.Popen | None = None
    try:
        store = tmp / "store"
        subprocess.run([str(LAUNCHER), "boot", str(store)], check=True)
        subprocess.run([str(LAUNCHER), "seed-admin", str(store), "admin", "admin-secret-password", "tok-admin-1"], check=True)
        port = free_port()
        proc = start_server(store, port)

        print("1. Verifying public signups are OFF by default...")
        st, _, raw = req(port, "GET", "/signup")
        assert_eq(st, 403, "GET /signup returns 403 when disabled")
        st, _, _ = req(
            port, "POST", "/signup",
            urllib.parse.urlencode({"username": "alice", "password": "alice-password-1"}),
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 403, "POST /signup rejected (403) when disabled")

        print("2. Enabling signups via admin /users/signups with tight cap (max_per_hour=5, max_users=3)...")
        admin_cookie, admin_csrf = login(port, "admin", "admin-secret-password")
        form = urllib.parse.urlencode({"csrf": admin_csrf, "enabled": "on", "max_per_hour": "5", "max_users": "3"})
        st, _, raw = req(
            port, "POST", "/users/signups", form,
            {"Cookie": admin_cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 200, "admin enables signups via POST /users/signups")
        assert_true("OPEN (5/hr" in raw.decode("utf-8", errors="replace"), "/users shows OPEN signup status")

        st, _, wraw = req(port, "GET", "/welcome")
        assert_eq(st, 200, "GET /welcome -> 200")
        assert_true("Create Free Account" in wraw.decode("utf-8", errors="replace"), "/welcome shows Create Free Account card")

        print("3. Verifying honeypot, reserved username, and clean signup for alice & bob...")
        st, _, _ = req(
            port, "POST", "/signup",
            urllib.parse.urlencode({"username": "spambot", "password": "spambot-password", "website": "http://spam"}),
            {"Content-Type": "application/x-www-form-urlencoded", "X-Real-IP": "10.0.0.1"},
        )
        assert_eq(st, 400, "honeypot field rejects bot signup (400)")

        st, _, _ = req(
            port, "POST", "/signup",
            urllib.parse.urlencode({"username": "system", "password": "system-password-1"}),
            {"Content-Type": "application/x-www-form-urlencoded", "X-Real-IP": "10.0.0.2"},
        )
        assert_eq(st, 400, "reserved username 'system' rejected (400)")

        st, _, raw = req(
            port, "POST", "/signup",
            urllib.parse.urlencode({"username": "alice", "password": "alice-password-1"}),
            {"Content-Type": "application/x-www-form-urlencoded", "X-Real-IP": "10.0.0.3"},
        )
        assert_eq(st, 201, "POST /signup creates alice (201)", raw.decode("utf-8", errors="replace"))

        st, _, _ = req(
            port, "POST", "/signup",
            urllib.parse.urlencode({"username": "bob", "password": "bob-password-123"}),
            {"Content-Type": "application/x-www-form-urlencoded", "X-Real-IP": "10.0.0.4"},
        )
        assert_eq(st, 201, "POST /signup creates bob (201)")

        # User cap is 3 (admin + alice + bob = 3), so charlie must hit 429!
        st, _, _ = req(
            port, "POST", "/signup",
            urllib.parse.urlencode({"username": "charlie", "password": "charlie-password"}),
            {"Content-Type": "application/x-www-form-urlencoded", "X-Real-IP": "10.0.0.5"},
        )
        assert_eq(st, 429, "user cap blocks 4th user charlie (429)")

        print("4. Verifying Profile 'Fork Your Own' card + cross-tenant /live/<owner>/* isolation...")
        alice_cookie, alice_csrf = login(port, "alice", "alice-password-1")
        bob_cookie, _ = login(port, "bob", "bob-password-123")

        st, _, prof_b = req(port, "GET", "/profile", headers={"Cookie": alice_cookie})
        prof_html = prof_b.decode("utf-8", errors="replace")
        assert_true("pp-drive init" in prof_html and "pp-sync graduate" in prof_html and "--user alice" in prof_html,
                    "/profile renders personalized Fork Your Own (pp-drive + pp-sync graduate) card")

        # Alice compiles a live handler
        compile_body = json.dumps({
            "src": 'export def secret_app req = "<h1>Alice Private App</h1>"'
        })
        st, _, craw = req(
            port, "POST", "/api/compile", compile_body,
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "alice compiles /live/alice/secret_app", craw.decode("utf-8", errors="replace"))

        st, _, a_live = req(port, "GET", "/live/alice/secret_app", headers={"Cookie": alice_cookie})
        assert_eq(st, 200, "alice accesses her own /live/alice/secret_app (200)")
        assert_true("Alice Private App" in a_live.decode("utf-8", errors="replace"), "alice sees her app output")

        st, _, _ = req(port, "GET", "/live/alice/secret_app", headers={"Cookie": bob_cookie})
        assert_eq(st, 403, "bob DENIED cross-tenant /live/alice/secret_app (403)")

        st, _, _ = req(port, "GET", "/live/alice/secret_app", headers={"Cookie": admin_cookie})
        assert_eq(st, 200, "admin can still inspect /live/alice/secret_app for moderation (200)")

        print("5. Verifying admin 1-click Revoke & Remove immediately invalidates bob's live session...")
        del_form = urllib.parse.urlencode({"csrf": admin_csrf, "username": "bob"})
        st, _, raw = req(
            port, "POST", "/users/delete", del_form,
            {"Cookie": admin_cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 200, "admin removes bob via POST /users/delete")
        st, _, _ = req(port, "GET", "/api/live", headers={"Cookie": bob_cookie})
        assert_eq(st, 401, "bob's live session cookie is revoked immediately (401)")

        print("\nALL PUBLIC SIGNUP, GUARDRAIL, FORK UX & LIVE ISOLATION TESTS PASSED!")
        return 0
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
