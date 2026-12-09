# 3rd Year StudyHub

A complete, modern, responsive College Study Material Management Platform built with Flask.
Supports explicitly configured SQLite (optional local development), PostgreSQL/NeonDB, and MySQL.

## Features

- **Student Portal**: Register, login, browse subjects, live search suggestions, view materials, download files, bookmark favorites, manage profile, and receive persistent real-time notifications
- **Admin Panel**: Complete dashboard with subject management, material upload/management, user management, contact messages, announcements, categories, and statistics
- **Database-Driven**: All subjects, materials, and categories managed from Admin Panel
- **Multi-Database Support**: explicitly selected SQLite (optional local development), PostgreSQL/NeonDB, and MySQL
- **Responsive Design**: Works on mobile, tablet, and desktop with dark mode support
- **PDF Viewer**: Multi-page continuous vertical scroll viewer powered by local PDF.js v3.11.174, featuring a custom dark-themed right-side scrollbar, on-demand lazy canvas/text-layer rendering, text selection and copying, document-wide keyword search with synchronized multi-page jump, and responsive zoom/fit-width controls without external CDN dependencies
- **Announcements**: Admin-published announcements are persisted as private user notifications and delivered in real time
- **Cookie consent**: Necessary session/security cookies remain enabled; optional display preferences are opt-in
- **Social previews**: Public pages include page-aware Open Graph and Twitter/X metadata with a configurable canonical HTTPS origin
- **Google sign-in**: Optional Google OpenID Connect login and registration using verified email claims and the existing server-side session policy
- **Secure**: Password hashing, session management, file upload validation, environment variables for credentials

## Technology Stack

- **Backend**: Python 3.8+, Flask 3.0
- **Database**: SQLite (development), PostgreSQL/NeonDB (production), MySQL
- **Frontend**: HTML5, CSS3, Bootstrap 5, JavaScript (Vanilla), Socket.IO client, Font Awesome 6
- **Real time**: Flask-SocketIO with the threading backend and notification polling fallback
- **Production**: Gunicorn
- **PostgreSQL Driver**: psycopg (v3)

## Project Structure

