#!/usr/bin/env python3
"""Localhost HTTP BEP 23 tracker + persistent BEP 3 TCP seeder swarm for Pricklypear Tuna BT showcase.

Reads .torrent files from --torrents and matching payload files from --seed-data,
verifies every SHA-1 piece on load, spawns a persistent BEP 3 TCP seeder per torrent
on localhost, and serves compact BEP 23 peer lists on http://127.0.0.1:<tracker-port>/announce
plus JSON status on GET /health.
"""

from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import signal
import socket
import struct
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

BEP3_PROTO = b"\x13BitTorrent protocol"
SEEDER_PEER_ID = b"-PP0100-DEMO00000000"
MAX_REQUEST_LEN = 131072
MAX_MSG_LEN = 2 * 1024 * 1024
MAX_CONCURRENT_CONNS = 32
MAX_BDECODE_DEPTH = 32
MAX_TORRENT_BYTES = 16 * 1024 * 1024
MAX_PAYLOAD_BYTES = 16 * 1024 * 1024
MIN_RESCAN_INTERVAL = 5.0


def bencode(v: Any) -> bytes:
    if isinstance(v, bool):
        v = int(v)
    if isinstance(v, int):
        return b"i" + str(v).encode("ascii") + b"e"
    if isinstance(v, bytes):
        return str(len(v)).encode("ascii") + b":" + v
    if isinstance(v, str):
        b = v.encode("utf-8")
        return str(len(b)).encode("ascii") + b":" + b
    if isinstance(v, list):
        return b"l" + b"".join(bencode(x) for x in v) + b"e"
    if isinstance(v, dict):
        items = sorted(
            ((k.encode("utf-8") if isinstance(k, str) else k, val) for k, val in v.items()),
            key=lambda kv: kv[0],
        )
        return b"d" + b"".join(bencode(k) + bencode(val) for k, val in items) + b"e"
    raise TypeError(f"Unsupported bencode type: {type(v)!r}")


def _bdecode_at(
    buf: bytes,
    idx: int,
    capture_info: list[bytes],
    depth: int = 0,
    max_depth: int = MAX_BDECODE_DEPTH,
) -> tuple[Any, int]:
    if depth > max_depth:
        raise ValueError(f"bencode nesting exceeds max_depth={max_depth}")
    if idx >= len(buf):
        raise ValueError("unexpected end of bencode buffer")
    ch = buf[idx : idx + 1]
    if ch == b"i":
        end = buf.index(b"e", idx + 1)
        return int(buf[idx + 1 : end].decode("ascii")), end + 1
    if ch == b"l":
        idx += 1
        out: list[Any] = []
        while idx < len(buf) and buf[idx : idx + 1] != b"e":
            item, idx = _bdecode_at(buf, idx, capture_info, depth + 1, max_depth)
            out.append(item)
        if idx >= len(buf):
            raise ValueError("unterminated bencode list")
        return out, idx + 1
    if ch == b"d":
        idx += 1
        out_d: dict[bytes, Any] = {}
        while idx < len(buf) and buf[idx : idx + 1] != b"e":
            key, idx = _bdecode_at(buf, idx, capture_info, depth + 1, max_depth)
            if not isinstance(key, bytes):
                raise ValueError("bencode dict key must be bytes")
            val_start = idx
            val, idx = _bdecode_at(buf, idx, capture_info, depth + 1, max_depth)
            if key == b"info" and not capture_info:
                capture_info.append(buf[val_start:idx])
            out_d[key] = val
        if idx >= len(buf):
            raise ValueError("unterminated bencode dict")
        return out_d, idx + 1
    if ch.isdigit():
        colon = buf.index(b":", idx)
        length = int(buf[idx:colon].decode("ascii"))
        if length < 0:
            raise ValueError("negative bencode byte string length")
        start = colon + 1
        end = start + length
        if end > len(buf):
            raise ValueError("truncated bencode byte string")
        return buf[start:end], end
    raise ValueError(f"invalid bencode byte {ch!r} at offset {idx}")


