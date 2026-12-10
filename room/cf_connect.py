"""The relay on a Cloudflare account through OAuth, as Spark would do it for a colleague.
This is the test of that design, with a PRIVATE OAuth client on the developer's own account: it deploys a TEST relay
(spark-room-relay-oauth-test), never the live one (spark-room-relay).

    python3 room/cf_connect.py connect --client-id <id>    consent in the browser, the tokens into the Keychain,
                                                           the scopes the token has, the accounts it reaches
    python3 room/cf_connect.py deploy [--subdomain <name>] the test relay uploaded through the Workers REST API,
                                                           on workers.dev, /health checked
    python3 room/cf_connect.py status                      what is stored (never the tokens), the relay's /health
    python3 room/cf_connect.py forget                      the tokens revoked and taken out of the Keychain

The flow (developers.cloudflare.com/fundamentals/oauth/, read 2026-12-06): Authorization Code with PKCE (S256) and no
client secret (token_endpoint_auth_method "none", for a desktop app); the consent page at dash.cloudflare.com/oauth2/auth,
the code exchanged at dash.cloudflare.com/oauth2/token; the redirect caught on this Mac at a fixed loopback address,
http://127.0.0.1:47613/oauth/callback. The access token is used as a Bearer token on api.cloudflare.com/client/v4.

The tokens are kept in the login Keychain (service "Spark Cloudflare (test)", account: the client ID), written through
`security -i` on its standard input so they never appear in a process list, and never printed or logged. In the app,
Electron's safeStorage (also the Keychain) takes this place.

Standard library only. Every address can be pointed elsewhere for the tests (room/test/test_cf_connect.py).
"""
import argparse
import base64
import hashlib
import http.server
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
DASH = "https://dash.cloudflare.com"
API = "https://api.cloudflare.com/client/v4"
DEV_URL = "https://{name}.{sub}.workers.dev"
PORT, CALLBACK = 47613, "/oauth/callback"
TEST_NAME = "spark-room-relay-oauth-test"
LIVE_NAMES = {"spark-room-relay"}  # the live relay: this script never touches it
SERVICE = "Spark Cloudflare (test)"
# Exactly the scopes ticked on the client "Spark (testing)" (2026-12-07): asking for one the client lacks is
# refused with `invalid_scope` before any page shows. Workers Admin uploads the script with its Durable Object
# migration and puts it on workers.dev; offline_access brings the refresh token. NodeGX measured the same names on
# its own private client (OpenNoodl phase-135 ODT-000, 2026-11-07): `workers-scripts.admin` = the dashboard's
# Workers → Admin, a loopback redirect accepted (its port matched loosely), tokens of 3599 s, a refresh that rotates
# the refresh token. NodeGX also had Account Settings Read; whether GET /accounts needs it is not known, so `connect`
# says so if the list is refused, and `deploy --account <id>` goes on without it.
SCOPES = ["workers-scripts.admin", "user-details.read", "offline_access"]


class Failed(Exception):
    pass


def b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def pkce(verifier: str | None = None) -> tuple[str, str]:
    """RFC 7636: a fresh verifier (43 characters) and its S256 challenge."""
    verifier = verifier or b64url(secrets.token_bytes(32))
    return verifier, b64url(hashlib.sha256(verifier.encode()).digest())


