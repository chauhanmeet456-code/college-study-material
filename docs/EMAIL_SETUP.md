# Gmail API Email Configuration Guide - StudyHub

## Overview
StudyHub sends all transactional emails (Login OTP, OTP Resend, Password Reset, Admin Password Reset, Account Deletion OTP, and Session/Deletion Notifications) through **Google's official Gmail API over HTTPS (port 443)**.

Legacy Gmail SMTP ports (25, 465, 587) are completely removed so StudyHub runs reliably on the Render Free Plan.

---

## Required Environment Variables

| Variable | Feature | Purpose |
|---|---|---|
| `GMAIL_CLIENT_ID` | Gmail API | Dedicated Google Cloud OAuth 2.0 Client ID for Gmail email sending |
| `GMAIL_CLIENT_SECRET` | Gmail API | Dedicated Google Cloud OAuth 2.0 Client Secret for Gmail email sending |
| `GMAIL_REFRESH_TOKEN` | Gmail API | Offline OAuth 2.0 refresh token authorized for `https://www.googleapis.com/auth/gmail.send` |
| `GMAIL_SENDER_EMAIL` | Gmail API | Your Gmail address (e.g., `your_email@gmail.com`) |
| `GMAIL_API_TIMEOUT` | Gmail API | Optional HTTPS request timeout in seconds (default: `15`) |
| `GOOGLE_CLIENT_ID` | Continue with Google | Separate Google Cloud OAuth 2.0 Web Client ID for user Sign-In |
| `GOOGLE_CLIENT_SECRET` | Continue with Google | Separate Google Cloud OAuth 2.0 Web Client Secret for user Sign-In |

> **Important:** Gmail API email sending (`utils/gmail_service.py`) uses `GMAIL_CLIENT_ID` and `GMAIL_CLIENT_SECRET`, completely separated from "Continue with Google" Sign-In (`utils/google_oauth.py`), which uses `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.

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
4. Under **Scopes**, click **Add or Remove Scopes** and add only the minimum required scope for Gmail sending:
   - `https://www.googleapis.com/auth/gmail.send`
   (Your separate Google Sign-In client requests `openid email profile` automatically.)
5. While in **Testing** publishing status, add your `GMAIL_SENDER_EMAIL` under **Test users** (or publish the app to **In production**; refresh tokens in Testing status expire after 7 days unless published).

### 3. Create Separate OAuth 2.0 Credentials

1. **Gmail API OAuth Client (`GMAIL_CLIENT_ID` / `GMAIL_CLIENT_SECRET`):**
   - Go to **APIs & Services -> Credentials -> Create Credentials -> OAuth client ID**.
   - Choose **Desktop app** (or **Web application** with `http://localhost:8080/` in **Authorized redirect URIs**) for generating your offline Gmail refresh token.
   - Copy the **Client ID** (`GMAIL_CLIENT_ID`) and **Client Secret** (`GMAIL_CLIENT_SECRET`).
2. **Continue with Google Sign-In OAuth Client (`GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`):**
   - Create a separate **Web application** OAuth 2.0 client ID.
   - Add `https://college-study-material.onrender.com/google/callback` (and `http://127.0.0.1:5000/google/callback` for local testing) to **Authorized redirect URIs**.
   - Copy the **Client ID** (`GOOGLE_CLIENT_ID`) and **Client Secret** (`GOOGLE_CLIENT_SECRET`).

### 4. Obtain an Offline Refresh Token
Set `GMAIL_CLIENT_ID` and `GMAIL_CLIENT_SECRET` in your local `.env` (or terminal environment) and run:

```bash
python scripts/generate_gmail_token.py
```

1. Sign in with the Gmail account matching `GMAIL_SENDER_EMAIL`.
2. Grant the requested permission (`Send email on your behalf` — `https://www.googleapis.com/auth/gmail.send`).
3. Copy the printed `GMAIL_REFRESH_TOKEN`.

### 5. Configure Credentials Securely on Render
In your Render Web Service dashboard (**Environment -> Environment Variables**):
- **Gmail API (OTP & notifications):**
  - `GMAIL_CLIENT_ID` = `<your-gmail-oauth-client-id>`
  - `GMAIL_CLIENT_SECRET` = `<your-gmail-oauth-client-secret>`
  - `GMAIL_REFRESH_TOKEN` = `<your-offline-refresh-token>`
  - `GMAIL_SENDER_EMAIL` = `<your-gmail-address>`
- **Continue with Google Sign-In:**
  - `GOOGLE_CLIENT_ID` = `<your-google-login-client-id>`
  - `GOOGLE_CLIENT_SECRET` = `<your-google-login-client-secret>`

Never commit `.env`, refresh tokens, or client secrets to Git.

---

## Testing Without Email Credentials

If any of the four Gmail API variables are missing, `OTPManager.is_configured()` returns `False`:
1. Login/OTP routes display `"We couldn't send the verification code. Please try again later."`
2. `/api/send-otp` returns `503`.
3. Notification jobs stay safely queued (`pending`) for future worker processing.
4. Automated tests mock Gmail API HTTP requests (`tests/test_gmail_api_service.py` and `tests/tests_smtp_resilience.py`) without calling live Google APIs.
