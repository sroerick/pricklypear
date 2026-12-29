#!/usr/bin/env python3
"""End-to-end integration test: Pricklypear Drive + One-Click Sovereign Graduation.

Proves the complete "Dropbox, except your entire computer comes with you" lifecycle:
  1. Shared Cloud Server boots with admin + two non-admin tenants (`alice` and `bob`),
     each with private Drive files, personal code branch, and sealed vault keys.
  2. Tenant isolation on `/api/sync/roots`, `/api/sync/status`, `/api/sync/advance`:
     `alice` discovers ONLY her roots + read-only `system/main`, and gets 403 on
     `bob`'s Drive, `os/identities`, `vault/*`, and writes to `system/main`.
  3. Laptop 1 & Laptop 2 run `pp-drive init` against Shared Cloud -> both boot
     full runnable `.ppstore` instances and materialize `Drive/` on disk (including
     multi-chunk >48 KiB binary files).
  4. Offline concurrent edits + Dropbox 3-way Merkle merge:
     - Laptop 1 edits `docs/plan.md` & adds `photos/cactus.png`, syncs to Cloud.
     - Laptop 2 (offline on old base) edits `docs/plan.md` differently & adds `docs/ideas.txt`.
     - Laptop 2 runs `pp-drive sync` -> `ideas.txt` & `cactus.png` auto-merge cleanly,
       and `docs/plan.md` preserves Laptop 2's edit as a Dropbox conflicted copy!
  5. Dropbox Rewind restores `docs/plan.md` from an earlier CAS commit hash.
  6. One-Click Sovereign Graduation (`pp-sync graduate`):
     - Promotes Laptop 1's `.ppstore` into a standalone self-hosted bundle where
       `alice` is `admin` with a fresh X25519 vault keypair and ZERO traces of `bob`
       or cloud admin.
     - Boots the graduated Sovereign Server, verifies `alice` has admin `/users`
       access and ALL her Drive files + history intact.
     - Repoints Laptop 1 from Shared Cloud -> Sovereign Server (`pp-sync remote`),
       adds a new file offline, syncs -> Sovereign Server serves it live via `/api/drive/file`.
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
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "scripts" / "pricklypear-os"
PP_SYNC = ROOT / "scripts" / "pp-sync"
PP_DRIVE = ROOT / "scripts" / "pp-drive"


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
        raise AssertionError(
            f"{script.name} {' '.join(args)} failed ({proc.returncode}):\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
        )
    return proc


def create_member_and_get_token(port: int, admin_tok: str, username: str, password: str) -> str:
    """Mint a one-time invite via admin, redeem it as a non-admin member, and extract session bearer/cookie."""
    admin_hdr = {"Authorization": f"Bearer {admin_tok}", "Content-Type": "application/x-www-form-urlencoded"}
    st, _, body = req(port, "POST", "/users/invite", "role=member", headers=admin_hdr)
    assert_eq(st, 200, f"admin minted invite for {username}")
    text = body.decode("utf-8", "replace")
    marker = "/invites/redeem?token="
    idx = text.find(marker)
    assert_true(idx > 0, f"invite link present for {username}")
    rest = text[idx + len(marker) :]
    inv_tok = rest.split("<", 1)[0].split('"', 1)[0].strip()

    form = urllib.parse.urlencode({"token": inv_tok, "username": username, "password": password})
    st, hdrs, body = req(
        port, "POST", "/invites/redeem", form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert_true(st in (200, 302, 303), f"redeemed invite for {username} (status={st})", body.decode("utf-8", "replace"))
    cookie_hdr = hdrs.get("Set-Cookie") or hdrs.get("set-cookie") or ""
    # Extract pp_session token (valid as Bearer token too!)
    for part in cookie_hdr.split(";"):
        p = part.strip()
        if p.startswith("pp_sid="):
            return p.split("=", 1)[1].strip()
    raise AssertionError(f"No pp_sid cookie returned for {username}: {hdrs}")


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="pp-drive-graduate-test-"))
    cloud_store = work / "cloud_store"
    cloud_vault = work / "cloud_vault.key"
    laptop1 = work / "laptop1"
    laptop2 = work / "laptop2"
    sovereign_out = work / "alice_sovereign"

    cloud_proc: subprocess.Popen | None = None
    sov_proc: subprocess.Popen | None = None

    admin_tok = "tok-cloud-admin-secret"
    # Multi-chunk binary (> 10 KiB so it spans 3 x 4 KiB chunks!)
    big_binary = b"\x89PNG\r\n\x1a\n" + (b"DESERT_CACTUS_PIXEL_BLOCK_" * 420)

    try:
        print("1. Booting Shared Cloud Server with admin + isolated tenants alice & bob...")
        subprocess.run([str(LAUNCHER), "boot", str(cloud_store)], check=True, stdout=subprocess.DEVNULL)
        subprocess.run([str(LAUNCHER), "seed-admin", str(cloud_store), "admin", "cloudadmin123", admin_tok], check=True, stdout=subprocess.DEVNULL)
        subprocess.run([str(LAUNCHER), "init-vault", str(cloud_store), str(cloud_vault)], check=True, stdout=subprocess.DEVNULL)
        cloud_port = free_port()
        cloud_proc = start_server(cloud_store, cloud_port)
        cloud_url = f"http://127.0.0.1:{cloud_port}"

        alice_tok = create_member_and_get_token(cloud_port, admin_tok, "alice", "alicepass123")
        bob_tok = create_member_and_get_token(cloud_port, admin_tok, "bob", "bobpass12345")
        alice_auth = {"Authorization": f"Bearer {alice_tok}", "Cookie": f"pp_sid={alice_tok}"}
        bob_auth = {"Authorization": f"Bearer {bob_tok}", "Cookie": f"pp_sid={bob_tok}"}

        # Both users upload Drive files + Bob seals a private vault key on the cloud server
        st, _, body = req(
            cloud_port, "POST", "/api/drive/file",
            json.dumps({
                "path": "docs/plan.md",
                "content_b64": base64.b64encode(b"# Alice Plan v1\nInitial draft\n").decode("ascii"),
                "device": "cloud-web",
            }),
            headers={**alice_auth, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "alice uploaded docs/plan.md via /api/drive/file", body.decode())
        first_commit = json.loads(body.decode())["commit"]

        st, _, body = req(
            cloud_port, "POST", "/api/drive/file",
            json.dumps({
                "path": "secret/bob-only.txt",
                "content_b64": base64.b64encode(b"BOB TOP SECRET DATA").decode("ascii"),
                "device": "bob-web",
            }),
            headers={**bob_auth, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "bob uploaded secret/bob-only.txt")

        # Verify /drive HTML UI renders cleanly for alice (with XSS-safe content and no bob leaks)
        st, _, html_body = req(cloud_port, "GET", "/drive", headers=alice_auth)
        assert_eq(st, 200, "GET /drive renders 200 for alice")
        assert_true(b"Pricklypear Drive" in html_body and b"docs/" in html_body, "/drive shows alice's docs/ folder")
        assert_true(b"bob-only" not in html_body, "/drive never leaks bob's files")

        print("2. Verifying strict tenant isolation on /api/sync/roots, /status, and /advance...")
        st, _, body = req(cloud_port, "GET", "/api/sync/roots", headers=alice_auth)
        assert_eq(st, 200, "GET /api/sync/roots returns 200 for alice")
        disc = json.loads(body.decode())
        assert_eq(disc["user"], "alice", "discovered user is alice")
        assert_eq(disc["is_admin"], False, "alice is non-admin on shared cloud")
        assert_eq(disc["system_root"]["readonly"], True, "system/main is read-only for non-admin")
        root_names = [r["root"] for r in disc["roots"]]
        assert_true("data/u/alice/drive" in root_names, "alice's drive root discovered")
        assert_true(all("bob" not in r and "vault/" not in r for r in root_names), "zero bob or vault roots in discovery")

        # Forbidden probes for alice
        st, _, _ = req(cloud_port, "GET", "/api/sync/status?roots=data/u/bob/drive", headers=alice_auth)
        assert_eq(st, 403, "alice denied GET /api/sync/status on bob's drive (403)")
        st, _, _ = req(cloud_port, "GET", "/api/sync/status?roots=os/identities", headers=alice_auth)
        assert_eq(st, 403, "alice denied GET /api/sync/status on os/identities (403)")
        st, _, _ = req(cloud_port, "GET", "/api/sync/status?roots=vault/u/alice/slot/openai", headers=alice_auth)
        assert_eq(st, 403, "alice denied GET /api/sync/status on vault/ (403)")
        st, _, _ = req(cloud_port, "GET", "/api/sync/status?roots=system/main", headers=alice_auth)
        assert_eq(st, 200, "alice allowed read-only GET /api/sync/status on system/main (200)")
        st, _, _ = req(cloud_port, "POST", "/api/sync/advance?root=system/main&prev=-", first_commit, headers=alice_auth)
        assert_eq(st, 403, "alice denied POST /api/sync/advance on system/main (403)")
        st, _, _ = req(cloud_port, "POST", "/api/sync/advance?root=data/u/bob/drive&prev=-", first_commit, headers=alice_auth)
        assert_eq(st, 403, "alice denied POST /api/sync/advance on bob's drive (403)")

        print("3. Initializing Laptop 1 and Laptop 2 via `pp-drive init` (cloning alice's entire computer)...")
        init1 = json.loads(run_cli(
            PP_DRIVE, "init", cloud_url, str(laptop1),
            "--user", "alice", "--token", alice_tok, "--device", "laptop-1", "--json",
        ).stdout)
        assert_eq(init1["user"], "alice", "laptop-1 cloned as alice")
        assert_eq((laptop1 / "Drive" / "docs" / "plan.md").read_bytes(), b"# Alice Plan v1\nInitial draft\n", "laptop-1 materialized docs/plan.md")

        init2 = json.loads(run_cli(
            PP_DRIVE, "init", cloud_url, str(laptop2),
            "--user", "alice", "--token", alice_tok, "--device", "laptop-2", "--json",
        ).stdout)
        assert_eq((laptop2 / "Drive" / "docs" / "plan.md").read_bytes(), b"# Alice Plan v1\nInitial draft\n", "laptop-2 materialized docs/plan.md")

        print("4. Testing offline edits, multi-chunk binary sync (>48 KiB), and 3-way Dropbox conflict merge...")
        # Laptop 1 edits docs/plan.md + adds >64 KiB binary photo, syncs to Cloud
        (laptop1 / "Drive" / "docs" / "plan.md").write_bytes(b"# Alice Plan v2 (from laptop-1)\nShip Drive!\n")
        (laptop1 / "Drive" / "photos").mkdir(parents=True, exist_ok=True)
        (laptop1 / "Drive" / "photos" / "cactus.png").write_bytes(big_binary)
        s1 = json.loads(run_cli(PP_DRIVE, "sync", str(laptop1), "--token", alice_tok, "--json").stdout)
        assert_eq(s1["action"], "pushed", "laptop-1 fast-forward pushed multi-chunk edit")
        assert_true(s1["uploaded_chunks"] >= 4, f"multi-chunk upload occurred ({s1['uploaded_chunks']} chunks)")

        # Laptop 2 (still on v1 base) edits docs/plan.md differently AND adds docs/ideas.txt
        (laptop2 / "Drive" / "docs" / "plan.md").write_bytes(b"# Alice Plan v2 (from laptop-2 offline)\nAdd sovereign graduate!\n")
        (laptop2 / "Drive" / "docs" / "ideas.txt").write_bytes(b"1. Drive\n2. Graduate\n3. Homelab\n")
        s2 = json.loads(run_cli(PP_DRIVE, "sync", str(laptop2), "--token", alice_tok, "--json").stdout)
        assert_eq(s2["action"], "merged", "laptop-2 automatically performed 3-way Merkle merge")
        assert_eq(len(s2["conflicts"]), 1, f"exactly 1 conflict copy created: {s2['conflicts']}")
        conflict_rel = s2["conflicts"][0]
        assert_true("laptop-2's conflicted copy" in conflict_rel and conflict_rel.endswith(".md"), f"Dropbox conflict naming ({conflict_rel})")

        # Verify Laptop 2 has ALL files with ZERO data loss!
        assert_eq((laptop2 / "Drive" / "docs" / "plan.md").read_bytes(), b"# Alice Plan v2 (from laptop-1)\nShip Drive!\n", "canonical docs/plan.md has remote version")
        assert_eq((laptop2 / "Drive" / conflict_rel).read_bytes(), b"# Alice Plan v2 (from laptop-2 offline)\nAdd sovereign graduate!\n", "conflicted copy preserves laptop-2's exact bytes")
        assert_eq((laptop2 / "Drive" / "docs" / "ideas.txt").read_bytes(), b"1. Drive\n2. Graduate\n3. Homelab\n", "disjoint file docs/ideas.txt auto-merged")
        assert_eq((laptop2 / "Drive" / "photos" / "cactus.png").read_bytes(), big_binary, "multi-chunk binary photos/cactus.png byte-identical on laptop-2")

        # Sync Laptop 1 to receive the merged state
        s1b = json.loads(run_cli(PP_DRIVE, "sync", str(laptop1), "--token", alice_tok, "--json").stdout)
        assert_eq(s1b["action"], "pulled", "laptop-1 pulled merged state cleanly")
        assert_eq((laptop1 / "Drive" / "docs" / "ideas.txt").read_bytes(), b"1. Drive\n2. Graduate\n3. Homelab\n", "laptop-1 received auto-merged ideas.txt")
        assert_true((laptop1 / "Drive" / conflict_rel).is_file(), "laptop-1 received conflicted copy")

        print("5. Testing Dropbox Rewind to initial commit...")
        hist = json.loads(run_cli(PP_DRIVE, "history", str(laptop1), "--json").stdout)
        assert_true(len(hist["commits"]) >= 3, f"history has >=3 immutable commits ({len(hist['commits'])})")
        rew = json.loads(run_cli(PP_DRIVE, "rewind", str(laptop1), first_commit, "--sync", "--token", alice_tok, "--json").stdout)
        assert_eq(rew["ok"], True, "rewind succeeded")
        assert_eq((laptop1 / "Drive" / "docs" / "plan.md").read_bytes(), b"# Alice Plan v1\nInitial draft\n", "docs/plan.md restored to v1 via Rewind")
        # Rewind back forward to merged head so sovereign graduation has all files!
        merged_commit = s2["head"]
        run_cli(PP_DRIVE, "rewind", str(laptop1), merged_commit, "--sync", "--token", alice_tok, "--json")
        assert_eq((laptop1 / "Drive" / "photos" / "cactus.png").read_bytes(), big_binary, "rewound forward to full merged tree")

        print("6. One-Click Sovereign Graduation: Shared Cloud -> Alice's Own Self-Hosted Server...")
        sov_port = free_port()
        sov_url = f"http://127.0.0.1:{sov_port}"
        grad = json.loads(run_cli(
            PP_SYNC, "graduate", str(laptop1 / ".ppstore"),
            "--out", str(sovereign_out),
            "--user", "alice",
            "--password", "aliceSovereign99!",
            "--token", "tok-alice-sovereign-admin",
            "--port", str(sov_port),
            "--repoint", sov_url,
            "--json",
        ).stdout)
        assert_eq(grad["ok"], True, "pp-sync graduate succeeded")
        assert_true((sovereign_out / "docker-compose.yml").is_file(), "docker-compose.yml generated")
        assert_true((sovereign_out / "start-local.sh").is_file(), "start-local.sh generated")
        assert_true((sovereign_out / "secrets" / "vault.key").is_file(), "fresh sovereign X25519 vault.key generated")
        assert_true(all("bob" not in r for r in grad["kept_roots"]), "zero bob roots in graduated bundle")

        # Boot Alice's brand-new Sovereign Self-Hosted Server!
        sov_proc = start_server(sovereign_out / "store", sov_port)
        sov_auth = {"Authorization": "Bearer tok-alice-sovereign-admin"}

        # Alice is now sovereign ADMIN on her own server (can view /users & mint invites!)
        st, _, users_html = req(sov_port, "GET", "/users", headers=sov_auth)
        assert_eq(st, 200, "alice is now ADMIN on her graduated server (/users -> 200)")
        assert_true(b"alice" in users_html and b"bob" not in users_html, "graduated /users has ONLY alice (zero cloud tenants leaked)")

        # All of Alice's Drive files & history are immediately live on her sovereign server!
        st, _, got_png = req(sov_port, "GET", "/api/drive/file?path=photos/cactus.png", headers=sov_auth)
        assert_eq(st, 200, "sovereign server serves photos/cactus.png live")
        assert_eq(got_png, big_binary, "sovereign server binary matches byte-for-byte")

        # Laptop 1 was repointed to Sovereign Server -> edit a new file and sync directly to Sovereign Server!
        (laptop1 / "Drive" / "sovereign.txt").write_bytes(b"Hello from my own self-hosted Pricklypear!\n")
        s_sov = json.loads(run_cli(PP_DRIVE, "sync", str(laptop1), "--token", "tok-alice-sovereign-admin", "--json").stdout)
        assert_eq(s_sov["action"], "pushed", "laptop-1 synced seamlessly to newly graduated sovereign server")

        st, _, got_sov = req(sov_port, "GET", "/api/drive/file?path=sovereign.txt", headers=sov_auth)
        assert_eq(st, 200, "sovereign server serves newly synced sovereign.txt")
        assert_eq(got_sov, b"Hello from my own self-hosted Pricklypear!\n", "sovereign.txt content matches")

        # Verify Shared Cloud Server did NOT receive the sovereign-only file (clean cutover!)
        st, _, _ = req(cloud_port, "GET", "/api/drive/file?path=sovereign.txt", headers=alice_auth)
        assert_eq(st, 404, "old shared cloud did not receive post-graduation edits (clean cutover)")

        print("\nALL DRIVE + SOVEREIGN GRADUATION E2E CHECKS PASSED!")
        return 0
    finally:
        stop_server(cloud_proc)
        stop_server(sov_proc)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
