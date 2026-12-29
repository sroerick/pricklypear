#!/usr/bin/env python3
"""End-to-end live integration test for Pricklypear Minimal OS (`Kernel + Filmstrip + Horse`).

Verifies:
  1. Minimal base boot (VM + Compiler + Kernel + Filmstrip + Horse ONLY — zero domain apps!).
  2. Public surfaces (/api/health, /.well-known/agent.json, /os, /packages, /api/packages, /repl).
  3. Auth + login + X-Forwarded-Proto Secure cookie upgrade.
  4. Native Filmstrip shell (`GET /`) + Native Horse Agent surface (`/horse`, `/api/horse/thread`,
     `/api/horse/post`, `/api/horse/config`, `/api/horse/clear`, JSON-RPC `horse.post` / `horse.thread`).
  5. Live In-VM Tuna compiler (ML + Lisp) + capability-gated algebraic effect sandbox + fuel DoS.
  6. Persistent CAS-compiled web handler (`POST /api/compile` -> `GET /live/admin/hello_web`).
  7. Opt-in dynamic package installation (`install-pkg` adding `pp_app_inspector`, `demo_plugin`,
     and `tcvm_lang_forth` into the SAME CAS store, preserving admin + Horse thread + CAS routes!),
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
REPO_ROOT = os.path.dirname(ROOT)
LAUNCHER = os.path.join(ROOT, "scripts", "pricklypear-os")
TUNA_NATIVE = os.environ.get("TUNA_NATIVE", os.path.join(REPO_ROOT, "tuna-native"))
TPACK_REPOS = os.environ.get("TPACK_REPOS", os.path.join(REPO_ROOT, "tpack-repos"))
TSH_V0 = os.environ.get("TSH_V0", os.path.join(REPO_ROOT, "tsh-v0"))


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
        print("1. Booting MINIMAL Pricklypear OS (VM + Compiler + Kernel + Filmstrip + Horse + Sealed Vault)...")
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

        print("3. Verifying minimal distribution surface (Kernel + Filmstrip + Horse, NO opt-in apps yet)...")
        st, _, _, body = req(port, "GET", "/.well-known/agent.json")
        assert_eq(st, 200, "GET /.well-known/agent.json 200")
        manifest = json.loads(body)
        assert_eq(manifest["distribution"], "minimal-filmstrip-horse", "distribution == minimal-filmstrip-horse")
        assert_eq(manifest["mounted_apps"], [], "minimal base has 0 opt-in apps mounted")
        assert_true("horse-cas-threads" in manifest["protocol_caps"], "horse-cas-threads advertised", body)

        st, _, _, body = req(port, "GET", "/api/packages")
        assert_eq(st, 200, "GET /api/packages 200")
        pkg_names = {p["package"] for p in json.loads(body)["packages"]}
        for core_pkg in ("core/std", "core/compiler", "tcvm_pricklypear", "pp_os_runtime", "tcvm_horse", "core/horse_park", "core/grants", "core/journal"):
            assert_true(core_pkg in pkg_names, f"minimal core package present: {core_pkg}", str(sorted(pkg_names)))
        for opt_pkg in ("tcvm_lang_forth", "demo_plugin", "pp_app_inspector"):
            assert_true(opt_pkg not in pkg_names, f"opt-in package absent from minimal base: {opt_pkg}", str(sorted(pkg_names)))

        print("4. Testing auth, Filmstrip (/), and native Horse CAS threads (/horse + /api/horse/*)...")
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

        st, _, _, body = req(port, "GET", "/horse", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /horse agent console -> 200")
        assert_true('id="horse-pane"' in body and "erde/u/admin" in body and "Hi, I'm Horse." in body and "32768" in body, "/horse renders clean chat UI + 32768 default max_tokens", body[:300])

        st, hdrs_rd, _, _ = req(port, "GET", "/erde", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 302, "Legacy GET /erde redirects -> 302")
        assert_eq(hdrs_rd.get("Location") or hdrs_rd.get("location", ""), "/horse", "Legacy GET /erde Location -> /horse")
        st, _, _, body_alias = req(port, "GET", "/api/erde/thread", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "Legacy GET /api/erde/thread alias -> 200", body_alias)

        st, _, _, body = req(port, "POST", "/api/horse/config", json.dumps({
            "wire": "openai",
            "base_url": "https://api.synthetic.new/openai",
            "model": "syn:large:text",
            "key_env": "SYNTHETIC_API_KEY",
            "max_tokens": 2048,
            "policy": "Stay minimal like Pi."
        }), auth_hdr)
        assert_eq(st, 200, "POST /api/horse/config -> 200", body)
        cfg_doc = json.loads(body)
        assert_eq(cfg_doc["policy"], "Stay minimal like Pi.", "Horse policy saved to CAS")
        assert_eq(cfg_doc["llm_cfg"]["max_tokens"], 2048, "Horse llm_cfg saved to CAS (no secrets)")

        st, _, _, body = req(port, "POST", "/api/horse/post", json.dumps({"prompt": "Inspect loaded packages"}), auth_hdr)
        assert_eq(st, 200, "POST /api/horse/post -> 200", body)
        th = json.loads(body)
        assert_eq(th["status"], "pending", "Horse thread queued in CAS")
        assert_eq(th["pending"], ["admin"], "Horse pending queue includes admin")
        assert_eq(len(th["messages"]), 1, "Horse thread has 1 user message")

        st, _, _, body = req(port, "POST", "/rpc", json.dumps({"jsonrpc": "2.0", "id": 7, "method": "horse.thread", "params": {}}), auth_hdr)
        assert_eq(st, 200, "POST /rpc horse.thread -> 200", body)
        assert_eq(json.loads(body)["result"]["status"], "pending", "RPC horse.thread reads live CAS state")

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

        # Confirm previously persisted CAS state (Horse thread + compiled route) survived package install!
        st, _, _, body = req(port2, "GET", "/api/horse/thread", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "Horse thread survived opt-in package install")
        assert_eq(json.loads(body)["status"], "pending", "Horse queued message persisted across install/restart")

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

        # Verify Horse clear works
        st, _, _, body = req(port2, "POST", "/api/horse/clear", "{}", auth_hdr)
        assert_eq(st, 200, "POST /api/horse/clear -> 200")
        assert_eq(json.loads(body)["messages"], [], "Horse thread cleared cleanly")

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
        res_gated = subprocess.run(
            ["python3", os.path.join(ROOT, "deploy", "pp-horse-worker-run"), "--unseal-test", "admin", "openai"],
            env=worker_env,
            capture_output=True,
            text=True,
        )
        assert_true(res_gated.returncode != 0, "--unseal-test rejected without PP_ALLOW_UNSEAL_TEST=1", res_gated.stdout + res_gated.stderr)
        worker_env["PP_ALLOW_UNSEAL_TEST"] = "1"
        unsealed = subprocess.check_output(
            ["python3", os.path.join(ROOT, "deploy", "pp-horse-worker-run"), "--unseal-test", "admin", "openai"],
            env=worker_env,
            text=True,
        ).strip()
        assert_eq(unsealed, secret_val, "Isolated worker unseals pure-Tuna X25519+ChaCha20-Poly1305 envelope bit-for-bit")

        # Revocation removes key from profile and invalidates worker unseal
        st, _, _, body = req(port2, "POST", "/api/profile/keys/delete", json.dumps({"slot": "openai"}), auth_hdr)
        assert_eq(st, 200, "POST /api/profile/keys/delete -> 200", body)
        assert_eq(json.loads(body)["keys"], [], "revoked key removed from profile index")
        res_rev = subprocess.run(
            ["python3", os.path.join(ROOT, "deploy", "pp-horse-worker-run"), "--unseal-test", "admin", "openai"],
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

        # Unauthenticated GET / and /welcome show the Pi + Roam onboarding page
        st, _, _, body = req(port2, "GET", "/")
        assert_eq(st, 200, "Unauthenticated GET / -> 200 Welcome")
        assert_true("Welcome to Pricklypear" in body and "/invites/redeem" in body, "Welcome screen explains self-editing OS + invite redemption")

        # Authenticated GET / renders unified branch-driven Filmstrip shell (minimal system/main + admin/personal)
        st, _, _, body = req(
            port2,
            "GET",
            "/",
            headers={"Authorization": "Bearer tok-admin-secret", "Host": "pricklypear.rocks"},
        )
        assert_eq(st, 200, "GET / Filmstrip -> 200")
        assert_true("fs-shell-data" in body and "/static/filmstrip.js" in body, "GET / renders Filmstrip shell")
        assert_true('<aside id="fs-review-panel"' not in body and '"review_drawer":false' in body, "Untouched minimal install has NO review drawer")
        assert_true('id="fs-open-feedback"' in body and '/static/feedback.js' in body and 'data-mothership="https://pricklypear.rocks"' in body, "Untouched minimal install has universal feedback popup + mothership config")
        assert_true('id="fs-app-tabs"' not in body and 'id="fs-open-pal"' not in body, "Topbar drops redundant launcher and 5 shortcut tabs")
        assert_true('"/notes/welcome"' in body, "Minimal Filmstrip opens Welcome Note alongside Horse")
        assert_true('"/notes"' in body and '"/horse"' in body and '"/office"' not in body, "Untouched minimal install has core apps only (no hardcoded showcase apps)")

        # Auto-seeded Welcome Note exists on first login with clean OmniOutliner UI (zero exposed edit/add form clutter)
        st, _, _, body = req(port2, "GET", "/notes/welcome", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /notes/welcome auto-seeded -> 200")
        assert_true("Welcome to Pricklypear" in body and "agent harness" in body, "Welcome note explains self-editing harness")
        assert_true('class="ol-tree"' in body and 'data-ol-add=' in body and 'data-ol-edit=' in body and '/static/notes.js' in body, "Notes uses OmniOutliner icon controls")
        assert_true('class="note-add"' not in body and 'class="note-edit"' not in body, "Notes removes exposed edit/add form clutter")
        st, _, _, body = req(port2, "GET", "/static/notes.js")
        assert_eq(st, 200, "GET /static/notes.js -> 200")
        assert_true("__ppNotesInit" in body, "notes.js payload valid")
        # Inline add child + state toggle via POST /notes/welcome works cleanly
        st, _, _, frag = req(
            port2, "POST", "/notes/welcome",
            urllib.parse.urlencode({"action": "add", "parent": "w-tips", "title": "Nested child item", "body": "Clean outline", "state": "none"}),
            {**auth_hdr, "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true"},
        )
        assert_eq(st, 200, "HX POST /notes/welcome add child -> 200")
        assert_true("Nested child item" in frag and 'class="ol-kids"' in frag, "Added child renders nested inside .ol-kids")

        # Pi + Roam Studio remains available at GET /studio
        st, _, _, body = req(
            port2,
            "GET",
            "/studio",
            headers={"Authorization": "Bearer tok-admin-secret", "Host": "pricklypear.rocks"},
        )
        assert_eq(st, 200, "GET /studio Pi + Roam Studio -> 200")
        assert_true("pp-studio-cfg" in body and "/static/studio.js" in body, "Studio loads /static/studio.js and config")
        assert_true('src="/notes"' in body and "What do you want to create?" in body, "Studio mounts /notes canvas + Horse creation dialogue")

        st, _, _, body = req(port2, "GET", "/static/studio.js")
        assert_eq(st, 200, "GET /static/studio.js -> 200")

        # Static scripts & branch-gated floating feedback widget on /finance + SAMEORIGIN iframe header
        st, _, _, body = req(port2, "GET", "/static/feedback.js")
        assert_eq(st, 200, "GET /static/feedback.js -> 200")
        assert_true("__ppFeedbackInit" in body and "pp-fb-pick" in body and "cssSelectorFor" in body, "feedback.js payload valid with Pick Element")
        st, _, _, body = req(port2, "GET", "/static/filmstrip.js")
        assert_eq(st, 200, "GET /static/filmstrip.js -> 200")
        assert_true("handleShellKey" in body and "Digit" in body, "filmstrip.js forwards shell shortcuts from iframes with e.code")

        st, hdrs_fin, _, body = req(port2, "GET", "/finance", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /finance -> 200")
        assert_eq(hdrs_fin.get("X-Frame-Options"), "SAMEORIGIN", "/finance allows SAMEORIGIN framing inside Filmstrip")
        assert_true("/static/feedback.js" in body and 'data-mothership="https://pricklypear.rocks"' in body, "universal feedback popup auto-injected on untouched system/main")

        st, _, _, body = req(port2, "GET", "/os", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /os -> 200")
        assert_true("/static/feedback.js" in body, "universal feedback popup injected on core /os page")

        print("8b. Testing Native Branch-Scoped App Installation, Inheritance, Promotion & Extensions...")
        # Fork system/showcase from system/main
        st, _, _, body = req(
            port2, "POST", "/api/branches/fork",
            json.dumps({"branch": "system/showcase", "parent": "system/main"}),
            auth_hdr,
        )
        assert_eq(st, 200, "POST /api/branches/fork system/showcase -> 200", body)

        # Reject legacy external mounts on system/main
        st, _, _, body = req(
            port2, "POST", "/api/apps/install",
            json.dumps({"branch": "system/main", "slug": "office", "url": "/office", "kind": "external"}),
            auth_hdr,
        )
        assert_eq(st, 400, "external app rejected on system/main (400)", body)
        assert_true("external_not_allowed_on_system_main" in body, "clear error code for external on system/main", body)

        # Auto-discover .tpack manifest when installing pp_app_inspector onto system/showcase
        st, _, _, body = req(
            port2, "POST", "/api/apps/install",
            json.dumps({"branch": "system/showcase", "slug": "inspector"}),
            auth_hdr,
        )
        assert_eq(st, 200, "Install .tpack inspector onto system/showcase -> 200", body)
        inst_app = json.loads(body)["app"]
        assert_eq(inst_app["name"], "Image Inspector", "auto-discovered pp_app_inspector_manifest name")
        assert_eq(inst_app["kind"], "tpack", "inspector installed as kind=tpack")
        assert_eq(inst_app["url"], "/apps/inspector", "inspector mounted at /apps/inspector")

        # Install temporary legacy showcase app + enable review/feedback extensions ONLY on system/showcase
        st, _, _, body = req(
            port2, "POST", "/api/apps/install",
            json.dumps({"branch": "system/showcase", "slug": "office", "name": "Office", "url": "/office", "desktop": "Showcase", "order": 10, "kind": "external"}),
            auth_hdr,
        )
        assert_eq(st, 200, "Install office onto system/showcase -> 200", body)
        for ext_name, ext_val in [("review_drawer", "on"), ("feedback_widget", "on"), ("desktop_order", "Showcase,Workspace,System")]:
            st, _, _, body = req(
                port2, "POST", "/api/branches/ext",
                json.dumps({"branch": "system/showcase", "extension": ext_name, "value": ext_val}),
                auth_hdr,
            )
            assert_eq(st, 200, f"Set {ext_name}={ext_val} on system/showcase -> 200", body)

        # Verify system/main is still completely untouched
        st, _, _, body = req(port2, "GET", "/api/apps?branch=system/main", headers=auth_hdr)
        assert_eq(st, 200, "GET /api/apps?branch=system/main -> 200")
        main_slugs = [a["slug"] for a in json.loads(body)["apps"]]
        assert_true("notes" in main_slugs and "horse" in main_slugs, "system/main keeps core apps", str(main_slugs))
        assert_true("inspector" not in main_slugs and "office" not in main_slugs, "system/main untouched by showcase installs", str(main_slugs))

        # Verify X-PP-Branch: system/showcase renders review drawer, office, inspector, and feedback widget
        sh_hdr = {"Authorization": "Bearer tok-admin-secret", "X-PP-Branch": "system/showcase"}
        st, _, _, body = req(port2, "GET", "/", headers=sh_hdr)
        assert_eq(st, 200, "GET / with X-PP-Branch: system/showcase -> 200")
        assert_true('<aside id="fs-review-panel"' in body and "fs-branch-pinned" in body, "X-PP-Branch: system/showcase enables review drawer & pinned badge")
        assert_true("Image Inspector" in body and '"/office"' in body, "system/showcase Filmstrip shows showcase + .tpack apps")

        st, _, _, body = req(port2, "GET", "/finance", headers=sh_hdr)
        assert_eq(st, 200, "GET /finance on system/showcase -> 200")
        assert_true("/static/feedback.js" in body, "floating feedback widget auto-injected when branch enables feedback_widget")

        # GET /review resolves to system/showcase automatically when forked
        st, _, _, body = req(port2, "GET", "/review", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /review Showcase -> 200")
        assert_true("fs-shell-data" in body and '<aside id="fs-review-panel"' in body, "/review renders Filmstrip on system/showcase")

        # Branch switch cookie works
        st, _, sc_sw, body = req(
            port2, "POST", "/api/branches/switch",
            json.dumps({"branch": "system/showcase"}),
            auth_hdr,
        )
        assert_eq(st, 200, "POST /api/branches/switch -> 200", body)
        sw_cookie = next((c.split(";", 1)[0] for c in sc_sw if c.startswith("pp_branch=")), "")
        assert_eq(sw_cookie, "pp_branch=system/showcase", "pp_branch cookie set")
        st, _, _, body = req(port2, "GET", "/", headers={"Authorization": "Bearer tok-admin-secret", "Cookie": sw_cookie})
        assert_true('<aside id="fs-review-panel"' in body and '"/office"' in body, "pp_branch=system/showcase cookie activates showcase branch on /")

        # Promote .tpack plugin (inspector) from system/showcase -> system/main succeeds; promoting external (office) fails
        st, _, _, body = req(
            port2, "POST", "/api/apps/promote",
            json.dumps({"slug": "office", "src": "system/showcase", "dst": "system/main"}),
            auth_hdr,
        )
        assert_eq(st, 400, "Promoting external app into system/main rejected (400)", body)

        st, _, _, body = req(
            port2, "POST", "/api/apps/promote",
            json.dumps({"slug": "inspector", "src": "system/showcase", "dst": "system/main"}),
            auth_hdr,
        )
        assert_eq(st, 200, "Promote .tpack inspector from system/showcase -> system/main -> 200", body)
        st, _, _, body = req(port2, "GET", "/api/apps?branch=system/main", headers=auth_hdr)
        main_slugs2 = [a["slug"] for a in json.loads(body)["apps"]]
        assert_true("inspector" in main_slugs2, "Promoted inspector now globally installed on system/main", str(main_slugs2))

        # Offline CLI app list works
        cli_out = subprocess.check_output(
            [os.path.join(ROOT, "scripts", "pricklypear-os"), "app", store, "list", "system/main"],
            text=True,
        ).strip()
        assert_true('"inspector"' in cli_out, "CLI app list reads promoted inspector from system/main", cli_out)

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

        print("8c. Testing Public Mothership Feedback Intake (fail-closed, CORS, sanitization, opt-in)...")
        # OPTIONS preflight returns 204 + Access-Control-Allow-Origin: *
        st, hdrs_opt, _, _ = req(port2, "OPTIONS", "/api/feedback/intake", headers={"Origin": "https://selfhosted.example"})
        assert_eq(st, 204, "OPTIONS /api/feedback/intake -> 204")
        assert_eq(hdrs_opt.get("Access-Control-Allow-Origin"), "*", "intake OPTIONS allows cross-origin *")

        # Fail-closed by default when os/config/mothership_intake is unset
        st, hdrs_in, _, body = req(
            port2,
            "POST",
            "/api/feedback/intake",
            json.dumps({"app": "notes", "verdict": "idea", "title": "Popup test", "notes": "Great minimal popup!", "source_host": "selfhosted.example"}),
            {"Origin": "https://selfhosted.example"},
        )
        assert_eq(st, 403, "POST /api/feedback/intake fails closed (403) by default", body)
        assert_true("mothership_intake_disabled" in body, "clear disabled error code", body)

        # Enable mothership intake via CLI and verify unauthenticated cross-origin POST works
        ms_on = subprocess.check_output(
            [os.path.join(ROOT, "scripts", "pricklypear-os"), "mothership-intake", store, "on"],
            text=True,
        ).strip()
        assert_true('"mothership_intake":"on"' in ms_on, "CLI enables mothership intake", ms_on)

        # Reject empty notes/title (400), SVG/HTML screenshot MIME (400), and oversized >600KB body (413)
        st, _, _, body = req(port2, "POST", "/api/feedback/intake", json.dumps({"app": "notes"}), {"Origin": "https://selfhosted.example"})
        assert_eq(st, 400, "intake rejects empty notes/title (400)", body)
        st, _, _, body = req(
            port2, "POST", "/api/feedback/intake",
            json.dumps({"app": "notes", "notes": "bad mime", "screenshot": {"name": "x.svg", "mime": "image/svg+xml", "data_b64": "PHN2Zz48L3N2Zz4="}}),
            {"Origin": "https://selfhosted.example"},
        )
        assert_eq(st, 400, "intake rejects non-raster SVG screenshot MIME (400)", body)
        assert_true("invalid_screenshot_mime" in body, "clear invalid_screenshot_mime error", body)
        st, _, _, body = req(port2, "POST", "/api/feedback/intake", json.dumps({"app": "notes", "notes": "A" * 620000}), {"Origin": "https://selfhosted.example"})
        assert_eq(st, 413, "intake rejects >600KB payload (413)", body)

        # Valid unauthenticated mothership intake submission with PNG screenshot (attempts reporter spoof -> must bind mothership:<host>)
        png_1x1_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2dIAAAAASUVORK5CYII="
        st, hdrs_in, _, body = req(
            port2,
            "POST",
            "/api/feedback/intake",
            json.dumps({
                "app": "notes",
                "verdict": "idea",
                "severity": "low",
                "title": "Remote popup idea",
                "notes": "Submitted from self-hosted instance",
                "route": "/notes/welcome",
                "version": "0.8.1",
                "reporter": "admin",
                "source_host": "selfhosted.example:8080",
                "screenshot": {"name": "capture.png", "mime": "image/png", "data_b64": png_1x1_b64},
            }),
            {"Origin": "https://selfhosted.example:8080", "X-Real-IP": "198.51.100.7"},
        )
        assert_eq(st, 200, "POST /api/feedback/intake (enabled + screenshot) -> 200", body)
        assert_eq(hdrs_in.get("Access-Control-Allow-Origin"), "*", "intake POST returns CORS *")
        in_doc = json.loads(body)
        assert_true(in_doc.get("ok") and in_doc.get("received_by") == "mothership" and in_doc.get("attachment_count") == 1, "intake response ok + received_by + 1 attachment", body)
        ms_id = in_doc["id"]

        # Verify stored item has forced mothership reporter + batch + screenshot blob and shows thumbnail in /feedback?source=mothership
        st, _, _, body = req(port2, "GET", f"/api/bugs/{ms_id}", headers=auth_hdr)
        assert_eq(st, 200, f"GET /api/bugs/{ms_id} -> 200", body)
        ms_item = json.loads(body)["item"]
        assert_eq(ms_item["reporter"], "mothership:selfhosted.example:8080", "intake forces mothership:<host> reporter (no admin spoof)")
        assert_eq(ms_item["batch"], "mothership", "intake tags batch=mothership")
        assert_eq(len(ms_item["attachments"]), 1, "intake stored 1 screenshot attachment")
        shot_hash = ms_item["attachments"][0]["hash"]
        st, shot_hdrs, _, _ = req(port2, "GET", f"/api/bugs/blob/{shot_hash}", headers=auth_hdr)
        assert_eq(st, 200, "GET /api/bugs/blob/<hash> -> 200")
        assert_eq(shot_hdrs.get("Content-Type"), "image/png", "screenshot blob served as image/png")
        st, _, _, body = req(port2, "GET", "/feedback?source=mothership", headers=auth_hdr)
        assert_eq(st, 200, "GET /feedback?source=mothership -> 200")
        assert_true(ms_id in body and "Remote popup idea" in body and f"/api/bugs/blob/{shot_hash}" in body, "mothership filter renders received item + screenshot thumbnail")

        # Verify branch can explicitly disable feedback popup via ext:feedback_widget=off
        st, _, _, body = req(
            port2, "POST", "/api/branches/ext",
            json.dumps({"branch": "system/showcase", "extension": "feedback_widget", "value": "off"}),
            auth_hdr,
        )
        assert_eq(st, 200, "Set feedback_widget=off on system/showcase -> 200", body)
        st, _, _, body = req(port2, "GET", "/finance", headers=sh_hdr)
        assert_eq(st, 200, "GET /finance with feedback_widget=off -> 200")
        assert_true("/static/feedback.js" not in body, "feedback popup suppressed when branch explicitly sets feedback_widget=off")
        req(
            port2, "POST", "/api/branches/ext",
            json.dumps({"branch": "system/showcase", "extension": "feedback_widget", "value": "on"}),
            auth_hdr,
        )

        st, _, _, body = req(port2, "GET", "/feedback", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /feedback queue -> 200")
        assert_true("FB-0001" in body and "FB-0002" in body, "/feedback renders both CAS feedback items")

        print("9. Testing Horse Roam Notes & Live App-Builder Tools (notes_write/read + tuna_compile/live_test)...")
        def horse_tool(user, tool, inp):
            r = subprocess.run(
                [os.path.join(TUNA_NATIVE, "bin", "tcvm"), "call", store, "--authority", "worker",
                 "pp_os_horse_exec_tool_json", json.dumps({"user": user, "tool": tool, "input": inp})],
                capture_output=True, text=True, check=True,
            )
            return json.loads(r.stdout.strip())

        nw1 = horse_tool("admin", "notes_write", {"doc_id": "daily-log", "title": "Daily Log"})
        assert_true(nw1.get("ok"), "Horse notes_write creates Roam doc", str(nw1))
        nw2 = horse_tool("admin", "notes_write", {
            "doc_id": "daily-log", "title": "Ship Pricklypear Pi+Roam",
            "body": "Notes + self-editing apps in CAS", "state": "todo", "tags": "launch,focus"
        })
        assert_true(nw2.get("ok"), "Horse notes_write appends outline node", str(nw2))
        nl = horse_tool("admin", "notes_list", {})
        assert_true(nl.get("ok") and "daily-log" in nl.get("output", ""), "Horse notes_list sees created doc", str(nl))
        nr = horse_tool("admin", "notes_read", {"doc_id": "daily-log"})
        assert_true(nr.get("ok") and "Ship Pricklypear Pi+Roam" in nr.get("output", ""), "Horse notes_read reads full outline", str(nr))

        # Verify web /notes shows the exact note written by Horse!
        st, _, _, body = req(port2, "GET", "/notes/daily-log", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /notes/daily-log -> 200")
        assert_true("Ship Pricklypear Pi+Roam" in body, "Web /notes renders Horse-written outline node")

        # Horse compiles and self-tests a live stateful CAS counter app!
        counter_src = (
            'export def counter req =\n'
            '  let key = "data/u/admin/counter" in\n'
            '  let cur = match prim("store.get_root", key) with | <true, h> -> (match prim("store.get", h) with | <true, n> -> n | _ -> 0) | _ -> 0 in\n'
            '  let next = if req.method == "POST" then cur + 1 else cur in\n'
            '  let _ = if req.method == "POST" then let p = prim("store.get_root", key) in prim("store.cas_root", key, p, prim("store.put", next)) else false in\n'
            '  "<div class=\\"card\\"><h1>Counter: " ++ prim("int.to_bytes", next) ++ "</h1></div>"'
        )
        tc = horse_tool("admin", "tuna_compile", {"src": counter_src})
        assert_true(tc.get("ok") and "/live/admin/counter" in tc.get("output", ""), "Horse tuna_compile mounts /live/admin/counter", str(tc))
        lt_get = horse_tool("admin", "live_test", {"def": "counter", "method": "GET"})
        assert_true(lt_get.get("ok") and "Counter: 0" in lt_get.get("output", ""), "Horse live_test GET verified", str(lt_get))
        lt_post = horse_tool("admin", "live_test", {"def": "counter", "method": "POST"})
        assert_true(lt_post.get("ok") and "Counter: 1" in lt_post.get("output", ""), "Horse live_test POST persisted CAS state", str(lt_post))
        ll = horse_tool("admin", "live_list", {})
        assert_true(ll.get("ok") and "/live/admin/counter" in ll.get("output", ""), "Horse live_list lists compiled app", str(ll))

        # Verify docs_read accurately documents prim("bytes.to_int", s) -> <true, n> and Horse auto-binds core/std + core/json + pp_os_html_esc!
        doc_prim = horse_tool("admin", "docs_read", {"topic": "primitives"})
        assert_true(
            doc_prim.get("ok")
            and '<true, n>' in doc_prim.get("output", "")
            and 'bytes_to_int' in doc_prim.get("output", ""),
            "docs_read(primitives) accurately documents prim(\"bytes.to_int\") -> <true, n> and auto-bound bytes_to_int",
            str(doc_prim),
        )
        ev1 = horse_tool("admin", "tuna_eval", {"expr": 'match bytes_to_int "42" with | <"some" | n> -> n + 1 | _ -> -1'})
        assert_true(ev1.get("ok") and ev1.get("output") == "43", "Horse tuna_eval auto-binds core/std bytes_to_int", str(ev1))
        ev2 = horse_tool("admin", "tuna_eval", {"expr": '(match bytes_to_int "-7" with | <"some" | n> -> n * 2 | _ -> 0)'})
        assert_true(ev2.get("ok") and ev2.get("output") == "-14", "Horse tuna_eval auto-binds parenthesized ML expr", str(ev2))
        ev3 = horse_tool("admin", "tuna_eval", {"expr": 'bytes_join "," [bytes_trim " hi "; int_to_bytes 9; pp_os_html_esc "<ok>"]'})
        assert_true(ev3.get("ok") and ev3.get("output") == "hi,9,&lt;ok&gt;", "Horse tuna_eval auto-binds core/std + pp_os_html_esc", str(ev3))
        ev4 = horse_tool("admin", "tuna_eval", {"expr": "(+ 20 22)"})
        assert_true(ev4.get("ok") and ev4.get("output") == "42", "Horse tuna_eval preserves Lisp fallback", str(ev4))
        ev_blk = horse_tool("admin", "tuna_eval", {"expr": 'pp_os_vault_get_sealed "x"'})
        assert_true(not ev_blk.get("ok"), "Horse tuna_eval refuses to auto-bind pp_os_vault_*", str(ev_blk))
        ev_blk2 = horse_tool("admin", "tuna_eval", {"expr": 'prim("image.resolve", "pp_os_horse_worker_tick")'})
        assert_true(not ev_blk2.get("ok") and "restricted_export" in ev_blk2.get("error", ""), "Horse sandbox blocks image.resolve on pp_os_horse_worker_*", str(ev_blk2))

        score_src = (
            'import "core/std" [bytes_to_int, int_to_bytes, bytes_trim]\n'
            'export def score_init = { total = 0; log = [] }\n'
            'export def score_update st msg =\n'
            '  match msg.act with\n'
            '  | "add" ->\n'
            '      (match bytes_to_int (bytes_trim msg.val) with\n'
            '       | <"some" | n> -> { total = st.total + n; log = ("+" ++ int_to_bytes n) :: st.log }\n'
            '       | _ -> st)\n'
            '  | _ -> st\n'
            'export def score_view st =\n'
            '  let items = bytes_join ", " (list_map pp_os_html_esc (list_rev st.log)) in\n'
            '  "<div class=\\"card\\"><h1>Score: " ++ int_to_bytes st.total ++ "</h1><p>" ++ items ++ "</p></div>"\n'
        )
        tc_score = horse_tool("admin", "tuna_compile", {"src": score_src})
        assert_true(tc_score.get("ok") and "/live/admin/score" in tc_score.get("output", ""), "Horse tuna_compile builds TEA app using auto-bound core/std & pp_os_html_esc", str(tc_score))
        lt_sc0 = horse_tool("admin", "live_test", {"def": "score", "method": "GET"})
        assert_true(lt_sc0.get("ok") and "Score: 0" in lt_sc0.get("output", ""), "Horse live_test GET score -> 0", str(lt_sc0))
        lt_sc1 = horse_tool("admin", "live_test", {"def": "score", "method": "POST", "act": "add", "val": " 15 "})
        assert_true(lt_sc1.get("ok") and "Score: 15" in lt_sc1.get("output", "") and "+15" in lt_sc1.get("output", ""), "Horse live_test POST score parsed decimal via bytes_to_int", str(lt_sc1))
        st, _, _, body = req(port2, "GET", "/live/admin/score", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /live/admin/score -> 200")
        assert_true("Score: 15" in body and "+15" in body, "Web /live/admin/score renders closure compiled by Horse with core/std")

        st, _, _, body = req(port2, "GET", "/api/live", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "GET /api/live -> 200")
        assert_true("counter" in body, "/api/live exposes compiled app to Studio")

        print("10. Testing Multi-User Invite -> Redeem -> Isolated Workspace & CAS Sandbox...")
        st, _, _, body = req(port2, "GET", "/users", headers={"Authorization": "Bearer tok-admin-secret"})
        assert_eq(st, 200, "Admin GET /users -> 200")
        assert_true("Mint One-Time Invite Link" in body, "/users renders invite UI")

        st, _, _, body = req(
            port2, "POST", "/users/invite",
            urllib.parse.urlencode({"role": "member"}),
            {"Authorization": "Bearer tok-admin-secret", "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 200, "Admin POST /users/invite -> 200")
        import re
        m_tok = re.search(r"/invites/redeem\?token=([A-Za-z0-9_-]+)", body)
        assert_true(m_tok is not None, "Invite response includes pre-filled /invites/redeem?token= link", body[:400])
        invite_tok = m_tok.group(1)

        st, _, _, body = req(port2, "GET", f"/invites/redeem?token={invite_tok}")
        assert_eq(st, 200, "GET /invites/redeem?token=... -> 200")
        assert_true(invite_tok in body, "Redeem form pre-fills invite token")

        st, _, sc_alice, _ = req(
            port2, "POST", "/invites/redeem",
            urllib.parse.urlencode({"token": invite_tok, "username": "alice", "password": "alicepass123"}),
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 302, "POST /invites/redeem (alice) -> 302")
        alice_cookie = next((c.split(";", 1)[0] for c in sc_alice if c.startswith("pp_sid=")), "")
        assert_true(bool(alice_cookie), "alice received session cookie", str(sc_alice))
        # Alice lands in her own Filmstrip (inheriting system/main, incl. promoted inspector!), is denied admin /users and system/* branch writes!
        st, _, _, body = req(port2, "GET", "/", headers={"Cookie": alice_cookie})
        assert_eq(st, 200, "alice GET / Filmstrip -> 200")
        assert_true("fs-shell-data" in body and "alice/personal" in body, "Filmstrip personalizes active branch alice/personal")
        assert_true("Image Inspector" in body and '"/office"' not in body, "alice inherits promoted inspector from system/main, NOT showcase office")
        m_csrf = re.search(r'<meta\s+name="pp-csrf"\s+content="([^"]+)"', body)
        assert_true(m_csrf is not None, "alice Filmstrip page injects pp-csrf meta token")
        alice_hdr = {"Cookie": alice_cookie, "X-CSRF-Token": m_csrf.group(1), "Content-Type": "application/json"}
        st, _, _, body = req(port2, "GET", "/studio", headers={"Cookie": alice_cookie})
        assert_eq(st, 200, "alice GET /studio -> 200")
        assert_true("/live/alice/" in body, "Studio personalizes /live/alice/ for alice")

        # Non-admin alice cannot fork or install onto system/* branches
        st, _, _, _ = req(
            port2, "POST", "/api/branches/fork",
            json.dumps({"branch": "system/rogue", "parent": "system/main"}),
            alice_hdr,
        )
        assert_eq(st, 403, "Non-admin alice cannot fork system/* branch (403)")
        st, _, _, _ = req(
            port2, "POST", "/api/apps/install",
            json.dumps({"branch": "system/main", "slug": "rogue", "url": "/live/alice/rogue", "kind": "live"}),
            alice_hdr,
        )
        assert_eq(st, 403, "Non-admin alice cannot install onto system/main (403)")

        # Alice CAN install her own live app onto alice/personal and tombstone an inherited app (browser) without affecting system/main
        st, _, _, body = req(
            port2, "POST", "/api/apps/install",
            json.dumps({"branch": "alice/personal", "slug": "journal", "name": "Alice Journal", "url": "/live/alice/journal", "desktop": "Workspace", "order": 15, "kind": "live"}),
            alice_hdr,
        )
        assert_eq(st, 200, "alice installs personal live app onto alice/personal -> 200", body)
        st, _, _, body = req(
            port2, "POST", "/api/apps/uninstall",
            json.dumps({"branch": "alice/personal", "slug": "browser"}),
            alice_hdr,
        )
        assert_eq(st, 200, "alice tombstones inherited browser on alice/personal -> 200", body)
        assert_eq(json.loads(body)["mode"], "tombstoned", "hiding inherited app uses tombstone")

        st, _, _, body = req(port2, "GET", "/api/apps", headers=alice_hdr)
        alice_slugs = [a["slug"] for a in json.loads(body)["apps"]]
        assert_true("journal" in alice_slugs and "browser" not in alice_slugs and "drive" not in alice_slugs and "pads" not in alice_slugs, "alice/personal sees journal and hides browser (drive & pads absent)", str(alice_slugs))
        st, _, _, body = req(port2, "GET", "/api/apps?branch=system/main", headers=auth_hdr)
        main_slugs3 = [a["slug"] for a in json.loads(body)["apps"]]
        assert_true("browser" in main_slugs3 and "drive" not in main_slugs3 and "pads" not in main_slugs3 and "journal" not in main_slugs3, "system/main still has browser, no drive/pads, and does not see alice's journal", str(main_slugs3))

        st, _, _, _ = req(port2, "GET", "/users", headers={"Cookie": alice_cookie})
        assert_eq(st, 403, "Non-admin alice GET /users -> 403")

        st, _, _, body = req(
            port2, "POST", "/api/eval",
            json.dumps({"expr": 'prim("store.get_root", "os/identities")'}),
            alice_hdr,
        )
        assert_eq(st, 403, "alice REPL store.get_root on os/identities denied (403)", body)

        st, _, _, body = req(
            port2, "POST", "/api/eval",
            json.dumps({"expr": 'prim("store.get_root", "data/u/admin/counter")'}),
            alice_hdr,
        )
        assert_eq(st, 403, "alice REPL store.get_root on admin data denied (403)", body)

        alice_denied_cas = horse_tool("alice", "cas_get", {"root": "data/u/admin/counter"})
        assert_true(not alice_denied_cas.get("ok"), "Horse cas_get blocks alice from reading admin CAS", str(alice_denied_cas))

        # Alice can create her own isolated notes and compile her own live app!
        anw = horse_tool("alice", "notes_write", {"doc_id": "alice-ideas", "title": "Alice Private Notes"})
        assert_true(anw.get("ok"), "alice can write her own isolated notes", str(anw))
        st, _, _, body = req(port2, "GET", "/notes", headers={"Cookie": alice_cookie})
        assert_eq(st, 200, "alice GET /notes -> 200")
        assert_true("alice-ideas" in body and "daily-log" not in body, "alice /notes shows only alice's docs (not admin's)")

        print("11. Testing HTMX 4 + Honest Optimistic Loading (/static/htmx.min.js, /static/hx-optimistic.js, partials)...")
        st, hdrs, _, htmx_body = req(port2, "GET", "/static/htmx.min.js")
        assert_eq(st, 200, "GET /static/htmx.min.js -> 200")
        assert_true("4.0.0-beta6" in htmx_body and len(htmx_body) > 30000, "serves full HTMX 4 bundle")
        assert_true("javascript" in hdrs.get("Content-Type", ""), "htmx.min.js Content-Type is JS", str(hdrs))

        st, hdrs, _, opt_body = req(port2, "GET", "/static/hx-optimistic.js")
        assert_eq(st, 200, "GET /static/hx-optimistic.js -> 200")
        assert_true("registerExtension('hx-optimistic'" in opt_body and "outerMorph" in opt_body, "serves hx-optimistic extension")

        st, _, _, css_body = req(port2, "GET", "/static/theme.css")
        assert_eq(st, 200, "GET /static/theme.css -> 200")
        assert_true(".hx-optimistic-pending" in css_body and ".hx-optimistic-closing" in css_body, "theme.css includes honest pending styles")

        # Decorated app page (/notes) and OS pages (/horse, /feedback, /drive) inject HTMX + hx-optimistic
        assert_true('/static/htmx.min.js' in body and '/static/hx-optimistic.js' in body, "/notes injects HTMX 4 + hx-optimistic scripts")
        for pg, marker in (
            ("/horse", 'hx-optimistic="append:#horse-msgs"'),
            ("/feedback", 'hx-optimistic="prepend:#feedback-tbody"'),
            ("/drive", 'hx-optimistic="prepend:#drive-entries-tbody"'),
        ):
            st, _, _, pbody = req(port2, "GET", pg, headers={"Authorization": "Bearer tok-admin-secret"})
            assert_eq(st, 200, f"GET {pg} -> 200")
            assert_true('/static/htmx.min.js' in pbody and '/static/hx-optimistic.js' in pbody, f"{pg} loads HTMX + hx-optimistic")
            assert_true(marker in pbody, f"{pg} declares honest optimistic hook ({marker})")

        # HX-Request: true mutations return clean partial fragments (no <!doctype html>)
        hx_hdr = {
            "Authorization": "Bearer tok-admin-secret",
            "Content-Type": "application/x-www-form-urlencoded",
            "HX-Request": "true",
        }
        st, _, _, frag = req(port2, "POST", "/horse/post", urllib.parse.urlencode({"prompt": "optimistic hello"}), hx_hdr)
        assert_eq(st, 200, "HX POST /horse/post -> 200 partial")
        assert_true('id="horse-pane"' in frag and "optimistic hello" in frag and "<!doctype html>" not in frag, "HX /horse/post returns clean #horse-pane fragment")

        st, _, _, frag = req(
            port2, "POST", "/feedback",
            urllib.parse.urlencode({"app": "notes", "verdict": "idea", "severity": "low", "route": "/notes", "title": "Instant greyed feedback", "notes": "Works via HTMX"}),
            hx_hdr,
        )
        assert_eq(st, 200, "HX POST /feedback -> 200 partial")
        assert_true('id="feedback-pane"' in frag and "Instant greyed feedback" in frag and "<!doctype html>" not in frag, "HX /feedback returns clean #feedback-pane fragment")

        st, _, _, frag = req(port2, "POST", "/drive/mkdir", urllib.parse.urlencode({"dir": "", "name": "opt-folder"}), hx_hdr)
        assert_eq(st, 200, "HX POST /drive/mkdir -> 200 partial")
        assert_true('id="drive-pane"' in frag and "opt-folder/" in frag and "<!doctype html>" not in frag, "HX /drive/mkdir returns clean #drive-pane fragment")

        st, _, _, frag = req(port2, "POST", "/drive/delete", urllib.parse.urlencode({"path": "opt-folder", "return_path": ""}), hx_hdr)
        assert_eq(st, 200, "HX POST /drive/delete -> 200 partial")
        assert_true('id="drive-pane"' in frag and "opt-folder/" not in frag and "<!doctype html>" not in frag, "HX /drive/delete removes folder in clean fragment")

        print("\nALL PI+ROAM STUDIO + HORSE TOOLS + MULTI-USER + VAULT + HTMX OPTIMISTIC CHECKS PASSED!")
        return 0
    finally:
        if proc is not None:
            stop_server(proc)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
