"""Get a Gmail refresh token for LeadSense, once, on your own computer.

    .venv\\Scripts\\python.exe docs\\tools\\gmail_auth.py

It asks for the OAuth client ID and secret of a "Desktop app" client from Google Cloud, opens Google's consent page
in your browser, and catches the answer on a one-off address on this computer (127.0.0.1, a random port). The token
it prints allows one thing only, sending mail as you (scope gmail.send): it can't read, list or delete your mail.
Put it in GMAIL_REFRESH_TOKEN on the server (Render: Environment), never in Git.

Uses PKCE and a random state, so a page that guessed the port couldn't swap in its own code.
"""

import base64
import getpass
import hashlib
import http.server
import json
import secrets
import sys
import urllib.parse
import urllib.request
import webbrowser

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/gmail.send"


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def consent_url(client_id: str, redirect_uri: str, state: str, challenge: str) -> str:
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })


def _wait_for_code(expected_state: str) -> tuple[http.server.HTTPServer, dict]:
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (the name http.server calls)
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if query.get("state", [""])[0] != expected_state:
                result["error"] = "state did not match"
            elif "code" in query:
                result["code"] = query["code"][0]
            else:
                result["error"] = query.get("error", ["no code"])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Done. You can close this tab and go back to the terminal.")

        def log_message(self, *args):  # keep the code out of the terminal
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    return server, result


def main() -> int:
    print("LeadSense: Gmail sign-in (send-only)\n")
    client_id = input("OAuth client ID: ").strip()
    client_secret = getpass.getpass("OAuth client secret (hidden): ").strip()
    if not client_id or not client_secret:
        print("Both are needed.")
        return 1

    state = secrets.token_urlsafe(24)
    verifier, challenge = _pkce()
    server, result = _wait_for_code(state)
    redirect_uri = f"http://127.0.0.1:{server.server_address[1]}"
    url = consent_url(client_id, redirect_uri, state, challenge)
    print("\nOpening Google in your browser. If it doesn't open, paste this address into it:\n")
    print(url + "\n")
    webbrowser.open(url)
    server.timeout = 300
    server.handle_request()
    server.server_close()
    if "code" not in result:
        print(f"No code came back: {result.get('error', 'timed out')}.")
        return 1

    body = urllib.parse.urlencode({
        "code": result["code"],
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    }).encode()
    request = urllib.request.Request(TOKEN_URL, data=body, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(request, timeout=20) as resp:  # noqa: S310 (a fixed https address)
            data = json.loads(resp.read(65_536))
    except Exception as exc:
        print(f"Google refused the exchange: {type(exc).__name__}.")
        return 1
    token = data.get("refresh_token") if isinstance(data, dict) else None
    if not token:
        print("Google gave no refresh token. Remove LeadSense's access at myaccount.google.com/permissions and retry.")
        return 1
    print("Done. Set these on the server (Render: your service, Environment), not in Git:\n")
    print(f"GMAIL_CLIENT_ID={client_id}")
    print("GMAIL_CLIENT_SECRET=<the secret you typed>")
    print(f"GMAIL_REFRESH_TOKEN={token}")
    print("GMAIL_SENDER=<the Gmail address you just signed in with>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