class Keychain:
    """The tokens in the login Keychain, by `security`. Written on its standard input: never on a command line."""

    def __init__(self, service: str = SERVICE):
        self.service = service

    def save(self, account: str, value: dict) -> None:
        secret = json.dumps(value).replace("\\", "\\\\").replace('"', '\\"')
        cmd = f'add-generic-password -U -s "{self.service}" -a "{account}" -w "{secret}"\n'
        r = subprocess.run(["security", "-i"], input=cmd, capture_output=True, text=True, timeout=30)
        if r.returncode or "error" in (r.stderr or "").lower():
            raise Failed("the Keychain did not take the tokens")  # its own message could quote the command

    def load(self, account: str) -> dict | None:
        r = subprocess.run(["security", "find-generic-password", "-s", self.service, "-a", account, "-w"],
                           capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None

    def delete(self, account: str) -> None:
        subprocess.run(["security", "delete-generic-password", "-s", self.service, "-a", account],
                       capture_output=True, timeout=30)


def bundle(repo: Path = HERE) -> list[tuple[str, bytes, str]]:
    """The Worker as the Workers API takes it: every module by its path, the way relay/worker.mjs imports them (the
    .mjs as ES modules, the page's files and rrweb as text, as wrangler.toml's Text rule does)."""
    import re
    out, todo, seen = [], ["relay/worker.mjs"], set()
    while todo:
        name = todo.pop(0)
        if name in seen:
            continue
        seen.add(name)
        data = (repo / name).read_bytes()
        if name.endswith(".mjs"):
            out.append((name, data, "application/javascript+module"))
            for ref in re.findall(r"""^import\s[^'"]*['"](\.[^'"]+)['"]""", data.decode(), re.M):
                todo.append(os.path.normpath(os.path.join(os.path.dirname(name), ref)))
        else:
            out.append((name, data, "text/plain"))
    return out


def multipart(metadata: dict, parts: list[tuple[str, bytes, str]]) -> tuple[bytes, str]:
    boundary = "spark-" + uuid.uuid4().hex
    body = b""
    for name, data, ctype in [("metadata", json.dumps(metadata).encode(), "application/json")] + parts:
        fn = "" if name == "metadata" else f'; filename="{name}"'
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"{fn}\r\n"
                 f"Content-Type: {ctype}\r\n\r\n").encode() + data + b"\r\n"
    return body + f"--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


