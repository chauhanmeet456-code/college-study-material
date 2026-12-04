"""One-time helper to obtain an offline Gmail API refresh token.

Reads GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET from the environment (or .env),
requests only the minimum scope ``https://www.googleapis.com/auth/gmail.send``,
and prints the resulting ``GMAIL_REFRESH_TOKEN`` for local/Render configuration.

Usage:
    python scripts/generate_gmail_token.py
"""
import os
import sys

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, root)

from google_auth_oauthlib.flow import InstalledAppFlow
from config import Config
from utils.gmail_service import GMAIL_SEND_SCOPE


def main():
    client_id = (Config.GOOGLE_CLIENT_ID or '').strip()
    client_secret = (Config.GOOGLE_CLIENT_SECRET or '').strip()

    if not client_id or not client_secret or 'ENTER_YOUR_' in client_id:
        print(
            'Error: Configure valid GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET '
            'in your environment or .env file first.'
        )
        sys.exit(1)

    client_config = {
        'installed': {
            'client_id': client_id,
            'client_secret': client_secret,
            'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
            'token_uri': 'https://oauth2.googleapis.com/token',
            'redirect_uris': ['http://localhost'],
        }
    }

    flow = InstalledAppFlow.from_client_config(
        client_config,
        scopes=[GMAIL_SEND_SCOPE],
    )
    creds = flow.run_local_server(
        port=8080,
        access_type='offline',
        prompt='consent',
    )

    if not creds.refresh_token:
        print(
            'Warning: Google did not return a refresh token. Revoke prior '
            'consent for this app in Google Account Permissions and re-run.'
        )
        sys.exit(1)

    print('\nGmail API OAuth authorization succeeded!')
    print('Scope granted:', GMAIL_SEND_SCOPE)
    print('\nAdd this to your Render Environment Variables (never commit to Git):')
    print(f'GMAIL_REFRESH_TOKEN={creds.refresh_token}')


if __name__ == '__main__':
    main()
