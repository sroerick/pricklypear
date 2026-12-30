#!/usr/bin/env python3
"""End-to-end test suite for the CAS-native Pricklypear Software Factory.

Verifies:
  1. `pkg/pp_factory` over `core/horse_schedule` (`pick_sliding_slot`, `aimd_update_one`)
     and `pkg/tcvm_horse_thread` (`erde/factory/thread/*`).
  2. In-image CAS source seeding (`factory/src/meta` + `factory/src/file/*`).
  3. Simultaneous edits on the SAME `.tuna` file by parallel Horse lanes:
     - Non-overlapping edits from identical `base_sha` 3-way rebase cleanly onto `main`!
     - Overlapping same-line conflict cleanly aborts and requeues ticket as `needs_rebase`!
  4. Mandatory review (cross-lane preference, `request_changes` bounce, human gate on `/feedback`).
  5. 429 AIMD lane backoff (`aimd_update_one`).
  6. Checkpoint bundling (`factory.record_checkpoint` -> `deployed` + refreshed `base_sha`).
  7. Local dev-box Chromium CDP `stage_and_snap` (zero Chromium in PP image!) + PNG CAS blob upload.
  8. `pp-horse-worker-run` fail-closed `verify_worker_image_integrity` stays green.
"""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PP_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from pp_factory_common import (  # noqa: E402
    CDP_REVIEW_MJS,
    CHROMIUM_BIN,
    TCVM_BIN,
    FactoryClient,
    base_tpack_list,
    pick_free_port,
    stage_and_snap,
    wait_for_health,
)


def load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def init_temp_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    # Copy minimal tracked package so incremental pack works on the temp repo too
    pkg_dir = repo_dir / "packages" / "pp_app_inspector"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PP_ROOT / "packages" / "pp_app_inspector" / "pp_app_inspector.tuna", pkg_dir / "pp_app_inspector.tuna")
    shutil.copytree(PP_ROOT / "bundles", repo_dir / "bundles")

    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo_dir), check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.email", "factory-test@pricklypear.local"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Factory Test"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-m", "initial base"], cwd=str(repo_dir), check=True, stdout=subprocess.DEVNULL)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo_dir), capture_output=True, text=True, check=True).stdout.strip()


