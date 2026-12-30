#!/usr/bin/env python3
"""Shared client, incremental Tuna packer, local staging + Chromium CDP harness for pp-factory."""

from __future__ import annotations

import base64
import difflib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PP_ROOT = SCRIPT_DIR.parent
REPO_ROOT = PP_ROOT.parent
TUNA_NATIVE = Path(os.environ.get("TUNA_NATIVE", str(REPO_ROOT / "tuna-native")))
TPACK_REPOS = Path(os.environ.get("TPACK_REPOS", str(REPO_ROOT / "tpack-repos")))
TCVM_BIN = Path(os.environ.get("PP_TCVM_BIN", str(TUNA_NATIVE / "bin" / "tcvm")))
CDP_REVIEW_MJS = Path(os.environ.get("PP_CDP_REVIEW", str(REPO_ROOT / "ui-review" / "cdp_review.mjs")))
CHROMIUM_BIN = os.environ.get("CHROMIUM_BIN", "/usr/bin/chromium")

SEED_DIR = TUNA_NATIVE / "seed"
LIBS_DIR = TUNA_NATIVE / "libraries"
HORSE_BUNDLES = TPACK_REPOS / "tcvm-horse" / "bundles"

# Editable pure-Tuna packages in topological build order
PACKAGE_SPECS: list[dict[str, Any]] = [
    {
        "rel_path": "packages/pp_app_inspector/pp_app_inspector.tuna",
        "pkg_name": "pkg/pp_app_inspector",
        "version": "0.1.0",
        "bundle": "pp_app_inspector.tpack",
        "deps": [LIBS_DIR / "core_std.tpack"],
    },
    {
        "rel_path": "packages/pp_cas_sync/pp_cas_sync.tuna",
        "pkg_name": "pkg/pp_cas_sync",
        "version": "0.1.0",
        "bundle": "pp_cas_sync.tpack",
        "deps": [LIBS_DIR / "core_std.tpack", LIBS_DIR / "core_bytes.tpack"],
    },
    {
        "rel_path": "packages/pp_bugs/pp_bugs.tuna",
        "pkg_name": "pkg/pp_bugs",
        "version": "0.1.0",
        "bundle": "pp_bugs.tpack",
        "deps": [LIBS_DIR / "core_std.tpack", LIBS_DIR / "core_bytes.tpack", LIBS_DIR / "core_json.tpack"],
    },
    {
        "rel_path": "packages/pp_factory/pp_factory.tuna",
        "pkg_name": "pkg/pp_factory",
        "version": "0.1.0",
        "bundle": "pp_factory.tpack",
        "deps": [
            LIBS_DIR / "core_std.tpack",
            LIBS_DIR / "core_bytes.tpack",
            LIBS_DIR / "core_json.tpack",
            HORSE_BUNDLES / "tcvm_horse_schedule.tpack",
            HORSE_BUNDLES / "tcvm_horse_thread.tpack",
            "bundle:pp_bugs.tpack",
        ],
    },
    {
        "rel_path": "packages/pp_drive/pp_drive.tuna",
        "pkg_name": "pkg/pp_drive",
        "version": "0.1.0",
        "bundle": "pp_drive.tpack",
        "deps": [LIBS_DIR / "core_std.tpack", LIBS_DIR / "core_bytes.tpack", LIBS_DIR / "core_json.tpack"],
    },
    {
        "rel_path": "packages/pp_htmx/pp_htmx.tuna",
        "pkg_name": "pkg/pp_htmx",
        "version": "0.2.0",
        "bundle": "pp_htmx.tpack",
        "deps": [LIBS_DIR / "core_std.tpack"],
    },
    {
        "rel_path": "packages/pp_os_runtime/pp_os_runtime.tuna",
        "pkg_name": "pkg/pp_os_runtime",
        "version": "0.11.0",
        "bundle": "pp_os_runtime.tpack",
        "deps": [
            LIBS_DIR / "core_std.tpack",
            LIBS_DIR / "core_bytes.tpack",
            LIBS_DIR / "core_json.tpack",
            TPACK_REPOS / "tcvm-pricklypear" / "bundles" / "tcvm_pricklypear.tpack",
            TPACK_REPOS / "tcvm-pp-onetree" / "bundles" / "tcvm_pp_onetree.tpack",
            TPACK_REPOS / "tcvm-pp-notes" / "bundles" / "tcvm_pp_notes.tpack",
            HORSE_BUNDLES / "tcvm_horse_thread.tpack",
            "bundle:tcvm_crypto_aead.tpack",
            "bundle:pp_cas_sync.tpack",
            "bundle:pp_bugs.tpack",
            "bundle:pp_factory.tpack",
            "bundle:pp_drive.tpack",
            "bundle:pp_htmx.tpack",
            "bundle:pp_docs.tpack",
        ],
    },
    {
        "rel_path": "packages/pp_os_horse_worker/pp_os_horse_worker.tuna",
        "pkg_name": "pkg/pp_os_horse_worker",
        "version": "0.11.0",
        "bundle": "pp_os_horse_worker.tpack",
        "deps": [
            LIBS_DIR / "core_std.tpack",
            LIBS_DIR / "core_json.tpack",
            TPACK_REPOS / "tcvm-pp-onetree" / "bundles" / "tcvm_pp_onetree.tpack",
            TPACK_REPOS / "tcvm-pp-notes" / "bundles" / "tcvm_pp_notes.tpack",
            HORSE_BUNDLES / "tcvm_horse_thread.tpack",
            HORSE_BUNDLES / "tcvm_horse_runner.tpack",
            "bundle:pp_bugs.tpack",
            "bundle:pp_docs.tpack",
        ],
    },
]