```
college-study-material/
├── app.py                    # Flask application factory and entry point
├── config.py                 # Environment and application configuration
├── init_sqlite.py            # Local SQLite schema initializer
├── init_postgres.py          # PostgreSQL schema initializer
├── migrate_to_postgres.py    # SQLite → PostgreSQL migration utility
├── migrate_materials_to_b2.py # Backblaze B2 material migration utility
├── requirements.txt          # Python dependencies
├── Procfile                  # Render/Gunicorn process entry
├── pytest.ini                # Pytest discovery configuration
├── .env.example              # Environment variable template
├── .env                      # Local secrets (gitignored; never edit or commit)
├── models/
│   ├── __init__.py
│   ├── user.py
│   ├── admin.py
│   ├── subject.py
│   ├── material.py
│   ├── message.py
│   ├── notification.py
│   ├── oauth_account.py
│   ├── session.py
│   └── settings.py
├── routes/
│   ├── __init__.py
│   ├── main.py
│   ├── auth.py
│   ├── user.py
│   └── admin.py
├── templates/
│   ├── base.html
│   ├── index.html
│   ├── subjects.html
│   ├── subject_details.html
│   ├── material_details.html
│   ├── pdf_viewer.html
│   ├── search.html
│   ├── explore.html
│   ├── notes.html
│   ├── assignments.html
│   ├── books.html
│   ├── practicals.html
│   ├── question_papers.html
│   ├── important_questions.html
│   ├── syllabus.html
│   ├── about.html
│   ├── contact.html
│   ├── privacy_policy.html
│   ├── terms_of_service.html
│   ├── cookie_policy.html
│   ├── partials/
│   │   ├── cookie_consent.html
│   │   └── social_metadata.html
│   ├── auth/
│   │   ├── login.html
│   │   ├── register.html
│   │   ├── forgot_password.html
│   │   └── reset_password.html
│   ├── admin/
│   │   ├── base.html
│   │   ├── login.html
│   │   ├── dashboard.html
│   │   ├── subjects.html
│   │   ├── add_subject.html
│   │   ├── edit_subject.html
│   │   ├── add_material.html
│   │   ├── edit_material.html
│   │   ├── materials.html
│   │   ├── users.html
│   │   ├── user_detail.html
│   │   ├── messages.html
│   │   ├── message_detail.html
│   │   ├── categories.html
│   │   ├── announcements.html
│   │   ├── settings.html
│   │   ├── profile.html
│   │   ├── forgot_password.html
│   │   ├── reset_password.html
│   │   ├── deleted_users.html
│   │   ├── deletion_requests.html
│   │   ├── user_security.html
│   │   ├── user_login_history.html
│   │   ├── audit_log.html
│   │   └── failed_attempts.html
│   └── user/
│       ├── profile.html
│       ├── favorites.html
│       ├── notifications.html
│       ├── confirm_delete_account.html
│       └── login_history.html
├── static/
│   ├── 404.html
│   ├── 500.html
│   ├── 403.html
│   ├── offline.html
│   ├── manifest.webmanifest
│   ├── service-worker.js
│   ├── css/
│   │   ├── auth-oauth.css
│   │   ├── cookie-consent.css
│   │   ├── skeleton.css
│   │   ├── studyhub-admin.css
│   │   ├── studyhub-auth.css
│   │   └── studyhub-shell.css
│   ├── js/
│   │   ├── pwa.js
│   │   ├── studyhub.js
│   │   ├── pdf.min.js             # Standalone PDF.js renderer
│   │   └── pdf.worker.min.js      # PDF.js web worker
│   ├── favicons/
│   ├── images/                # og-studyhub.png (1200 x 630 default preview)
│   └── uploads/
│       ├── assignments/
│       ├── books/             # tracked with .gitkeep
│       ├── important_questions/ # tracked with .gitkeep
│       ├── notes/             # tracked with .gitkeep
│       ├── other/             # tracked with .gitkeep
│       ├── practicals/
│       ├── profiles/
│       ├── question_papers/   # tracked with .gitkeep
│       └── syllabus/          # tracked with .gitkeep
├── utils/
│   ├── database.py            # Database abstraction layer (SQLite/PostgreSQL/MySQL)
│   ├── storage.py             # Private Backblaze B2 S3-compatible storage
│   ├── auth.py
│   ├── notifications.py
│   ├── decorators.py
│   ├── device.py
│   ├── guest_activity.py
│   ├── helpers.py
│   ├── otp.py
│   ├── security.py
│   ├── realtime.py
│   ├── notification_worker.py
│   ├── cookie_consent.py
│   ├── google_oauth.py
│   └── seo.py
├── scripts/                  # Standalone diagnostic & maintenance tools
│   ├── diagnostic_login.py    # Standalone login diagnostic script
│   └── diagnostic_cursor.py   # Standalone cursor wrapper diagnostic
├── instance/
│   ├── college_study.sqlite        # SQLite database (primary local dev/testing)
│   ├── college_study.sqlite.bak    # SQLite backup
│   └── studyhub-local.sqlite       # Synchronized local SQLite fallback
├── tests/
│   ├── conftest.py                 # Pytest fixtures and app factory
│   ├── test_*.py                   # 9 unit test suites
│   └── tests_*.py                  # 8 integration test suites (267 automated tests)
├── docs/
│   ├── README.md
│   ├── DATABASE_SETUP.md
│   ├── SETUP.md
│   ├── TESTING.md
│   ├── PERFORMANCE_OPTIMIZATION_REPORT.md
│   ├── SEO_PWA_PERFORMANCE_REPORT.md
│   ├── CLEANUP_INVENTORY.md
│   ├── CLEANUP_INVENTORY_REPORT.md
│   └── other maintained setup, design, and recovery documents
├── reports/                  # Migration reports and recovery records
├── backups/                  # Protected local recovery and pre-change copies
├── scratch/                  # Temporary diagnostics and browser captures; not runtime code
├── venv/                     # Local virtual environment (not deployed)
├── .kilo/                    # Preserved developer agent/worktree configuration
└── .git/                     # Repository metadata
```

