#!/usr/bin/env python3
"""End-to-end verification for reusable `pkg/pp_plans`, `pp_stripe_lib`, `pp-billing`,
dynamic per-tier quotas in `pp-blobd`, live app limits, and Horse worker turn quotas.
"""

from __future__ import annotations

import hashlib
import http.client
import http.server
import json
import os
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"
LAUNCHER = ROOT / "scripts" / "pricklypear-os"

sys.path.insert(0, str(DEPLOY))
from pp_stripe_lib import (  # noqa: E402
    PlanPriceMap,
    extract_plan_update_from_event,
    sign_stripe_payload,
    verify_stripe_signature,
)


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
    rh = {k.lower(): v for k, v in resp.getheaders()}
    conn.close()
    return resp.status, rh, data


def assert_eq(got, want, label: str, detail: str = "") -> None:
    if got != want:
        raise AssertionError(f"FAIL [{label}]: got={got!r}, want={want!r}" + (f" ({detail})" if detail else ""))
    print(f"  PASS {label}")


def assert_true(cond: bool, label: str, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL [{label}]: {detail}")
    print(f"  PASS {label}")


def extract_cookie(hdrs: dict[str, str]) -> str:
    sc = hdrs.get("set-cookie", "")
    if "pp_sid=" in sc:
        return sc.split(";", 1)[0]
    return ""


def extract_csrf(html: str) -> str:
    m = re.search(r'<meta\s+name="pp-csrf"\s+content="([^"]+)"', html)
    return m.group(1) if m else ""


def login(port: int, username: str, password: str) -> tuple[str, str]:
    body = urllib.parse.urlencode({"username": username, "password": password})
    st, hdrs, _ = req(port, "POST", "/login", body, {"Content-Type": "application/x-www-form-urlencoded"})
    assert_true(st in (200, 302, 303), f"login {username}", f"status={st}")
    cookie = extract_cookie(hdrs)
    assert_true(bool(cookie), f"cookie returned for {username}")
    st2, _, html_b = req(port, "GET", "/profile", headers={"Cookie": cookie})
    assert_eq(st2, 200, f"GET /profile as {username}")
    csrf = extract_csrf(html_b.decode("utf-8", errors="replace"))
    return cookie, csrf


def start_mock_stripe(port: int):
    captured: list[dict] = []

    class MockStripeHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            cl = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(cl) if cl > 0 else b""
            form = urllib.parse.parse_qs(raw.decode("utf-8", "replace"))
            captured.append({"path": self.path, "form": form})
            if self.path == "/v1/checkout/sessions":
                resp = {"id": "cs_test_123", "url": "https://checkout.stripe.test/c/pay/cs_test_123"}
            elif self.path == "/v1/billing_portal/sessions":
                resp = {"id": "bps_test_123", "url": "https://billing.stripe.test/p/session/bps_test_123"}
            else:
                self.send_response(404)
                self.end_headers()
                return
            out = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    class _Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    srv = _Srv(("127.0.0.1", port), MockStripeHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, captured


def wait_health(port: int, path: str, proc: subprocess.Popen, label: str) -> None:
    deadline = time.time() + 15.0
    while time.time() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"{label} exited early ({proc.returncode}):\n{out}\n{err}")
        try:
            st, _, _ = req(port, "GET", path)
            if st == 200:
                return
        except Exception:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError(f"Timed out waiting for {label}")


def test_stripe_lib_unit() -> None:
    print("1. Unit-testing reusable pp_stripe_lib...")
    secret = "whsec_test_unit_secret"
    payload = b'{"id":"evt_1","type":"checkout.session.completed"}'
    now = 1_750_000_000
    sig = sign_stripe_payload(payload, secret, timestamp=now)
    assert_true(verify_stripe_signature(payload, sig, secret, tolerance_s=300, now_s=now + 10), "valid Stripe HMAC signature verifies")
    assert_true(not verify_stripe_signature(payload + b" ", sig, secret, tolerance_s=300, now_s=now + 10), "tampered payload rejected")
    assert_true(not verify_stripe_signature(payload, sig, "wrong_secret", tolerance_s=300, now_s=now + 10), "wrong secret rejected")
    assert_true(not verify_stripe_signature(payload, sig, secret, tolerance_s=300, now_s=now + 900), "expired replay timestamp rejected")

    pm = PlanPriceMap({"seedling": "price_seed", "pro": "price_pro", "power": "price_pow"})
    ev_checkout = {
        "id": "evt_c1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "client_reference_id": "alice",
                "customer": "cus_alice",
                "subscription": "sub_alice",
                "payment_status": "paid",
                "metadata": {"pp_user": "alice", "pp_plan": "pro"},
            }
        },
    }
    upd = extract_plan_update_from_event(ev_checkout, pm)
    assert_true(upd is not None and upd.user == "alice" and upd.plan == "pro" and upd.status == "active", "checkout.session.completed maps cleanly")

    ev_del = {
        "id": "evt_d1",
        "type": "customer.subscription.deleted",
        "data": {
            "object": {
                "id": "sub_alice",
                "customer": "cus_alice",
                "status": "canceled",
                "metadata": {"pp_user": "alice"},
                "items": {"data": [{"price": {"id": "price_pro"}}]},
            }
        },
    }
    upd2 = extract_plan_update_from_event(ev_del, pm)
    assert_true(upd2 is not None and upd2.plan == "pro" and upd2.status == "canceled", "subscription.deleted maps to canceled")