SPEC_BY_PATH: dict[str, dict[str, Any]] = {s["rel_path"]: s for s in PACKAGE_SPECS}
TRACKED_SOURCE_PATHS: list[str] = [s["rel_path"] for s in PACKAGE_SPECS]


def base_tpack_list(bundles_dir: Path, overrides: dict[str, Path] | None = None) -> list[Path]:
    ov = overrides or {}

    def b(name: str) -> Path:
        return ov.get(name, bundles_dir / name)

    return [
        LIBS_DIR / "core_std.tpack",
        LIBS_DIR / "core_bytes.tpack",
        LIBS_DIR / "core_crypto.tpack",
        LIBS_DIR / "core_llm.tpack",
        SEED_DIR / "compiler.tpack",
        SEED_DIR / "compiler-package.tpack",
        b("tcvm_crypto_aead.tpack"),
        b("pp_cas_sync.tpack"),
        b("pp_bugs.tpack"),
        b("pp_factory.tpack"),
        b("pp_drive.tpack"),
        b("pp_htmx.tpack"),
        b("pp_docs.tpack"),
        b("pp_plans.tpack"),
        TPACK_REPOS / "tcvm-pricklypear" / "bundles" / "tcvm_pricklypear.tpack",
        b("pp_os_runtime.tpack"),
        HORSE_BUNDLES / "core_journal.tpack",
        HORSE_BUNDLES / "core_grants.tpack",
        HORSE_BUNDLES / "tcvm_horse_prompt.tpack",
        HORSE_BUNDLES / "tcvm_horse_turn.tpack",
        HORSE_BUNDLES / "tcvm_horse_park.tpack",
        HORSE_BUNDLES / "tcvm_horse_schedule.tpack",
        HORSE_BUNDLES / "tcvm_horse_thread.tpack",
        HORSE_BUNDLES / "tcvm_horse_runner.tpack",
        b("pp_os_horse_worker.tpack"),
        b("pp_horse_worker.tpack"),
        b("pp_horse_server.tpack"),
    ]


# ============================================================================
# 1. Unified Factory Client (Remote JSON-RPC OR Local TCVM CAS Store)
# ============================================================================

