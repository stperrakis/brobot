"""Connect your Google account without the dashboard. Run where BroBot is installed:

    .venv/bin/python -m scripts.google_auth          read-only (for dry-run mode)
    .venv/bin/python -m scripts.google_auth --reports  may also put reports in your inbox
    .venv/bin/python -m scripts.google_auth --live   may also change labels and events
"""
import argparse
import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from app.config import get_config
from app.container import build_services
from app.services.account import known_address, save_address
from app.services.google_auth import GoogleNotConnected
from app.services.google_connect import WAIT_SECONDS
from app.services.retry import TemporaryError

PORT = 8765
REDIRECT = f"http://127.0.0.1:{PORT}/"


def wait_for_code(state: str) -> str:
    result: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            valid = secrets.compare_digest(query.get("state", ""), state)
            if valid:
                result.update(query)
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Done. You can close this tab and return to the terminal."
                             if valid else b"Unexpected request.")

        def log_message(self, *args):
            """Keep the authorization code out of the terminal."""

    with HTTPServer(("127.0.0.1", PORT), Handler) as server:
        server.timeout = 5
        end = time.monotonic() + WAIT_SECONDS
        while not result and time.monotonic() < end:
            server.handle_request()
    if "code" not in result:
        raise SystemExit(f"Not connected: {result.get('error', 'timed out')}")
    return result["code"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--reports", action="store_true")
    chosen = parser.parse_args()
    services = build_services(get_config())
    try:
        attempt = services.connect.begin(
            "live" if chosen.live else "reports" if chosen.reports else "read", REDIRECT)
        print(f"1. On your computer, keep this running:\n\n   ssh -N -L {PORT}:127.0.0.1:{PORT} USER@HOST\n\n"
              f"2. Open this address in your computer's browser:\n\n   {attempt.url()}\n", flush=True)
        code = wait_for_code(attempt.state)
        address, _ = services.connect.finish(attempt.state, code, known_address(services))
    except (GoogleNotConnected, TemporaryError) as error:
        raise SystemExit(f"Not connected: {error}") from error
    save_address(services, address)
    print("Google is connected.")


if __name__ == "__main__":
    main()