def parse_torrent_file(torrent_path: Path, seed_data_dir: Path) -> dict[str, Any]:
    t_size = torrent_path.stat().st_size
    if t_size > MAX_TORRENT_BYTES:
        raise ValueError(f"{torrent_path.name}: torrent size {t_size} exceeds limit {MAX_TORRENT_BYTES}")
    raw = torrent_path.read_bytes()
    info_raw_box: list[bytes] = []
    meta, _ = _bdecode_at(raw, 0, info_raw_box)
    if not isinstance(meta, dict) or b"info" not in meta or not info_raw_box:
        raise ValueError(f"{torrent_path.name}: missing info dictionary")
    info = meta[b"info"]
    if not isinstance(info, dict):
        raise ValueError(f"{torrent_path.name}: info is not a dict")

    info_hash = hashlib.sha1(info_raw_box[0]).digest()
    name_b = info.get(b"name")
    piece_length = info.get(b"piece length")
    pieces = info.get(b"pieces")
    if not isinstance(name_b, bytes) or not isinstance(piece_length, int) or piece_length <= 0:
        raise ValueError(f"{torrent_path.name}: invalid name or piece length")
    if not isinstance(pieces, bytes) or len(pieces) == 0 or len(pieces) % 20 != 0:
        raise ValueError(f"{torrent_path.name}: missing or invalid v1 pieces")

    name = name_b.decode("utf-8", errors="replace")
    if "/" in name or "\\" in name or name in ("", ".", ".."):
        raise ValueError(f"{torrent_path.name}: unsafe torrent name {name!r}")

    seed_root = seed_data_dir.resolve()

    if b"length" in info:
        expected_len = int(info[b"length"])
        if expected_len < 0 or expected_len > MAX_PAYLOAD_BYTES:
            raise ValueError(f"{torrent_path.name}: payload length {expected_len} exceeds limit {MAX_PAYLOAD_BYTES}")
        data_file = seed_data_dir / name
        resolved_data = data_file.resolve()
        if not resolved_data.is_relative_to(seed_root):
            raise ValueError(f"{torrent_path.name}: payload path escapes seed_data_dir: {data_file}")
        if not resolved_data.is_file():
            raise FileNotFoundError(f"missing seed payload {data_file}")
        fsize = resolved_data.stat().st_size
        if fsize > MAX_PAYLOAD_BYTES:
            raise ValueError(f"{data_file}: size {fsize} exceeds limit {MAX_PAYLOAD_BYTES}")
        payload = resolved_data.read_bytes()
        if len(payload) != expected_len:
            raise ValueError(f"{data_file}: length {len(payload)} != expected {expected_len}")
    elif b"files" in info and isinstance(info[b"files"], list):
        chunks: list[bytes] = []
        total_len = 0
        base_dir = seed_data_dir / name
        for entry in info[b"files"]:
            if not isinstance(entry, dict):
                continue
            elen = int(entry.get(b"length", 0))
            if elen < 0 or total_len + elen > MAX_PAYLOAD_BYTES:
                raise ValueError(f"{torrent_path.name}: total payload exceeds limit {MAX_PAYLOAD_BYTES}")
            attr = entry.get(b"attr", b"")
            if isinstance(attr, bytes) and b"p" in attr:
                chunks.append(b"\x00" * elen)
                total_len += elen
                continue
            parts = [p.decode("utf-8", errors="replace") for p in entry.get(b"path", [])]
            if any(p in ("", ".", "..") or "/" in p or "\\" in p for p in parts):
                raise ValueError(f"{torrent_path.name}: unsafe file path {parts!r}")
            fpath = base_dir.joinpath(*parts)
            resolved_fpath = fpath.resolve()
            if not resolved_fpath.is_relative_to(seed_root):
                raise ValueError(f"{torrent_path.name}: payload path escapes seed_data_dir: {fpath}")
            if not resolved_fpath.is_file():
                raise FileNotFoundError(f"missing seed payload {fpath}")
            fsize = resolved_fpath.stat().st_size
            if fsize > MAX_PAYLOAD_BYTES or total_len + fsize > MAX_PAYLOAD_BYTES:
                raise ValueError(f"{fpath}: size {fsize} exceeds limit {MAX_PAYLOAD_BYTES}")
            fdata = resolved_fpath.read_bytes()
            if len(fdata) != elen:
                raise ValueError(f"{fpath}: length {len(fdata)} != expected {elen}")
            chunks.append(fdata)
            total_len += len(fdata)
        payload = b"".join(chunks)
    else:
        raise ValueError(f"{torrent_path.name}: unsupported torrent layout")

    num_pieces = len(pieces) // 20
    for i in range(num_pieces):
        chunk = payload[i * piece_length : (i + 1) * piece_length]
        expected_hash = pieces[i * 20 : (i + 1) * 20]
        if hashlib.sha1(chunk).digest() != expected_hash:
            raise ValueError(f"{torrent_path.name}: SHA-1 mismatch on piece {i}")

    return {
        "name": name,
        "info_hash": info_hash,
        "info_hash_hex": info_hash.hex(),
        "piece_length": piece_length,
        "num_pieces": num_pieces,
        "payload": payload,
    }


