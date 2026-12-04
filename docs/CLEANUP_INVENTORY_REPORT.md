# StudyHub Pre-Cleanup Inventory Report

**Date**: 2026-11-25  
**Audit Scope**: Complete recursive repository scan excluding `.git` and `venv`.  
**Total Files Audited**: 1,188  

---

## 1. Executive Summary

A comprehensive multi-pass audit of the StudyHub codebase was conducted to identify duplicate files, obsolete scripts, temporary files, misplaced scripts, and empty directories.

| Category | File Count | Status | Action Plan |
| :--- | :---: | :--- | :--- |
| **ACTIVE** | 147 | Application core, models, routes, utils, templates, static, active tests | Preserve untouched |
| **DOCUMENTATION** | 16 | Markdown guides in `docs/` and root `README.md` | Preserve & update `README.md` |
| **CONFIGURATION** | 232 | Environment (`.env*`), Git, Procfile, pytest.ini, requirements.txt, .kilo worktrees | Preserve untouched |
| **DATABASE / STORAGE** | 499 | SQLite databases in `instance/` and historical checkpoints in `backups/` | Strictly preserve (NEVER delete) |
| **UPLOADS** | 9 | PDFs and user avatar images in `static/uploads/` | Strictly preserve (NEVER delete) |
| **MISPLACED** | 2 | `tests/diagnostic_login_test.py` and `tests/diagnostic_test.py` | Move to `scripts/` to fix pytest discovery |
| **TEMPORARY / CACHE** | 283 | Scratch files (`scratch/`), bytecode (`__pycache__`), pytest caches | Archive scratch to backup, clean temp files |
| **OBSOLETE / UNUSED** | 0 | None identified in active codebase | None |
| **DUPLICATE** | 0 | None in active codebase (excluding intentional empty `__init__.py`) | Preserve package initializers |

---

## 2. Directory Breakdown

### Root Directory (13 files)
- `app.py` — Application factory & entry point [ACTIVE]
- `config.py` — Application configuration & environment parsing [CONFIGURATION]
- `.env` — Local secrets & active SQLite configuration [CONFIGURATION]
- `.env.example` — Environment variable template [CONFIGURATION]
- `.gitignore` — Version control ignore rules [CONFIGURATION]
- `Procfile` — Render production process definition (`web: gunicorn app:app`) [CONFIGURATION]
- `README.md` — Project architecture & setup documentation [DOCUMENTATION]
- `requirements.txt` — Python package dependencies [CONFIGURATION]
- `pytest.ini` — Pytest discovery configuration [CONFIGURATION]
- `init_sqlite.py` — Local SQLite schema initializer [ACTIVE]
- `init_postgres.py` — Remote PostgreSQL schema initializer [ACTIVE]
- `migrate_to_postgres.py` — SQLite → PostgreSQL migration utility [ACTIVE]
- `migrate_materials_to_b2.py` — Backblaze B2 object storage migration utility [ACTIVE]

### Application Models (`models/` — 10 files) [ACTIVE]
- `__init__.py` — Package initializer
- `admin.py` — Admin user model & authentication queries
- `material.py` — Study material metadata, subjects, categories, downloads
- `message.py` — Contact form messages & inquiries
- `notification.py` — System & user notification management
- `oauth_account.py` — OAuth linked accounts
- `session.py` — Database-backed session storage & device tracking
- `settings.py` — Dynamic system settings key-value store
- `subject.py` — Academic subjects, semesters, codes
- `user.py` — Student user accounts, profile details, password hashes

### Application Routes (`routes/` — 5 files) [ACTIVE]
- `__init__.py` — Blueprint initializer
- `admin.py` — Administrator control panel, CRUD operations, logs, settings
- `auth.py` — User authentication, registration, OTP login, password recovery
- `main.py` — Public portal, browse notes, search, subjects, materials, PDF viewer
- `user.py` — Student profile, bookmarked favorites, notifications, login history

### Utilities & Services (`utils/` — 15 files) [ACTIVE]
- `auth.py`, `cookie_consent.py`, `database.py`, `decorators.py`, `device.py`
- `google_oauth.py`, `guest_activity.py`, `helpers.py`, `notification_worker.py`
- `notifications.py`, `otp.py`, `realtime.py`, `security.py`, `seo.py`, `storage.py`

