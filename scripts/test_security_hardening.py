#!/usr/bin/env python3
"""Live adversarial security regression test suite for Pricklypear OS.

Boots a fresh temporary Pricklypear OS store (`boot`, `init-vault`, `seed-admin`,
`tcvm serve` on an ephemeral localhost port), provisions `admin`, `alice`, and `bob`,
and adversarially verifies every hardened security invariant over live HTTP & CLI:

  1. C1 — `/live/<owner>/<def>` privilege & CSP isolation + `/api/review/batches` admin gate.
  2. C2 — Fail-closed Sync ACL + DAG reachability enforcement.
  3. C3 — `/api/horse/config` SSRF & `$VAULT` / env secret exfil protection.
  4. C4 — Stored XSS / CRLF / `Cache-Control` hardening on `/api/bugs/blob/*` & `/api/drive/file`.
  5. C5 — Cross-tenant Drive IDOR protection (`list?commit=...`, `file?commit=...`, `rewind`).
  6. C6 — Remote 46-byte cyclic TPK3 DoS rejection (prompt `400`, zero hang).
  7. H2 — Central CSRF enforcement on cookie-authed mutations + working `/logout`.
  8. H5 & H6 — Drive CRLF redirect hardening, `live.list` tenant isolation,
     `pp_bugs` reporter binding, and admin-only bug status updates.
  9. H5 (CLI) — `pp-os-ctl` & `pp-docker-ctl` package traversal rejection.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "scripts" / "pricklypear-os"
PP_OS_CTL = ROOT / "deploy" / "pp-os-ctl"
PP_DOCKER_CTL = ROOT / "docker" / "pp-docker-ctl"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def req(
    port: int,
    method: str,
    path: str,
    body: bytes | str = b"",
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, str], list[str], bytes]:
    hdrs = dict(headers or {})
    if isinstance(body, str):
        body = body.encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        res_hdrs = {k.lower(): v for k, v in resp.getheaders()}
        set_cookies = resp.headers.get_all("Set-Cookie") or []
        return resp.status, res_hdrs, set_cookies, data
    finally:
        conn.close()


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
            raise RuntimeError(
                f"tcvm serve exited early ({proc.returncode}):\nOUT: {out}\nERR: {err}"
            )
        try:
            st, _, _, _ = req(port, "GET", "/api/health", timeout=2.0)
            if st == 200:
                return proc
        except Exception:
            time.sleep(0.05)
    proc.kill()
    out, err = proc.communicate()
    raise RuntimeError(f"Timed out waiting for tcvm serve:\nOUT: {out}\nERR: {err}")


def stop_server(proc: subprocess.Popen | None) -> None:
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def assert_eq(got, want, label: str, detail: str = "") -> None:
    if got != want:
        extra = f" ({detail})" if detail else ""
        raise AssertionError(f"FAIL [{label}]: got={got!r}, want={want!r}{extra}")
    print(f"  PASS {label}")


def assert_true(cond: bool, label: str, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL [{label}]: {detail}")
    print(f"  PASS {label}")


def extract_csrf_meta(html: str) -> str:
    m = re.search(r'<meta\s+name="pp-csrf"\s+content="([^"]+)"', html)
    return m.group(1) if m else ""


def extract_cookie(set_cookies: list[str], name: str = "pp_sid") -> str:
    prefix = f"{name}="
    for sc in set_cookies:
        part = sc.split(";", 1)[0].strip()
        if part.startswith(prefix):
            return part
    return ""


def provision_tenant(
    port: int,
    admin_hdr: dict[str, str],
    username: str,
    password: str,
) -> tuple[str, str]:
    """Mint a one-time member invite as admin, redeem it, and return (cookie, csrf)."""
    st, _, _, raw = req(
        port,
        "POST",
        "/users/invite",
        urllib.parse.urlencode({"role": "member"}),
        {**admin_hdr, "Content-Type": "application/x-www-form-urlencoded"},
    )
    body = raw.decode("utf-8", errors="replace")
    assert_eq(st, 200, f"admin minted invite for {username}", body[:300])
    m = re.search(r"/invites/redeem\?token=([A-Za-z0-9_-]+)", body)
    assert_true(m is not None, f"invite token parsed for {username}", body[:300])
    tok = m.group(1)

    st, _, sc, raw = req(
        port,
        "POST",
        "/invites/redeem",
        urllib.parse.urlencode({"token": tok, "username": username, "password": password}),
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert_eq(st, 302, f"redeem invite created tenant {username}", raw.decode("utf-8", errors="replace"))
    cookie = extract_cookie(sc)
    assert_true(bool(cookie), f"{username} received pp_sid cookie", str(sc))

    st, _, _, html_b = req(port, "GET", "/os", headers={"Cookie": cookie})
    assert_eq(st, 200, f"{username} GET /os -> 200")
    csrf = extract_csrf_meta(html_b.decode("utf-8", errors="replace"))
    assert_true(bool(csrf), f"{username} extracted pp-csrf token from /os")
    return cookie, csrf


def login_session(port: int, username: str, password: str) -> tuple[str, str]:
    st, _, sc, raw = req(
        port,
        "POST",
        "/login",
        urllib.parse.urlencode({"username": username, "password": password}),
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert_eq(st, 302, f"POST /login ({username}) -> 302", raw.decode("utf-8", errors="replace"))
    cookie = extract_cookie(sc)
    assert_true(bool(cookie), f"{username} login returned pp_sid cookie", str(sc))
    st, _, _, html_b = req(port, "GET", "/os", headers={"Cookie": cookie})
    assert_eq(st, 200, f"{username} GET /os after login -> 200")
    csrf = extract_csrf_meta(html_b.decode("utf-8", errors="replace"))
    assert_true(bool(csrf), f"{username} login session has pp-csrf meta")
    return cookie, csrf


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="pp-sec-hardening-test-"))
    store = work / "store"
    vault_key = work / "vault.key"
    proc: subprocess.Popen | None = None

    admin_token = "tok-sec-admin-0001"
    admin_auth = {"Authorization": f"Bearer {admin_token}"}
    admin_json = {**admin_auth, "Content-Type": "application/json"}

    try:
        print("0. Booting fresh temporary Pricklypear OS store & provisioning admin, alice, bob...")
        subprocess.run([str(LAUNCHER), "boot", str(store)], check=True, stdout=subprocess.DEVNULL)
        vault_out = subprocess.check_output(
            [str(LAUNCHER), "init-vault", str(store), str(vault_key)],
            text=True,
        ).strip()
        assert_true(json.loads(vault_out).get("ok") is True, "init-vault succeeded", vault_out)
        seed_out = subprocess.check_output(
            [str(LAUNCHER), "seed-admin", str(store), "admin", "adminpass123", admin_token],
            text=True,
        ).strip()
        assert_true(json.loads(seed_out).get("ok") is True, "seed-admin succeeded", seed_out)

        port = free_port()
        proc = start_server(store, port)

        alice_cookie, alice_csrf = provision_tenant(port, admin_auth, "alice", "alicepass123")
        bob_cookie, bob_csrf = provision_tenant(port, admin_auth, "bob", "bobpass123")

        alice_hdr = {"Cookie": alice_cookie}
        alice_json = {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"}
        bob_json = {"Cookie": bob_cookie, "X-CSRF-Token": bob_csrf, "Content-Type": "application/json"}

        # =====================================================================
        # 1. C1 — /live/<owner>/<def> privilege & CSP isolation + /api/review/batches
        # =====================================================================
        print("\n1. [C1] Testing /live/<owner>/<def> privilege & CSP isolation + /api/review/batches...")
        st, hdrs, _, raw = req(port, "GET", "/live/alice/app")
        loc = hdrs.get("location", "")
        assert_true(
            st == 401 or (st == 302 and "/login" in loc),
            "unauthenticated GET /live/alice/app -> 401 or 302 to /login",
            f"status={st}, location={loc!r}, body={raw[:200]!r}",
        )

        # Alice compiles:
        #  (a) `evil_read`: tries `prim("store.get_root", "os/identities")` and returns
        #      `<"resp" | 200, "text/html", "<script>alert(1)</script>">`.
        #  (b) `xss_resp`: returns `<"resp" | 200, "text/html", "<script>alert(1)</script>...(user/is_admin)">`
        #      to verify HTTP 200 CSP + nosniff + execution under non-admin owner `alice`!
        alice_src = (
            'export def evil_read req =\n'
            '  let _ = prim("store.get_root", "os/identities") in\n'
            '  <"resp" | 200, "text/html", "<script>alert(1)</script>">\n'
            'export def xss_resp req =\n'
            '  let role = if req.is_admin then "ADMIN" else "NONADMIN" in\n'
            '  <"resp" | 200, "text/html", "<script>alert(1)</script>owner=" ++ req.user ++ ";role=" ++ role>\n'
        )
        st, _, _, raw = req(port, "POST", "/api/compile", json.dumps({"src": alice_src}), alice_json)
        assert_eq(st, 200, "alice compiles live handlers evil_read + xss_resp", raw.decode("utf-8", errors="replace"))

        # Admin visits /live/alice/evil_read -> MUST NOT read os/identities, MUST have nosniff + sandbox CSP!
        st, hdrs, _, raw = req(port, "GET", "/live/alice/evil_read", headers=admin_auth)
        body = raw.decode("utf-8", errors="replace")
        assert_true(
            st != 200 and "capability_denied" in body and "<script>alert(1)</script>" not in body,
            "admin visiting /live/alice/evil_read blocks prim(store.get_root, os/identities)",
            f"status={st}, body={body[:300]!r}",
        )
        assert_eq(
            hdrs.get("x-content-type-options", "").lower(),
            "nosniff",
            "/live/alice/evil_read includes X-Content-Type-Options: nosniff",
            str(hdrs),
        )
        assert_true(
            "sandbox" in hdrs.get("content-security-policy", "").lower(),
            "/live/alice/evil_read includes Content-Security-Policy with sandbox",
            str(hdrs),
        )

        # Admin visits /live/alice/xss_resp -> 200, runs as non-admin `alice` (NOT visitor `admin`), nosniff + sandbox CSP!
        st, hdrs, _, raw = req(port, "GET", "/live/alice/xss_resp", headers=admin_auth)
        body = raw.decode("utf-8", errors="replace")
        assert_eq(st, 200, "admin visiting /live/alice/xss_resp -> 200", body)
        assert_true(
            "owner=alice;role=NONADMIN" in body and "owner=admin" not in body and "role=ADMIN" not in body,
            "/live/alice/xss_resp executes as non-admin owner alice (not visitor admin)",
            body,
        )
        assert_eq(
            hdrs.get("x-content-type-options", "").lower(),
            "nosniff",
            "/live/alice/xss_resp includes X-Content-Type-Options: nosniff",
            str(hdrs),
        )
        assert_true(
            "sandbox" in hdrs.get("content-security-policy", "").lower(),
            "/live/alice/xss_resp includes Content-Security-Policy with sandbox",
            str(hdrs),
        )
        assert_true(
            'name="pp-csrf"' not in body,
            "/live/alice/xss_resp does not receive injected visitor pp-csrf meta",
            body,
        )

        # Non-admin alice POST /api/review/batches -> 403
        batch_payload = {
            "id": "alice-batch",
            "title": "Alice Batch",
            "apps": [{"slug": "notes", "name": "Notes", "url": "/notes"}],
        }
        st, _, _, raw = req(port, "POST", "/api/review/batches", json.dumps(batch_payload), alice_json)
        assert_eq(st, 403, "non-admin alice POST /api/review/batches -> 403", raw.decode("utf-8", errors="replace"))

        # Admin POST /api/review/batches with javascript: URL -> rejected (400) & never saved
        bad_batch_js = {
            "id": "bad-js-batch",
            "title": "Bad JS",
            "apps": [{"slug": "evil", "name": "Evil", "url": "javascript:alert(1)"}],
        }
        st, _, _, raw = req(port, "POST", "/api/review/batches", json.dumps(bad_batch_js), admin_json)
        assert_eq(st, 400, "admin POST /api/review/batches with javascript:alert(1) rejected (400)", raw.decode("utf-8", errors="replace"))

        # Admin POST /api/review/batches with /live/alice/evil URL -> rejected (400) & never saved
        bad_batch_live = {
            "id": "bad-live-batch",
            "title": "Bad Live",
            "apps": [{"slug": "evil", "name": "Evil", "url": "/live/alice/evil"}],
        }
        st, _, _, raw = req(port, "POST", "/api/review/batches", json.dumps(bad_batch_live), admin_json)
        assert_eq(st, 400, "admin POST /api/review/batches with /live/alice/evil rejected (400)", raw.decode("utf-8", errors="replace"))

        st, _, _, raw = req(port, "GET", "/api/review/batches", headers=admin_auth)
        batches_text = raw.decode("utf-8", errors="replace")
        assert_eq(st, 200, "GET /api/review/batches -> 200")
        assert_true(
            "javascript:alert(1)" not in batches_text
            and "/live/alice/evil" not in batches_text
            and "bad-js-batch" not in batches_text
            and "bad-live-batch" not in batches_text,
            "rejected review batch URLs were never saved",
            batches_text,
        )

        # =====================================================================
        # 2. C2 — Fail-closed Sync ACL + DAG reachability
        # =====================================================================
        print("\n2. [C2] Testing Fail-closed Sync ACL + DAG reachability...")
        for forbidden_root in ("data.u.admin.notes.docs", "live/admin/index", "data/bugs/index"):
            q = urllib.parse.urlencode({"roots": forbidden_root})
            st, _, _, raw = req(port, "GET", f"/api/sync/status?{q}", headers=alice_hdr)
            assert_eq(
                st,
                403,
                f"alice GET /api/sync/status?roots={forbidden_root} -> 403",
                raw.decode("utf-8", errors="replace"),
            )

        dummy_hex = "0" * 64
        st, _, _, raw = req(
            port,
            "POST",
            "/api/sync/advance?root=live/admin/def/x&prev=-",
            dummy_hex,
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "text/plain"},
        )
        assert_eq(
            st,
            403,
            "alice POST /api/sync/advance?root=live/admin/def/x&prev=- -> 403",
            raw.decode("utf-8", errors="replace"),
        )

        # Seed alice's Drive root and bob's Drive root so both have valid CAS commits
        st, _, _, raw = req(
            port,
            "POST",
            "/api/drive/file",
            json.dumps({
                "path": "alice-note.txt",
                "content_b64": base64.b64encode(b"alice own file").decode("ascii"),
                "mime": "text/plain",
            }),
            alice_json,
        )
        assert_eq(st, 200, "alice uploads own drive file", raw.decode("utf-8", errors="replace"))
        alice_commit = json.loads(raw.decode("utf-8"))["commit"]

        st, _, _, raw = req(
            port,
            "POST",
            "/api/drive/file",
            json.dumps({
                "path": "bob-secret.txt",
                "content_b64": base64.b64encode(b"bob-top-secret-payload-9911").decode("ascii"),
                "mime": "text/plain",
            }),
            bob_json,
        )
        assert_eq(st, 200, "bob uploads secret drive file", raw.decode("utf-8", errors="replace"))
        bob_commit = json.loads(raw.decode("utf-8"))["commit"]
        bob_manifest = json.loads(raw.decode("utf-8"))["manifest"]

        # Also fetch admin's os/identities root hash
        st, _, _, raw = req(port, "GET", "/api/sync/status?roots=os/identities", headers=admin_auth)
        assert_eq(st, 200, "admin reads os/identities sync status")
        admin_ident_hash = raw.decode("utf-8").strip().split(" ", 1)[1]

        # Alice attempts unbound object exfil using her own allowed root `data/u/alice/drive`
        for label, target_h in (
            ("bob_commit", bob_commit),
            ("bob_manifest", bob_manifest),
            ("admin_os_identities", admin_ident_hash),
        ):
            st, _, _, raw = req(
                port,
                "GET",
                f"/api/sync/object/{target_h}?root=data/u/alice/drive",
                headers=alice_hdr,
            )
            assert_eq(
                st,
                403,
                f"alice GET /api/sync/object/<{label}>?root=data/u/alice/drive -> 403",
                raw.decode("utf-8", errors="replace"),
            )
            st, _, _, raw = req(
                port,
                "GET",
                f"/api/sync/refs/{target_h}?root=data/u/alice/drive",
                headers=alice_hdr,
            )
            assert_eq(
                st,
                403,
                f"alice GET /api/sync/refs/<{label}>?root=data/u/alice/drive -> 403",
                raw.decode("utf-8", errors="replace"),
            )

        # Missing root param must also be blocked for non-admin
        st, _, _, raw = req(port, "GET", f"/api/sync/object/{bob_commit}", headers=alice_hdr)
        assert_eq(st, 403, "alice GET /api/sync/object/<bob_commit> without root -> 403", raw.decode("utf-8", errors="replace"))

        # Positive control: alice CAN read her own reachable commit under data/u/alice/drive
        st, _, _, raw = req(
            port,
            "GET",
            f"/api/sync/object/{alice_commit}?root=data/u/alice/drive",
            headers=alice_hdr,
        )
        assert_eq(st, 200, "positive control: alice can sync her own reachable drive commit")

        # =====================================================================
        # 3. C3 — /api/horse/config SSRF & $VAULT exfil protection
        # =====================================================================
        print("\n3. [C3] Testing /api/horse/config SSRF & $VAULT exfil protection...")
        horse_cases = [
            (
                "evil external host + server OPENAI_API_KEY",
                {"wire": "openai", "base_url": "https://evil.example/v1", "model": "gpt-4o", "key_env": "OPENAI_API_KEY"},
            ),
            (
                "loopback SSRF http://127.0.0.1:18080/v1",
                {"wire": "openai", "base_url": "http://127.0.0.1:18080/v1", "model": "gpt-4o", "key_env": "USER:openai"},
            ),
            (
                "newline config injection in key_env",
                {
                    "wire": "openai",
                    "base_url": "https://api.openai.com/v1",
                    "model": "gpt-4o",
                    "key_env": "OPENAI_API_KEY\noutput = /tmp/pwn",
                },
            ),
            (
                "approved host with non-USER server key_env",
                {"wire": "openai", "base_url": "https://api.openai.com/v1", "model": "gpt-4o", "key_env": "OPENAI_API_KEY"},
            ),
        ]
        for desc, payload in horse_cases:
            st, _, _, raw = req(port, "POST", "/api/horse/config", json.dumps(payload), alice_json)
            assert_eq(st, 400, f"alice POST /api/horse/config rejected (400): {desc}", raw.decode("utf-8", errors="replace"))

        # =====================================================================
        # 4. C4 — Stored XSS / CRLF / Cache-Control on /api/bugs/blob/* & /api/drive/file
        # =====================================================================
        print("\n4. [C4] Testing Stored XSS / CRLF / Cache-Control on /api/bugs/blob/* & /api/drive/file...")
        html_payload = b"<!doctype html><html><body><script>alert('xss')</script></body></html>"
        svg_payload = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>'

        def verify_hardened_download(label: str, st: int, hdrs: dict[str, str], raw: bytes, expected_bytes: bytes) -> None:
            assert_eq(st, 200, f"{label} -> 200", raw[:200].decode("utf-8", errors="replace"))
            assert_eq(raw, expected_bytes, f"{label} bytes preserved")
            ct = hdrs.get("content-type", "").lower()
            assert_true(
                "text/html" not in ct and "image/svg+xml" not in ct,
                f"{label} Content-Type is neutralized (not text/html or image/svg+xml)",
                f"Content-Type={ct!r}",
            )
            assert_eq(
                hdrs.get("x-content-type-options", "").lower(),
                "nosniff",
                f"{label} has X-Content-Type-Options: nosniff",
                str(hdrs),
            )
            assert_true(
                "sandbox" in hdrs.get("content-security-policy", "").lower(),
                f"{label} has Content-Security-Policy with sandbox",
                str(hdrs),
            )
            assert_true(
                "attachment" in hdrs.get("content-disposition", "").lower(),
                f"{label} has Content-Disposition: attachment",
                str(hdrs),
            )
            cc = hdrs.get("cache-control", "").lower()
            assert_true(
                "private" in cc and "public" not in cc,
                f"{label} Cache-Control has private and NOT public",
                f"Cache-Control={cc!r}",
            )

        # Bugs blobs: HTML + SVG
        for fname, mime, payload in (
            ("xss.html", "text/html", html_payload),
            ("xss.svg", "image/svg+xml", svg_payload),
        ):
            st, _, _, raw = req(
                port,
                "POST",
                "/api/bugs/blob",
                json.dumps({"name": fname, "mime": mime, "data_b64": base64.b64encode(payload).decode("ascii")}),
                alice_json,
            )
            assert_eq(st, 200, f"POST /api/bugs/blob ({mime}) -> 200", raw.decode("utf-8", errors="replace"))
            blob_h = json.loads(raw.decode("utf-8"))["hash"]
            st, hdrs, _, dl = req(port, "GET", f"/api/bugs/blob/{blob_h}", headers=alice_hdr)
            verify_hardened_download(f"GET /api/bugs/blob ({mime})", st, hdrs, dl, payload)

        # Drive files: HTML + SVG
        for fname, mime, payload in (
            ("xss.html", "text/html", html_payload),
            ("xss.svg", "image/svg+xml", svg_payload),
        ):
            st, _, _, raw = req(
                port,
                "POST",
                "/api/drive/file",
                json.dumps({"path": fname, "mime": mime, "content_b64": base64.b64encode(payload).decode("ascii")}),
                alice_json,
            )
            assert_eq(st, 200, f"POST /api/drive/file ({mime}) -> 200", raw.decode("utf-8", errors="replace"))
            st, hdrs, _, dl = req(
                port,
                "GET",
                f"/api/drive/file?path={urllib.parse.quote(fname)}",
                headers=alice_hdr,
            )
            verify_hardened_download(f"GET /api/drive/file ({mime})", st, hdrs, dl, payload)

        # CRLF injection in mime on /api/bugs/blob
        crlf_mime = "text/plain\r\nX-Injected: yes"
        st, hdrs, _, raw = req(
            port,
            "POST",
            "/api/bugs/blob",
            json.dumps({"name": "crlf.txt", "mime": crlf_mime, "data_b64": base64.b64encode(b"hi").decode("ascii")}),
            alice_json,
        )
        if st == 400:
            assert_eq(st, 400, "POST /api/bugs/blob rejects CRLF mime (400)", raw.decode("utf-8", errors="replace"))
        else:
            assert_eq(st, 200, "POST /api/bugs/blob CRLF mime sanitized")
            blob_h = json.loads(raw.decode("utf-8"))["hash"]
            st2, hdrs2, _, _ = req(port, "GET", f"/api/bugs/blob/{blob_h}", headers=alice_hdr)
            assert_eq(st2, 200, "GET /api/bugs/blob CRLF fallback -> 200")
            assert_true("x-injected" not in hdrs2, "zero X-Injected header on /api/bugs/blob", str(hdrs2))

        # CRLF injection in mime on /api/drive/file
        st, hdrs, _, raw = req(
            port,
            "POST",
            "/api/drive/file",
            json.dumps({"path": "crlf.txt", "mime": crlf_mime, "content_b64": base64.b64encode(b"hi").decode("ascii")}),
            alice_json,
        )
        if st == 400:
            assert_eq(st, 400, "POST /api/drive/file rejects CRLF mime (400)", raw.decode("utf-8", errors="replace"))
        else:
            assert_eq(st, 200, "POST /api/drive/file CRLF mime sanitized on ingest")
            st2, hdrs2, _, _ = req(port, "GET", "/api/drive/file?path=crlf.txt", headers=alice_hdr)
            assert_eq(st2, 200, "GET /api/drive/file?path=crlf.txt -> 200")
            assert_true("x-injected" not in hdrs2, "zero X-Injected header on /api/drive/file", str(hdrs2))
            assert_true(
                "\r" not in hdrs2.get("content-type", "") and "\n" not in hdrs2.get("content-type", ""),
                "no CRLF in /api/drive/file Content-Type",
                str(hdrs2),
            )

        # =====================================================================
        # 5. C5 — Cross-tenant Drive IDOR
        # =====================================================================
        print("\n5. [C5] Testing Cross-tenant Drive IDOR protection...")
        st, _, _, raw = req(port, "GET", f"/api/drive/list?commit={bob_commit}", headers=alice_hdr)
        body = raw.decode("utf-8", errors="replace")
        list_doc = json.loads(body)
        assert_true(
            (st != 200 or list_doc.get("ok") is False) and "bob-secret.txt" not in body,
            "alice GET /api/drive/list?commit=<bob_commit> denied & does not leak bob's files",
            f"status={st}, body={body}",
        )

        st, _, _, raw = req(
            port,
            "GET",
            f"/api/drive/file?path=bob-secret.txt&commit={bob_commit}",
            headers=alice_hdr,
        )
        body = raw.decode("utf-8", errors="replace")
        assert_true(
            st != 200 and "bob-top-secret-payload-9911" not in body,
            "alice GET /api/drive/file?path=bob-secret.txt&commit=<bob_commit> denied",
            f"status={st}, body={body}",
        )

        st, _, _, raw = req(
            port,
            "POST",
            "/api/drive/rewind",
            json.dumps({"target": bob_commit}),
            alice_json,
        )
        body = raw.decode("utf-8", errors="replace")
        rew_doc = json.loads(body)
        assert_true(
            st == 400 and rew_doc.get("ok") is False,
            "alice POST /api/drive/rewind with target=<bob_commit> denied (400)",
            f"status={st}, body={body}",
        )

        # =====================================================================
        # 6. C6 — Remote 46-byte cyclic TPK3 DoS rejection
        # =====================================================================
        print("\n6. [C6] Testing remote 46-byte cyclic TPK3 DoS rejection...")
        # Exact 46-byte cyclic TPK3: magic="TPK3" (4B), ncount=1 (4B), root_id=1 (4B),
        # 32-byte header hash (32B), node 1 = Stem(a=1) -> tag=1, varint(1)=1 (2B). Total = 46 bytes.
        cyclic_hdr_hash = hashlib.sha256(b"cyclic-tpk3-dos-probe").digest()
        cyclic_tpk3 = b"TPK3" + struct.pack(">II", 1, 1) + cyclic_hdr_hash + bytes([1, 1])
        assert_eq(len(cyclic_tpk3), 46, "cyclic TPK3 payload is exactly 46 bytes")

        t0 = time.monotonic()
        st, _, _, raw = req(
            port,
            "POST",
            "/api/sync/object",
            base64.b64encode(cyclic_tpk3),
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "text/plain"},
            timeout=5.0,
        )
        elapsed = time.monotonic() - t0
        body = raw.decode("utf-8", errors="replace")
        assert_eq(st, 400, "POST /api/sync/object cyclic 46-byte TPK3 rejected (400)", body)
        assert_true("cycle" in body.lower(), "cyclic TPK3 rejection mentions cycle", body)
        assert_true(elapsed < 3.0, f"cyclic TPK3 rejected promptly ({elapsed:.3f}s < 3.0s)", f"elapsed={elapsed}")

        # Verify server remained responsive after DoS attempt
        st, _, _, _ = req(port, "GET", "/api/health", timeout=3.0)
        assert_eq(st, 200, "server remains healthy after cyclic TPK3 probe")

        # =====================================================================
        # 7. H2 — Central CSRF enforcement + Working /logout
        # =====================================================================
        print("\n7. [H2] Testing Central CSRF enforcement + Working /logout...")
        # Cookie-authed POST /api/horse/post WITHOUT CSRF -> 403
        st, _, _, raw = req(
            port,
            "POST",
            "/api/horse/post",
            json.dumps({"prompt": "csrf-bypass-attempt"}),
            {"Cookie": alice_cookie, "Content-Type": "application/json"},
        )
        assert_eq(st, 403, "cookie-authed POST /api/horse/post without CSRF -> 403", raw.decode("utf-8", errors="replace"))

        # Cookie-authed POST /api/horse/post WITH wrong CSRF -> 403
        st, _, _, raw = req(
            port,
            "POST",
            "/api/horse/post",
            json.dumps({"prompt": "csrf-wrong-attempt"}),
            {"Cookie": alice_cookie, "X-CSRF-Token": "forged-token", "Content-Type": "application/json"},
        )
        assert_eq(st, 403, "cookie-authed POST /api/horse/post with forged CSRF -> 403", raw.decode("utf-8", errors="replace"))

        # Inspect GET / and GET /os HTML for <meta name="pp-csrf"> and <form method="post" action="/logout"> with hidden csrf
        logout_csrf = ""
        for page in ("/", "/os"):
            st, _, _, html_b = req(port, "GET", page, headers=alice_hdr)
            html = html_b.decode("utf-8", errors="replace")
            assert_eq(st, 200, f"alice GET {page} -> 200")
            meta_tok = extract_csrf_meta(html)
            assert_true(bool(meta_tok), f"GET {page} contains <meta name=\"pp-csrf\" ...>")
            m_form = re.search(
                r'<form\b[^>]*method="post"[^>]*action="/logout"[^>]*>(.*?)</form>',
                html,
                flags=re.IGNORECASE | re.DOTALL,
            )
            assert_true(m_form is not None, f'GET {page} contains <form method="post" action="/logout">', html[:500])
            form_inner = m_form.group(1)
            m_inp = re.search(
                r'<input\s+type="hidden"\s+name="csrf"\s+value="([^"]+)"',
                form_inner,
                flags=re.IGNORECASE,
            )
            assert_true(
                m_inp is not None and m_inp.group(1) == meta_tok,
                f'GET {page} /logout form includes matching <input type="hidden" name="csrf" value="...">',
                form_inner,
            )
            logout_csrf = m_inp.group(1)

        # Submit POST /logout with cookie + extracted form csrf token -> 302 & session invalidated!
        st, _, _, raw = req(
            port,
            "POST",
            "/logout",
            urllib.parse.urlencode({"csrf": logout_csrf}),
            {"Cookie": alice_cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 302, "POST /logout with cookie + csrf -> 302", raw.decode("utf-8", errors="replace"))

        # Old cookie MUST now be rejected as unauthenticated (401)!
        st, _, _, raw = req(port, "GET", "/api/horse/thread", headers=alice_hdr)
        assert_eq(st, 401, "logged-out cookie rejected on GET /api/horse/thread (401)", raw.decode("utf-8", errors="replace"))
        st, _, _, raw = req(
            port,
            "GET",
            "/api/auth/check",
            headers={**alice_hdr, "Accept": "application/json"},
        )
        assert_eq(st, 401, "logged-out cookie rejected on GET /api/auth/check (401)", raw.decode("utf-8", errors="replace"))

        # Re-login alice for H5/H6 checks
        alice_cookie, alice_csrf = login_session(port, "alice", "alicepass123")
        alice_hdr = {"Cookie": alice_cookie}
        alice_json = {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"}

        # =====================================================================
        # 8. H5 & H6 — Drive CRLF redirect, live.list isolation, pp_bugs reporter & status
        # =====================================================================
        print("\n8. [H5 & H6] Testing Drive CRLF redirect, live.list isolation, pp_bugs reporter & admin-only status...")
        # Drive CRLF redirect check via POST /drive/delete
        st, hdrs, _, raw = req(
            port,
            "POST",
            "/drive/delete",
            urllib.parse.urlencode({
                "path": "does-not-exist",
                "return_path": "docs\r\nX-Split: 1",
                "csrf": alice_csrf,
            }),
            {"Cookie": alice_cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 302, "alice POST /drive/delete returns 302 redirect", raw.decode("utf-8", errors="replace"))
        assert_true("x-split" not in hdrs, "POST /drive/delete CRLF return_path emits ZERO X-Split header", str(hdrs))
        loc = hdrs.get("location", "")
        assert_true("\r" not in loc and "\n" not in loc, "Location header contains zero CR/LF", repr(loc))

        # Admin compiles a live app so we verify alice's live.list cannot enumerate it
        st, _, _, raw = req(
            port,
            "POST",
            "/api/compile",
            json.dumps({"src": 'export def admin_secret_app req = "secret"'}),
            admin_json,
        )
        assert_eq(st, 200, "admin compiles admin_secret_app", raw.decode("utf-8", errors="replace"))

        # Alice calls RPC live.list with {"user": "admin"} -> forbidden / error, no admin apps
        st, _, _, raw = req(
            port,
            "POST",
            "/rpc",
            json.dumps({"jsonrpc": "2.0", "id": 11, "method": "live.list", "params": {"user": "admin"}}),
            alice_json,
        )
        body = raw.decode("utf-8", errors="replace")
        rpc_doc = json.loads(body)
        assert_true(
            (st == 403 or "error" in rpc_doc) and "admin_secret_app" not in body,
            'alice POST /rpc live.list {"user":"admin"} denied & does not leak admin apps',
            f"status={st}, body={body}",
        )

        # Alice submits bug trying to spoof reporter="admin" -> saved reporter MUST be "alice"!
        st, _, _, raw = req(
            port,
            "POST",
            "/api/bugs",
            json.dumps({"title": "spoof", "notes": "attempting reporter spoof", "reporter": "admin"}),
            alice_json,
        )
        body = raw.decode("utf-8", errors="replace")
        assert_eq(st, 200, "alice POST /api/bugs -> 200", body)
        bug_item = json.loads(body)["item"]
        assert_eq(bug_item["reporter"], "alice", 'saved bug ticket binds reporter == "alice" (not "admin")', body)
        bug_id = bug_item["id"]

        st, _, _, raw = req(port, "GET", f"/api/bugs/{bug_id}", headers=alice_hdr)
        assert_eq(st, 200, f"GET /api/bugs/{bug_id} -> 200")
        assert_eq(json.loads(raw.decode("utf-8"))["item"]["reporter"], "alice", "persisted bug detail has reporter == alice")

        # Alice tries to change bug status -> 403 (HTTP) and forbidden (RPC)
        st, _, _, raw = req(
            port,
            "POST",
            "/api/bugs/status",
            json.dumps({"id": bug_id, "status": "verified"}),
            alice_json,
        )
        assert_eq(st, 403, "non-admin alice POST /api/bugs/status -> 403", raw.decode("utf-8", errors="replace"))

        st, _, _, raw = req(
            port,
            "POST",
            "/rpc",
            json.dumps({"jsonrpc": "2.0", "id": 12, "method": "bugs.status", "params": {"id": bug_id, "status": "verified"}}),
            alice_json,
        )
        rpc_st = json.loads(raw.decode("utf-8", errors="replace"))
        assert_true("error" in rpc_st, "non-admin alice POST /rpc bugs.status returns error", str(rpc_st))

        # =====================================================================
        # 9. H5 (CLI) — pp-os-ctl / pp-docker-ctl package traversal check
        # =====================================================================
        print("\n9. [H5 CLI] Testing pp-os-ctl & pp-docker-ctl package traversal rejection...")
        res_os = subprocess.run(
            ["bash", str(PP_OS_CTL), "remove", "../../../etc/passwd"],
            capture_output=True,
            text=True,
        )
        assert_true(
            res_os.returncode != 0 and "Invalid package name" in (res_os.stderr + res_os.stdout),
            "pp-os-ctl remove ../../../etc/passwd exits non-zero with Invalid package name",
            f"rc={res_os.returncode}, out={res_os.stdout!r}, err={res_os.stderr!r}",
        )
        assert_true(Path("/etc/passwd").is_file(), "/etc/passwd untouched")

        # Also test pp-docker-ctl against an isolated temp plugins dir with an outside canary file
        plug_dir = work / "plugins"
        plug_dir.mkdir()
        canary = work / "canary.tpack"
        canary.write_text("do-not-delete", encoding="utf-8")
        docker_env = {**os.environ, "PP_PLUGINS_DIR": str(plug_dir), "PP_STORE_DIR": str(store)}
        for bad_arg in ("../../../etc/passwd", "../canary", "../canary.tpack"):
            res_dk = subprocess.run(
                ["bash", str(PP_DOCKER_CTL), "remove", bad_arg],
                env=docker_env,
                capture_output=True,
                text=True,
            )
            assert_true(
                res_dk.returncode != 0 and "Invalid package name" in (res_dk.stderr + res_dk.stdout),
                f"pp-docker-ctl remove {bad_arg} exits non-zero",
                f"rc={res_dk.returncode}, out={res_dk.stdout!r}, err={res_dk.stderr!r}",
            )
        assert_true(canary.is_file() and canary.read_text(encoding="utf-8") == "do-not-delete", "outside canary file untouched by pp-docker-ctl traversal attempt")

        # =====================================================================
        # 10. Branch-Scoped App Install Hardening (IDOR, URL XSS, CSRF, CLI)
        # =====================================================================
        print("\n10. [Branch App Install] Testing parent-fork IDOR, URL XSS, CSRF & CLI validation...")
        # Ensure bob/personal exists (visit / as bob)
        st, _, _, _ = req(port, "GET", "/", headers={"Cookie": bob_cookie})
        assert_eq(st, 200, "bob GET / creates bob/personal")

        # Cross-tenant parent-fork IDOR: alice tries to fork alice/spy from bob/personal
        st, _, _, raw = req(
            port,
            "POST",
            "/api/branches/fork",
            json.dumps({"branch": "alice/spy", "parent": "bob/personal"}),
            alice_json,
        )
        assert_eq(st, 403, "alice cannot fork bob/personal as parent (403 IDOR blocked)", raw.decode("utf-8", errors="replace"))

        # Malicious app URLs rejected on alice/personal & system/main
        for bad_url, label in (
            ("javascript:alert(1)", "javascript: URL"),
            ("https://evil.example/phish", "external https URL"),
            ("//evil.example/x", "protocol-relative URL"),
            ("/live/bob/secret", "cross-tenant /live/bob/* URL on alice/personal"),
        ):
            st, _, _, raw = req(
                port,
                "POST",
                "/api/apps/install",
                json.dumps({"branch": "alice/personal", "slug": "badapp", "url": bad_url}),
                alice_json,
            )
            assert_eq(st, 400, f"alice /api/apps/install rejects {label} (400)", raw.decode("utf-8", errors="replace"))

        st, _, _, raw = req(
            port,
            "POST",
            "/api/apps/install",
            json.dumps({"branch": "system/main", "slug": "badlive", "url": "/live/alice/evil", "kind": "live"}),
            admin_json,
        )
        assert_eq(st, 400, "system/main rejects /live/* app install (400)", raw.decode("utf-8", errors="replace"))

        # CSRF enforced on cookie-authed POST /api/branches/switch (missing token -> 403, valid token -> 200 + HttpOnly)
        st, _, _, raw = req(
            port,
            "POST",
            "/api/branches/switch",
            json.dumps({"branch": "system/main"}),
            {"Cookie": alice_cookie, "Content-Type": "application/json"},
        )
        assert_eq(st, 403, "cookie POST /api/branches/switch without CSRF rejected (403)", raw.decode("utf-8", errors="replace"))

        st, _, sc_sw, raw = req(
            port,
            "POST",
            "/api/branches/switch",
            json.dumps({"branch": "system/main"}),
            alice_json,
        )
        assert_eq(st, 200, "cookie POST /api/branches/switch with valid CSRF succeeds (200)", raw.decode("utf-8", errors="replace"))
        assert_true(
            any("pp_branch=system/main" in c and "httponly" in c.lower() for c in sc_sw),
            "pp_branch Set-Cookie includes HttpOnly",
            str(sc_sw),
        )

        # CLI branch/slug traversal rejection in pp-os-ctl & pp-docker-ctl
        for ctl_path, env_arg in ((PP_OS_CTL, os.environ), (PP_DOCKER_CTL, docker_env)):
            res_br = subprocess.run(
                ["bash", str(ctl_path), "branch", "fork", "../evil/main"],
                env=env_arg,
                capture_output=True,
                text=True,
            )
            assert_true(
                res_br.returncode != 0 and "Invalid branch ref" in (res_br.stderr + res_br.stdout),
                f"{ctl_path.name} rejects traversal branch ref",
                f"rc={res_br.returncode}, err={res_br.stderr!r}",
            )
            res_sl = subprocess.run(
                ["bash", str(ctl_path), "app", "uninstall", "system/main", "../bad"],
                env=env_arg,
                capture_output=True,
                text=True,
            )
            assert_true(
                res_sl.returncode != 0 and "Invalid slug" in (res_sl.stderr + res_sl.stdout),
                f"{ctl_path.name} rejects invalid app slug",
                f"rc={res_sl.returncode}, err={res_sl.stderr!r}",
            )

        print("\nALL LIVE ADVERSARIAL SECURITY HARDENING TESTS PASSED!")
        return 0
    finally:
        stop_server(proc)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
