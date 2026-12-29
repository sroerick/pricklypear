#!/usr/bin/env python3
"""End-to-end test of the complete Pricklypear Demo Flow:

  1. Cloud signup + compile live TEA To-Do app (v1) + add initial todo ("Buy milk").
  2. Download personal single-file binary -> boots locally PRE-PAIRED to Cloud via
     scoped `ppsync_` token (verifies token scope rejects /api/profile/keys).
  3. Disconnect to Local-Only -> add local todo ("Buy avocados") -> upgrade UI to v2
     (with in-app `pp_tea_history` time-travel bar) -> trigger REAL Time Paradox
     (`__pp_rewind` with `restore_code=1` to v1 so the in-app bar vanishes!) ->
     rescue via OS `/sync` System Time-Travel (`POST /api/live/rewind` with `restore_code=true`).
  4. Meanwhile on Cloud (v1), add remote todo ("Deploy to prod").
  5. Spin up fresh Target Server (simulating `docker compose up -d` with default `admin`)
     -> Push & Promote from Local Binary to Target Server via `/api/sync/promote`.
  6. Reconnect Target Server back to Cloud via `/api/sync/connect` -> verify divergence
     detection, live v1<->v2 `?at=<base>&code=commit` scrub, pure `?merge=<h1>,<h2>`
     preview showing all 3 todos, then `POST /api/live/merge` -> verify BOTH Target
     and Cloud converge on v2 UI + all 3 todos ("Buy milk", "Buy avocados", "Deploy to prod")!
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
BLOBD = ROOT / "deploy" / "pp-blobd"
SYNCD = ROOT / "deploy" / "pp-syncd"
BASE_BIN = ROOT / "dist" / "pricklypear-linux-x86_64"
TCVM_BIN = ROOT.parent / "tuna-native" / "bin" / "tcvm"


TODO_V1_SRC = r'''
export def todo_init = []

export def todo_update items msg =
  match msg.act with
  | "add" -> if msg.val == "" then items else msg.val :: items
  | _ -> items

export def todo_view items =
  let rec render xs acc =
    match xs with
    | [] -> acc
    | h :: t -> render t (acc ++ "<li>" ++ h ++ "</li>")
  in
  "<div class=\"card\"><h1>Todo v1</h1><ul>" ++ render items "" ++ "</ul>"
  ++ "<form method=\"post\"><input name=\"val\" placeholder=\"New todo\"><button name=\"act\" value=\"add\">Add</button></form></div>"
'''

TODO_V2_SRC = r'''
export def todo_init = []

export def todo_update items msg =
  match msg.act with
  | "add" -> if msg.val == "" then items else msg.val :: items
  | _ -> items

export def todo_view items =
  let rec render xs acc =
    match xs with
    | [] -> acc
    | h :: t -> render t (acc ++ "<li>✓ " ++ h ++ "</li>")
  in
  let hist =
    match prim("image.resolve", "pp_tea_history") with
    | <true, f> -> f "data/u/alice/app/todo"
    | _ -> []
  in
  let rec render_h xs acc =
    match xs with
    | [] -> acc
    | c :: t ->
        render_h t (acc ++ "<form method=\"post\" style=\"display:inline\"><input type=\"hidden\" name=\"act\" value=\"__pp_rewind\"><input type=\"hidden\" name=\"val\" value=\"" ++ c.hash ++ "\"><input type=\"hidden\" name=\"restore_code\" value=\"1\"><button type=\"submit\">" ++ c.short ++ "</button></form>")
  in
  "<div class=\"card\"><h1>Todo v2 · TIME_TRAVEL_V2</h1><ul>" ++ render items "" ++ "</ul>"
  ++ "<form method=\"post\"><input name=\"val\" placeholder=\"New todo\"><button name=\"act\" value=\"add\">Add</button></form>"
  ++ "<div class=\"tt-inapp\">In-App Time Travel: " ++ render_h hist "" ++ "</div></div>"
'''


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


def extract_live_csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    return m.group(1) if m else ""


def assert_eq(got, want, label: str) -> None:
    if got != want:
        raise AssertionError(f"FAIL [{label}]: got={got!r}, want={want!r}")
    print(f"  PASS {label}")


def assert_true(cond: bool, label: str, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL [{label}]: {detail}")
    print(f"  PASS {label}")


def wait_http(port: int, path: str, proc: subprocess.Popen, timeout: float = 25.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"Process exited ({proc.returncode}):\n{out}\n{err}")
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
            raise RuntimeError(f"Executable exited ({proc.returncode}):\n{out}\n{err}")
        if path.is_file() and path.stat().st_size > 0:
            return path.read_text(encoding="utf-8").strip()
        time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {path}")


def wait_until(pred, desc: str, timeout: float = 40.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = pred()
        if last:
            return last
        time.sleep(0.3)
    raise AssertionError(f"Timed out waiting for {desc} (last={last!r})")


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
    assert_true(st in (200, 302, 303), f"login {username} on :{port}", f"status={st}")
    cookie = extract_cookie(hdrs)
    st2, _, raw = req(port, "GET", "/profile", headers={"Cookie": cookie})
    assert_eq(st2, 200, f"GET /profile as {username}")
    return cookie, extract_csrf(raw.decode("utf-8", errors="replace"))


def post_live_todo(port: int, cookie: str, params: dict[str, str]) -> str:
    st, _, raw = req(port, "GET", "/live/alice/todo", headers={"Cookie": cookie})
    assert_eq(st, 200, f"GET /live/alice/todo on :{port}")
    csrf = extract_live_csrf(raw.decode("utf-8", errors="replace"))
    p = dict(params)
    if csrf:
        p["csrf"] = csrf
    st2, _, raw2 = req(
        port, "POST", "/live/alice/todo",
        urllib.parse.urlencode(p),
        {"Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"},
    )
    assert_eq(st2, 200, f"POST /live/alice/todo ({params.get('act')}) on :{port}")
    return raw2.decode("utf-8", errors="replace")


def main() -> int:
    assert_true(BASE_BIN.is_file(), "dist/pricklypear-linux-x86_64 exists")
    tmp = Path(tempfile.mkdtemp(prefix="pp-demo-e2e-"))
    procs: list[subprocess.Popen] = []
    try:
        # =====================================================================
        # BEAT 1: Cloud (`pricklypear.rocks`) signup + build To-Do v1
        # =====================================================================
        print("\n=== BEAT 1: Cloud Signup + Live TEA To-Do v1 ===")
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
        blob_env["PP_PUBLIC_URL"] = f"http://127.0.0.1:{cloud_port}"
        blob_env["PP_BLOB_DIR"] = str(cloud_blobs)
        blob_env["PP_BLOB_BACKEND"] = "local"
        blob_env["PP_EXPORT_BASE_BIN"] = str(BASE_BIN)
        blob_proc = subprocess.Popen(
            [sys.executable, str(BLOBD), "--bind", "127.0.0.1", "--port", str(blob_port)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=blob_env,
        )
        procs.append(blob_proc)
        wait_http(blob_port, "/api/drive/blobs/health", blob_proc)

        adm_c, adm_csrf = login(cloud_port, "admin", "admin-cloud-pass")
        st, _, _ = req(
            cloud_port, "POST", "/users/signups",
            urllib.parse.urlencode({"csrf": adm_csrf, "enabled": "on", "max_per_hour": "20", "max_users": "50"}),
            {"Cookie": adm_c, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 200, "enabled signups on cloud")
        st, _, _ = req(
            cloud_port, "POST", "/signup",
            urllib.parse.urlencode({"username": "alice", "password": "alice-cloud-pass"}),
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 201, "signed up alice on cloud")
        alice_cloud_c, alice_cloud_csrf = login(cloud_port, "alice", "alice-cloud-pass")

        st, _, craw = req(
            cloud_port, "POST", "/api/compile",
            json.dumps({"src": TODO_V1_SRC}),
            {"Cookie": alice_cloud_c, "X-CSRF-Token": alice_cloud_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "compiled TEA To-Do v1 on cloud")
        html1 = post_live_todo(cloud_port, alice_cloud_c, {"act": "add", "val": "Buy milk"})
        assert_true("Buy milk" in html1 and "Todo v1" in html1, "initial todo 'Buy milk' saved on cloud")

        # =====================================================================
        # BEAT 2: Download Personal Binary -> Boot Locally PRE-PAIRED
        # =====================================================================
        print("\n=== BEAT 2: Download Personal Binary & Pre-Paired Local Boot ===")
        st, _, exe_bytes = req(
            blob_port, "POST", "/api/export/download",
            urllib.parse.urlencode({"csrf": alice_cloud_csrf}),
            {"Cookie": alice_cloud_c, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 200, "POST /api/export/download -> 200")
        local_exe = tmp / "pricklypear-alice-linux-x86_64"
        local_exe.write_bytes(exe_bytes)
        os.chmod(local_exe, 0o755)

        local_dir = tmp / "local-data"
        local_url_file = tmp / "local-url.txt"
        local_port = free_port()
        local_env = dict(os.environ)
        local_env["PP_SYNC_INTERVAL"] = "1"
        local_proc = subprocess.Popen(
            [str(local_exe), "--port", str(local_port), "--dir", str(local_dir), "--no-browser", "--write-url", str(local_url_file)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=local_env,
        )
        procs.append(local_proc)
        login_url = wait_file(local_url_file, local_proc)
        auth_path = urllib.parse.urlsplit(login_url).path + "?" + urllib.parse.urlsplit(login_url).query
        st, hdrs, _ = req(local_port, "GET", auth_path)
        assert_eq(st, 302, "local binary loopback auto-login (302)")
        local_c = extract_cookie(hdrs)
        st, _, prof_raw = req(local_port, "GET", "/profile", headers={"Cookie": local_c})
        local_csrf = extract_csrf(prof_raw.decode("utf-8", errors="replace"))

        # Verify scoped sync token baked into secrets/sync.json (0600) AND scope enforcement!
        sync_seed = local_dir / "secrets" / "sync.json"
        assert_true(sync_seed.is_file(), "pre-paired secrets/sync.json extracted")
        assert_eq(os.stat(sync_seed).st_mode & 0o777, 0o600, "secrets/sync.json has mode 0600")
        seed_doc = json.loads(sync_seed.read_text(encoding="utf-8"))
        scoped_tok = seed_doc["token"]
        assert_true(scoped_tok.startswith("ppsync_"), "scoped ppsync_ token minted")

        # Scoped token MUST work on /api/sync/roots and FAIL on /api/profile/keys
        st_ok, _, _ = req(cloud_port, "GET", "/api/sync/roots", headers={"Authorization": f"Bearer {scoped_tok}"})
        assert_eq(st_ok, 200, "scoped ppsync_ token works on /api/sync/roots")
        st_no, _, _ = req(cloud_port, "GET", "/api/profile/keys", headers={"Authorization": f"Bearer {scoped_tok}"})
        assert_eq(st_no, 401, "scoped ppsync_ token rejected on /api/profile/keys (401)")

        # Verify local To-Do app already has 'Buy milk' AND /sync panel shows pre-paired remote!
        st, _, todo_local = req(local_port, "GET", "/live/alice/todo", headers={"Cookie": local_c})
        assert_eq(st, 200, "GET /live/alice/todo on local binary")
        assert_true("Buy milk" in todo_local.decode("utf-8", "replace"), "local binary contains 'Buy milk' from cloud")

        panel = wait_until(
            lambda: (lambda r: r if (r.get("config") or {}).get("enabled") and (r.get("config") or {}).get("remote_url") else None)(
                json.loads(req(local_port, "GET", "/api/sync/panel", headers={"Cookie": local_c})[2].decode("utf-8"))
            ),
            "local binary pre-paired sync panel",
        )
        assert_true(str(cloud_port) in panel["config"]["remote_url"], "Sync tab pre-paired to cloud origin")

        # =====================================================================
        # BEAT 3: Disconnect Local-Only -> Local Edit -> Upgrade v2 -> TIME PARADOX -> System Rescue!
        # =====================================================================
        print("\n=== BEAT 3: Local-Only Disconnect + v2 Upgrade + Time Paradox + System Rescue ===")
        st, _, _ = req(
            local_port, "POST", "/api/sync/disconnect", "{}",
            {"Cookie": local_c, "X-CSRF-Token": local_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "disconnected local binary to Local-Only")

        html2 = post_live_todo(local_port, local_c, {"act": "add", "val": "Buy avocados"})
        assert_true("Buy avocados" in html2 and "Buy milk" in html2, "added 'Buy avocados' locally")

        # Record the v1 commit hash before upgrading to v2
        h_doc = json.loads(req(local_port, "GET", "/api/live/history?app=todo", headers={"Cookie": local_c})[2].decode("utf-8"))
        v1_commit_hash = h_doc["item"]["local_head"]

        # Upgrade to v2 (adds in-app time-travel bar using pp_tea_history!)
        st, _, _ = req(
            local_port, "POST", "/api/compile",
            json.dumps({"src": TODO_V2_SRC}),
            {"Cookie": local_c, "X-CSRF-Token": local_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "upgraded local To-Do app to v2 (with in-app time-travel)")
        st, _, v2_html = req(local_port, "GET", "/live/alice/todo", headers={"Cookie": local_c})
        v2_txt = v2_html.decode("utf-8", "replace")
        assert_true("TIME_TRAVEL_V2" in v2_txt and "In-App Time Travel" in v2_txt, "v2 renders in-app time-travel bar via pp_tea_history")

        h_doc_v2 = json.loads(req(local_port, "GET", "/api/live/history?app=todo", headers={"Cookie": local_c})[2].decode("utf-8"))
        v2_commit_hash = h_doc_v2["item"]["local_head"]
        assert_true(v2_commit_hash != v1_commit_hash, "v2 code upgrade recorded new CAS commit")

        # TRIGGER TIME PARADOX: use in-app __pp_rewind with restore_code=1 back to v1!
        paradox_html = post_live_todo(local_port, local_c, {"act": "__pp_rewind", "val": v1_commit_hash, "restore_code": "1"})
        assert_true("Todo v1" in paradox_html and "TIME_TRAVEL_V2" not in paradox_html, "TIME PARADOX: in-app time-travel bar vanished after rewinding to v1!")

        # RESCUE VIA SYSTEM TIME-TRAVEL (/api/live/rewind in /sync)!
        st, _, rraw = req(
            local_port, "POST", "/api/live/rewind",
            json.dumps({"app": "todo", "hash": v2_commit_hash, "restore_code": True}),
            {"Cookie": local_c, "X-CSRF-Token": local_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "System Time-Travel rescued v2 commit")
        rdoc = json.loads(rraw.decode("utf-8"))
        assert_true(rdoc.get("code_restored") is True, "System Time-Travel restored v2 UI code")
        st, _, rescued_html = req(local_port, "GET", "/live/alice/todo", headers={"Cookie": local_c})
        assert_true("TIME_TRAVEL_V2" in rescued_html.decode("utf-8", "replace") and "Buy avocados" in rescued_html.decode("utf-8", "replace"), "Rescued app has v2 UI + 'Buy avocados'")

        # =====================================================================
        # BEAT 4: Simultaneous Cloud Edit + Push & Promote to Fresh Self-Hosted Target
        # =====================================================================
        print("\n=== BEAT 4: Cloud Edit + Push & Promote to Fresh Target (Docker) ===")
        cloud_html = post_live_todo(cloud_port, alice_cloud_c, {"act": "add", "val": "Deploy to prod"})
        assert_true("Deploy to prod" in cloud_html and "Buy avocados" not in cloud_html, "added 'Deploy to prod' on cloud (v1, diverged from local)")

        # Boot fresh Target server (simulating `docker compose up -d` with default `admin`)
        docker_store = tmp / "docker-store"
        docker_secrets = tmp / "docker-secrets"
        docker_secrets.mkdir(parents=True, exist_ok=True)
        subprocess.run([str(LAUNCHER), "boot", str(docker_store)], check=True)
        subprocess.run([str(LAUNCHER), "seed-admin", str(docker_store), "admin", "docker-admin-pass", "tok-docker-admin"], check=True)
        subprocess.run([str(LAUNCHER), "init-vault", str(docker_store), str(docker_secrets / "vault.key")], check=True)

        docker_port = free_port()
        docker_proc = subprocess.Popen(
            [str(LAUNCHER), "serve", str(docker_store), str(docker_port)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        procs.append(docker_proc)
        wait_http(docker_port, "/api/health", docker_proc)

        # Start pp-syncd on Target (Docker) instance too
        dsync_env = dict(os.environ)
        dsync_env["PP_TCVM_BIN"] = str(TCVM_BIN)
        dsync_env["PP_STORE_DIR"] = str(docker_store)
        dsync_env["PP_SECRETS_DIR"] = str(docker_secrets)
        dsync_env["PP_VAULT_KEY"] = str(docker_secrets / "vault.key")
        dsync_env["PP_SYNC_INTERVAL"] = "1"
        dsync_proc = subprocess.Popen(
            [sys.executable, str(SYNCD)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=dsync_env,
        )
        procs.append(dsync_proc)

        # From Local Binary, Push & Promote to fresh Target Server!
        st, _, _ = req(
            local_port, "POST", "/api/sync/promote",
            json.dumps({
                "target_url": f"http://127.0.0.1:{docker_port}",
                "admin_user": "admin",
                "admin_password": "docker-admin-pass",
                "switch_remote": False,
            }),
            {"Cookie": local_c, "X-CSRF-Token": local_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "queued Push & Promote to fresh Target Server")

        prom_panel = wait_until(
            lambda: (lambda r: r if (r.get("status") or {}).get("promoted_url") else None)(
                json.loads(req(local_port, "GET", "/api/sync/panel", headers={"Cookie": local_c})[2].decode("utf-8"))
            ),
            "Push & Promote completion",
        )
        alice_docker_pw = prom_panel["status"]["promoted_pass"]
        assert_true(bool(alice_docker_pw), "Target Server created sovereign admin 'alice' with password")

        alice_docker_c, alice_docker_csrf = login(docker_port, "alice", alice_docker_pw)
        st, _, d_todo = req(docker_port, "GET", "/live/alice/todo", headers={"Cookie": alice_docker_c})
        d_txt = d_todo.decode("utf-8", "replace")
        assert_true(
            "TIME_TRAVEL_V2" in d_txt and "Buy avocados" in d_txt and "Buy milk" in d_txt,
            "Self-hosted Target has v2 UI + 'Buy milk' + 'Buy avocados'",
            f"status={st}, prom_status={prom_panel['status']}, body={d_txt[:350]!r}",
        )

        # =====================================================================
        # BEAT 5: Reconnect Target Server to Cloud -> Divergence -> 3-Way Merge!
        # =====================================================================
        print("\n=== BEAT 5: Reconnect Target to Cloud -> 3-Way Merge & Sync ===")
        st, _, _ = req(
            docker_port, "POST", "/api/sync/connect",
            json.dumps({
                "remote_url": f"http://127.0.0.1:{cloud_port}",
                "remote_user": "alice",
                "password": "alice-cloud-pass",
            }),
            {"Cookie": alice_docker_c, "X-CSRF-Token": alice_docker_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "reconnected Target Server to Cloud")

        div_item = wait_until(
            lambda: (lambda d: d["item"] if d.get("item", {}).get("diverged") else None)(
                json.loads(req(docker_port, "GET", "/api/live/history?app=todo", headers={"Cookie": alice_docker_c})[2].decode("utf-8"))
            ),
            "divergence detection on Target Server",
        )
        assert_eq(div_item["merge_strategy"], "tea_replay", "3-way merge strategy is pure TEA action replay")
        assert_true(bool(div_item["base_hash"]), "found common ancestor (base_hash)")

        # Check pure Time-Travel scrub back to base with v1 UI!
        st, _, base_preview = req(
            docker_port, "GET", f"/live/alice/todo?at={div_item['base_hash']}&code=commit",
            headers={"Cookie": alice_docker_c},
        )
        assert_eq(st, 200, "GET ?at=<base>&code=commit -> 200")
        bp_txt = base_preview.decode("utf-8", "replace")
        assert_true("Todo v1" in bp_txt and "Buy milk" in bp_txt and "Buy avocados" not in bp_txt, "Time-travel scrub to base morphs UI back to v1 with only 'Buy milk'")

        # Check pure 3-Way Merge Preview BEFORE committing!
        st, _, merge_preview = req(docker_port, "GET", div_item["merge_preview_url"], headers={"Cookie": alice_docker_c})
        assert_eq(st, 200, "GET ?merge=<local>,<remote> -> 200")
        mp_txt = merge_preview.decode("utf-8", "replace")
        assert_true(
            "Buy milk" in mp_txt and "Buy avocados" in mp_txt and "Deploy to prod" in mp_txt and "TIME_TRAVEL_V2" in mp_txt,
            "Pure 3-way merge preview has v2 UI + ALL 3 todos before committing!",
            f"preview={mp_txt[:400]}",
        )

        # Commit 3-Way Merge & push back to Cloud!
        st, _, mraw = req(
            docker_port, "POST", "/api/live/merge",
            json.dumps({"app": "todo", "mode": "3way"}),
            {"Cookie": alice_docker_c, "X-CSRF-Token": alice_docker_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "POST /api/live/merge committed 2-parent merge commit")
        mdoc = json.loads(mraw.decode("utf-8"))
        assert_eq(len(mdoc["parents"]), 2, "merge commit has 2 parents in CAS")

        # Verify Target Server immediately has all 3 todos + v2 UI
        st, _, final_docker = req(docker_port, "GET", "/live/alice/todo", headers={"Cookie": alice_docker_c})
        fd_txt = final_docker.decode("utf-8", "replace")
        assert_true("Buy milk" in fd_txt and "Buy avocados" in fd_txt and "Deploy to prod" in fd_txt and "TIME_TRAVEL_V2" in fd_txt, "Target Server live app has v2 UI + all 3 merged todos")

        # Verify Cloud (`pricklypear.rocks`) ALSO receives BOTH merged todos AND v2 UI automatically!
        cloud_final = wait_until(
            lambda: (lambda t: t if ("Buy avocados" in t and "Deploy to prod" in t and "TIME_TRAVEL_V2" in t) else None)(
                req(cloud_port, "GET", "/live/alice/todo", headers={"Cookie": alice_cloud_c})[2].decode("utf-8", "replace")
            ),
            "Cloud receiving 3-way merged todos + v2 UI",
        )
        assert_true("Buy milk" in cloud_final and "Buy avocados" in cloud_final and "Deploy to prod" in cloud_final and "TIME_TRAVEL_V2" in cloud_final, "Cloud converged on v2 UI + all 3 merged todos!")

        print("\nALL DEMO E2E CHECKS PASSED! 🎉")
        return 0
    finally:
        for p in procs:
            stop_proc(p)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