### Jinja2 Templates (`templates/` — 57 files) [ACTIVE]
- Root Public (20 files): `base.html`, `index.html`, `subjects.html`, `subject_details.html`, `material_details.html`, `pdf_viewer.html`, `search.html`, `explore.html`, `notes.html`, `assignments.html`, `books.html`, `practicals.html`, `question_papers.html`, `important_questions.html`, `syllabus.html`, `about.html`, `contact.html`, `privacy_policy.html`, `terms_of_service.html`, `cookie_policy.html`
- Partials (2 files): `partials/cookie_consent.html`, `partials/social_metadata.html`
- Authentication (4 files): `auth/login.html`, `auth/register.html`, `auth/forgot_password.html`, `auth/reset_password.html`
- User Portal (5 files): `user/profile.html`, `user/favorites.html`, `user/notifications.html`, `user/confirm_delete_account.html`, `user/login_history.html`
- Admin Portal (26 files): `admin/base.html`, `admin/login.html`, `admin/dashboard.html`, `admin/subjects.html`, `admin/add_subject.html`, `admin/edit_subject.html`, `admin/add_material.html`, `admin/edit_material.html`, `admin/materials.html`, `admin/users.html`, `admin/user_detail.html`, `admin/messages.html`, `admin/message_detail.html`, `admin/categories.html`, `admin/announcements.html`, `admin/settings.html`, `admin/profile.html`, `admin/forgot_password.html`, `admin/reset_password.html`, `admin/deleted_users.html`, `admin/deletion_requests.html`, `admin/user_security.html`, `admin/user_login_history.html`, `admin/audit_log.html`, `admin/failed_attempts.html`

### Static Assets (`static/` — 46 files) [ACTIVE + UPLOADS]
- CSS (6 files): `css/auth-oauth.css`, `css/cookie-consent.css`, `css/skeleton.css`, `css/studyhub-admin.css`, `css/studyhub-auth.css`, `css/studyhub-shell.css`
- JavaScript (2 files): `js/pwa.js`, `js/studyhub.js`
- Favicons (20 SVG/PNG/ICO icons in `favicons/`)
- Brand Images (1 file: `images/og-studyhub.png`)
- Static Pages (6 files): `403.html`, `404.html`, `500.html`, `offline.html`, `manifest.webmanifest`, `service-worker.js`
- Active Uploads (9 files): 8 PDFs in `uploads/practicals/`, 1 image in `uploads/profiles/`
- Empty Upload Directories (6 directories): `uploads/books/`, `uploads/important_questions/`, `uploads/notes/`, `uploads/other/`, `uploads/question_papers/`, `uploads/syllabus/`

### Automated Tests (`tests/` — 20 files) [ACTIVE: 18, MISPLACED: 2]
- `conftest.py` — Pytest test runner fixtures
- 9 Unit Tests: `test_b2_migration.py`, `test_cloud_storage.py`, `test_database_config.py`, `test_fixes_and_viewer.py`, `test_postgres_connection_pool.py`, `test_postgres_migration_safety.py`, `test_schema_extension_authorization.py`, `test_studyhub_features.py`
- 9 Integration Tests: `tests_account_deletion_and_session_email.py`, `tests_datetime_serialization.py`, `tests_immediate_transaction.py`, `tests_otp_delivery.py`, `tests_project.py`, `tests_session_edge_cases.py`, `tests_session_management.py`, `tests_session_revocation_popup.py`, `tests_smtp_resilience.py`
- 2 Misplaced Diagnostics: `diagnostic_login_test.py`, `diagnostic_test.py` (target for relocation to `scripts/`)

---

## 3. Reference Verification Findings

- Every model in `models/` is imported and in active use by `routes/`, `app.py`, or `utils/`.
- Every route blueprint in `routes/` is registered in `app.py`.
- Every utility in `utils/` is imported across the application.
- All 57 Jinja templates are actively rendered by route endpoints or included in other templates.
- All 6 CSS files and 2 JS files are linked and loaded in `base.html`, `admin/base.html`, or auth templates.
- Zero broken imports or dangling references detected.