class FactoryClient:
    """Talks to either a remote Pricklypear OS server (`/rpc`) or a local CAS store."""

    def __init__(
        self,
        url: str | None = None,
        token: str | None = None,
        store_dir: Path | str | None = None,
        actor: str = "pp-factory",
    ) -> None:
        self.url = url.rstrip("/") if url else ""
        self.token = token or ""
        self.store_dir = Path(store_dir) if store_dir else None
        self.actor = actor
        if not self.url and not self.store_dir:
            raise ValueError("FactoryClient requires either url or store_dir")

    def rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        if self.url:
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode("utf-8")
            headers = {"Content-Type": "application/json"}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            req = urllib.request.Request(f"{self.url}/rpc", data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    doc = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"RPC {method} HTTP {exc.code}: {raw[:300]}") from exc
            if "error" in doc and doc["error"]:
                raise RuntimeError(f"RPC {method} error: {doc['error']}")
            return doc.get("result") or {}

        # Local CAS store mode via `tcvm call`
        assert self.store_dir is not None
        if method.startswith("factory."):
            op = method.split(".", 1)[1]
            def_name = "pp_factory_cli_call"
        elif method.startswith("bugs."):
            op = method.split(".", 1)[1]
            def_name = "pp_bugs_cli_call"
        else:
            raise RuntimeError(f"Unsupported local RPC method: {method}")

        payload = json.dumps({"op": op, "actor": self.actor, "params": params})
        res = subprocess.run(
            [str(TCVM_BIN), "call", str(self.store_dir), "--authority", "data", def_name, payload],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode != 0:
            raise RuntimeError(f"tcvm call {def_name} failed: {res.stderr.strip() or res.stdout.strip()}")
        out = res.stdout.strip()
        if not out:
            raise RuntimeError(f"tcvm call {def_name} returned empty output")
        doc = json.loads(out)
        if not doc.get("ok"):
            raise RuntimeError(f"Local {method} error: {doc.get('error', doc)}")
        return doc

    def get_blob_bytes(self, blob_hash: str) -> bytes | None:
        if not re.fullmatch(r"[0-9a-f]{64}", blob_hash or ""):
            return None
        if self.url:
            headers = {}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            req = urllib.request.Request(f"{self.url}/api/bugs/blob/{blob_hash}", headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return resp.read()
            except Exception:
                return None
        return None

    def put_png_blob(self, name: str, raw_png: bytes) -> str:
        b64 = base64.b64encode(raw_png).decode("ascii")
        res = self.rpc("bugs.put_blob", {"name": name, "mime": "image/png", "data_b64": b64})
        if "hash" in res:
            return str(res["hash"])
        att = res.get("attachment") or {}
        return str(att.get("hash", ""))


# ============================================================================
# 2. Symbol-Level Tuna Navigation & Unified Diff Helpers
# ============================================================================

DEF_RE = re.compile(r"^(export\s+)?def(\s+rec)?\s+([a-zA-Z_][a-zA-Z0-9_]*)\b")


def list_tuna_defs(content: str) -> list[dict[str, Any]]:
    lines = content.splitlines()
    starts: list[tuple[int, str, bool]] = []
    for idx, line in enumerate(lines):
        m = DEF_RE.match(line)
        if m:
            starts.append((idx + 1, m.group(3), bool(m.group(1))))
    out: list[dict[str, Any]] = []
    for i, (start_ln, name, exported) in enumerate(starts):
        end_ln = (starts[i + 1][0] - 1) if (i + 1 < len(starts)) else len(lines)
        while end_ln > start_ln and lines[end_ln - 1].strip() == "":
            end_ln -= 1
        out.append({"name": name, "exported": exported, "start": start_ln, "end": end_ln})
    return out


def read_tuna_def(content: str, def_name: str) -> str | None:
    lines = content.splitlines()
    for d in list_tuna_defs(content):
        if d["name"] == def_name:
            chunk = [f"{ln}: {lines[ln - 1]}" for ln in range(d["start"], d["end"] + 1)]
            return "\n".join(chunk)
    return None


def search_tuna(content: str, query: str, max_hits: int = 40) -> list[str]:
    q = query.lower()
    hits: list[str] = []
    for idx, line in enumerate(content.splitlines(), start=1):
        if q in line.lower():
            hits.append(f"{idx}: {line}")
            if len(hits) >= max_hits:
                break
    return hits


def make_unified_diff(base_files: dict[str, str], edited_files: dict[str, str]) -> str:
    parts: list[str] = []
    for rel_path in sorted(edited_files.keys()):
        before = base_files.get(rel_path, "").splitlines(keepends=True)
        after = edited_files[rel_path].splitlines(keepends=True)
        if before == after:
            continue
        diff = difflib.unified_diff(before, after, fromfile=f"a/{rel_path}", tofile=f"b/{rel_path}", n=3)
        parts.append("".join(diff))
    return "".join(parts)


# ============================================================================
# 3. Incremental `.tpack` Repacking (Only Touched Packages + Dependents)
# ============================================================================

def _affected_specs(changed_paths: set[str]) -> list[dict[str, Any]]:
    dirty_bundles: set[str] = set()
    selected: list[dict[str, Any]] = []
    for spec in PACKAGE_SPECS:
        is_direct = spec["rel_path"] in changed_paths
        depends_on_dirty = any(
            isinstance(d, str) and d.startswith("bundle:") and d.split(":", 1)[1] in dirty_bundles
            for d in spec["deps"]
        )
        if is_direct or depends_on_dirty:
            selected.append(spec)
            dirty_bundles.add(spec["bundle"])
    return selected


def pack_changed_packages(
    edited_files: dict[str, str],
    out_bundles_dir: Path,
    base_bundles_dir: Path | None = None,
    verify: bool = True,
) -> tuple[bool, str, dict[str, Path]]:
    """Incrementally pack only the edited packages (and their dependents) into out_bundles_dir."""
    base_bdir = base_bundles_dir or (PP_ROOT / "bundles")
    out_bundles_dir.mkdir(parents=True, exist_ok=True)
    specs = _affected_specs(set(edited_files.keys()))
    if not specs:
        return True, "no packages affected", {}

    overrides: dict[str, Path] = {}
    logs: list[str] = []
    with tempfile.TemporaryDirectory(prefix="pp-pack-src-") as src_tmp:
        src_root = Path(src_tmp)
        for spec in specs:
            rel = spec["rel_path"]
            if rel in edited_files:
                src_file = src_root / rel
                src_file.parent.mkdir(parents=True, exist_ok=True)
                src_file.write_text(edited_files[rel], encoding="utf-8")
            else:
                src_file = PP_ROOT / rel
            out_tpack = out_bundles_dir / spec["bundle"]
            cmd = [
                str(TCVM_BIN),
                "pack",
                "--no-stdlib",
                "--toolchain",
                str(SEED_DIR),
            ]
            for dep in spec["deps"]:
                if isinstance(dep, str) and dep.startswith("bundle:"):
                    bname = dep.split(":", 1)[1]
                    dep_path = overrides.get(bname, base_bdir / bname)
                else:
                    dep_path = Path(dep)
                cmd.extend(["--dep", str(dep_path)])
            cmd.extend([spec["pkg_name"], spec["version"], str(src_file), str(out_tpack)])

            env = os.environ.copy()
            env["TCVM_SELFHOST_FUEL"] = "100000000000"
            p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)
            if p.returncode != 0:
                err = (p.stderr or p.stdout or "").strip()
                return False, f"pack failed for {spec['pkg_name']}:\n{err}", overrides
            if verify:
                vp = subprocess.run([str(TCVM_BIN), "verify", str(out_tpack)], capture_output=True, text=True, timeout=60)
                if vp.returncode != 0:
                    err = (vp.stderr or vp.stdout or "").strip()
                    return False, f"verify failed for {spec['pkg_name']}:\n{err}", overrides
            overrides[spec["bundle"]] = out_tpack
            logs.append(f"packed+verified {spec['pkg_name']} -> {out_tpack.name}")
    return True, "\n".join(logs), overrides


# ============================================================================
# 4. Ephemeral Local Staging Server + Local Chromium CDP Snap/Drive
# ============================================================================

def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def parse_viewport(vp_str: str) -> dict[str, Any]:
    s = (vp_str or "desktop").strip().lower()
    if s == "mobile":
        return {"width": 390, "height": 844, "mobile": True}
    if s == "tablet":
        return {"width": 834, "height": 1112, "mobile": False}
    m = re.match(r"^(\d{3,4})x(\d{3,4})$", s)
    if m:
        w, h = int(m.group(1)), int(m.group(2))
        return {"width": max(320, min(2560, w)), "height": max(480, min(2160, h)), "mobile": w <= 500}
    return {"width": 1440, "height": 900, "mobile": False}


def wait_for_health(base_url: str, timeout_s: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/api/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.15)
    return False


def stage_and_snap(
    bundle_overrides: dict[str, Path] | None,
    route: str = "/",
    viewport: str = "desktop",
    extra_steps: list[dict[str, Any]] | None = None,
    full_page: bool = False,
    base_bundles_dir: Path | None = None,
) -> dict[str, Any]:
    """Boot an ephemeral local `tcvm serve` with bundle_overrides and screenshot via local Chromium CDP."""
    if not CDP_REVIEW_MJS.is_file():
        return {"ok": False, "error": f"cdp_review.mjs not found at {CDP_REVIEW_MJS}"}
    if not Path(CHROMIUM_BIN).exists():
        return {"ok": False, "error": f"Chromium not found at {CHROMIUM_BIN}"}

    base_bdir = base_bundles_dir or (PP_ROOT / "bundles")
    tpacks = [str(p) for p in base_tpack_list(base_bdir, bundle_overrides)]
    clean_route = route if route.startswith("/") else f"/{route}"

    with tempfile.TemporaryDirectory(prefix="pp-stage-") as tmp:
        tmp_dir = Path(tmp)
        store_dir = tmp_dir / "store"
        out_dir = tmp_dir / "cdp-out"
        store_dir.mkdir()
        out_dir.mkdir()

        boot_p = subprocess.run([str(TCVM_BIN), "boot", str(store_dir), *tpacks], capture_output=True, text=True, timeout=60)
        if boot_p.returncode != 0:
            return {"ok": False, "error": f"tcvm boot failed: {boot_p.stderr or boot_p.stdout}"}

        admin_pass = "stage-" + secrets.token_hex(8)
        admin_tok = "tok-" + secrets.token_hex(12)
        seed_payload = json.dumps({"user": "admin", "password": admin_pass, "token": admin_tok})
        seed_p = subprocess.run(
            [str(TCVM_BIN), "call", str(store_dir), "--authority", "data", "pp_os_boot_admin", seed_payload],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if seed_p.returncode != 0:
            return {"ok": False, "error": f"seed admin failed: {seed_p.stderr or seed_p.stdout}"}

        port = pick_free_port()
        base_url = f"http://127.0.0.1:{port}"
        srv = subprocess.Popen(
            [str(TCVM_BIN), "serve", str(store_dir), "--authority", "data", "--port", str(port)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            if not wait_for_health(base_url, timeout_s=15.0):
                srv.terminate()
                err = srv.stderr.read() if srv.stderr else ""
                return {"ok": False, "error": f"staging server failed to start: {err[:400]}"}

            steps: list[dict[str, Any]] = [
                {"type": "goto", "url": "/login", "settle_ms": 300, "label": "open login"},
                {"type": "fill", "selector": "input[name='username'], input[name='user']", "value": "admin", "label": "fill user"},
                {"type": "fill", "selector": "input[name='password']", "value": admin_pass, "label": "fill pass"},
                {"type": "submit_form", "selector": "form", "label": "submit login"},
                {"type": "wait", "ms": 450, "label": "settle auth"},
                {"type": "goto", "url": clean_route, "settle_ms": 600, "label": f"visit {clean_route}"},
            ]
            for st in extra_steps or []:
                if isinstance(st, dict) and st.get("type"):
                    steps.append(st)
            steps.append({"type": "audit", "label": "dom audit"})
            steps.append({"type": "screenshot", "name": "snap.png", "full_page": bool(full_page), "label": "capture png"})

            script_path = tmp_dir / "drive.json"
            script_path.write_text(
                json.dumps({"app": "pricklypear-stage", "base_url": base_url, "viewport": parse_viewport(viewport), "steps": steps}),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["CHROMIUM_BIN"] = CHROMIUM_BIN
            cdp_p = subprocess.run(
                ["node", str(CDP_REVIEW_MJS), "drive", str(script_path), str(out_dir)],
                capture_output=True,
                text=True,
                env=env,
                timeout=90,
            )
            if cdp_p.returncode != 0:
                return {"ok": False, "error": f"cdp_review failed: {(cdp_p.stderr or cdp_p.stdout)[:500]}"}

            report_path = out_dir / "drive-report.json"
            report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
            png_path = out_dir / "snap.png"
            png_bytes = png_path.read_bytes() if png_path.is_file() else b""

            console_errs: list[str] = []
            net_errs: list[str] = []
            exceptions: list[str] = []
            step_errs: list[str] = []
            audit: dict[str, Any] = {}
            for s in report.get("steps", []):
                console_errs.extend(s.get("console_errors") or [])
                net_errs.extend(s.get("network_errors") or [])
                exceptions.extend(s.get("exceptions") or [])
                if not s.get("ok"):
                    step_errs.append(f"{s.get('label')}: {s.get('error')}")
                if s.get("type") == "audit" and isinstance(s.get("audit"), dict):
                    audit = s["audit"]

            return {
                "ok": True,
                "route": clean_route,
                "viewport": viewport,
                "png_bytes": png_bytes,
                "console_errors": console_errs,
                "network_errors": net_errs,
                "exceptions": exceptions,
                "step_errors": step_errs,
                "audit": audit,
            }
        finally:
            srv.terminate()
            try:
                srv.wait(timeout=5)
            except subprocess.TimeoutExpired:
                srv.kill()
                srv.wait(timeout=5)
