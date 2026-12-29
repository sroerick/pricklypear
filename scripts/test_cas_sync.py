#!/usr/bin/env python3
"""End-to-end integration test for Pricklypear OS CAS Sync + CAS-Native Bug Harness.

Verifies:
  1. `pkg/pp_cas_sync` security & tamper rejection (`401`, `403 vault/`, `400 hash_mismatch`, `/api/sync/refs`).
  2. `pkg/pp_bugs` immutable event DAG + separate CAS attachment blobs (`/api/bugs/*`, `/api/bugs/blob/*`, `/rpc`).
  3. `bugctl.py` remote mode (`--url`) submitting structured QA bugs with PNG screenshot blobs.
  4. `bugctl.py sync clone` (`pp-sync`) pulling `data/bugs/index` + full event chains + PNG blobs to local Store B.
  5. `bugctl.py` offline local-CAS mode (`--store` via `tcvm call pp_bugs_cli_call`): list, show, comment + attach, status + commit.
  6. `bugctl.py sync push` pushing ONLY delta TPK3 chunks (including new local attachment blob) back to Server A.
  7. Server A serving locally-created events & attachment blobs live over HTTP.
  8. Concurrent divergence detection (`diverged`) and conflict refusal on both `push` and `pull`.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT.parent
LAUNCHER = ROOT / "scripts" / "pricklypear-os"
PP_SYNC = ROOT / "scripts" / "pp-sync"
BUGCTL = REPO_ROOT / "ui-review" / "bugctl.py"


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
    conn.close()
    return resp.status, dict(resp.getheaders()), data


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
        raise AssertionError(f"FAIL [{label}]: got={got!r}, want={want!r}" + (f" ({detail})" if detail else ""))
    print(f"  PASS {label}")


def assert_true(cond: bool, label: str, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL [{label}]: {detail}")
    print(f"  PASS {label}")


def run_cli(script: Path, *args: str, expect_ok: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True)
    if expect_ok and proc.returncode != 0:
        raise AssertionError(f"{script.name} {' '.join(args)} failed ({proc.returncode}):\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    return proc


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="pp-cas-sync-bugs-test-"))
    store_a = work / "store_a"
    store_b = work / "store_b"
    shot1 = work / "forge_error.png"
    shot2 = work / "verified_fix.png"
    # Minimal valid PNG magic + distinct payload bytes
    png1_bytes = b"\x89PNG\r\n\x1a\nFAKE_FORGE_SCREENSHOT_PAYLOAD_01"
    png2_bytes = b"\x89PNG\r\n\x1a\nFAKE_VERIFIED_FIX_PAYLOAD_02"
    shot1.write_bytes(png1_bytes)
    shot2.write_bytes(png2_bytes)

    proc_a: subprocess.Popen | None = None
    proc_b: subprocess.Popen | None = None
    tok = "tok-sync-admin-test"
    auth = {"Authorization": f"Bearer {tok}"}

    try:
        print("1. Booting Server A and creating web feedback + structured QA bug with screenshot blob...")
        subprocess.run([str(LAUNCHER), "boot", str(store_a)], check=True, stdout=subprocess.DEVNULL)
        subprocess.run([str(LAUNCHER), "seed-admin", str(store_a), "admin", "syncpass123", tok], check=True, stdout=subprocess.DEVNULL)
        port_a = free_port()
        proc_a = start_server(store_a, port_a)
        url_a = f"http://127.0.0.1:{port_a}"

        # Quick web feedback via /api/feedback (like floating widget)
        st, _, body = req(
            port_a, "POST", "/api/feedback",
            json.dumps({"app": "bt", "title": "BT errors on start", "notes": "when i start bittorrent it errors", "verdict": "needs_polish"}),
            headers={**auth, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "Server A created FB-0001 via /api/feedback", body.decode())
        assert_eq(json.loads(body.decode())["item"]["id"], "FB-0001", "FB-0001 assigned")

        # Structured QA report with PNG screenshot via `bugctl.py submit --url ...`
        sub_proc = run_cli(
            BUGCTL, "submit",
            "--url", url_a, "--token", tok,
            "--app", "forge",
            "--title", "Git forge shows ref_not_found:HEAD",
            "--severity", "high", "--category", "functional",
            "--route", "/repos/tuna-town/tree",
            "--repro", "Open Forge", "--repro", "Click Files tab",
            "--expected", "File tree listing",
            "--actual", "ref_not_found:HEAD error banner",
            "--console-error", "GET /repos/tuna-town/tree 500",
            "--screenshot", str(shot1),
        )
        fb2 = json.loads(sub_proc.stdout)["item"]
        assert_eq(fb2["id"], "FB-0002", "bugctl remote submit created FB-0002")
        assert_eq(fb2["attachment_count"], 1, "FB-0002 has 1 CAS blob attachment")

        # Fetch full detail via GET /api/bugs/FB-0002 and verify binary PNG blob retrieval
        st, _, body = req(port_a, "GET", "/api/bugs/FB-0002", headers=auth)
        assert_eq(st, 200, "GET /api/bugs/FB-0002 returns 200")
        detail = json.loads(body.decode())["item"]
        assert_eq(detail["repro_steps"], ["Open Forge", "Click Files tab"], "structured repro_steps preserved in CAS")
        assert_eq(detail["console_errors"], ["GET /repos/tuna-town/tree 500"], "console_errors preserved in CAS")
        assert_eq(len(detail["attachments"]), 1, "attachment metadata present")
        blob1_hash = detail["attachments"][0]["hash"]
        st, hdrs, raw_png1 = req(port_a, "GET", f"/api/bugs/blob/{blob1_hash}", headers=auth)
        assert_eq(st, 200, "GET /api/bugs/blob/<hash> returns 200")
        assert_eq(hdrs.get("Content-Type"), "image/png", "blob served with image/png Content-Type")
        assert_eq(raw_png1, png1_bytes, "blob bytes match original PNG bit-for-bit")

        print("2. Verifying /api/sync/* security & integrity gates...")
        st, _, idx_status = req(port_a, "GET", "/api/sync/status?roots=data/bugs/index", headers=auth)
        assert_eq(st, 200, "GET /api/sync/status?roots=data/bugs/index -> 200")
        idx_h = idx_status.decode().strip().split(" ", 1)[1]
        st, _, _ = req(port_a, "GET", f"/api/sync/object/{idx_h}")
        assert_eq(st, 401, "unauthenticated GET /api/sync/object denied (401)")
        st, _, _ = req(port_a, "GET", "/api/sync/status?roots=vault/u/admin/slot/openai", headers=auth)
        assert_eq(st, 403, "vault/ sync status denied (403)")
        st, _, _ = req(port_a, "GET", "/api/sync/status?roots=vault%2Fu%2Fadmin", headers=auth)
        assert_eq(st, 403, "percent-encoded vault%2F sync denied (403)")

        st, _, raw_idx = req(port_a, "GET", f"/api/sync/object/{idx_h}", headers=auth)
        assert_eq(st, 200, "GET /api/sync/object/<idx_h> returns raw TPK3")
        tampered = bytearray(raw_idx)
        tampered[12] ^= 0xFF
        st, _, body = req(port_a, "POST", "/api/sync/object", base64.b64encode(bytes(tampered)), headers={**auth, "Content-Type": "text/plain"})
        assert_eq(st, 400, "tampered TPK3 rejected (400)", body.decode())
        assert_true("hash_mismatch" in body.decode(), "rejection reports hash_mismatch")

        print("3. Cloning ONLY `data/bugs/index` -> local Store B via `bugctl sync clone`...")
        cl_proc = run_cli(BUGCTL, "sync", "clone", "--url", url_a, "--token", tok, "--store", str(store_b), "--json")
        cl_doc = json.loads(cl_proc.stdout)
        assert_true(cl_doc["ok"] is True, "bugctl sync clone succeeded", cl_proc.stdout)
        # Must have pulled index + FB-0001 genesis + FB-0002 genesis + PNG1 blob = 4 chunks!
        assert_eq(cl_doc["downloaded_chunks"], 4, "cloned index + 2 ticket events + 1 PNG blob via Merkle refs", cl_proc.stdout)
        assert_true((store_b / "chunks" / blob1_hash[:2] / f"{blob1_hash}.tpack").is_file(), "PNG1 blob chunk materialized locally in Store B")

        print("4. Working 100% OFFLINE via `bugctl --store <store_b>` (zero local HTTP server)...")
        ls_proc = run_cli(BUGCTL, "list", "--store", str(store_b), "--json")
        local_items = json.loads(ls_proc.stdout)
        assert_eq(len(local_items), 2, "offline bugctl list sees exact 2 cloned tickets")

        # Append comment + new local PNG screenshot + status change with commit SHA offline!
        cm_proc = run_cli(BUGCTL, "comment", "--store", str(store_b), "--actor", "local-agent", "FB-0002", "Fixed HEAD ref seeding", "--commit", "deadbeef", "--attach", str(shot2))
        assert_true(json.loads(cm_proc.stdout)["ok"] is True, "offline bugctl comment + attachment succeeded")

        st_proc = run_cli(BUGCTL, "status", "--store", str(store_b), "--actor", "local-agent", "FB-0002", "verified", "--note", "Playwright confirmed Files tab renders", "--commit", "deadbeef")
        assert_eq(json.loads(st_proc.stdout)["item"]["status"], "verified", "offline bugctl status transitioned FB-0002 -> verified")

        # Verify offline `bugctl show FB-0002 --json` preserves original notes + has 4 events + 2 attachments!
        sh_proc = run_cli(BUGCTL, "show", "--store", str(store_b), "FB-0002", "--json")
        sh_item = json.loads(sh_proc.stdout)
        assert_eq(sh_item["actual"], "ref_not_found:HEAD error banner", "original actual field preserved untouched")
        assert_eq(len(sh_item["events"]), 4, "immutable Merkle event chain has 4 events (created, commented, attachment_added, status_changed)")
        assert_eq(len(sh_item["attachments"]), 2, "both remote & locally-added attachments present")
        blob2_hash = sh_item["attachments"][1]["hash"]

        # Verify `bugctl sync status` detects `ahead`
        sy_st = run_cli(BUGCTL, "sync", "status", "--store", str(store_b), "--token", tok, "--json")
        st_rows = {r["root"]: r["state"] for r in json.loads(sy_st.stdout)["roots"]}
        assert_eq(st_rows["data/bugs/index"], "ahead", "sync status reports ahead on data/bugs/index")

        print("5. Pushing local delta chunks + new screenshot blob -> Server A via `bugctl sync push`...")
        push_proc = run_cli(BUGCTL, "sync", "push", "--store", str(store_b), "--token", tok, "--json")
        push_doc = json.loads(push_proc.stdout)
        assert_true(push_doc["ok"] is True, "bugctl sync push succeeded", push_proc.stdout)
        # Delta chunks: new index + commented ev + attachment_added ev + status_changed ev + PNG2 blob = 5 chunks (none of the 4 existing chunks re-uploaded!)
        assert_eq(push_doc["uploaded_chunks"], 5, "uploaded only 5 new delta chunks (events + PNG2 blob + index)", push_proc.stdout)

        # Verify Server A IMMEDIATELY serves updated FB-0002, all 4 events, commit SHA, and PNG2 blob!
        st, _, body = req(port_a, "GET", "/api/bugs/FB-0002", headers=auth)
        assert_eq(st, 200, "Server A serves synced FB-0002 detail")
        rem_item = json.loads(body.decode())["item"]
        assert_eq(rem_item["status"], "verified", "Server A reflects verified status from offline push")
        assert_eq(rem_item["commit"], "deadbeef", "Server A reflects linked commit SHA")
        assert_eq(len(rem_item["events"]), 4, "Server A has full 4-event immutable Merkle history")
        st, hdrs, raw_png2 = req(port_a, "GET", f"/api/bugs/blob/{blob2_hash}", headers=auth)
        assert_eq(st, 200, "Server A serves locally-attached PNG2 blob over HTTP")
        assert_eq(raw_png2, png2_bytes, "Server A PNG2 blob matches bit-for-bit")

        print("6. Verifying concurrent divergence conflict safety...")
        # Server A creates FB-0003 remotely while Store B creates FB-0003 offline
        st, _, _ = req(port_a, "POST", "/api/feedback", json.dumps({"app": "office", "title": "Remote edit"}), headers={**auth, "Content-Type": "application/json"})
        assert_eq(st, 200, "Server A created remote FB-0003")
        run_cli(BUGCTL, "submit", "--store", str(store_b), "--app", "mail", "--title", "Divergent local edit")

        sy_st = run_cli(BUGCTL, "sync", "status", "--store", str(store_b), "--token", tok, "--json")
        assert_eq(json.loads(sy_st.stdout)["roots"][0]["state"], "diverged", "sync status detects diverged")

        push_bad = run_cli(BUGCTL, "sync", "push", "--store", str(store_b), "--token", tok, "--json", expect_ok=False)
        assert_true(push_bad.returncode != 0, "push refuses to overwrite diverged remote root")

        pull_bad = run_cli(BUGCTL, "sync", "pull", "--store", str(store_b), "--token", tok, "--json", expect_ok=False)
        assert_true(pull_bad.returncode != 0, "pull refuses to clobber dirty local root without --force")

        pull_ok = run_cli(BUGCTL, "sync", "pull", "--store", str(store_b), "--token", tok, "--force", "--json")
        assert_true(json.loads(pull_ok.stdout)["ok"] is True, "pull --force converges cleanly")
        sh_rem = json.loads(run_cli(BUGCTL, "show", "--store", str(store_b), "FB-0003", "--json").stdout)
        assert_eq(sh_rem["title"], "Remote edit", "Store B converged to Server A's FB-0003")

        print("\nALL CAS SYNC + CAS-NATIVE BUG HARNESS END-TO-END TESTS PASSED!")
        return 0
    finally:
        stop_server(proc_b)
        stop_server(proc_a)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
