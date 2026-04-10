"""One-time local OAuth flow to mint a Gmail refresh token.

Run from the repo root with the project venv active:

    uv run python scripts/authorize_gmail.py

Requires `credentials/client_secret.json` downloaded from the Google Cloud
Console (OAuth client type: Desktop). Writes `credentials/token.json` that the
bot loads at runtime.
"""

from __future__ import annotations

import sys
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    client_secret = repo_root / "credentials" / "client_secret.json"
    token_path = repo_root / "credentials" / "token.json"

    if not client_secret.exists():
        print(f"Missing {client_secret}", file=sys.stderr)
        print(
            "Download a Desktop OAuth client from the Google Cloud Console "
            "and save it at that path.",
            file=sys.stderr,
        )
        return 1

    flow = InstalledAppFlow.from_client_secrets_file(str(client_secret), SCOPES)
    creds = flow.run_local_server(port=0)

    token_path.write_text(creds.to_json())
    print(f"Wrote {token_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
