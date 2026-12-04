# Gmail API Email Configuration Guide - StudyHub

## Overview
StudyHub sends all transactional emails (Login OTP, OTP Resend, Password Reset, Admin Password Reset, Account Deletion OTP, and Session/Deletion Notifications) through **Google's official Gmail API over HTTPS (port 443)**.

Legacy Gmail SMTP ports (25, 465, 587) are completely removed so StudyHub runs reliably on the Render Free Plan.

---

## Required Environment Variables

| Variable | Purpose |
|---|---|
| `GOOGLE_CLIENT_ID` | Google Cloud OAuth 2.0 Client ID |
| `GOOGLE_CLIENT_SECRET` | Google Cloud OAuth 2.0 Client Secret |
| `GMAIL_REFRESH_TOKEN` | Offline OAuth 2.0 refresh token authorized for `https://www.googleapis.com/auth/gmail.send` |
| `GMAIL_SENDER_EMAIL` | Your Gmail address (e.g., `your_email@gmail.com`) |
| `GMAIL_API_TIMEOUT` | Optional HTTPS request timeout in seconds (default: `15`) |

> **Note:** Gmail sending OAuth uses standalone offline credentials in `utils/gmail_service.py` and remains completely separate from user Google Sign-In (`utils/google_oauth.py`).

---

## Step-by-Step Google Cloud & OAuth Setup

### 1. Enable the Gmail API
1. Open [Google Cloud Console](https://console.cloud.google.com/).
2. Select or create your StudyHub project.
3. Go to **APIs & Services -> Library**.
4. Search for **Gmail API** and click **Enable**.

### 2. Configure the OAuth Consent Screen
1. Go to **APIs & Services -> OAuth consent screen**.
2. Choose **External** (or Internal for Google Workspace) and click **Create**.
3. Fill in **App name** (`StudyHub`), **User support email**, and **Developer contact information**.
4. Under **Scopes**, click **Add or Remove Scopes** and add only the minimum required scope:
   - `https://www.googleapis.com/auth/gmail.send`
5. While in **Testing** publishing status, add your `GMAIL_SENDER_EMAIL` under **Test users** (or publish the app for production if required; note that refresh tokens in Testing status expire after 7 days unless the consent screen is published to **In production**).

### 3. Create OAuth 2.0 Credentials
1. Go to **APIs & Services -> Credentials -> Create Credentials -> OAuth client ID**.
2. Choose **Web application** (if sharing with your web login client) or **Desktop app** (for generating the refresh token locally):
   - If using **Web application**, add `http://localhost:8080/` (or the port used during token generation) to **Authorized redirect URIs**, alongside your Render Google Login callback `https://college-study-material.onrender.com/google/callback`.
3. Copy the **Client ID** (`GOOGLE_CLIENT_ID`) and **Client Secret** (`GOOGLE_CLIENT_SECRET`).

### 4. Obtain an Offline Refresh Token
Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in your local `.env` (or terminal environment) and run:

```bash
python scripts/generate_gmail_token.py
```

1. Sign in with the Gmail account matching `GMAIL_SENDER_EMAIL`.
2. Grant the requested permission (`Send email on your behalf` — `https://www.googleapis.com/auth/gmail.send`).
3. Copy the printed `GMAIL_REFRESH_TOKEN`.

### 5. Configure Credentials Securely on Render
In your Render Web Service dashboard (**Environment -> Environment Variables**):
- `GOOGLE_CLIENT_ID` = `<your-client-id>`
- `GOOGLE_CLIENT_SECRET` = `<your-client-secret>`
- `GMAIL_REFRESH_TOKEN` = `<your-offline-refresh-token>`
- `GMAIL_SENDER_EMAIL` = `<your-gmail-address>`

Never commit `.env`, refresh tokens, or client secrets to Git.

---

## Testing Without Email Credentials

If any of the four Gmail API variables are missing, `OTPManager.is_configured()` returns `False`:
1. Login/OTP routes display `"We couldn't send the verification code. Please try again later."`
2. `/api/send-otp` returns `503`.
3. Notification jobs stay safely queued (`pending`) for future worker processing.
4. Automated tests mock Gmail API HTTP requests (`tests/test_gmail_api_service.py` and `tests/tests_smtp_resilience.py`) without calling live Google APIs.