Python source belongs in `app.py`, `routes/`, `models/`, or `utils/`.
Maintained automated tests belong in `tests/`. Jinja templates belong in
`templates/`, static assets in `static/css/`, `static/js/`, `static/images/`,
and `static/favicons/`, and database migration tools remain at the project root
as documented here and in [DATABASE_SETUP.md](docs/DATABASE_SETUP.md).
The `instance/`, `backups/`, `static/uploads/`, `.env`, `venv/`, `.git/`, and
`.kilo/` areas are protected operational or recovery directories and must not
be normalized or deleted without separate review.

## Installation

### Prerequisites

- Python 3.8+
- pip
- Virtual environment tool
- For production: PostgreSQL (NeonDB) or MySQL account

### Step 1: Clone or Download

```bash
cd college-study-material
```

### Step 2: Create Virtual Environment

```bash
# Windows
python -m venv venv
venv\Scripts\activate

# Linux/Mac
python3 -m venv venv
source venv/bin/activate
```

### Step 3: Install Dependencies

```bash
pip install -r requirements.txt
```

### Step 4: Configure Environment

Create `.env` file from example:

```bash
cp .env.example .env
```

Edit `.env` based on your database choice:

#### Option A: SQLite (Development - simplest)

```env
DATABASE_BACKEND=sqlite
USE_SQLITE=true
SECRET_KEY=your_very_long_random_secret_key

# SMTP for OTP and queued notification emails
MAIL_SERVER=smtp.gmail.com
MAIL_PORT=587
MAIL_USERNAME=your_email@gmail.com
MAIL_PASSWORD=your_app_password
MAIL_CONNECT_TIMEOUT=3
MAIL_TIMEOUT=10
MAIL_SEND_TIMEOUT=8
```

#### Option B: Local PostgreSQL

Set `DEV_DATABASE_URL` to the local PostgreSQL instance in `.env`; do not put
the Render production URL in the local environment:

```env
USE_SQLITE=false
DATABASE_BACKEND=postgresql
DEV_DATABASE_URL=postgresql://postgres@localhost:5432/college_study

# Optional: SMTP for OTP emails
MAIL_SERVER=smtp.gmail.com
MAIL_PORT=587
MAIL_USERNAME=your_email@gmail.com
MAIL_PASSWORD=your_app_password
```

For Render, configure the production PostgreSQL connection as `DATABASE_URL`
in the Render environment. Local development never falls back to a remote
`DATABASE_URL`. To use MySQL locally instead, explicitly configure the `DB_*`
variables. SQLite is used only when `USE_SQLITE=true`; its optional path can be
set with `SQLITE_DB`. Set `DATABASE_BACKEND=sqlite` to choose SQLite even when
a development PostgreSQL URL is also present.

### Step 5: Initialize Database

#### For SQLite:

Set `DATABASE_BACKEND=sqlite` in the local `.env` first; SQLite is never
selected automatically and is disabled on Render.

```bash
python init_sqlite.py
```

#### For PostgreSQL/NeonDB:

```bash
python init_postgres.py
```

If you have existing data in SQLite and want to migrate it to PostgreSQL, see the [Database Setup Guide](docs/DATABASE_SETUP.md).

### Step 6: Run Application

```bash
python app.py
```

Visit: https://college-study-material.onrender.com

- **Student Site**: https://college-study-material.onrender.com
- **Admin Login**: https://college-study-material.onrender.com/admin/login

### Open Graph and canonical URLs