def test_worker_speedups_and_guards() -> None:
    """Verify deferred tcvm pack, capped max_steps requeue/escalation, and non-empty request_changes review notes."""
    wmod = load_module("pp_factory_worker_mod", SCRIPT_DIR / "pp-factory-worker")

    # 1. Capped max_steps exhaustion: attempt 1/2 -> requeue open; attempt 2/2 -> escalate needs_approval
    st1, note1 = wmod.choose_max_steps_disposition({"events": []}, max_step_retries=2, model="deepseek", max_steps=28)
    assert st1 == "open" and "attempt 1/2" in note1, (st1, note1)
    st2, note2 = wmod.choose_max_steps_disposition(
        {"events": [{"note": note1}]}, max_step_retries=2, model="syn", max_steps=28
    )
    assert st2 == "needs_approval" and "attempt 2/2" in note2 and "escalated" in note2, (st2, note2)

    # 2. Reject empty or placeholder request_changes notes; accept concrete feedback & approve
    for bad in ("", "   ", "request_changes", "Request Changes", "reject", "fix it"):
        ok, err = wmod.validate_review_note("request_changes", bad)
        assert not ok and "error:" in err, f"expected rejection for {bad!r}, got {(ok, err)}"
    ok_good, clean_good = wmod.validate_review_note("request_changes", "Missing null check on railEl when collapsed.")
    assert ok_good and "Missing null check" in clean_good
    ok_app, _ = wmod.validate_review_note("approve", "Looks good")
    assert ok_app

    # 3. Deferred packing: 3 sequential patch_file calls invoke pack_changed_packages 0 times;
    #    stage_and_snap invokes it ONCE; submit_fix after clean snap invokes it 0 extra times!
    pack_calls: list[dict] = []
    rpc_calls: list[tuple[str, dict]] = []

    class FakeClient:
        def rpc(self, method: str, params: dict | None = None):
            params = params or {}
            rpc_calls.append((method, params))
            if method == "bugs.get":
                return {"item": {"id": "FB-9999", "app": "pricklypear-os", "verdict": "bug", "severity": "medium", "status": "in_progress", "route": "/feedback", "viewport": "desktop", "title": "Test", "notes": "Test", "events": [], "attachments": []}}
            if method == "factory.get_src":
                if params.get("path"):
                    return {"content": "-- line1\n-- line2\n-- line3\n"}
                return {"src": {"git_sha": "deadbeef1234", "files": [{"path": "packages/pp_app_inspector/pp_app_inspector.tuna"}]}}
            return {"ok": True}

        def get_blob_bytes(self, _h: str):
            return None

        def put_png_blob(self, _name: str, _raw: bytes) -> str:
            return "a" * 64

    orig_call_llm = wmod.call_llm
    orig_resolve = wmod.resolve_llm_config
    orig_pack = wmod.pack_changed_packages
    orig_snap = wmod.stage_and_snap
    wmod._SRC_CACHE.clear()

    turns = iter([
        ("", [
            {"id": "t1", "name": "patch_file", "args": {"path": "packages/pp_app_inspector/pp_app_inspector.tuna", "old_text": "-- line1", "new_text": "-- patch1"}},
            {"id": "t2", "name": "patch_file", "args": {"path": "packages/pp_app_inspector/pp_app_inspector.tuna", "old_text": "-- line2", "new_text": "-- patch2"}},
            {"id": "t3", "name": "patch_file", "args": {"path": "packages/pp_app_inspector/pp_app_inspector.tuna", "old_text": "-- line3", "new_text": "-- patch3"}},
        ]),
        ("", [{"id": "t4", "name": "stage_and_snap", "args": {"route": "/feedback"}}]),
        ("", [{"id": "t5", "name": "submit_fix", "args": {"summary": "Batched 3 patches cleanly"}}]),
    ])
    try:
        wmod.resolve_llm_config = lambda m, u, k: {"wire": "openai", "base_url": "http://mock", "api_key": "k", "model": m}
        wmod.call_llm = lambda cfg, sys_p, msgs, tools, max_tokens=8192: next(turns)

        def fake_pack(edited, out_dir, verify=True):
            pack_calls.append(dict(edited))
            return True, "packed ok", {}

        wmod.pack_changed_packages = fake_pack
        wmod.stage_and_snap = lambda ov, route="/", viewport="desktop", extra_steps=None, full_page=False: {
            "ok": True, "route": route, "viewport": viewport, "png_bytes": b"\x89PNG\r\n\x1a\nfake",
            "console_errors": [], "network_errors": [], "exceptions": [], "step_errors": [], "audit": {},
        }

        ok, is_429, summary = wmod.run_fixer_lane(
            FakeClient(),
            {"bug_id": "FB-9999", "model": "mock-model", "thread_id": "FB-9999"},
            "", "", max_steps=10, max_step_retries=2,
        )
        assert ok and not is_429 and "Batched 3 patches" in summary
        assert len(pack_calls) == 1, f"expected exactly 1 deferred pack call across 3 patches + snap + submit, got {len(pack_calls)}"
        assert "-- patch1" in pack_calls[0]["packages/pp_app_inspector/pp_app_inspector.tuna"]
        assert "-- patch3" in pack_calls[0]["packages/pp_app_inspector/pp_app_inspector.tuna"]

        # 4. Reviewer rejects empty request_changes note and retries until concrete note is given
        rev_turns = iter([
            ("", [{"id": "r1", "name": "record_review", "args": {"verdict": "request_changes", "note": ""}}]),
            ("", [{"id": "r2", "name": "record_review", "args": {"verdict": "request_changes", "note": "request_changes"}}]),
            ("", [{"id": "r3", "name": "record_review", "args": {"verdict": "request_changes", "note": "Collapsed rail click handler still highlights previous app."}}]),
        ])
        wmod.call_llm = lambda cfg, sys_p, msgs, tools, max_tokens=2048: next(rev_turns)
        rev_rpcs: list[dict] = []

        class FakeRevClient(FakeClient):
            def rpc(self, method: str, params: dict | None = None):
                params = params or {}
                if method == "factory.get_candidate":
                    return {"candidate": {"attempt": 1, "model": "m1", "base_sha": "abc", "summary": "s", "diff": "+x"}}
                if method == "factory.record_review":
                    rev_rpcs.append(params)
                    return {"ok": True, "next_status": "open"}
                return super().rpc(method, params)

        rok, r429, rmsg = wmod.run_reviewer_lane(
            FakeRevClient(),
            {"bug_id": "FB-9999", "model": "mock-rev", "thread_id": "FB-9999-review"},
            "", "",
        )
        assert rok and not r429 and len(rev_rpcs) == 1
        assert "Collapsed rail click handler" in rev_rpcs[0]["note"]

        # 5. propose_design tool posts concrete options and pauses ticket at needs_approval
        design_rpcs: list[tuple[str, dict]] = []

        class FakeDesignClient(FakeClient):
            def rpc(self, method: str, params: dict | None = None):
                params = params or {}
                design_rpcs.append((method, params))
                return super().rpc(method, params)

        design_turns = iter([
            ("", [{
                "id": "d1",
                "name": "propose_design",
                "args": {
                    "summary": "Minimize vs width-cycle button behavior",
                    "options": [
                        {"label": "Option A", "description": "Single button with deferred collapse"},
                        {"label": "Option B", "description": "Separate Minimize button + hover-deferred size cycle"},
                    ],
                    "recommendation": "Option B preserves prevWidth restore cleanly.",
                },
            }]),
        ])
        wmod.call_llm = lambda cfg, sys_p, msgs, tools, max_tokens=8192: next(design_turns)
        dok, d429, dsum = wmod.run_fixer_lane(
            FakeDesignClient(),
            {"bug_id": "FB-9999", "model": "mock-designer", "thread_id": "FB-9999"},
            "", "", max_steps=6, max_step_retries=2,
        )
        assert dok and not d429 and "design proposal:" in dsum
        comment_calls = [p for m, p in design_rpcs if m == "bugs.comment"]
        status_calls = [p for m, p in design_rpcs if m == "bugs.status"]
        assert len(comment_calls) == 1 and "Option B" in comment_calls[0]["note"]
        assert len(status_calls) == 1 and status_calls[0]["status"] == "needs_approval"
    finally:
        wmod.call_llm = orig_call_llm
        wmod.resolve_llm_config = orig_resolve
        wmod.pack_changed_packages = orig_pack
        wmod.stage_and_snap = orig_snap

    print("PASS 0: worker deferred tcvm pack, capped max_steps escalation, and non-empty request_changes guard verified")