def main() -> int:
    test_stripe_lib_unit()

    tmp = Path(tempfile.mkdtemp(prefix="pp-plans-billing-test-"))
    procs: list[subprocess.Popen] = []
    mock_stripe = None
    try:
        store = tmp / "store"
        blobs_dir = tmp / "blobs"
        subprocess.run([str(LAUNCHER), "boot", str(store)], check=True)
        subprocess.run([str(LAUNCHER), "seed-admin", str(store), "admin", "admin-secret-password", "tok-admin-billing-1"], check=True)

        core_port = free_port()
        blob_port = free_port()
        billing_port = free_port()
        stripe_port = free_port()

        mock_stripe, stripe_calls = start_mock_stripe(stripe_port)

        core_proc = subprocess.Popen(
            [str(LAUNCHER), "serve", str(store), str(core_port)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        procs.append(core_proc)
        wait_health(core_port, "/api/health", core_proc, "pricklypear-core")

        blob_env = dict(os.environ)
        blob_env.update({
            "PP_CORE_URL": f"http://127.0.0.1:{core_port}",
            "PP_BLOB_BIND": "127.0.0.1",
            "PP_BLOB_PORT": str(blob_port),
            "PP_BLOB_DIR": str(blobs_dir),
            "PP_BLOB_BACKEND": "local",
            "PP_BLOB_USER_QUOTA_BYTES": "0",
        })
        blob_proc = subprocess.Popen(
            [str(DEPLOY / "pp-blobd")],
            env=blob_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        procs.append(blob_proc)
        wait_health(blob_port, "/api/drive/blobs/health", blob_proc, "pp-blobd")

        wh_secret = "whsec_integration_test_123"
        bill_env = dict(os.environ)
        bill_env.update({
            "PP_CORE_URL": f"http://127.0.0.1:{core_port}",
            "PP_BILLING_BIND": "127.0.0.1",
            "PP_BILLING_PORT": str(billing_port),
            "PP_BILLING_ADMIN_TOKEN": "tok-admin-billing-1",
            "PP_PUBLIC_URL": "https://pricklypear.rocks",
            "STRIPE_API_BASE": f"http://127.0.0.1:{stripe_port}",
            "STRIPE_SECRET_KEY": "sk_test_mock_123",
            "STRIPE_WEBHOOK_SECRET": wh_secret,
            "STRIPE_PRICE_SEEDLING": "price_seedling_yr",
            "STRIPE_PRICE_PRO": "price_pro_mo",
            "STRIPE_PRICE_POWER": "price_power_mo",
        })
        bill_proc = subprocess.Popen(
            [sys.executable, str(DEPLOY / "pp-billing")],
            env=bill_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        procs.append(bill_proc)
        wait_health(billing_port, "/api/billing/health", bill_proc, "pp-billing")

        print("2. Enabling public signups & creating alice...")
        admin_cookie, admin_csrf = login(core_port, "admin", "admin-secret-password")
        st, _, _ = req(
            core_port, "POST", "/users/signups",
            urllib.parse.urlencode({"csrf": admin_csrf, "enabled": "on", "max_per_hour": "20", "max_users": "50"}),
            {"Cookie": admin_cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 200, "admin enables signups")
        st, _, _ = req(
            core_port, "POST", "/signup",
            urllib.parse.urlencode({"username": "alice", "password": "alice-password-1"}),
            {"Content-Type": "application/x-www-form-urlencoded", "X-Real-IP": "10.1.0.1"},
        )
        assert_eq(st, 201, "alice signs up")
        alice_cookie, alice_csrf = login(core_port, "alice", "alice-password-1")

        print("3. Verifying default self-hosted mode is unlimited...")
        st, rh, body = req(core_port, "GET", "/api/auth/check", headers={"Cookie": alice_cookie})
        assert_eq(st, 200, "/api/auth/check 200")
        assert_eq(rh.get("x-pricklypear-plan"), "unlimited", "unenforced mode reports unlimited plan")
        assert_eq(rh.get("x-pricklypear-blob-quota"), "0", "unenforced mode reports 0 (unlimited) blob quota")

        print("4. Enabling plan enforcement (default=free, billing_url=/api/billing)...")
        st, _, uhtml = req(
            core_port, "POST", "/users/plans",
            urllib.parse.urlencode({
                "csrf": admin_csrf, "enforced": "on", "default_plan": "free", "billing_url": "/api/billing"
            }),
            {"Cookie": admin_cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert_eq(st, 200, "admin enables plan enforcement via /users/plans")
        assert_true("ENFORCED (default: free)" in uhtml.decode("utf-8", "replace"), "/users shows ENFORCED badge")

        st, rh, _ = req(core_port, "GET", "/api/auth/check", headers={"Cookie": alice_cookie})
        assert_eq(rh.get("x-pricklypear-plan"), "free", "alice now resolves to free plan")
        assert_eq(rh.get("x-pricklypear-blob-quota"), str(512 * 1024 * 1024), "free plan emits 512 MiB blob quota header")

        # Verify pp-blobd dynamically picks up alice's 512 MiB quota!
        st, _, cfg_b = req(blob_port, "GET", "/api/drive/blobs/config", headers={"Cookie": alice_cookie})
        assert_eq(st, 200, "pp-blobd /config 200 for alice")
        cfg = json.loads(cfg_b.decode("utf-8"))
        assert_eq(cfg["plan"], "free", "pp-blobd reports alice plan=free")
        assert_eq(cfg["quota_bytes"], 512 * 1024 * 1024, "pp-blobd dynamically enforces 512 MiB for free user")

        print("5. Verifying Free tier live-app cap (max 3 apps; edits allowed; 4th blocked with 402)...")
        for i in range(1, 4):
            st, _, craw = req(
                core_port, "POST", "/api/compile",
                json.dumps({"src": f'export def app{i} req = "<h1>App {i}</h1>"'}),
                {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"},
            )
            assert_eq(st, 200, f"alice compiles app{i} (within free cap 3)", craw.decode("utf-8", "replace"))

        # Editing existing app2 must still succeed at cap!
        st, _, craw = req(
            core_port, "POST", "/api/compile",
            json.dumps({"src": 'export def app2 req = "<h1>App 2 v2</h1>"'}),
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "editing existing app2 succeeds even at app cap")

        # 4th new app must be blocked (402)!
        st, _, craw = req(
            core_port, "POST", "/api/compile",
            json.dumps({"src": 'export def app4 req = "<h1>App 4</h1>"'}),
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 402, "4th new live app blocked with 402 on free plan", craw.decode("utf-8", "replace"))
        assert_true("live_app_limit_exceeded" in craw.decode("utf-8", "replace"), "error specifies live_app_limit_exceeded")

        # Running /live/alice/app1 records monthly request usage
        st, _, _ = req(core_port, "GET", "/live/alice/app1", headers={"Cookie": alice_cookie})
        assert_eq(st, 200, "GET /live/alice/app1 succeeds")
        st, _, pjson = req(core_port, "GET", "/api/plan", headers={"Cookie": alice_cookie})
        assert_eq(st, 200, "GET /api/plan succeeds")
        pdoc = json.loads(pjson.decode("utf-8"))
        assert_eq(pdoc["usage"]["live_reqs_month"], 1, "live request counter incremented to 1")

        print("6. Verifying Horse worker enforces hosted Tuna-Qwen quota on Free tier...")
        # Post a pending prompt for alice (defaults to hosted SYNTHETIC_API_KEY)
        st, _, _ = req(
            core_port, "POST", "/api/horse/post",
            json.dumps({"prompt": "hello from free user"}),
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "alice posts Horse prompt")
        tcvm_bin = ROOT.parent / "tuna-native" / "bin" / "tcvm"
        claim_out = subprocess.check_output(
            [str(tcvm_bin), "call", str(store), "--authority", "worker", "pp_os_horse_worker_claim_json", "alice"],
            text=True,
        ).strip()
        claim_doc = json.loads(claim_out)
        assert_eq(claim_doc["ok"], False, "hosted AI turn denied on free plan (0 hosted turns/day)", claim_out)
        assert_eq(claim_doc["error"], "hosted_ai_not_included", "worker returns hosted_ai_not_included")

        print("7. Verifying capability-separated pp-billing Checkout + Stripe Webhook upgrade to Pro...")
        st, _, cout = req(
            billing_port, "POST", "/api/billing/checkout",
            json.dumps({"plan": "pro"}),
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "POST /api/billing/checkout creates Stripe Checkout session", cout.decode("utf-8", "replace"))
        assert_true("checkout.stripe.test" in cout.decode("utf-8", "replace"), "returns Stripe Checkout URL")
        assert_eq(stripe_calls[-1]["form"]["metadata[pp_user]"][0], "alice", "Stripe metadata binds pp_user=alice")

        # Tampered webhook must be rejected (400)
        wh_ev = {
            "id": "evt_upgrade_alice_pro",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "client_reference_id": "alice",
                    "customer": "cus_alice_99",
                    "subscription": "sub_alice_pro",
                    "payment_status": "paid",
                    "metadata": {"pp_user": "alice", "pp_plan": "pro"},
                }
            },
        }
        wh_raw = json.dumps(wh_ev).encode("utf-8")
        st, _, _ = req(
            billing_port, "POST", "/api/billing/webhook", wh_raw,
            {"Content-Type": "application/json", "Stripe-Signature": "t=123,v1=deadbeef"},
        )
        assert_eq(st, 400, "forged Stripe webhook signature rejected (400)")

        # Valid signed webhook upgrades alice to Pro!
        good_sig = sign_stripe_payload(wh_raw, wh_secret)
        st, _, wh_resp = req(
            billing_port, "POST", "/api/billing/webhook", wh_raw,
            {"Content-Type": "application/json", "Stripe-Signature": good_sig},
        )
        assert_eq(st, 200, "valid Stripe webhook upgrades alice to Pro", wh_resp.decode("utf-8", "replace"))

        # Duplicate webhook replay is idempotently ignored
        st, _, wh_dup = req(
            billing_port, "POST", "/api/billing/webhook", wh_raw,
            {"Content-Type": "application/json", "Stripe-Signature": good_sig},
        )
        assert_eq(st, 200, "duplicate Stripe event returns 200")
        assert_eq(json.loads(wh_dup.decode("utf-8")).get("duplicate"), True, "duplicate webhook marked duplicate=True")

        # Verify pp-blobd immediately reflects Pro's 50 GiB quota!
        st, _, cfg_b2 = req(blob_port, "GET", "/api/drive/blobs/config", headers={"Cookie": alice_cookie})
        cfg2 = json.loads(cfg_b2.decode("utf-8"))
        assert_eq(cfg2["plan"], "pro", "pp-blobd immediately sees alice upgraded to pro")
        assert_eq(cfg2["quota_bytes"], 50 * 1024 * 1024 * 1024, "pp-blobd updates alice quota to 50 GiB")

        # Verify 4th live app now compiles cleanly on Pro!
        st, _, craw2 = req(
            core_port, "POST", "/api/compile",
            json.dumps({"src": 'export def app4 req = "<h1>App 4 unlocked on Pro!</h1>"'}),
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "4th live app compiles cleanly after upgrading to Pro", craw2.decode("utf-8", "replace"))

        # Verify hosted AI turn now succeeds on Pro (150 turns/day)!
        st, _, _ = req(
            core_port, "POST", "/api/horse/post",
            json.dumps({"prompt": "hello from pro user"}),
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "alice posts Horse prompt on Pro")
        claim_out2 = subprocess.check_output(
            [str(tcvm_bin), "call", str(store), "--authority", "worker", "pp_os_horse_worker_claim_json", "alice"],
            text=True,
        ).strip()
        claim_doc2 = json.loads(claim_out2)
        assert_eq(claim_doc2["status"], "claimed", "hosted AI turn claimed cleanly on Pro plan", claim_out2)

        # Verify Billing Portal opens with alice's persisted customer_id!
        st, _, pout = req(
            billing_port, "POST", "/api/billing/portal", b"{}",
            {"Cookie": alice_cookie, "X-CSRF-Token": alice_csrf, "Content-Type": "application/json"},
        )
        assert_eq(st, 200, "POST /api/billing/portal opens Stripe portal", pout.decode("utf-8", "replace"))
        assert_eq(stripe_calls[-1]["form"]["customer"][0], "cus_alice_99", "portal uses persisted customer_id")

        # Verify /profile renders Plan & Usage + Manage Billing button
        st, _, prof_b = req(core_port, "GET", "/profile", headers={"Cookie": alice_cookie})
        prof_html = prof_b.decode("utf-8", "replace")
        assert_true("Plan &amp; Usage" in prof_html and "Manage Billing" in prof_html, "/profile displays Plan & Usage + Manage Billing")

        print("8. Verifying subscription cancellation webhook downgrades alice back to Free...")
        cancel_ev = {
            "id": "evt_cancel_alice",
            "type": "customer.subscription.deleted",
            "data": {
                "object": {
                    "id": "sub_alice_pro",
                    "customer": "cus_alice_99",
                    "status": "canceled",
                    "metadata": {"pp_user": "alice"},
                    "items": {"data": [{"price": {"id": "price_pro_mo"}}]},
                }
            },
        }
        c_raw = json.dumps(cancel_ev).encode("utf-8")
        st, _, _ = req(
            billing_port, "POST", "/api/billing/webhook", c_raw,
            {"Content-Type": "application/json", "Stripe-Signature": sign_stripe_payload(c_raw, wh_secret)},
        )
        assert_eq(st, 200, "subscription.deleted webhook accepted")
        st, rh, _ = req(core_port, "GET", "/api/auth/check", headers={"Cookie": alice_cookie})
        assert_eq(rh.get("x-pricklypear-plan"), "free", "canceled subscription immediately downgrades alice to free")

        print("\nALL REUSABLE PLANS, QUOTA, BLOBD, WORKER & STRIPE BILLING TESTS PASSED!")
        return 0
    finally:
        if mock_stripe is not None:
            mock_stripe.shutdown()
        for p in procs:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