StudyHub uses `PUBLIC_BASE_URL` (an origin only, without a path or trailing
slash) to emit absolute canonical, Open Graph, Twitter/X, and preview-image
URLs. The supplied Render deployment falls back to
`https://college-study-material.onrender.com` when this setting is empty; set
`PUBLIC_BASE_URL` explicitly when using a custom domain. Local testing/debug may
use a loopback origin for local rendering only. Put the default 1200 × 630
preview image at
`static/images/og-studyhub.png`. Replace that file to customize the shared
preview image. Public material and subject pages use their own titles and
descriptions, and Login and Registration have dedicated metadata. Private
account/admin pages use generic metadata and are marked `noindex`.

### Crawling, PWA, and caching

`/robots.txt` and `/sitemap.xml` are served by Flask. The sitemap includes
public informational/category pages and active subjects/material detail pages;
it never lists upload, PDF, stream, or download URLs. Search results and
account/admin/API routes are not indexable.

The public site registers `/service-worker.js` and links
`static/manifest.webmanifest`. The worker may cache allowlisted static assets
and the offline fallback only. It does not cache page HTML, PDFs, uploads,
admin/login pages, APIs, or authenticated responses. Dynamic responses use
`private, no-store`; public assets with content-hash query strings use
long-lived immutable browser caching. When changing the worker's cache
structure, increment `STATIC_CACHE` in `static/service-worker.js`; activation
removes older `studyhub-*` caches.

Search filters use a delayed skeleton only while their AJAX results are
pending; the server-rendered result list remains available without JavaScript.
The same reusable shimmer styles support the notification dropdown's initial
request. Reduced-motion preferences disable the shimmer animation.

### Runtime performance checks

The Render `Procfile` binds Gunicorn to `0.0.0.0` and Render's `PORT`.
`/healthz` is a lightweight process health check and does not query the
database. Slow requests include an `X-Request-ID` and request-correlated
homepage/database timings in the logs; SQL parameters are not logged. PostgreSQL
connections are health-checked after five seconds idle, rather than issuing a
network probe on every in-request pool checkout.

### Legal pages

The public Privacy Policy and Terms of Service are available at
`/privacy-policy` and `/terms-of-service`. Their content and “Last updated”
dates are maintained in `templates/privacy_policy.html` and
`templates/terms_of_service.html`. Review both with an appropriate legal
professional before relying on them as binding terms or a jurisdiction-specific
privacy notice. For the supplied Render deployment, set `PUBLIC_BASE_URL` to
`https://college-study-material.onrender.com` in the deployment environment;
the application does not infer a production canonical URL from a local host or
temporary tunnel.

### Google sign-in setup

Google sign-in is optional. Create an OAuth 2.0 Client ID of type **Web
application** in Google Cloud Console, configure the OAuth consent screen, and
add this exact **Authorized redirect URI**:

```text
https://your-production-domain.tld/google/callback
```

Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in the deployment environment
(never commit them — keep them separate from `GMAIL_CLIENT_ID` and
`GMAIL_CLIENT_SECRET`, which are dedicated to Gmail API email sending), and set
`PUBLIC_BASE_URL` to the same HTTPS origin. For
local development, configure the exact local callback URI displayed/used by
your local deployment. StudyHub uses OpenID Connect `openid email profile`,
requires Google's verified email claim, and lets Authlib validate OAuth state.
New Google identities are stored separately from password credentials. An
existing account is linked only after Google returns a verified matching
email; inactive and deleted accounts cannot sign in.

### Email notification worker

Login, registration, and password-reset OTPs remain synchronous and are sent
only after credentials are validated. Account-deletion confirmation emails are
stored in the database transaction with the deletion and are delivered by a
separate worker process; the Flask request does not wait for SMTP.

Run the worker in a separate terminal or supervised process:

```bash
python -m utils.notification_worker
```

