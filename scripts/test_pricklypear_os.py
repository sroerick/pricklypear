#!/usr/bin/env python3
"""End-to-end live integration test for Pricklypear Minimal OS (`Kernel + Filmstrip + Erde`).

Verifies:
  1. Minimal base boot (VM + Compiler + Kernel + Filmstrip + Erde ONLY — zero domain apps!).
  2. Public surfaces (/api/health, /.well-known/agent.json, /os, /packages, /api/packages, /repl).
  3. Auth + login + X-Forwarded-Proto Secure cookie upgrade.
  4. Native Filmstrip shell (`GET /`) + Native Erde Agent surface (`/erde`, `/api/erde/thread`,
     `/api/erde/post`, `/api/erde/config`, `/api/erde/clear`, JSON-RPC `erde.post` / `erde.thread`).
  5. Live In-VM Tuna compiler (ML + Lisp) + capability-gated algebraic effect sandbox + fuel DoS.
  6. Persistent CAS-compiled web handler (`POST /api/compile` -> `GET /live/admin/hello_web`).
  7. Opt-in dynamic package installation (`install-pkg` adding `pp_app_inspector`, `demo_plugin`,
     and `tcvm_lang_forth` into the SAME CAS store, preserving admin + Erde thread + CAS routes!),
     then verifying `/apps/inspector`, `/api/call` Forth + `demo_plugin`, and live `/live/admin/hello_web`!
"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
LAUNCHER = os.path.join(ROOT, "scripts", "pricklypear-os")
TPACK_REPOS = "/home/roerick/repomaxx/tpack-repos"
TSH_V0 = "/home/roerick/repomaxx/tsh-v0"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def req(port: int, method: str, path: str, body: bytes | str = b"", headers: dict[str, str] | None = None):
    hdrs = dict(headers or {})
    if isinstance(body, str):
        body = body.encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    conn.request(method, path, body=body, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read()
    res_hdrs = dict(resp.getheaders())
    set_cookies = resp.headers.get_all("Set-Cookie") or []
    conn.close()
    return resp.status, res_hdrs, set_cookies, data.decode("utf-8", errors="replace")


def start_server(store: str, port: int) -> subprocess.Popen:
    proc = subprocess.Popen(
        [LAUNCHER, "serve", store, str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.time() + 15.0
    while time.time() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"tcvm serve exited early ({proc.returncode}):\nOUT: {out}\nERR: {err}")
        try:
            st, _, _, _ = req(port, "GET", "/api/health")
            if st == 200:
                return proc
        except Exception:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("Timed out waiting for tcvm serve")


def stop_server(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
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


def main() -> int:
    work = tempfile.mkdtemp(prefix="pp-min-os-test-")
    store = os.path.join(work, "store")
    proc: subprocess.Popen | None = None
    try:
        print("1. Booting MINIMAL Pricklypear OS (VM + Compiler + Kernel + Filmstrip + Erde + Sealed Vault)...")
        subprocess.run([LAUNCHER, "boot", store], check=True)
        vault_key_file = os.path.join(work, "vault.key")
        vault_init = subprocess.check_output([LAUNCHER, "init-vault", store, vault_key_file], text=True).strip()
        assert_true(json.loads(vault_init).get("ok") is True, "init-vault X25519 pubkey registered in CAS", vault_init)
        seed_out = subprocess.check_output(
            [LAUNCHER, "seed-admin", store, "admin", "pricklypass123", "tok-admin-secret"],
            text=True,
        ).strip()
        seed_doc = json.loads(seed_out)
        assert_true(seed_doc.get("ok") is True and seed_doc.get("status") == "seeded", "seed-admin", seed_out)

        port = free_port()
        print(f"2. Starting live minimal `tcvm serve` on 127.0.0.1:{port}...")
        proc = start_server(store, port)

        print("3. Verifying minimal distribution surface (Kernel + Filmstrip + Erde, NO opt-in apps yet)...")
        st, _, _, body = req(port, "GET", "/.well-known/agent.json")
        assert_eq(st, 200, "GET /.well-known/agent.json 200")
        manifest = json.loads(body)
        assert_eq(manifest["distribution"], "minimal-filmstrip-erde", "distribution == minimal-filmstrip-erde")
        assert_eq(manifest["mounted_apps"], [], "minimal base has 0 opt-in apps mounted")
        assert_true("erde-cas-threads" in manifest["protocol_caps"], "erde-cas-threads advertised", body)

        st, _, _, body = req(port, "GET", "/api/packages")
        assert_eq(st, 200, "GET /api/packages 200")
        pkg_names = {p["package"] for p in json.loads(body)["packages"]}
        for core_pkg in ("core/std", "core/compiler", "tcvm_pricklypear", "pp_os_runtime", "tcvm_erde", "core/erde_park", "core/grants", "core/journal"):
            assert_true(core_pkg in pkg_names, f"minimal core package present: {core_pkg}", str(sorted(pkg_names)))
        for opt_pkg in ("tcvm_lang_forth", "demo_plugin", "pp_app_inspector"):
            assert_true(opt_pkg not in pkg_names, f"opt-in package absent from minimal base: {opt_pkg}", str(sorted(pkg_names)))

        print("4. Testing auth, Filmstrip (/), and native Erde CAS threads (/erde + /api/erde/*)...")
        form = urllib.parse.urlencode({"username": "admin", "password": "pricklypass123"})
        st, _, set_cookies, _ = req(
            port,
            "POST",
            "/login",
            body=form,
            headers={"Content-Type": "application/x-www-form-urlencoded", "X-Forwarded-Proto": "https"},
        )
        assert_eq(st, 302, "POST /login -> 302")
        assert_true(any("; Secure" in c for c in set_cookies), "X-Forwarded-Proto upgrades Set-Cookie with ; Secure", str(set_cookies))

        auth_hdr = {"Authorization": "Bearer tok-admin-secret", "Content-Type": "application/json"}

        st, _, _, body = req(port, "GET", "/", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET / Filmstrip shell -> 200")

        st, _, _, body = req(port, "GET", "/erde", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /erde agent console -> 200")
        assert_true("Erde Agent Thread" in body and "erde/u/admin" in body, "/erde renders user namespace", body[:300])

        st, _, _, body = req(port, "POST", "/api/erde/config", json.dumps({
            "wire": "openai",
            "base_url": "https://api.synthetic.new/openai",
            "model": "syn:large:text",
            "key_env": "SYNTHETIC_API_KEY",
            "max_tokens": 2048,
            "policy": "Stay minimal like Pi."
        }), auth_hdr)
        assert_eq(st, 200, "POST /api/erde/config -> 200", body)
        cfg_doc = json.loads(body)
        assert_eq(cfg_doc["policy"], "Stay minimal like Pi.", "Erde policy saved to CAS")
        assert_eq(cfg_doc["llm_cfg"]["max_tokens"], 2048, "Erde llm_cfg saved to CAS (no secrets)")

        st, _, _, body = req(port, "POST", "/api/erde/post", json.dumps({"prompt": "Inspect loaded packages"}), auth_hdr)
        assert_eq(st, 200, "POST /api/erde/post -> 200", body)
        th = json.loads(body)
        assert_eq(th["status"], "pending", "Erde thread queued in CAS")
        assert_eq(th["pending"], ["admin"], "Erde pending queue includes admin")
        assert_eq(len(th["messages"]), 1, "Erde thread has 1 user message")

        st, _, _, body = req(port, "POST", "/rpc", json.dumps({"jsonrpc": "2.0", "id": 7, "method": "erde.thread", "params": {}}), auth_hdr)
        assert_eq(st, 200, "POST /rpc erde.thread -> 200", body)
        assert_eq(json.loads(body)["result"]["status"], "pending", "RPC erde.thread reads live CAS state")

        print("5. Testing real in-VM Tuna compiler (ML + Lisp) + capability sandbox + live CAS handler...")
        st, _, _, body = req(port, "POST", "/api/eval", json.dumps({"expr": "let rec fact n = if n <= 1 then 1 else n * fact (n - 1) in fact 10"}), auth_hdr)
        assert_eq(st, 200, "ML fact 10 -> 200", body)
        assert_eq(json.loads(body)["value"], "3628800", "ML fact 10 == 3628800")

        st, _, _, body = req(port, "POST", "/api/eval", json.dumps({"expr": "(let ((sq (fn (x) (* x x)))) (sq 9))"}), auth_hdr)
        assert_eq(st, 200, "Lisp (sq 9) -> 200", body)
        assert_eq(json.loads(body)["value"], "81", "Lisp (sq 9) == 81")

        st, _, _, body = req(port, "POST", "/api/eval", json.dumps({"expr": 'prim("tcp.listen", <"127.0.0.1", 0>)'}), auth_hdr)
        assert_eq(st, 403, "Unauthorized tcp.listen blocked (403)")

        st, _, _, body = req(port, "POST", "/api/eval", json.dumps({"expr": "let rec spin n = spin (n + 1) in spin 0", "fuel": 5000}), auth_hdr)
        assert_eq(st, 400, "Infinite loop halted (400 budget_exceeded)")

        src_prog = 'export def hello_web req = "<html lang=\\"en\\"><body><h1>Live CAS Route for " ++ req.user ++ "</h1></body></html>"'
        st, _, _, body = req(port, "POST", "/api/compile", json.dumps({"src": src_prog}), auth_hdr)
        assert_eq(st, 200, "POST /api/compile -> 200", body)

        st, _, _, body = req(port, "GET", "/live/admin/hello_web", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /live/admin/hello_web -> 200")
        assert_true("Live CAS Route for admin" in body, "CAS handler rendered", body)

        print("6. Testing opt-in package install (adding pp_app_inspector, demo_plugin, Forth) preserving CAS state...")
        stop_server(proc)
        for extra in (
            os.path.join(ROOT, "bundles", "pp_app_inspector.tpack"),
            os.path.join(TSH_V0, "plugins", "demo_plugin.tpack"),
            os.path.join(TPACK_REPOS, "tcvm-lang-forth", "bundles", "tcvm_lang_forth.tpack"),
        ):
            subprocess.run([LAUNCHER, "install-pkg", store, extra], check=True)

        port2 = free_port()
        proc = start_server(store, port2)

        # Confirm previously persisted CAS state (Erde thread + compiled route) survived package install!
        st, _, _, body = req(port2, "GET", "/api/erde/thread", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "Erde thread survived opt-in package install")
        assert_eq(json.loads(body)["status"], "pending", "Erde queued message persisted across install/restart")

        st, _, _, body = req(port2, "GET", "/live/admin/hello_web", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "Compiled CAS route survived opt-in package install")

        # Confirm opt-in packages & dynamic app are now live!
        st, _, _, body = req(port2, "GET", "/apps/inspector", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "Opt-in dynamic app GET /apps/inspector -> 200")
        assert_true("Dynamic Plugin App: Live Image Inspector" in body, "inspector app live after install", body[:200])

        st, _, _, body = req(port2, "POST", "/api/call", json.dumps({"def": "tcvm_lang_forth_run_output", "arg": "6 7 * ."}), auth_hdr)
        assert_eq(st, 200, "Opt-in Forth package /api/call -> 200", body)
        assert_true("42" in json.loads(body)["value"], "Forth '6 7 * .' -> 42", body)

        st, _, _, body = req(port2, "POST", "/api/call", json.dumps({"def": "demo_plugin_greet", "arg": "Minimal OS"}), auth_hdr)
        assert_eq(st, 200, "Opt-in demo_plugin /api/call -> 200", body)
        assert_eq(json.loads(body)["value"], "hello from dynamic plugin, Minimal OS!", "demo_plugin output")

        # Verify Erde clear works
        st, _, _, body = req(port2, "POST", "/api/erde/clear", "{}", auth_hdr)
        assert_eq(st, 200, "POST /api/erde/clear -> 200")
        assert_eq(json.loads(body)["messages"], [], "Erde thread cleared cleanly")

        print("7. Testing Asymmetric X25519 Sealed-Box Profile Key Vault & security boundaries...")
        st, _, _, body = req(port2, "GET", "/profile", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /profile -> 200")
        assert_true("X25519 vault pubkey:" in body, "/profile displays encrypt-only X25519 pubkey", body[:400])

        secret_val = "sk-prickly-test-super-secret-99887766"
        st, _, _, body = req(port2, "POST", "/api/profile/keys", json.dumps({
            "slot": "openai",
            "provider": "openai",
            "api_key": secret_val,
        }), auth_hdr)
        assert_eq(st, 200, "POST /api/profile/keys (X25519+ChaCha20-Poly1305 seal) -> 200", body)
        put_doc = json.loads(body)
        assert_true(secret_val not in body, "POST /api/profile/keys never echoes plaintext secret", body)
        assert_eq(put_doc["key"]["key_env"], "USER:openai", "key_env == USER:openai")
        assert_eq(put_doc["key"]["masked"], "sk-p••••7766", "masked secret prefix+suffix only")

        # Verify ZERO plaintext secret exists anywhere on disk inside the CAS store!
        found_plain = False
        for root_d, _, files in os.walk(store):
            for fn in files:
                fp = os.path.join(root_d, fn)
                try:
                    if secret_val.encode("utf-8") in open(fp, "rb").read():
                        found_plain = True
                except OSError:
                    pass
        assert_true(not found_plain, "ZERO plaintext secret bytes anywhere on disk in CAS store")

        # Defense-in-depth: REPL/eval cannot read vault/ roots or resolve pp_os_vault_* exports
        st, _, _, body = req(port2, "POST", "/api/eval", json.dumps({"expr": 'prim("store.get_root", "vault/u/admin/slot/openai")'}), auth_hdr)
        assert_eq(st, 403, "REPL store.get_root on vault/ denied (403)", body)
        assert_true("capability_denied:vault" in body, "capability_denied:vault returned", body)

        st, _, _, body = req(port2, "POST", "/api/eval", json.dumps({"expr": 'prim("image.resolve", "pp_os_vault_get_sealed")'}), auth_hdr)
        assert_eq(st, 403, "REPL image.resolve on pp_os_vault_* denied (403)", body)

        st, _, _, body = req(port2, "GET", "/api/sync/status?roots=vault/u/admin/slot/openai", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 403, "CAS /api/sync/status on vault/ denied (403)", body)

        # Cross-language cryptographic unseal by isolated worker wrapper using vault.key
        worker_env = dict(os.environ)
        worker_env["PP_TCVM_BIN"] = "/home/roerick/repomaxx/tuna-native/bin/tcvm"
        worker_env["PP_STORE_DIR"] = store
        worker_env["PP_VAULT_KEY"] = vault_key_file
        unsealed = subprocess.check_output(
            ["python3", os.path.join(ROOT, "deploy", "pp-erde-worker-run"), "--unseal-test", "admin", "openai"],
            env=worker_env,
            text=True,
        ).strip()
        assert_eq(unsealed, secret_val, "Isolated worker unseals pure-Tuna X25519+ChaCha20-Poly1305 envelope bit-for-bit")

        # Revocation removes key from profile and invalidates worker unseal
        st, _, _, body = req(port2, "POST", "/api/profile/keys/delete", json.dumps({"slot": "openai"}), auth_hdr)
        assert_eq(st, 200, "POST /api/profile/keys/delete -> 200", body)
        assert_eq(json.loads(body)["keys"], [], "revoked key removed from profile index")
        res_rev = subprocess.run(
            ["python3", os.path.join(ROOT, "deploy", "pp-erde-worker-run"), "--unseal-test", "admin", "openai"],
            env=worker_env,
            capture_output=True,
            text=True,
        )
        assert_true(res_rev.returncode != 0, "revoked slot cannot be unsealed by worker", res_rev.stdout)

        print("8. Testing Filmstrip Showcase, CAS Feedback Drawer, Caddy forward_auth & Subdomain Cookies...")
        # Subdomain cookie scoping + HTTPS Secure upgrade
        st, _, sc_dom, _ = req(
            port2,
            "POST",
            "/login",
            body=urllib.parse.urlencode({"username": "admin", "password": "pricklypass123"}),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Host": "pricklypear.rocks",
                "X-Forwarded-Proto": "https",
            },
        )
        assert_eq(st, 302, "POST /login on pricklypear.rocks -> 302")
        assert_true(
            any("Domain=.pricklypear.rocks" in c and "; Secure" in c for c in sc_dom),
            "Set-Cookie scoped to Domain=.pricklypear.rocks + Secure",
            str(sc_dom),
        )

        # Caddy forward_auth check: authed vs unauthed browser vs unauthed API
        st, hdrs_auth, _, body = req(port2, "GET", "/api/auth/check", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /api/auth/check authed -> 200", body)
        assert_eq(hdrs_auth.get("X-Pricklypear-User"), "admin", "X-Pricklypear-User header emitted")

        st, hdrs_redir, _, _ = req(
            port2,
            "GET",
            "/api/auth/check",
            headers={"Accept": "text/html"},
        )
        assert_eq(st, 302, "GET /api/auth/check unauthed browser -> 302 login redirect")
        assert_eq(hdrs_redir.get("Location"), "/login", "redirects to same-origin /login")

        st, _, _, _ = req(port2, "GET", "/api/auth/check", headers={"Accept": "application/json"})
        assert_eq(st, 401, "GET /api/auth/check unauthed JSON -> 401")

        # Filmstrip Virtual Desktop Showcase at GET / and GET /review (same-origin paths, zero subdomains)
        st, _, _, body = req(
            port2,
            "GET",
            "/",
            headers={"Authorization": "Bearer tok-admin-secret", "Host": "pricklypear.rocks"},
        )
        assert_eq(st, 200, "GET / Filmstrip Showcase -> 200")
        assert_true("fs-showcase-data" in body and '"/office"' in body and '"/bt"' in body, "Filmstrip Showcase uses same-origin paths (/office, /bt)")
        assert_true("desktop-habitat" in body and "desktop-os" in body, "Filmstrip includes Virtual Desktops (Showcase, Habitat, OS)")
        assert_true("/static/filmstrip.js" in body, "Filmstrip Showcase loads /static/filmstrip.js")

        st, _, _, body = req(
            port2,
            "GET",
            "/review",
            headers={"Authorization": "Bearer tok-admin-secret"},
        )
        assert_eq(st, 200, "GET /review alias -> 200")
        assert_true('"/forge"' in body and '"/mail"' in body and '"/music"' in body, "/review renders all same-origin showcase paths")

        # Static scripts & floating feedback widget injection on /finance + SAMEORIGIN iframe header
        st, _, _, body = req(port2, "GET", "/static/feedback.js")
        assert_eq(st, 200, "GET /static/feedback.js -> 200")
        assert_true("__ppFeedbackInit" in body, "feedback.js payload valid")
        st, _, _, body = req(port2, "GET", "/static/filmstrip.js")
        assert_eq(st, 200, "GET /static/filmstrip.js -> 200")

        st, hdrs_fin, _, body = req(port2, "GET", "/finance", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /finance -> 200")
        assert_eq(hdrs_fin.get("X-Frame-Options"), "SAMEORIGIN", "/finance allows SAMEORIGIN framing inside Filmstrip")
        assert_true("/static/feedback.js" in body, "floating feedback widget auto-injected on /finance")

        # CAS Feedback API + CORS + JSON-RPC bugs.submit / bugs.list / bugs.status
        st, hdrs_cors, _, body = req(
            port2,
            "POST",
            "/api/feedback",
            json.dumps({
                "app": "office",
                "verdict": "on_track",
                "severity": "low",
                "title": "Motion decks look crisp",
                "notes": "60fps canvas animation works smoothly in Present mode.",
                "route": "/decks/welcome",
            }),
            {**auth_hdr, "Origin": "https://office.pricklypear.rocks"},
        )
        assert_eq(st, 200, "POST /api/feedback -> 200", body)
        assert_eq(hdrs_cors.get("Access-Control-Allow-Origin"), "https://office.pricklypear.rocks", "CORS allows subdomain feedback POST")
        fb1 = json.loads(body)["item"]
        assert_eq(fb1["id"], "FB-0001", "first CAS feedback ID == FB-0001")
        assert_eq(fb1["status"], "approved", "on_track verdict defaults status to approved")

        st, _, _, body = req(
            port2,
            "POST",
            "/rpc",
            json.dumps({
                "jsonrpc": "2.0",
                "id": 99,
                "method": "bugs.submit",
                "params": {
                    "app": "forge",
                    "verdict": "bug",
                    "severity": "high",
                    "title": "Diff wrap on mobile",
                    "summary": "Long lines overflow horizontally on 390px viewport.",
                    "route": "/repos/tuna-town/commit/abc",
                },
            }),
            auth_hdr,
        )
        assert_eq(st, 200, "POST /rpc bugs.submit -> 200", body)
        assert_eq(json.loads(body)["result"]["item"]["id"], "FB-0002", "RPC bugs.submit saves FB-0002 to CAS")

        st, _, _, body = req(
            port2,
            "POST",
            "/rpc",
            json.dumps({"jsonrpc": "2.0", "id": 100, "method": "bugs.list", "params": {"app": "forge"}}),
            auth_hdr,
        )
        assert_eq(st, 200, "POST /rpc bugs.list -> 200", body)
        assert_eq(json.loads(body)["result"]["count"], 1, "RPC bugs.list filters by app=forge")

        st, _, _, body = req(
            port2,
            "POST",
            "/rpc",
            json.dumps({"jsonrpc": "2.0", "id": 101, "method": "bugs.status", "params": {"id": "FB-0002", "status": "fixed", "note": "Wrapped pre"}}),
            auth_hdr,
        )
        assert_eq(st, 200, "POST /rpc bugs.status -> 200", body)
        assert_eq(json.loads(body)["result"]["item"]["status"], "fixed", "RPC bugs.status updates status in CAS")

        st, _, _, body = req(port2, "GET", "/feedback", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /feedback queue -> 200")
        assert_true("FB-0001" in body and "FB-0002" in body, "/feedback renders both CAS feedback items")

        print("\nALL MINIMAL PRICKLYPEAR OS + FILMSTRIP SHOWCASE + FEEDBACK + ERDE + VAULT CHECKS PASSED!")
        return 0
    finally:
        if proc is not None:
            stop_server(proc)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
