#!/usr/bin/env python3
"""Idempotently seed realistic demo content for the Batch 1 Pricklypear Showcase apps.

Only seeds each app if its data directory / store is not yet initialized, so user edits
and live testing persist across service restarts and upgrades.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path

SUITE_DIR = Path("/var/lib/pricklypear/suite")
BIN_DIR = Path("/opt/pricklypear-os/suite/bin")


def write_chord_wav(path: Path, freqs: tuple[float, ...], duration_s: float = 4.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 22050
    n = int(sr * duration_s)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        amp = 9000.0 / max(1, len(freqs))
        for i in range(n):
            t = i / sr
            env = min(1.0, t / 0.15) * min(1.0, (duration_s - t) / 0.35)
            val = sum(math.sin(2.0 * math.pi * f * t) for f in freqs)
            sample = max(-32767, min(32767, int(amp * env * val)))
            frames.extend(struct.pack("<h", sample))
        wf.writeframes(bytes(frames))


def seed_music() -> None:
    music_dir = SUITE_DIR / "music-lib"
    marker = music_dir / ".seeded"
    if marker.exists():
        print("[seed] music-lib already seeded")
        return
    print("[seed] generating sample WAV tracks for Tuna Music...")
    write_chord_wav(music_dir / "Tree Calculus Trio" / "Prickly Sessions" / "01 - Desert Bloom.wav", (261.63, 329.63, 392.00, 493.88), 6.0)
    write_chord_wav(music_dir / "Tree Calculus Trio" / "Prickly Sessions" / "02 - Combinator Blues.wav", (220.00, 261.63, 329.63, 392.00), 6.0)
    write_chord_wav(music_dir / "Tuna Town Ensemble" / "Night Shift" / "01 - Signal Path.wav", (293.66, 349.23, 440.00, 523.25), 6.0)
    write_chord_wav(music_dir / "Tuna Town Ensemble" / "Night Shift" / "02 - Root Hash Waltz.wav", (196.00, 246.94, 293.66, 392.00), 6.0)
    marker.write_text("seeded\n", encoding="utf-8")


def wait_http(url: str, timeout: float = 15.0) -> bool:
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status < 500:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


def seed_mail() -> None:
    marker = SUITE_DIR / ".mail-seeded"
    if marker.exists():
        print("[seed] mail.store already seeded")
        return
    if not wait_http("http://127.0.0.1:18083/api/health", timeout=15.0):
        print("[seed] tuna-maild not reachable on :18083; skipping mail seed")
        return
    print("[seed] delivering 4 sample emails into Tuna Mail INBOX via /send...")
    messages = [
        (
            "horse@pricklypear.rocks",
            "Welcome to Pricklypear Mail (Batch 1 Showcase)",
            "Welcome to Tuna Clay Webmail running natively on Tree Calculus!\n\n"
            "Things to try during your Filmstrip review:\n"
            "- Click through these seeded messages in INBOX\n"
            "- Open Compose and send a test reply to admin@pricklypear.rocks\n"
            "- Switch folders and check how readable the layout feels\n"
            "- Drop any notes right in the Filmstrip Feedback pane on the right.",
        ),
        (
            "finance@pricklypear.rocks",
            "Q4 Operating Budget Snapshot Ready",
            "Your December envelope balances are reconciled to $0.00 trial balance variance.\n"
            "Switch to Tab 4 (Finance) in Filmstrip to test recording a split expense or moving funds between envelopes.",
        ),
        (
            "forge@pricklypear.rocks",
            "[tuna-town] Review requested: Add showcase banner helper",
            "Branch feat/showcase-banner is ready for review in tuna-town.\n"
            "Switch to Tab 2 (Forge) in Filmstrip to inspect src/main.tuna, view commit diffs, and test Pull Requests.",
        ),
        (
            "studio@pricklypear.rocks",
            "Motion Decks 60fps Stage Notes",
            "Tip: In Tab 1 (Office), open Markdown + Motion Decks and click Present Fullscreen.\n"
            "Use Left/Right arrows or Space to step through live 60fps Canvas & SVG motion slides.",
        ),
    ]
    for sender, subj, body in messages:
        form = urllib.parse.urlencode({
            "from": sender,
            "to": "admin@pricklypear.rocks",
            "subject": subj,
            "body": body,
        }).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:18083/send",
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                _ = r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (302, 303):
                raise
    marker.write_text("seeded\n", encoding="utf-8")


def seed_git() -> None:
    git_store = SUITE_DIR / "git.store"
    marker = SUITE_DIR / ".git-seeded"
    if marker.exists():
        print("[seed] git.store already seeded")
        return
    tuna_git = BIN_DIR / "tuna-git"
    if not tuna_git.exists():
        print("[seed] tuna-git missing; skipping git seed")
        return
    print("[seed] importing sample tuna-town repository into Tuna Git CAS store...")
    tmp = Path(tempfile.mkdtemp(prefix="pp-git-seed-"))
    try:
        repo = tmp / "tuna-town"
        repo.mkdir()
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Pricklypear Maintainer",
            "GIT_AUTHOR_EMAIL": "admin@pricklypear.rocks",
            "GIT_COMMITTER_NAME": "Pricklypear Maintainer",
            "GIT_COMMITTER_EMAIL": "admin@pricklypear.rocks",
        }
        subprocess.run(["git", "init", "-b", "main"], cwd=repo, env=git_env, check=True, stdout=subprocess.PIPE)
        (repo / "README.md").write_text(
            "# Tuna Town Sample Repo\n\nPure Tree Calculus packages & services running on Pricklypear OS.\n\n## Highlights\n- Content-addressed Git objects in CAS\n- Interactive Clay tree/blob/diff viewer\n- Server-side 3-way Pull Request merge\n",
            encoding="utf-8",
        )
        (repo / "src").mkdir()
        (repo / "src" / "main.tuna").write_text(
            'export def greet name = "Hello from Tuna Town, " ++ name ++ "!"\n',
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=repo, env=git_env, check=True)
        subprocess.run(["git", "commit", "-m", "Initial commit: README and greeting helper"], cwd=repo, env=git_env, check=True, stdout=subprocess.PIPE)

        (repo / "docs").mkdir()
        (repo / "docs" / "architecture.md").write_text(
            "# Architecture\n\n1. Zero-dependency static Linux x86-64 binaries\n2. Single CAS store per app\n3. Filmstrip multi-pane showcase + Feedback drawer\n",
            encoding="utf-8",
        )
        (repo / "src" / "main.tuna").write_text(
            'export def greet name = "Welcome to Pricklypear, " ++ name ++ "!"\n\nexport def version _ = "0.7.0"\n',
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=repo, env=git_env, check=True)
        subprocess.run(["git", "commit", "-m", "Add architecture doc and version 0.7.0 helper"], cwd=repo, env=git_env, check=True, stdout=subprocess.PIPE)

        # Create a feature branch so PR creation/merge is ready to play with
        subprocess.run(["git", "checkout", "-b", "feat/showcase-banner"], cwd=repo, env=git_env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        (repo / "src" / "banner.tuna").write_text(
            'export def banner _ = "Pricklypear OS Batch 1 — GUI Maxxing Live!"\n',
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=repo, env=git_env, check=True)
        subprocess.run(["git", "commit", "-m", "Add showcase banner helper on feature branch"], cwd=repo, env=git_env, check=True, stdout=subprocess.PIPE)
        subprocess.run(["git", "checkout", "main"], cwd=repo, env=git_env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        git_store.mkdir(parents=True, exist_ok=True)
        # Import using `tuna-git --store ... import` or quick ephemeral serve? Check CLI via import-repo
        res = subprocess.run(
            [str(tuna_git), "--store", str(git_store), "import", str(repo), "--name", "tuna-town"],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            # Fallback: start ephemeral serve --import on a free port, wait for /health, then stop
            import socket
            import time
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                p = int(s.getsockname()[1])
            proc = subprocess.Popen(
                [str(tuna_git), "--store", str(git_store), "serve", "--host", "127.0.0.1", "--port", str(p), "--import", str(repo), "--name", "tuna-town"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                for _ in range(100):
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{p}/health", timeout=2) as r:
                            if r.status == 200:
                                break
                    except Exception:
                        time.sleep(0.1)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        marker.write_text("seeded\n", encoding="utf-8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def seed_live_finance(admin_token: str) -> None:
    if not admin_token:
        return
    marker = SUITE_DIR / ".finance-seeded"
    if marker.exists():
        print("[seed] finance already seeded")
        return
    print("[seed] bootstrapping sample Finance accounts & envelopes for admin...")
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:18080/finance/bootstrap",
            data=b"",
            headers={"Authorization": f"Bearer {admin_token}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            _ = r.read()
        marker.write_text("seeded\n", encoding="utf-8")
    except Exception as e:
        print(f"[seed] finance bootstrap skipped ({e})")


def _bencode(v) -> bytes:
    if isinstance(v, int):
        return b"i" + str(v).encode("ascii") + b"e"
    if isinstance(v, bytes):
        return str(len(v)).encode("ascii") + b":" + v
    if isinstance(v, str):
        b = v.encode("utf-8")
        return str(len(b)).encode("ascii") + b":" + b
    if isinstance(v, list):
        return b"l" + b"".join(_bencode(x) for x in v) + b"e"
    if isinstance(v, dict):
        items = sorted(
            ((k.encode("utf-8") if isinstance(k, str) else k, val) for k, val in v.items()),
            key=lambda kv: kv[0],
        )
        return b"d" + b"".join(_bencode(k) + _bencode(val) for k, val in items) + b"e"
    raise TypeError(type(v))


def _make_v1_torrent(name: str, data: bytes, announce: str, piece_length: int = 16384) -> bytes:
    pieces = b"".join(
        hashlib.sha1(data[i : i + piece_length]).digest()
        for i in range(0, len(data), piece_length)
    )
    info = {
        b"length": len(data),
        b"name": name.encode("utf-8"),
        b"piece length": piece_length,
        b"pieces": pieces,
    }
    return _bencode({
        b"announce": announce.encode("utf-8"),
        b"comment": b"Pricklypear OS Batch 1 Showcase Fixture",
        b"created by": b"tuna-bt / Pricklypear OS",
        b"info": info,
    })


def seed_bt() -> None:
    dl_dir = SUITE_DIR / "bt-downloads"
    seed_dir = SUITE_DIR / "bt-seed-data"
    tor_dir = SUITE_DIR / "bt-torrents"
    marker = tor_dir / ".seeded-v2"
    if marker.exists():
        print("[seed] bt-torrents already seeded (v2)")
        return
    print("[seed] generating sample .torrent files and verified seed payloads for Tuna BT...")
    dl_dir.mkdir(parents=True, exist_ok=True)
    seed_dir.mkdir(parents=True, exist_ok=True)
    tor_dir.mkdir(parents=True, exist_ok=True)

    # Clear legacy v1 pre-populated downloads so live downloads transfer fresh files into bt-downloads
    for old_name in ("pricklypear-sample-pack.txt", "tuna-town-snapshot.bin"):
        (dl_dir / old_name).unlink(missing_ok=True)

    tracker_url = "http://127.0.0.1:16969/announce"

    sample1 = (b"Pricklypear OS Tree Calculus Sample Pack\n" * 1600)
    (seed_dir / "pricklypear-sample-pack.txt").write_bytes(sample1)
    (tor_dir / "pricklypear-sample-pack.torrent").write_bytes(
        _make_v1_torrent("pricklypear-sample-pack.txt", sample1, tracker_url)
    )

    sample2 = bytes(((i * 73 + (i >> 5)) & 0xFF) for i in range(65536))
    (seed_dir / "tuna-town-snapshot.bin").write_bytes(sample2)
    (tor_dir / "tuna-town-snapshot.torrent").write_bytes(
        _make_v1_torrent("tuna-town-snapshot.bin", sample2, tracker_url)
    )
    marker.write_text("seeded-v2\n", encoding="utf-8")


SHOWCASE_APPS = [
    # Legacy external URL mounts (temporary migration bridge on system/showcase only — never on system/main)
    {
        "slug": "office",
        "name": "Office",
        "subtitle": "Docs & Motion-Graphics Decks Studio",
        "url": "/office",
        "desktop": "Showcase",
        "order": 10,
        "kind": "external",
        "checklist": [
            "Open Welcome to Tuna Docs and switch between Edit Mode and Publish Mode (Academic / Editorial)",
            "Export a PDF or Published HTML and check typography",
            "Open Markdown + Motion Decks and click Present Fullscreen (test arrow keys + 60fps motion)",
            "Create or edit a document and reload to verify CAS persistence",
        ],
    },
    {
        "slug": "forge",
        "name": "Forge",
        "subtitle": "Tuna Git Forge & Pull Requests",
        "url": "/forge",
        "desktop": "Showcase",
        "order": 20,
        "kind": "external",
        "checklist": [
            "Open the seeded tuna-town repository and browse files under src/main.tuna",
            "Click a commit in Recent Commits and inspect the colorized unified diff",
            "Open Pull Requests, create or inspect a PR, and test 1-click merge",
            "Check navigation tab pills, readability, and narrow/mobile feel",
        ],
    },
    {
        "slug": "mail",
        "name": "Mail",
        "subtitle": "Tuna Clay Webmail & JMAP",
        "url": "/mail",
        "desktop": "Showcase",
        "order": 30,
        "kind": "external",
        "checklist": [
            "Browse the seeded INBOX messages and inspect HTML email rendering",
            "Compose and send a test message or reply and check Sent / Inbox",
            "Test folder switching and search ergonomics",
            "Note what feels missing or clunky compared to Fastmail / Gmail",
        ],
    },
    {
        "slug": "finance",
        "name": "Finance",
        "subtitle": "YNAB-Style Double-Entry Budgeting",
        "url": "/finance",
        "desktop": "Showcase",
        "order": 40,
        "kind": "builtin",
        "checklist": [
            "Inspect KPI cards (Ready to Assign, On-Budget Cash, Net Worth)",
            "Record an expense or split transaction and verify envelope update",
            "Move funds between two envelopes (zero-sum) or add a goal",
            "Evaluate form ergonomics — does everyday entry feel fast?",
        ],
    },
    {
        "slug": "music",
        "name": "Music",
        "subtitle": "Tuna Music Web Player & OpenSubsonic",
        "url": "/music",
        "desktop": "Showcase",
        "order": 50,
        "kind": "external",
        "checklist": [
            "Open a seeded album (Prickly Sessions / Night Shift) and play a track",
            "Scrub the audio timeline (HTTP 206 Range streaming) and open the Queue drawer",
            "Switch between Albums, Artists, All Tracks, and Playlists tabs + test Search",
            "Check visual polish, cover art, and dark-studio feel",
        ],
    },
    {
        "slug": "bt",
        "name": "BitTorrent",
        "subtitle": "Tuna BT Web UI, Piece Map & Stack Tools",
        "url": "/bt",
        "desktop": "Showcase",
        "order": 60,
        "kind": "external",
        "checklist": [
            "Inspect a preloaded .torrent in the queue — check Overview, Piece Map, and Files tabs",
            "Run the SHA-1 Verifier on a seeded torrent and inspect the Activity Feed",
            "Open BT Stack Tools: paste a magnet: URI or test the Swarm Simulator & Bencode Decoder",
            "Evaluate the dark-studio layout, queue controls (Pause/Resume/Seed), and ergonomics",
        ],
    },
    # Incubating Habitat apps registered on system/showcase (system/main stays minimal)
    {"slug": "flashcards", "name": "Flashcards", "subtitle": "Spaced Repetition", "url": "/flashcards", "desktop": "Habitat", "order": 10, "kind": "builtin", "checklist": ["Add a card and test review flow"]},
    {"slug": "workout", "name": "Workout", "subtitle": "Training Log", "url": "/workout", "desktop": "Habitat", "order": 20, "kind": "builtin", "checklist": ["Log a set and verify history"]},
    {"slug": "songs", "name": "Songs", "subtitle": "Songbook", "url": "/songs", "desktop": "Habitat", "order": 30, "kind": "builtin", "checklist": ["Inspect song metadata and dropdowns"]},
    {"slug": "tables", "name": "Tables & BI", "subtitle": "Post-Spreadsheet Explorer", "url": "/tables", "desktop": "Habitat", "order": 40, "kind": "builtin", "checklist": []},
    {"slug": "dabar", "name": "Dabar", "subtitle": "Knowledge Shards", "url": "/dabar", "desktop": "Habitat", "order": 50, "kind": "builtin", "checklist": []},
    {"slug": "structed", "name": "Structed", "subtitle": "Structured Outliner", "url": "/structed", "desktop": "Habitat", "order": 60, "kind": "builtin", "checklist": []},
    {"slug": "orch", "name": "Orch", "subtitle": "Orchestrator", "url": "/orch", "desktop": "Habitat", "order": 70, "kind": "builtin", "checklist": []},
    {"slug": "feedback", "name": "Feedback Queue", "subtitle": "All Human Notes in CAS", "url": "/feedback", "desktop": "System", "order": 5, "kind": "builtin", "checklist": ["Review and triage submitted notes across apps"]},
]


def seed_showcase_branch(admin_token: str) -> None:
    if not admin_token:
        print("[seed] ADMIN_TOKEN unset; skipping system/showcase branch registration")
        return
    base = os.environ.get("PP_BASE_URL", "http://127.0.0.1:18080").rstrip("/")
    if not (base.startswith("http://") or base.startswith("https://")):
        raise ValueError(f"Unsupported PP_BASE_URL scheme: {base!r}")
    headers = {
        "Authorization": f"Bearer {admin_token}",
        "Content-Type": "application/json",
    }

    def api_post(path: str, payload: dict) -> dict:
        req = urllib.request.Request(
            f"{base}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))

    print("[seed] ensuring native CAS branch system/showcase (child of system/main)...")
    api_post("/api/branches/fork", {"branch": "system/showcase", "parent": "system/main"})
    for app in SHOWCASE_APPS:
        api_post("/api/apps/install", {**app, "branch": "system/showcase"})
    api_post("/api/branches/ext", {"branch": "system/showcase", "extension": "review_drawer", "value": "on"})
    api_post("/api/branches/ext", {"branch": "system/showcase", "extension": "feedback_widget", "value": "on"})
    api_post("/api/branches/ext", {"branch": "system/showcase", "extension": "desktop_order", "value": "Showcase,Workspace,Habitat,System"})
    print(f"[seed] registered {len(SHOWCASE_APPS)} apps and review extensions on branch system/showcase")


def main() -> int:
    SUITE_DIR.mkdir(parents=True, exist_ok=True)
    mode = os.sys.argv[1] if len(os.sys.argv) > 1 else "pre"
    if mode == "pre":
        seed_music()
        seed_git()
        seed_bt()
    elif mode == "post":
        tok = os.environ.get("ADMIN_TOKEN", "")
        seed_mail()
        seed_live_finance(tok)
        seed_showcase_branch(tok)
    elif mode == "branch":
        tok = os.environ.get("ADMIN_TOKEN", "")
        seed_showcase_branch(tok)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