def run_all_tests() -> None:
    test_worker_speedups_and_guards()
    rel_mod = load_module("pp_factory_release_mod", SCRIPT_DIR / "pp-factory-release")

    with tempfile.TemporaryDirectory(prefix="pp-factory-e2e-") as tmp:
        tmp_dir = Path(tmp)
        store_dir = tmp_dir / "store"
        repo_dir = tmp_dir / "repo"
        store_dir.mkdir()

        # 1. Boot live Pricklypear OS image with pp_factory.tpack
        tpacks = [str(p) for p in base_tpack_list(PP_ROOT / "bundles")]
        subprocess.run([str(TCVM_BIN), "boot", str(store_dir), *tpacks], check=True, stdout=subprocess.DEVNULL)

        # Verify pure-Tuna worker image integrity stays 100% green with pp_factory.tpack in system/main
        vi_env = dict(os.environ)
        vi_env["PP_STORE_DIR"] = str(store_dir)
        vi_out = subprocess.check_output(
            [str(PP_ROOT / "deploy" / "pp-horse-worker-run"), "--verify-integrity"],
            env=vi_env, text=True,
        )
        pkgs = json.loads(vi_out).get("packages") or {}
        assert "pkg/pp_factory" in pkgs, f"pkg/pp_factory missing from system/main: {sorted(pkgs.keys())}"
        print("PASS 1: booted image with pkg/pp_factory & pure-Tuna verify-integrity passed")

        admin_pass = "fact-" + secrets.token_hex(8)
        admin_tok = "tok-" + secrets.token_hex(16)
        subprocess.run(
            [str(TCVM_BIN), "call", str(store_dir), "--authority", "data", "pp_os_boot_admin",
             json.dumps({"user": "admin", "password": admin_pass, "token": admin_tok})],
            check=True, stdout=subprocess.DEVNULL,
        )

        port = pick_free_port()
        base_url = f"http://127.0.0.1:{port}"
        srv = subprocess.Popen(
            [str(TCVM_BIN), "serve", str(store_dir), "--authority", "data", "--port", str(port)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        try:
            assert wait_for_health(base_url, timeout_s=15.0), "server failed to start"
            client = FactoryClient(url=base_url, token=admin_tok, actor="admin")

            # 2. Seed temp Git repo into CAS factory/src/*
            base_sha = init_temp_git_repo(repo_dir)
            rel_mod.cmd_seed_src(client, repo_dir=repo_dir)
            src_meta = client.rpc("factory.get_src", {})["src"]
            assert src_meta["git_sha"] == base_sha
            src_path = "packages/pp_app_inspector/pp_app_inspector.tuna"
            orig_src = client.rpc("factory.get_src", {"path": src_path})["content"]
            assert "pp_app_inspector" in orig_src
            print(f"PASS 2: seeded CAS source tree at {base_sha[:12]}")

            # 3. Configure 2 Horse lanes: auto-approve ONLY for admin/roerick; external reporters hold at needs_approval!
            lcfg = client.rpc("factory.lanes_config", {
                "max_par": 3,
                "require_human_approval": False,
                "auto_approve_reporters": ["admin", "roerick"],
                "max_attempts": 2,
                "lanes": [
                    {"model": "lane-alpha", "max_cap": 2},
                    {"model": "lane-beta", "max_cap": 2},
                ],
            })["lanes"]
            assert len(lcfg["lanes"]) == 2
            assert lcfg["require_human_approval"] is False
            assert lcfg["auto_approve_reporters"] == ["admin", "roerick"]

            # File 3 bugs simultaneously: b1 & b2 by admin (auto-approve!), plus test an external reporter ticket (b4) holding at needs_approval
            b1 = client.rpc("bugs.submit", {"app": "pricklypear-os", "title": "Fix top comment", "notes": "add header note", "verdict": "bug", "route": "/feedback"})["item"]["id"]
            b2 = client.rpc("bugs.submit", {"app": "pricklypear-os", "title": "Fix bottom helper", "notes": "add footer note", "verdict": "bug", "route": "/feedback"})["item"]["id"]
            b3 = client.rpc("bugs.submit", {"app": "pricklypear-os", "title": "Conflicting top comment", "notes": "edits same top line as FB-0001", "verdict": "bug", "route": "/feedback"})["item"]["id"]

            # Schedule 2 parallel Horse lanes -> cold 1-slot warmup must spread across lane-alpha & lane-beta!
            j1 = client.rpc("factory.schedule_next", {})
            j2 = client.rpc("factory.schedule_next", {})
            assert j1["status"] == "claimed" and j2["status"] == "claimed"
            assert j1["bug_id"] == b1 and j2["bug_id"] == b2
            assert j1["model"] != j2["model"], f"expected spread across lanes, got {j1['model']} and {j2['model']}"

            # Append real Horse thread trace
            client.rpc("factory.trace", {"thread_id": j1["thread_id"], "kind": "tool", "label": "fix:patch_file", "detail": "edited header"})
            th1 = client.rpc("factory.thread", {"thread_id": j1["thread_id"]})["thread"]
            assert len(th1["trace"]) == 1 and th1["status"] == "running"
            print(f"PASS 3: Horse pick_sliding_slot spread concurrent jobs ({j1['bug_id']}->{j1['model']}, {j2['bug_id']}->{j2['model']})")

            # 4. Submit 2 simultaneous non-overlapping edits on the SAME file from the SAME base_sha
            lines = orig_src.splitlines()
            edit1_src = "\n".join(["-- FB-0001 header fix", *lines]) + "\n"
            edit2_src = "\n".join([*lines, "", "-- FB-0002 footer helper comment"]) + "\n"
            edit3_conflict_src = "\n".join(["-- FB-0003 conflicting header edit", *lines]) + "\n"

            client.rpc("factory.put_candidate", {
                "bug_id": b1, "base_sha": base_sha, "model": j1["model"],
                "summary": "Add FB-0001 header comment",
                "diff": "--- a\n+++ b\n+@@ -1 +1,2 @@\n+-- FB-0001 header fix",
                "files": [{"path": src_path, "content_b64": base64.b64encode(edit1_src.encode()).decode()}],
            })
            client.rpc("factory.release_slot", {"job_id": j1["job_id"], "model": j1["model"], "ok": True, "rate_limited": False, "reply": "submitted"})

            client.rpc("factory.put_candidate", {
                "bug_id": b2, "base_sha": base_sha, "model": j2["model"],
                "summary": "Add FB-0002 footer comment",
                "diff": "--- a\n+++ b\n+@@ footer @@\n+-- FB-0002 footer helper comment",
                "files": [{"path": src_path, "content_b64": base64.b64encode(edit2_src.encode()).decode()}],
            })
            # Test 429 AIMD backoff on release of j2's sibling slot (actually simulate ok=True for j2, 429 on j3 later)
            client.rpc("factory.release_slot", {"job_id": j2["job_id"], "model": j2["model"], "ok": True, "rate_limited": False, "reply": "submitted"})

            # 5. Mandatory review scheduling: must prioritize `in_review` AND prefer alternate model lane!
            r1 = client.rpc("factory.schedule_next", {})
            assert r1["status"] == "claimed" and r1["role"] == "review" and r1["bug_id"] == b1
            assert r1["model"] != j1["model"], f"expected cross-lane review: fixer={j1['model']} reviewer={r1['model']}"

            # Test request_changes bounce -> open -> re-fix -> approve -> needs_approval!
            rev_rej = client.rpc("factory.record_review", {"bug_id": b1, "verdict": "request_changes", "note": "Please refine note", "model": r1["model"]})
            assert rev_rej["next_status"] == "open"
            client.rpc("factory.release_slot", {"job_id": r1["job_id"], "model": r1["model"], "ok": True, "rate_limited": False, "reply": "requested changes"})

            # Review b2 (filed by admin, in auto_approve_reporters!) -> auto-approved straight to `approved`!
            r2 = client.rpc("factory.schedule_next", {})
            assert r2["role"] == "review" and r2["bug_id"] == b2
            rev2 = client.rpc("factory.record_review", {"bug_id": b2, "verdict": "approve", "note": "Clean footer fix", "model": r2["model"]})
            assert rev2["next_status"] == "approved", f"expected auto-approve for admin ticket, got {rev2['next_status']}"
            client.rpc("factory.release_slot", {"job_id": r2["job_id"], "model": r2["model"], "ok": True, "rate_limited": False, "reply": "approved"})

            # Now restrict auto_approve_reporters to ["roerick"] only -> admin-filed b1 MUST hold at needs_approval!
            client.rpc("factory.lanes_config", {"auto_approve_reporters": ["roerick"]})

            # Re-claim b1 (attempt 2), resubmit, and pass review -> held at needs_approval because reporter="admin" != "roerick"!
            j1b = client.rpc("factory.schedule_next", {})
            assert j1b["role"] == "fix" and j1b["bug_id"] == b1
            client.rpc("factory.put_candidate", {
                "bug_id": b1, "base_sha": base_sha, "model": j1b["model"],
                "summary": "Refined FB-0001 header comment",
                "diff": "+-- FB-0001 header fix",
                "files": [{"path": src_path, "content_b64": base64.b64encode(edit1_src.encode()).decode()}],
            })
            client.rpc("factory.release_slot", {"job_id": j1b["job_id"], "model": j1b["model"], "ok": True, "rate_limited": False, "reply": "resubmitted"})

            r1b = client.rpc("factory.schedule_next", {})
            assert r1b["role"] == "review" and r1b["bug_id"] == b1
            rev1b = client.rpc("factory.record_review", {"bug_id": b1, "verdict": "approve", "note": "Looks great now", "model": r1b["model"]})
            assert rev1b["next_status"] == "needs_approval", f"expected non-owner reporter to hold at needs_approval, got {rev1b['next_status']}"
            client.rpc("factory.release_slot", {"job_id": r1b["job_id"], "model": r1b["model"], "ok": True, "rate_limited": False, "reply": "held for human"})

            # Claim b3 (conflicting edit), test 429 AIMD backoff!
            j3 = client.rpc("factory.schedule_next", {})
            assert j3["role"] == "fix" and j3["bug_id"] == b3
            rel_429 = client.rpc("factory.release_slot", {"job_id": j3["job_id"], "model": j3["model"], "ok": False, "rate_limited": True, "reply": "HTTP 429"})["lanes"]
            hit_lane = [x for x in rel_429["lanes"] if x["model"] == j3["model"]][0]
            assert hit_lane["cooldown"] == 2 and hit_lane["rate_limited"] == 1 and hit_lane["cur_cap"] == 1
            # Put conflicting candidate for b3 and human-approve b1 + b3 (b2 is already auto-approved!)
            client.rpc("factory.put_candidate", {
                "bug_id": b3, "base_sha": base_sha, "model": j3["model"],
                "summary": "Conflicting header edit",
                "diff": "+-- FB-0003 conflicting header edit",
                "files": [{"path": src_path, "content_b64": base64.b64encode(edit3_conflict_src.encode()).decode()}],
            })
            print("PASS 4: per-reporter auto-approve, cross-lane review, request_changes bounce, and 429 AIMD backoff verified")

            # Verify /feedback HTML renders Factory bar + candidate UI + Approve button for held b1!
            req_fb = urllib.request.Request(f"{base_url}/feedback", headers={"Authorization": f"Bearer {admin_tok}"})
            fb_html = urllib.request.urlopen(req_fb, timeout=10).read().decode("utf-8")
            assert "Factory Candidate #2" in fb_html and "Approve &amp; Queue Merge" in fb_html and "Horse lanes: 2" in fb_html

            for bid in (b1, b3):
                client.rpc("factory.human_decision", {"bug_id": bid, "decision": "approve", "note": "Ship it"})
            print("PASS 5: /feedback UI shows Factory bar + candidate diffs + human approval gate")

            # 6. Serialized Merger (`land-once`) on simultaneous edits!
            #    b1 lands cleanly, b2 (non-overlapping on SAME file from SAME base_sha) 3-way rebases cleanly,
            #    b3 (same-line conflict with b1 from SAME base_sha) cleanly aborts and becomes `needs_rebase`!
            landed = rel_mod.cmd_land_once(client, repo_dir=repo_dir, target_branch="main", verify_pack=True)
            landed_ids = [x[0] for x in landed]
            assert landed_ids == [b1, b2], f"expected [{b1}, {b2}] to land cleanly, got {landed_ids}"

            merged_disk = (repo_dir / src_path).read_text(encoding="utf-8")
            assert "-- FB-0001 header fix" in merged_disk and "-- FB-0002 footer helper comment" in merged_disk
            assert "-- FB-0003 conflicting header edit" not in merged_disk

            t3 = client.rpc("bugs.get", {"id": b3})["item"]
            assert t3["status"] == "needs_rebase", f"expected {b3} to be needs_rebase, got {t3['status']}"
            print("PASS 6: simultaneous same-file edits 3-way rebased cleanly, real conflict bounced to needs_rebase")

            # 7. Checkpoint bundling (skip full repo rebuild since temp repo is minimal)
            cp_res = rel_mod.cmd_checkpoint(client, repo_dir=repo_dir, min_fixes=2, skip_build=True, do_tag=True)
            assert cp_res is not None and cp_res["checkpoint"]["tag"] == "v0.1.0"
            t1_after = client.rpc("bugs.get", {"id": b1})["item"]
            t2_after = client.rpc("bugs.get", {"id": b2})["item"]
            assert t1_after["status"] == "deployed" and t2_after["status"] == "deployed"
            new_meta = client.rpc("factory.get_src", {})["src"]
            assert new_meta["git_sha"] != base_sha
            print("PASS 7: checkpoint bundled 2 fixes -> deployed & refreshed CAS base_sha")

            # 8. REPL stdlib/image bindings + /static/filmstrip.css + admin patch stage/promote/clear + pull-live splicer
            orig_fs_js = urllib.request.urlopen(f"{base_url}/static/filmstrip.js", timeout=10).read().decode("utf-8")
            orig_fs_css = urllib.request.urlopen(f"{base_url}/static/filmstrip.css", timeout=10).read().decode("utf-8")
            assert ".fs-pane" in orig_fs_css and "<style>" not in orig_fs_css, "filmstrip.css should be raw CSS"

            # 8a. REPL eval uses core/std (`bytes_join`) + pure pp_os helper (`pp_os_html_esc`) with ZERO shims
            ev_res = client.rpc("tuna.eval", {"expr": 'bytes_join "|" [pp_os_html_esc "<b>a</b>"; bytes_trim "  hi  "]'})
            assert ev_res["value"] == "&lt;b&gt;a&lt;/b&gt;|hi", f"unexpected eval result: {ev_res}"

            # 8b. Admin stage patch (`live.stage`) compiles with `import` + `bytes_join` + no `export` and does NOT pollute `live/admin`
            live_before = client.rpc("live.list", {})["defs"]
            css_patch_src = (
                'import "core/std" [bytes_join]\n\n'
                'def pp_os_filmstrip_showcase_css =\n'
                '  bytes_join "\\n" [\n'
                '    "/* live-css-patch-ok */";\n'
                '    ".fs-pane{border-color:#7ee787}"\n'
                '  ]'
            )
            st_res = client.rpc("live.stage", {"src": css_patch_src, "preview": False, "note": "green pane border test"})
            assert st_res["ok"] is True and st_res["defs"][0]["def"] == "pp_os_filmstrip_showcase_css"
            assert st_res["defs"][0]["status"] == "staged" and st_res["defs"][0]["preview_applied"] is False

            # `live/admin` must remain completely unpolluted
            live_after = client.rpc("live.list", {})["defs"]
            assert [d["def"] for d in live_after] == [d["def"] for d in live_before], f"live/admin polluted: {live_after}"

            # Because preview=False, /static/filmstrip.css is still untouched before promote
            assert urllib.request.urlopen(f"{base_url}/static/filmstrip.css", timeout=10).read().decode("utf-8") == orig_fs_css

            # Explicit admin `live.promote` activates the override (still never mutating system/main directly)
            pr_res = client.rpc("live.promote", {"def": "pp_os_filmstrip_showcase_css", "note": "approved for pull-live"})
            assert pr_res["ok"] is True and pr_res["status"] == "promoted" and pr_res["override_applied"] is True
            with urllib.request.urlopen(f"{base_url}/static/filmstrip.css", timeout=10) as fr_css:
                overridden_css = fr_css.read().decode("utf-8")
                assert "live-css-patch-ok" in overridden_css and ".fs-pane{border-color:#7ee787}" in overridden_css
                assert fr_css.headers.get("X-PP-Live-Override") == "1"

            patches = client.rpc("live.patches", {})["patches"]
            p_css = next(p for p in patches if p["def"] == "pp_os_filmstrip_showcase_css")
            assert p_css["status"] == "promoted" and p_css["override_active"] is True

            # Raw /api/live/patch/<def> returns exact unescaped source + status header
            preq = urllib.request.Request(f"{base_url}/api/live/patch/pp_os_filmstrip_showcase_css", headers={"Authorization": f"Bearer {admin_tok}"})
            with urllib.request.urlopen(preq, timeout=10) as pr:
                assert pr.read().decode("utf-8") == css_patch_src
                assert pr.headers.get("X-PP-Patch-Status") == "promoted"
                assert len(pr.headers.get("X-PP-CAS-Hash", "")) == 64

            # 8c. `pp-factory-release pull-live` clones, strips `import`, preserves target's `export` modifier, splices cleanly, and clears
            dummy_tuna = Path(tmp) / "dummy_runtime.tuna"
            dummy_tuna.write_text(
                'def keep_top = "top"\n\n'
                'export def pp_os_filmstrip_showcase_css =\n'
                '  "old css"\n\n'
                'def keep_bottom = "bottom"\n',
                encoding="utf-8",
            )
            pull_res = rel_mod.cmd_pull_live(
                client,
                def_name="pp_os_filmstrip_showcase_css",
                target_file=str(dummy_tuna),
                repo_dir=repo_dir,
                source="patch",
                clear=True,
                verify=False,
            )
            assert pull_res["ok"] is True and pull_res["changed"] is True and pull_res["cleared"] == "pp_os_filmstrip_showcase_css"
            spliced = dummy_tuna.read_text(encoding="utf-8")
            assert "import " not in spliced
            assert 'export def pp_os_filmstrip_showcase_css =\n  bytes_join' in spliced
            assert 'def keep_top = "top"' in spliced and 'def keep_bottom = "bottom"' in spliced

            # Clearing patch restored original /static/filmstrip.css and removed patch from index
            with urllib.request.urlopen(f"{base_url}/static/filmstrip.css", timeout=10) as fr_css2:
                assert fr_css2.read().decode("utf-8") == orig_fs_css and fr_css2.headers.get("X-PP-Live-Override") is None
            assert client.rpc("live.patches", {})["patches"] == []

            # 8d. Legacy /api/compile + /api/live/src/<user>/<def> + /static/filmstrip.js override still works with `bytes_join`
            repl_override_src = 'export def pp_os_filmstrip_showcase_js =\n  bytes_join "\\n" ["/* live-repl-override-ok */"; "console.log(1);"]'
            creq = urllib.request.Request(
                f"{base_url}/api/compile",
                data=json.dumps({"src": repl_override_src}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {admin_tok}"},
                method="POST",
            )
            cres = json.loads(urllib.request.urlopen(creq, timeout=20).read().decode("utf-8"))
            assert cres["ok"] is True

            sreq = urllib.request.Request(f"{base_url}/api/live/src/admin/pp_os_filmstrip_showcase_js", headers={"Authorization": f"Bearer {admin_tok}"})
            with urllib.request.urlopen(sreq, timeout=10) as sr:
                assert sr.read().decode("utf-8") == repl_override_src
                assert len(sr.headers.get("X-PP-CAS-Hash", "")) == 64

            with urllib.request.urlopen(f"{base_url}/static/filmstrip.js", timeout=10) as fr:
                overridden_js = fr.read().decode("utf-8")
                assert "live-repl-override-ok" in overridden_js and fr.headers.get("X-PP-Live-Override") == "1"

            ovs = client.rpc("live.overrides", {})
            assert "filmstrip.js" in ovs["active"] and "filmstrip.css" in ovs["supported"], ovs
            clr = client.rpc("live.clear_override", {"asset": "filmstrip.js"})
            assert clr["cleared"] == "filmstrip.js"
            with urllib.request.urlopen(f"{base_url}/static/filmstrip.js", timeout=10) as fr2:
                assert fr2.read().decode("utf-8") == orig_fs_js and fr2.headers.get("X-PP-Live-Override") is None
            print("PASS 8: REPL stdlib/image bindings + filmstrip.css static override + stage/promote/clear + pull-live splicer verified")

            # 9. Local dev-box Chromium CDP staging & screenshot -> CAS blob upload
            if CDP_REVIEW_MJS.is_file() and Path(CHROMIUM_BIN).exists():
                snap = stage_and_snap(None, route="/feedback", viewport="desktop")
                assert snap["ok"], f"stage_and_snap failed: {snap}"
                assert len(snap["png_bytes"]) > 1000, "empty PNG captured"
                assert not snap["console_errors"], f"console errors: {snap['console_errors']}"
                assert not snap["network_errors"], f"network errors: {snap['network_errors']}"
                blob_h = client.put_png_blob("feedback-stage.png", snap["png_bytes"])
                assert len(blob_h) == 64
                print(f"PASS 8: local Chromium CDP staged & snapped /feedback ({len(snap['png_bytes'])}B PNG -> CAS {blob_h[:12]})")
            else:
                print("SKIP 8: Chromium or cdp_review.mjs not present")
        finally:
            srv.terminate()
            try:
                srv.wait(timeout=5)
            except subprocess.TimeoutExpired:
                srv.kill()
                srv.wait(timeout=5)

    print("\nALL FACTORY E2E TESTS PASSED!")


if __name__ == "__main__":
    run_all_tests()