The worker is not started when Flask is imported. It polls every
`NOTIFICATION_POLL_INTERVAL` seconds (default 15), retries confirmed transient
failures with bounded exponential backoff, and limits retries using
`NOTIFICATION_WORKER_MAX_ATTEMPTS` (default 5). Configure `MAIL_CONNECT_TIMEOUT`,
`MAIL_TIMEOUT`, and `MAIL_SEND_TIMEOUT` for bounded SMTP waits.

Queue jobs are stored in `pending_notifications`. Inspect their outcome with:

```sql
SELECT id, purpose, status, attempt, retryable, next_attempt_at, last_error
FROM pending_notifications
ORDER BY created_at DESC;
```

`pending` means delivery has not been attempted or SMTP was not configured;
`processing` is a leased job; `sent` means SMTP acceptance was confirmed;
`failed` is a confirmed failure (retryable jobs have a future attempt time);
and `ambiguous` means SMTP may have accepted the message, so it is not retried
automatically. After a worker restart, expired `processing` leases are marked
`ambiguous` rather than resent. Investigate permanent failures and ambiguous
jobs manually; do not mark ambiguous messages as delivered without evidence.

Online payments and financial transaction processing were audited and no
payment gateway, checkout, refund, or payment route/model/dependency was found.
Database transactions (`BEGIN`, `COMMIT`, `ROLLBACK`, and savepoints) remain
part of the required persistence layer.

## Database

The application supports three database backends with explicit environment
selection:

| Backend    | Config                                               | Use Case                     |
| ---------- | ---------------------------------------------------- | ---------------------------- |
| SQLite     | `USE_SQLITE=true`                                    | Local development            |
| PostgreSQL | `DEV_DATABASE_URL` locally; `DATABASE_URL` on Render | Local or production          |
| MySQL      | Explicit `DB_HOST`, `DB_NAME`, and `DB_USER`         | Local/alternative deployment |

Render requires `DATABASE_URL` and never falls back to SQLite or MySQL. Locally,
`DEV_DATABASE_URL` or `LOCAL_DATABASE_URL` selects PostgreSQL when configured;
otherwise `USE_SQLITE=true` selects SQLite or explicit `DB_*` settings select
MySQL. Set `DATABASE_BACKEND=postgresql` to require a local PostgreSQL URL.
A production `DATABASE_URL` is never selected locally.

The database abstraction layer (`utils/database.py`) handles:

- Connection management for all three backends
- Placeholder conversion (`?` → `%s` for PostgreSQL/MySQL)
- Row factory abstraction (dict-based for all backends)
- Transaction management (`BEGIN IMMEDIATE` for SQLite, standard transactions for PostgreSQL/MySQL)

See [DATABASE_SETUP.md](docs/DATABASE_SETUP.md) for detailed database configuration.

## Admin Features

- Dashboard with statistics
- Subject CRUD (Add, Edit, Delete, Activate/Deactivate)
- Material Management (Upload, Edit, Replace File, Delete, Feature/Unfeature)
  - Supported file types: PDF, DOC, DOCX, PPT, PPTX, ZIP, TXT, images, video
  - Maximum file size: 5GB
  - Supports direct file upload and folder uploads
- Category Management
- User Management (View, Activate, Deactivate, Soft Delete, Permanent Delete)
- Contact Messages (View, Mark Read, Delete)
- Announcements (Add, Edit, Delete, Activate/Deactivate)
- Admin Profile (Update info, Change password)
- Forgot password restricted to authorized admin email
- User Security: Login history, session management, audit log, failed login attempts

## Student Features

- Register / Login / Logout with OTP verification
- Browse subjects and materials
- Search materials
- Keyboard-accessible debounced autocomplete for materials and subjects
- Private notification history, unread counts, and read controls
- Filter by subject, category, file type, sort
- View materials online:
  - PDF inline preview
  - DOC/DOCX/TXT inline preview where browser supports it
  - PPT/PPTX download-only preview
  - Video playback
