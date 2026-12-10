"""room/cf_connect.py against a stand-in for Cloudflare on this Mac: the consent, the loopback redirect, the PKCE
exchange, the tokens kept out of sight, the upload with its Durable Object migration, workers.dev, /health, and never
the live relay. The real Cloudflare is tried by hand (the private client).

    python3 -m unittest room/test/test_cf_connect.py
"""
import base64
import email.parser
import email.policy
import hashlib
import http.server
import io
import json
import socket
import sys
import threading
import time
import unittest
import urllib.parse
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cf_connect as cf  # noqa: E402


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class Store(dict):
    def save(self, k, v): self[k] = dict(v)
    def load(self, k): return self.get(k)
    def delete(self, k): self.pop(k, None)


class FakeCloudflare:
    """dash.cloudflare.com's /oauth2 and api.cloudflare.com's few calls, on one local server."""

    def __init__(self):
        self.challenge = self.state = None
        self.calls, self.uploads, self.scripts, self.sub, self.enabled = [], [], [], "rich", []
        self.tokens = {"AT1"}
        self.accounts_refused = False
        me = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def reply(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

            def body(self):
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def authed(self):
                tok = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                if tok not in me.tokens:
                    self.reply(403, {"success": False, "errors": [{"message": "bad token"}]}); return False
                return True

            def do_POST(self):
                me.calls.append(("POST", self.path))
                if self.path == "/oauth2/token":
                    f = dict(urllib.parse.parse_qsl(self.body().decode()))
                    if "client_secret" in f or f.get("client_id") != "CID":
                        return self.reply(401, {"error": "invalid_client"})
                    if f["grant_type"] == "authorization_code":
                        ch = base64.urlsafe_b64encode(hashlib.sha256(f.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
                        if f.get("code") != "C1" or ch != me.challenge or f.get("redirect_uri") != me.redirect:
                            return self.reply(400, {"error": "invalid_grant"})
                        return self.reply(200, {"access_token": "AT1", "refresh_token": "RT1", "expires_in": 3600, "token_type": "bearer", "scope": "workers-scripts.admin user-details.read offline_access"})
                    if f["grant_type"] == "refresh_token" and f.get("refresh_token") == "RT1":
                        me.tokens.add("AT2")
                        return self.reply(200, {"access_token": "AT2", "expires_in": 3600, "token_type": "bearer"})
                    return self.reply(400, {"error": "invalid_grant"})
                if self.path == "/oauth2/revoke":
                    self.body(); return self.reply(200, {})
                if not self.authed(): return
                if self.path.endswith("/subdomain") and "/scripts/" in self.path:
                    me.enabled.append((self.path.split("/")[-2], json.loads(self.body())))
                    return self.reply(200, {"success": True, "result": {}})
                self.reply(404, {"success": False})

            def do_PUT(self):
                me.calls.append(("PUT", self.path))
                if not self.authed(): return
                data = self.body()
                if self.path.endswith("/workers/subdomain"):
                    me.sub = json.loads(data)["subdomain"]; return self.reply(200, {"success": True, "result": {"subdomain": me.sub}})
                if "/workers/scripts/" in self.path:
                    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + data)
                    parts = {p.get_param("name", header="content-disposition"): (p.get_content_type(), p.get_payload(decode=True)) for p in msg.iter_parts()}
                    name = self.path.rsplit("/", 1)[1]
                    me.uploads.append((name, json.loads(parts.pop("metadata")[1]), parts))
                    me.scripts = [s for s in me.scripts if s["id"] != name] + [{"id": name, "migration_tag": "v1"}]
                    return self.reply(200, {"success": True, "result": {"id": name, "etag": "e1"}})
                self.reply(404, {"success": False})

            def do_GET(self):
                me.calls.append(("GET", self.path))
                if self.path.startswith("/dev/") and self.path.endswith("/health"):
                    return self.reply(200, {"ok": True})
                if not self.authed(): return
                p = self.path.removeprefix("/client/v4")
                if p == "/oauth/scopes": return self.reply(200, {"success": True, "result": [{"id": "workers-scripts.admin", "name": "Workers Admin"}]})
                if p == "/accounts" and me.accounts_refused: return self.reply(403, {"success": False, "errors": [{"code": 10000, "message": "Authentication error"}]})
                if p == "/accounts": return self.reply(200, {"success": True, "result": [{"id": "A1", "name": "Alex's account"}]})
                if p == "/accounts/A1/workers/scripts": return self.reply(200, {"success": True, "result": me.scripts})
                if p == "/accounts/A1/workers/subdomain":
                    return self.reply(200, {"success": True, "result": {"subdomain": me.sub}}) if me.sub else self.reply(404, {"success": False})
                self.reply(404, {"success": False})

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def client(self, answer="good", store=None):
        """A Cloudflare client whose 'browser' answers the consent at once: good, a wrong state, or a refusal."""
        port = free_port()
        self.redirect = f"http://127.0.0.1:{port}/oauth/callback"
        self.opened = []

        def browser(url):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            self.opened.append(q)
            self.challenge, self.state = q["code_challenge"], q["state"]
            back = {"good": {"code": "C1", "state": q["state"]}, "wrong state": {"code": "C1", "state": "someone-else"},
                    "refused": {"error": "access_denied", "error_description": "The user said no", "state": q["state"]}}[answer]
            threading.Thread(target=lambda: urllib.request.urlopen(q["redirect_uri"] + "?" + urllib.parse.urlencode(back)).close() if answer == "good" else _quiet(q["redirect_uri"] + "?" + urllib.parse.urlencode(back)), daemon=True).start()

        return cf.Cloudflare("CID", dash=self.url, api=self.url + "/client/v4", dev_url=self.url + "/dev/{name}.{sub}",
                             store=store if store is not None else Store(), opener=browser, port=port, say=lambda *a: None)


def _quiet(url):
    try:
        urllib.request.urlopen(url).close()
    except OSError:
        pass


class TestConnect(unittest.TestCase):
    def setUp(self):
        self.fake = FakeCloudflare()
        self.addCleanup(self.fake.srv.shutdown)

    def test_pkce_is_rfc_7636(self):
        self.assertEqual(cf.pkce("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")[1], "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
        v, c = cf.pkce()
        self.assertTrue(43 <= len(v) <= 128 and c != v)

    def test_consent_then_tokens_kept_out_of_sight(self):
        store, out = Store(), io.StringIO()
        c = self.fake.client(store=store)
        with redirect_stdout(out):
            tok = c.connect(timeout=10)
        q = self.fake.opened[0]
        self.assertEqual((q["response_type"], q["code_challenge_method"], q["client_id"], q["redirect_uri"]),
                         ("code", "S256", "CID", c.redirect))
        self.assertTrue(c.redirect.startswith("http://127.0.0.1:") and c.redirect.endswith("/oauth/callback"))
        self.assertNotIn("client_secret", q)
        self.assertEqual(q["scope"].split(), cf.SCOPES)
        self.assertEqual((tok["access_token"], store["CID"]["refresh_token"]), ("AT1", "RT1"))
        self.assertNotIn("AT1", out.getvalue())
        self.assertEqual([x["id"] for x in c.scopes()], ["workers-scripts.admin"])
        self.assertEqual(c.accounts()[0]["id"], "A1")

    def test_an_answer_with_another_state_is_refused(self):
        with self.assertRaisesRegex(cf.Failed, "state"):
            self.fake.client("wrong state").connect(timeout=10)
        self.assertNotIn(("POST", "/oauth2/token"), self.fake.calls, "no code exchanged")

    def test_a_refusal_is_said(self):
        with self.assertRaisesRegex(cf.Failed, "access_denied"):
            self.fake.client("refused").connect(timeout=10)

    def test_connect_goes_on_when_the_accounts_cannot_be_listed(self):
        # the client may lack Account Settings Read: the tokens are kept, and the way on is said
        import tempfile, unittest.mock as um
        self.fake.accounts_refused = True
        cfg, out, c = Path(tempfile.mkdtemp()) / "cf.json", io.StringIO(), self.fake.client()
        with um.patch.object(cf, "CONFIG", cfg), um.patch.object(cf, "Cloudflare", lambda cid, host: c), redirect_stdout(out):
            self.assertEqual(cf.main(["connect", "--client-id", "CID"]), 0)
        self.assertIn("--account <id>", out.getvalue())
        self.assertEqual(json.loads(cfg.read_text()), {"client_id": "CID"})

    def test_an_expired_token_is_refreshed(self):
        store = Store(CID={"access_token": "AT1", "refresh_token": "RT1", "expires_at": int(time.time()) - 5})
        c = self.fake.client(store=store)
        self.assertEqual(c.accounts()[0]["id"], "A1")
        self.assertEqual((store["CID"]["access_token"], store["CID"]["refresh_token"]), ("AT2", "RT1"))


class TestDeploy(unittest.TestCase):
    def setUp(self):
        self.fake = FakeCloudflare()
        self.addCleanup(self.fake.srv.shutdown)
        self.c = self.fake.client(store=Store(CID={"access_token": "AT1", "refresh_token": "RT1", "expires_at": int(time.time()) + 3000}))

    def test_the_upload_the_migration_once_then_workers_dev_and_health(self):
        self.c.deploy("A1")
        name, meta, parts = self.fake.uploads[0]
        self.assertEqual(name, cf.TEST_NAME)
        self.assertEqual(meta["main_module"], "relay/worker.mjs")
        self.assertEqual(meta["bindings"], [{"type": "durable_object_namespace", "name": "ROOMS", "class_name": "RoomObject"}])
        self.assertEqual(meta["migrations"], {"new_tag": "v1", "new_sqlite_classes": ["RoomObject"]})
        self.assertEqual(parts["relay/worker.mjs"][0], "application/javascript+module")
        self.assertEqual(parts["web/learner.js"], ("text/plain", (cf.HERE / "web/learner.js").read_bytes()))
        self.assertIn("node_modules/rrweb/dist/rrweb.umd.min.cjs", parts)
        # every module the Worker imports is in the upload, by the path it is imported as
        self.assertEqual(sorted(parts), sorted(n for n, _, _ in cf.bundle()))
        self.c.deploy("A1")
        self.assertNotIn("migrations", self.fake.uploads[1][1], "the class exists: no second migration")
        url = self.c.workers_dev("A1")
        self.assertEqual(url, self.fake.url + f"/dev/{cf.TEST_NAME}.rich")
        self.assertEqual(self.fake.enabled, [(cf.TEST_NAME, {"enabled": True, "previews_enabled": False})])
        self.assertTrue(self.c.health(url, wait=5)["ok"])

    def test_never_the_live_relay(self):
        for live in cf.LIVE_NAMES:
            with self.assertRaisesRegex(cf.Failed, "live relay"):
                self.c.deploy("A1", name=live)
        self.assertFalse([c for c in self.fake.calls if c[0] == "PUT"])

    def test_no_workers_dev_name_yet(self):
        self.fake.sub = None
        with self.assertRaisesRegex(cf.Failed, "--subdomain"):
            self.c.workers_dev("A1")
        self.assertTrue(self.c.workers_dev("A1", subdomain="sparkt").endswith(f"{cf.TEST_NAME}.sparkt"))


if __name__ == "__main__":
    unittest.main()