class Cloudflare:
    def __init__(self, client_id: str, dash: str = DASH, api: str = API, dev_url: str = DEV_URL,
                 store=None, opener=webbrowser.open, port: int = PORT, host: str = "127.0.0.1", say=print):
        self.client_id, self.dash, self.api, self.dev_url = client_id, dash.rstrip("/"), api.rstrip("/"), dev_url
        self.store, self.opener, self.port, self.host, self.say = store if store is not None else Keychain(), opener, port, host, say
        self.redirect = f"http://{host}:{port}{CALLBACK}"
        self.tok = None

    # ---------- the consent ----------
    def consent_url(self, challenge: str, state: str, scopes=SCOPES) -> str:
        q = {"response_type": "code", "client_id": self.client_id, "redirect_uri": self.redirect,
             "scope": " ".join(scopes), "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
        return f"{self.dash}/oauth2/auth?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)

    def wait_for_code(self, state: str, timeout: float = 300, ready=None) -> str:
        """The browser comes back to the loopback address: its code, once the state matches. One request answered."""
        got = {}

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                q = dict(urllib.parse.parse_qsl(u.query))
                if u.path != CALLBACK:
                    self.send_response(404); self.end_headers(); return
                if q.get("state") != state:
                    got["error"] = "the answer did not carry this request's state (not ours, or replayed)"
                elif "error" in q:
                    got["error"] = f"Cloudflare said: {q['error']} {q.get('error_description', '')}".strip()
                elif "code" in q:
                    got["code"] = q["code"]
                else:
                    got["error"] = "the answer had no code"
                page = ("Spark is connected to Cloudflare. You can close this tab." if "code" in got
                        else "Spark was not connected: " + got["error"])
                body = f"<!doctype html><meta charset=utf-8><title>Spark</title><p style='font:18px system-ui;margin:40px'>{page}</p>".encode()
                self.send_response(200 if "code" in got else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        try:
            srv = http.server.HTTPServer((self.host if self.host != "localhost" else "127.0.0.1", self.port), H)
        except OSError as e:
            raise Failed(f"port {self.port} is in use on this Mac: the redirect address is fixed, so close what uses it ({e})")
        srv.timeout = 1
        if ready:
            ready()
        end = time.time() + timeout
        try:
            while not got and time.time() < end:
                srv.handle_request()
        finally:
            srv.server_close()
        if "error" in got:
            raise Failed(got["error"])
        if "code" not in got:
            raise Failed("no answer from the browser in time")
        return got["code"]

    def connect(self, scopes=SCOPES, timeout: float = 300) -> dict:
        verifier, challenge = pkce()
        state = b64url(secrets.token_bytes(16))
        url = self.consent_url(challenge, state, scopes)
        box, ready = {}, threading.Event()

        def catch():  # the loopback listener, up before the browser opens
            try:
                box["code"] = self.wait_for_code(state, timeout, ready=ready.set)
            except Failed as e:
                box["error"] = str(e)
                ready.set()
        t = threading.Thread(target=catch, daemon=True)
        t.start()
        ready.wait(5)
        if "error" in box:
            raise Failed(box["error"])
        self.say("Opening Cloudflare's consent page in the browser. Sign in, choose the account, Allow.")
        self.opener(url)
        t.join(timeout + 5)
        if "code" not in box:
            raise Failed(box.get("error", "no answer from the browser in time"))
        tok = self.token({"grant_type": "authorization_code", "code": box["code"], "redirect_uri": self.redirect,
                          "client_id": self.client_id, "code_verifier": verifier})
        self.store.save(self.client_id, tok)
        self.tok = tok
        return tok

    # ---------- the tokens ----------
    def token(self, form: dict) -> dict:
        req = urllib.request.Request(f"{self.dash}/oauth2/token", data=urllib.parse.urlencode(form).encode(),
                                     headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                j = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise Failed(f"the token exchange was refused ({e.code}): {_brief(e)}") from None
        if "access_token" not in j:
            raise Failed("the token answer had no access token")
        j["expires_at"] = int(time.time()) + int(j.get("expires_in") or 3600)
        return {k: j[k] for k in ("access_token", "refresh_token", "expires_at", "scope", "token_type") if k in j}

    def load(self) -> dict:
        tok = self.tok or self.store.load(self.client_id)
        if not tok:
            raise Failed("not connected yet: run `connect` first")
        if tok["expires_at"] - 60 < time.time():
            if not tok.get("refresh_token"):
                raise Failed("the access token has expired and there is no refresh token: run `connect` again")
            new = self.token({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": self.client_id})
            new.setdefault("refresh_token", tok["refresh_token"])
            self.store.save(self.client_id, new)
            tok = new
        self.tok = tok
        return tok

    def forget(self) -> None:
        tok = self.tok or self.store.load(self.client_id)
        if tok:
            for kind in ("refresh_token", "access_token"):
                if tok.get(kind):
                    try:
                        urllib.request.urlopen(urllib.request.Request(f"{self.dash}/oauth2/revoke", data=urllib.parse.urlencode(
                            {"token": tok[kind], "token_type_hint": kind, "client_id": self.client_id}).encode()), timeout=30).close()
                    except (urllib.error.URLError, OSError):
                        pass
        self.store.delete(self.client_id)
        self.tok = None

    # ---------- the API ----------
    def call(self, method: str, path: str, body=None, data: bytes | None = None, ctype: str | None = None, ok404=False):
        tok = self.load()
        headers = {"Authorization": f"Bearer {tok['access_token']}", "Accept": "application/json"}
        if body is not None:
            data, ctype = json.dumps(body).encode(), "application/json"
        if ctype:
            headers["Content-Type"] = ctype
        req = urllib.request.Request(self.api + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                j = json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if ok404 and e.code == 404:
                return None
            raise Failed(f"{method} {path}: {e.code} {_brief(e)}") from None
        if j.get("success") is False:
            raise Failed(f"{method} {path}: {j.get('errors')}")
        return j.get("result")

    def scopes(self) -> list:
        return self.call("GET", "/oauth/scopes") or []

    def accounts(self) -> list:
        return self.call("GET", "/accounts") or []

    def deploy(self, account: str, name: str = TEST_NAME, repo: Path = HERE) -> dict:
        if name in LIVE_NAMES:
            raise Failed(f"{name} is the live relay: this test deploys {TEST_NAME} only")
        scripts = self.call("GET", f"/accounts/{account}/workers/scripts") or []
        mine = next((s for s in scripts if s.get("id") == name), None)
        meta = {"main_module": "relay/worker.mjs", "compatibility_date": "2025-09-01",
                "bindings": [{"type": "durable_object_namespace", "name": "ROOMS", "class_name": "RoomObject"}]}
        # the Durable Object's class made with SQLite storage, the first time only (wrangler.toml's [[migrations]])
        if not mine or mine.get("migration_tag") != "v1":
            meta["migrations"] = {"new_tag": "v1", "new_sqlite_classes": ["RoomObject"]}
        body, ctype = multipart(meta, bundle(repo))
        return self.call("PUT", f"/accounts/{account}/workers/scripts/{name}", data=body, ctype=ctype)

    def workers_dev(self, account: str, name: str = TEST_NAME, subdomain: str | None = None) -> str:
        sub = (self.call("GET", f"/accounts/{account}/workers/subdomain", ok404=True) or {}).get("subdomain")
        if not sub:
            if not subdomain:
                raise Failed("this account has no workers.dev subdomain yet: give one with --subdomain <name>")
            sub = self.call("PUT", f"/accounts/{account}/workers/subdomain", body={"subdomain": subdomain})["subdomain"]
        self.call("POST", f"/accounts/{account}/workers/scripts/{name}/subdomain", body={"enabled": True, "previews_enabled": False})
        return self.dev_url.format(name=name, sub=sub)

    def health(self, url: str, wait: float = 120) -> dict:
        end, last = time.time() + wait, None
        while time.time() < end:
            try:
                with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=10) as r:
                    j = json.loads(r.read())
                    if j.get("ok"):
                        return j
            except (urllib.error.URLError, OSError, ValueError) as e:
                last = e
            time.sleep(3)  # a new workers.dev address takes a little while to answer
        raise Failed(f"{url}/health did not answer ok in {int(wait)} s ({last})")


def _brief(e: urllib.error.HTTPError) -> str:
    try:
        return e.read().decode(errors="replace")[:300]
    except OSError:
        return ""


CONFIG = Path(os.environ.get("SPARK_WORK") or "~/Spark").expanduser() / "_cf_test.json"  # no secrets: ids only


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("connect"); c.add_argument("--client-id"); c.add_argument("--scopes", default=" ".join(SCOPES))
    c.add_argument("--localhost", action="store_true", help="the redirect as http://localhost:47613/oauth/callback")
    d = sub.add_parser("deploy"); d.add_argument("--account"); d.add_argument("--subdomain")
    sub.add_parser("status"); sub.add_parser("forget")
    a = ap.parse_args(argv)
    cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    client_id = getattr(a, "client_id", None) or cfg.get("client_id")
    if not client_id:
        ap.error("--client-id: the OAuth client's ID, from Cloudflare (Manage Account → OAuth clients)")
    cf = Cloudflare(client_id, host="localhost" if getattr(a, "localhost", False) else "127.0.0.1")
    try:
        if a.cmd == "connect":
            tok = cf.connect(a.scopes.split())
            cfg["client_id"] = client_id
            print(f"Connected. The tokens are in the Keychain ({SERVICE}). Granted: {tok.get('scope', '(not said)')}; "
                  f"expires in {round((tok['expires_at'] - time.time()) / 60)} min; refresh token: {'yes' if tok.get('refresh_token') else 'no'}.")
            try:
                sc = cf.scopes()
                print(f"\nThe scopes Cloudflare offers ({len(sc)}):")
                for s in sc:
                    print(f"  {s.get('id')}  {s.get('name')}")
            except Failed as e:
                print(f"\nThe scope list could not be read with this token: {e}")
            CONFIG.write_text(json.dumps(cfg, indent=1))
            try:
                acc = cf.accounts()
            except Failed as e:
                acc = None
                print(f"\nThe accounts could not be listed ({e}). Give the account to deploy: --account <id> (the long id in"
                      " the dashboard's address, dash.cloudflare.com/<id>/…), or tick Account Settings → Read on the client"
                      " and connect again.")
            if acc is not None:
                print("\nThe accounts this token reaches:" if acc else "\nNo account reachable with this token.")
            for x in acc or []:
                print(f"  {x['id']}  {x.get('name')}")
            if acc and len(acc) == 1:
                cfg["account"] = acc[0]["id"]
            CONFIG.write_text(json.dumps(cfg, indent=1))
        elif a.cmd == "deploy":
            account = a.account or cfg.get("account")
            if not account:
                raise Failed("which account? --account <id> (connect lists them)")
            r = cf.deploy(account)
            print(f"Uploaded {TEST_NAME} ({(r or {}).get('etag', '')[:12] or 'ok'}).")
            url = cf.workers_dev(account, subdomain=a.subdomain)
            print(f"On {url}; waiting for /health…")
            print("Healthy:", cf.health(url))
            cfg.update(account=account, url=url)
            CONFIG.write_text(json.dumps(cfg, indent=1))
        elif a.cmd == "status":
            tok = cf.store.load(client_id)
            print(f"client {client_id}; tokens in the Keychain: {'yes' if tok else 'no'}"
                  + (f", expire {time.strftime('%H:%M', time.localtime(tok['expires_at']))}, refresh: {'yes' if tok.get('refresh_token') else 'no'}" if tok else ""))
            if cfg.get("url"):
                print(cfg["url"], cf.health(cfg["url"], wait=10))
        elif a.cmd == "forget":
            cf.forget()
            print("Revoked and taken out of the Keychain.")
    except Failed as e:
        print("Not done:", e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