- Download materials
- Bookmark favorites
- Manage profile
- Change password
- Request account deletion with OTP confirmation
- Multi-device session management (single active session, conflict detection)

## Security

- Passwords hashed with Werkzeug (PBKDF2)
- OTP-based authentication (login, password reset, account deletion)
- Server-side session validation with SHA-256 token hashing
- Single active session per user with multi-device conflict detection
- Login rate limiting (5 attempts per 15-minute window)
- CSRF protection on all POST forms and state-changing routes
- Session cookie hardening (HttpOnly, SameSite=Lax, Secure configurable)
- Security response headers (CSP, X-Frame-Options, X-Content-Type-Options, Referrer-Policy, Permissions-Policy)
- Flask session management
- Admin authentication decorators (`@admin_required`, `@user_required`)
- Secure file upload validation
- Environment variables for credentials
- SQL injection prevention via parameterized queries
- XSS protection via Jinja2 auto-escaping and explicit `|e` filters
- Soft delete for users with OTP confirmation
- Inactive materials hidden from public access
- Socket.IO rooms are joined only after validating the signed Flask session and active server-side user session
- Notification reads and updates are scoped to the authenticated user
- Cookie preferences use a signed, HttpOnly, SameSite=Lax cookie; HTTPS deployments should set `SESSION_COOKIE_SECURE=true`

## Notifications and cookie preferences

The application adds `user_notifications` and extends existing `announcements`
with publication time, optional link, and audience fields using additive
startup schema updates. Publishing active notes, books, assignments, practicals,
or announcements creates deduplicated notifications for the selected users.
The Socket.IO browser connection falls back to one notification poll per minute
when disconnected or unavailable. Current assignment records do not include a
deadline field, so deadline reminders are not scheduled.

The cookie banner offers accept, reject, and individual preference settings.
No analytics, advertising, or tracking cookies are introduced. A signed
`studyhub_cookie_consent` cookie records the selection; dark-mode persistence
is used only when optional preferences are enabled.

## Production Deployment

### Using Gunicorn

```bash
gunicorn --worker-class gthread --workers 1 --threads 100 'app:create_app()'
```

The threaded worker and `simple-websocket` dependency support Socket.IO
WebSocket upgrades. Configure the reverse proxy to forward WebSocket upgrade
headers. A single worker is intentional for the in-process Socket.IO server;
multi-worker or multi-instance deployments need a shared Socket.IO message
queue before scaling. Set `SESSION_COOKIE_SECURE=true` behind HTTPS.

### Environment Variables

```env
USE_SQLITE=false
DATABASE_URL=postgresql://user:password@host:5432/dbname?sslmode=require
SECRET_KEY=your_very_long_random_secret_key

# Gmail API OAuth Credentials (for OTP & notifications)
GMAIL_CLIENT_ID=your_gmail_oauth_client_id
GMAIL_CLIENT_SECRET=your_gmail_oauth_client_secret
GMAIL_REFRESH_TOKEN=your_gmail_offline_refresh_token
GMAIL_SENDER_EMAIL=your_email@gmail.com

# Continue with Google OAuth Credentials (for user Sign-In)
GOOGLE_CLIENT_ID=your_google_login_client_id
GOOGLE_CLIENT_SECRET=your_google_login_client_secret
```

### Backblaze B2 material storage

Set `B2_KEY_ID`, `B2_APPLICATION_KEY`, `B2_BUCKET_NAME`, `B2_ENDPOINT_URL`,
and `B2_REGION` in Render and in your local environment. Keep the bucket
private. New material uploads use the B2 S3-compatible API; existing local
material paths continue to work until migrated. Profile images continue using
the existing local upload storage.

Viewing and downloading B2 materials use short-lived, signed S3 URLs. The
database stores a `b2://` object reference, not a public bucket URL. Material
deletion removes all B2 versions only after the database record is deleted and
only when no other material references that object.

#### Check B2 storage access

From the project directory, run:

```powershell
python migrate_materials_to_b2.py --check-storage
```