def build_full_bitfield(num_pieces: int) -> bytes:
    nbytes = (num_pieces + 7) // 8
    out = bytearray(nbytes)
    for i in range(nbytes):
        bits_left = num_pieces - i * 8
        out[i] = 0xFF if bits_left >= 8 else ((0xFF << (8 - bits_left)) & 0xFF)
    return bytes(out)


def recv_exact(conn: socket.socket, n: int) -> bytes | None:
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        data = conn.recv(remaining)
        if not data:
            return None
        chunks.append(data)
        remaining -= len(data)
    return b"".join(chunks)


class Bep3Seeder:
    """Persistent multi-client BEP 3 TCP seeder for a single verified torrent."""

    def __init__(self, host: str, spec: dict[str, Any]) -> None:
        self.host = host
        self.name: str = spec["name"]
        self.info_hash: bytes = spec["info_hash"]
        self.info_hash_hex: str = spec["info_hash_hex"]
        self.piece_length: int = spec["piece_length"]
        self.num_pieces: int = spec["num_pieces"]
        self.payload: bytes = spec["payload"]
        self.bitfield: bytes = build_full_bitfield(self.num_pieces)

        self._lock = threading.Lock()
        self._conn_sem = threading.BoundedSemaphore(MAX_CONCURRENT_CONNS)
        self.served_blocks = 0
        self.connections = 0
        self._stop = threading.Event()

        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.host, 0))
        self._sock.listen(32)
        self._sock.settimeout(0.5)
        self.port: int = int(self._sock.getsockname()[1])

        self._thread = threading.Thread(
            target=self._accept_loop,
            name=f"seeder-{self.name}",
            daemon=True,
        )
        self._thread.start()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self._conn_sem.acquire(blocking=False):
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            with self._lock:
                self.connections += 1
            try:
                t = threading.Thread(
                    target=self._serve_peer,
                    args=(conn,),
                    daemon=True,
                )
                t.start()
            except Exception:
                self._conn_sem.release()
                try:
                    conn.close()
                except OSError:
                    pass

    def _serve_peer(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(15.0)
            hs = recv_exact(conn, 68)
            if hs is None or hs[:20] != BEP3_PROTO or hs[28:48] != self.info_hash:
                return

            conn.sendall(BEP3_PROTO + (b"\x00" * 8) + self.info_hash + SEEDER_PEER_ID)
            bf_msg = struct.pack(">IB", 1 + len(self.bitfield), 5) + self.bitfield
            conn.sendall(bf_msg)

            total = len(self.payload)
            while not self._stop.is_set():
                hdr = recv_exact(conn, 4)
                if hdr is None:
                    return
                (mlen,) = struct.unpack(">I", hdr)
                if mlen == 0:
                    continue
                if mlen > MAX_MSG_LEN:
                    return
                body = recv_exact(conn, mlen)
                if body is None:
                    return
                mid = body[0]
                if mid == 2:  # interested -> unchoke
                    conn.sendall(struct.pack(">IB", 1, 1))
                elif mid == 6 and len(body) >= 13:  # request
                    ridx, rbegin, rlen = struct.unpack(">III", body[1:13])
                    off = ridx * self.piece_length + rbegin
                    if (
                        ridx < 0
                        or ridx >= self.num_pieces
                        or rbegin < 0
                        or rlen <= 0
                        or rlen > MAX_REQUEST_LEN
                        or off + rlen > total
                    ):
                        return
                    block = self.payload[off : off + rlen]
                    piece_msg = struct.pack(">IBII", 9 + rlen, 7, ridx, rbegin) + block
                    conn.sendall(piece_msg)
                    with self._lock:
                        self.served_blocks += 1
        except (OSError, struct.error):
            return
        finally:
            try:
                conn.close()
            except OSError:
                pass
            self._conn_sem.release()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            served = self.served_blocks
            conns = self.connections
        return {
            "name": self.name,
            "infohash": self.info_hash_hex,
            "seed_port": self.port,
            "bytes": len(self.payload),
            "pieces": self.num_pieces,
            "connections": conns,
            "served_blocks": served,
        }

    def stop(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass


class SwarmRegistry:
    """Manages active BEP 3 seeders corresponding to .torrent files on disk."""

    def __init__(self, host: str, torrents_dir: Path, seed_data_dir: Path) -> None:
        self.host = host
        self.torrents_dir = torrents_dir
        self.seed_data_dir = seed_data_dir
        self._lock = threading.Lock()
        self._by_hash: dict[bytes, Bep3Seeder] = {}
        self._by_path: dict[Path, tuple[int, bytes]] = {}
        self._last_rescan: float = 0.0

    def rescan(self, force: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            if not force and (now - self._last_rescan) < MIN_RESCAN_INTERVAL:
                return
            self._last_rescan = now
            if not self.torrents_dir.is_dir():
                return
            torrents_root = self.torrents_dir.resolve()
            seen_paths: set[Path] = set()
            for tpath in sorted(self.torrents_dir.glob("*.torrent")):
                try:
                    resolved_tpath = tpath.resolve()
                except OSError:
                    continue
                if not resolved_tpath.is_relative_to(torrents_root):
                    print(f"[bt-demo-swarm] skipping symlink outside torrents_dir: {tpath.name}", file=sys.stderr, flush=True)
                    continue
                seen_paths.add(tpath)
                try:
                    mtime_ns = resolved_tpath.stat().st_mtime_ns
                except OSError:
                    continue
                prev = self._by_path.get(tpath)
                if prev is not None and prev[0] == mtime_ns and prev[1] in self._by_hash:
                    continue
                try:
                    spec = parse_torrent_file(resolved_tpath, self.seed_data_dir)
                except Exception as exc:
                    print(f"[bt-demo-swarm] skipping {tpath.name}: {exc}", file=sys.stderr, flush=True)
                    continue
                ih = spec["info_hash"]
                if prev is not None and prev[1] != ih:
                    old = self._by_hash.pop(prev[1], None)
                    if old is not None:
                        old.stop()
                old_same = self._by_hash.pop(ih, None)
                if old_same is not None:
                    old_same.stop()
                seeder = Bep3Seeder(self.host, spec)
                self._by_hash[ih] = seeder
                self._by_path[tpath] = (mtime_ns, ih)
                print(
                    f"[bt-demo-swarm] seeding {seeder.name} ({seeder.info_hash_hex[:12]}...) "
                    f"on {self.host}:{seeder.port} ({len(seeder.payload)} bytes, {seeder.num_pieces} pieces)",
                    flush=True,
                )

            stale = [p for p in self._by_path if p not in seen_paths]
            for p in stale:
                _, ih = self._by_path.pop(p)
                old = self._by_hash.pop(ih, None)
                if old is not None:
                    old.stop()

    def lookup(self, info_hash: bytes) -> Bep3Seeder | None:
        with self._lock:
            seeder = self._by_hash.get(info_hash)
        if seeder is not None:
            return seeder
        self.rescan()
        with self._lock:
            return self._by_hash.get(info_hash)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [s.stats() for s in self._by_hash.values()]

    def stop_all(self) -> None:
        with self._lock:
            seeders = list(self._by_hash.values())
            self._by_hash.clear()
            self._by_path.clear()
        for s in seeders:
            s.stop()


def parse_raw_query(query: str) -> dict[bytes, bytes]:
    params: dict[bytes, bytes] = {}
    if not query:
        return params
    for part in query.split("&"):
        if not part:
            continue
        if "=" in part:
            k, v = part.split("=", 1)
        else:
            k, v = part, ""
        params[urllib.parse.unquote_to_bytes(k)] = urllib.parse.unquote_to_bytes(v)
    return params


class TrackerServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], registry: SwarmRegistry, peer_ip: str) -> None:
        self.registry = registry
        self.peer_ip = peer_ip
        self._conn_sem = threading.BoundedSemaphore(MAX_CONCURRENT_CONNS)
        super().__init__(addr, TrackerHandler)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._conn_sem.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._conn_sem.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conn_sem.release()


class TrackerHandler(http.server.BaseHTTPRequestHandler):
    server: TrackerServer

    def setup(self) -> None:
        super().setup()
        self.request.settimeout(5.0)

    def _send(self, code: int, content_type: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path in ("/health", "/api/health"):
            payload = json.dumps({
                "ok": True,
                "tracker_port": self.server.server_address[1],
                "torrents": self.server.registry.snapshot(),
            }).encode("utf-8")
            self._send(200, "application/json", payload)
            return

        if parsed.path == "/announce":
            params = parse_raw_query(parsed.query)
            ih = params.get(b"info_hash")
            if ih is not None and len(ih) == 40:
                try:
                    ih = bytes.fromhex(ih.decode("ascii"))
                except ValueError:
                    pass
            if not ih or len(ih) != 20:
                body = bencode({b"failure reason": b"missing or invalid info_hash"})
                self._send(200, "text/plain", body)
                return

            seeder = self.server.registry.lookup(ih)
            if seeder is None:
                body = bencode({b"failure reason": b"unknown info_hash"})
                self._send(200, "text/plain", body)
                return

            if params.get(b"compact", b"1") == b"0":
                peers_val: Any = [
                    {
                        b"peer id": SEEDER_PEER_ID,
                        b"ip": self.server.peer_ip.encode("ascii"),
                        b"port": seeder.port,
                    }
                ]
            else:
                peers_val = socket.inet_aton(self.server.peer_ip) + struct.pack(">H", seeder.port)

            body = bencode({
                b"interval": 60,
                b"complete": 1,
                b"incomplete": 0,
                b"peers": peers_val,
            })
            self._send(200, "text/plain", body)
            return

        self._send(404, "text/plain", b"not found\n")

    def log_message(self, fmt: str, *args: Any) -> None:
        return


def main() -> int:
    parser = argparse.ArgumentParser(description="Localhost BEP 23 tracker + BEP 3 seeder swarm for Tuna BT demo")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--tracker-port", type=int, default=16969, help="HTTP tracker port (default: 16969, 0=ephemeral)")
    parser.add_argument("--torrents", default="/var/lib/pricklypear/suite/bt-torrents", help="Directory containing .torrent files")
    parser.add_argument("--seed-data", default="/var/lib/pricklypear/suite/bt-seed-data", help="Directory containing seed payload files")
    parser.add_argument("--rescan-interval", type=float, default=10.0, help="Seconds between directory rescans (0 to disable)")
    args = parser.parse_args()

    peer_ip = "127.0.0.1" if args.host in ("0.0.0.0", "localhost", "") else args.host
    registry = SwarmRegistry(args.host, Path(args.torrents), Path(args.seed_data))
    registry.rescan(force=True)

    httpd = TrackerServer((args.host, args.tracker_port), registry, peer_ip)
    bound_port = int(httpd.server_address[1])
    print(f"LISTEN {bound_port}", flush=True)
    print(f"[bt-demo-swarm] BEP 23 tracker listening on http://{args.host}:{bound_port}/announce", flush=True)

    stop_event = threading.Event()

    def _handle_sig(_signum: int, _frame: Any) -> None:
        stop_event.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    if args.rescan_interval > 0:
        def _rescan_loop() -> None:
            while not stop_event.wait(args.rescan_interval):
                registry.rescan()

        threading.Thread(target=_rescan_loop, name="rescan-loop", daemon=True).start()

    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        stop_event.set()
        httpd.server_close()
        registry.stop_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
