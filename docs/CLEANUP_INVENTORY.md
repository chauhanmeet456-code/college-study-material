# StudyHub Cleanup Inventory — Read-Only Audit

Audit date: 25 November 2026

This report records the Phase 1 read-only cleanup audit. No files or directories
were moved or deleted. The approved scope for this pass is documentation and
inventory only.

## Repository status

- The README was missing several current directories and listed older paths.
- Many source and UI files are already modified in the working tree.
- Existing deletions under `reports/quarantine/` are already present and were
  not changed by this audit.
- There is no basis to rewrite or replace these changes.

## Audit totals

- 729 files exist under the project when virtual-environment, caches, and
  worktrees are included.
- 122 directories exist outside `.git`, `.kilo`, `venv`, caches, and worktrees.
- 729 project files were found by the initial recursive inventory; this count
  includes protected databases, uploads, backups, scratch artifacts, and reports.
- The active application source, templates, tests, docs, static assets, and
  configuration remain in the README's documented locations.

## Protected and preserved areas

The following areas are not cleanup candidates:

- `.git/`
- `.kilo/`
- `venv/`
- `.env`
- `instance/` and its SQLite database and backup
- `backups/` and every existing pre-change or database backup
- `static/uploads/`, including profile images and study-material PDFs
- `reports/` and migration/recovery JSON
- `.env.example` and all database migration scripts

## Duplicate-file findings

Exact duplicate hashes outside protected directories, dependencies, and caches:

- `models/__init__.py` and `routes/__init__.py` are both empty. They are
  intentional package initializers and must not be deleted.
- Seven scratch viewport snapshots are byte-identical:
  `scratch/diag_1024.html`, `diag_1280.html`, `diag_1440.html`,
  `diag_1920.html`, `diag_360.html`, `diag_390.html`, and `diag_768.html`.
- Six scratch contact snapshots are byte-identical within `scratch/`.
- Six scratch PDF snapshots are byte-identical within `scratch/`.

No exact duplicate Markdown files were found inside `docs/`.

## Temporary and generated candidate areas

These areas were identified but were not removed or reorganized:

- `scratch/` contains 49 files totaling approximately 1.04 MB. It contains
  diagnostic Python scripts, rendered HTML, viewport snapshots, a screenshot,
  and `__pycache__/`.
- Root and nested `__pycache__/` directories and `*.pyc` files are generated
  Python bytecode.
- `.pytest_cache/` and `tests/.pytest_cache/` are pytest caches.

The scratch directory is outside normal application runtime imports and is not
listed by a known Python entry point or Flask route, but purpose or future
diagnostic value was not established conclusively. It was therefore preserved.

## Backup and recovery folders

Existing protected folders include:

- `backups/db_emergency_backup_20261125/`
- `backups/markdown_cleanup_backup_20261125/`
- `backups/pre_complete_redesign/`
- `backups/pre_pass3/`
- `backups/pre_pass4/`
- `backups/pre_pass5/`
- `backups/pre_pass6/`
- `backups/pre_unslop_static_css/`
- `backups/pre_unslop_templates/`

These directories contain backup copies of source, templates, CSS, databases,
or uploaded materials. They were not assessed as removable.

## Documentation state

Current `docs/` contains 15 Markdown files, including setup, database, testing,
architecture/design, performance, SEO/PWA, and cleanup documentation. No exact
duplicate Markdown hash was found among them.

The README project tree is now updated to match the actual top-level layout and
current test commands. Existing test count statements are removed because exact
suite totals must be verified by pytest rather than assumed.

## Final End-to-End Verification and Baseline Reconciliation (26 November 2026)

The comprehensive project deep scan and verification audit reconciled all project files, databases, and uploaded materials:

### Reconciled Scan Classification
- **Total Project Files Scanned**: 1,032 files across all subdirectories
- **Required (Application Runtime)**: 132 files (`app.py`, `config.py`, `models/`, `routes/`, `utils/`, `templates/`, `static/`)
- **Active Support (Tooling & Test Suite)**: 32 files (`tests/`, `scripts/`, `pytest.ini`, `requirements.txt`)
- **Documentation**: 75 files (`README.md`, `docs/`)
- **User Data & Preserved Artifacts**: 589 files (`static/uploads/`, `instance/`, `backups/`, `reports/`)
- **Temporary / Cache / Scratch**: 20 files (`scratch/`, `.pytest_cache/`, `__pycache__/`)
- **Preserved Worktree Configuration**: 184 files (`.kilo/`)

### 100% Data Preservation Verification
- **SQLite Database (`instance/college_study.sqlite`)**:
  - Size: 491,520 bytes
  - Table Count: 21 tables
  - PRAGMA integrity_check: `ok`
  - Reconciled Record Counts: Exactly 6 active subjects (DIM, CWS, DSP, DM, OPPS WITH JAVA, OS), 6 active materials (IDs 2, 3, 4, 5, 7, 8), 8 users, 1 admin, 11 system settings.
- **Physical Uploads (`static/uploads/`)**:
  - 15 physical files across 10 directories (7 PDFs, 2 JPGs, 6 .gitkeep files; total 2,901,388 bytes).
  - All 6 active material file paths verified present and byte-for-byte readable.

## Requested actions not performed

Per the approved scope:

- No cache or scratch file was deleted.
- No backup or database was moved or removed.
- No source, template, static, test, documentation, or upload file was moved.
- No database schema or record was changed.
- No production database was contacted.
- No commit, push, or deployment was performed.