The command loads `.env` without overriding existing process environment
variables, then performs an S3-compatible `HeadBucket` request using the
configured B2 endpoint and credentials. It prints only `PASS` or `FAIL` and
does not connect to the database or read, upload, or delete objects.

#### Back up Neon before migration

Create and verify a current Neon/PostgreSQL backup before changing any
`materials.file_path` values. You can use Neon’s backup/restore facility or
`pg_dump`. The existing Neon branch named `before-b2-migration` is a recovery
copy, not a PostgreSQL dump file, and cannot be passed as `--backup-file`.
Preserve that branch.

For a file backup, securely provide the Production URL as
`STUDYHUB_B2_PRODUCTION_DATABASE_URL` through your approved secret manager or
process environment. Do not put credentials in the repository, `.env`, shell
history, or command output. From PowerShell:

```powershell
New-Item -ItemType Directory -Force backups
pg_dump --format=custom --no-owner --file="backups\college-study-material.dump" "$env:STUDYHUB_B2_PRODUCTION_DATABASE_URL"
pg_restore --list "backups\college-study-material.dump"
```

Confirm `pg_dump` completed successfully and that `pg_restore --list` can read
the dump. Keep the backup private and outside Git. The full-database backup
route requires a valid `--backup-file`; the Neon branch does not bypass this
check.

For recovery, preserve `before-b2-migration`. If a migration problem occurs,
first stop further migration runs. Restore the dump or use Neon point-in-time
recovery into a separate database/branch, validate material IDs, subject
relationships, and file paths there, then plan any Production cutover
separately. Do not overwrite or promote the safety branch blindly: it may not
include legitimate Production writes made after it was created. Retained local
files and the migration report can help restore individual `file_path` values,
but do not substitute for a database backup.

##### Targeted Python rollback backup (not a full database backup)

If PostgreSQL client tools such as `pg_restore` are unavailable, the script can
create a checksum-validated JSON rollback file for exactly material IDs
`2, 3, 4, 5, 7, and 8`. It preserves each row's `id`, `file_path`, `file_name`,
`title`, and `file_size`; it does not contain subjects, relationships, or other
database data, and is **not a full database backup**. Keep the Neon recovery
branch and obtain a full dump or arrange Neon recovery separately.

Create the targeted backup before migration. This command reads and verifies
the six rows on the explicitly selected Production database but does not upload
files or modify database records. The output path must not already exist:

```powershell
python migrate_materials_to_b2.py --target production --confirm-production-host ep-sparkling-truth-b4b9nq18-pooler.c-6.us-east-2.aws.neon.tech --create-rollback-backup "backups\studyhub-material-paths.json"
```

Verify the saved file against the same live Production rows immediately before
proceeding:

```powershell
python migrate_materials_to_b2.py --target production --confirm-production-host ep-sparkling-truth-b4b9nq18-pooler.c-6.us-east-2.aws.neon.tech --verify-rollback-backup "backups\studyhub-material-paths.json"
```

After human review and approval, every `--apply` requires the verified
`--rollback-backup` for these six records. Apply checks its checksum and exact
live-row values before proceeding, limits the migration to those IDs, and
checks the rows again before starting. A full-database dump remains strongly
recommended; if available, pass both `--backup-file` and `--rollback-backup`.
The archive alone is not sufficient:

```powershell
python migrate_materials_to_b2.py --target production --confirm-production-host ep-sparkling-truth-b4b9nq18-pooler.c-6.us-east-2.aws.neon.tech --apply --rollback-backup "backups\studyhub-material-paths.json" --report "reports\b2-production-migration.json"
```

To restore original paths after migration, stop further migration runs and
review the migration report first. The guarded rollback updates only `file_path`
for these six records, only if their other saved fields still match and each
current path is either the saved original path or its expected deterministic
B2 path. It runs in one database transaction. It does not delete B2 objects,
local files, or records; clean up cloud objects only through a separately
reviewed procedure after confirming references and recovery needs:

```powershell
python migrate_materials_to_b2.py --target production --confirm-production-host ep-sparkling-truth-b4b9nq18-pooler.c-6.us-east-2.aws.neon.tech --rollback --rollback-backup "backups\studyhub-material-paths.json"
```

#### Dry-run and migrate

Run the migration from a machine that has the source local material files and
can connect to Neon and B2. Ordinary local runs use the configured Development
database (`DEV_DATABASE_URL`); they never use Production implicitly. For a
Production run, securely inject `STUDYHUB_B2_PRODUCTION_DATABASE_URL` into the
process, containing the Production PostgreSQL URL. The migration requires both
`--target production` and the exact expected hostname confirmation, and checks
the actual connected PostgreSQL host before reading or updating material
records. It rejects the known Development hostname for the Production target.
Passwords and connection URLs are not printed.

```powershell
python migrate_materials_to_b2.py --target production --confirm-production-host ep-sparkling-truth-b4b9nq18-pooler.c-6.us-east-2.aws.neon.tech --dry-run --report "reports\b2-production-dry-run.json"
```

Review the report for planned files, missing local files, and failures. Dry-run
does not upload files or update database records. Missing files are reported
without altering their database records. Before any apply uploads, the script
preflights all six local PDFs for readability and size, computes their SHA-256
digests, and verifies any pre-existing objects against those digests. A
preflight failure aborts before uploads or database updates. Only after a human
has reviewed the Production report and verified both the targeted rollback
backup and the full database recovery plan should an operator separately
approve a Production `--apply` run. The command must include
`--target production`, the same hostname confirmation, and
`--rollback-backup`; add `--backup-file` when a PostgreSQL archive is available.
Do not run `--apply` until that review and approval are complete.

```powershell
python migrate_materials_to_b2.py --target production --confirm-production-host ep-sparkling-truth-b4b9nq18-pooler.c-6.us-east-2.aws.neon.tech --apply --rollback-backup "backups\studyhub-material-paths.json" --backup-file "backups\college-study-material.dump" --report "reports\b2-production-migration.json"
```

The script maps each database row to a deterministic object key, verifies
object size and SHA-256, updates only `file_path` after verification, skips
already-migrated records, and retains every local file. Existing B2 objects
are verified and never overwritten when their content differs. Review the
JSON report; migration is complete only when all records are successful or
already verified and there are no missing or failed files.

`B2_PRESIGNED_URL_EXPIRY` optionally sets the signed URL lifetime in seconds
(default: 600). Do not commit credentials, database dumps, or `.env`.

## File Structure Notes

- Legacy local uploads remain in `static/uploads/`; new material uploads are
  stored privately in Backblaze B2 when configured
- Default categories: Notes, Assignment, Book, Practical, Question Paper, Important Question, Syllabus, Other
- Supported file types: PDF, DOC, DOCX, PPT, PPTX, ZIP, TXT, images, video

## Development Notes

- The development server (`python app.py`) is for development only
- Use `gunicorn` in production
- Never commit `.env` to version control
- Change the default `SECRET_KEY` in production
- Use strong database passwords
- Admin forgot password sends reset link to authorized email only

## Testing

Run the complete pytest suite from the project root:

```bash
python -m pytest -q
```

Run direct project, session, or targeted tests as needed:

```bash
python tests/tests_project.py
python tests/tests_session_management.py
python tests/tests_session_edge_cases.py
python -m pytest tests/test_database_config.py tests/test_schema_extension_authorization.py -q
python -m compileall -q app.py config.py models routes utils tests scripts
```

Local database tests must use an explicitly isolated SQLite database. Do not
run startup schema extensions or migrations against production PostgreSQL.
See [TESTING.md](docs/TESTING.md) for detailed test documentation.

## License

This project is licensed under the MIT License. See the [LICENSE](LICENSE) file for details.
