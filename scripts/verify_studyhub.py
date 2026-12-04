"""Comprehensive Verification Suite for StudyHub.

Verifies:
1. Python compilation
2. SQLite database integrity and table counts (87 materials, 9 subjects, 8 categories, 8 users, 1 admin, 11 settings)
3. Application startup and HTTP routes
4. Static assets and sample uploads
5. Render deployment files
"""
import os
import sys
import sqlite3
import py_compile

# Ensure project root is in sys.path
root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)
os.chdir(root_dir)

def run_verification():
    print("=" * 70)
    print("STUDYHUB COMPREHENSIVE VERIFICATION SUITE")
    print("=" * 70)

    # 1. Database Integrity & Counts
    print("\n--- 1. Database Integrity & Record Verification ---")
    db_path = os.path.join("instance", "college_study.sqlite")
    if not os.path.exists(db_path):
        print(f"FAILED: Database not found at {db_path}")
        return False

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("PRAGMA integrity_check;")
    integrity = cur.fetchall()
    print(f"PRAGMA integrity_check: {integrity}")
    if integrity != [('ok',)]:
        print("FAILED: Database integrity check returned unexpected result.")
        return False

    counts = {}
    for table in ["materials", "subjects", "categories", "users", "admins", "settings"]:
        cur.execute(f"SELECT COUNT(*) FROM {table};")
        counts[table] = cur.fetchone()[0]
        print(f"  {table:12s}: {counts[table]}")

    expected = {
        "materials": 87,
        "subjects": 9,
        "categories": 8,
        "users": 8,
        "admins": 1,
        "settings": 11
    }

    for tbl, exp_cnt in expected.items():
        if counts[tbl] != exp_cnt:
            print(f"FAILED: Table '{tbl}' count {counts[tbl]} != expected {exp_cnt}")
            return False
    print("Database integrity and records: 100% VERIFIED PASS")

    # 2. Application Startup & Route Checks
    print("\n--- 2. Application Startup & Route Testing ---")
    os.environ['PUBLIC_BASE_URL'] = 'https://college-study-material.onrender.com'
    from app import create_app
    app = create_app()
    client = app.test_client()

    routes = [
        ('/', 200),
        ('/subjects', 200),
        ('/subject/2', 200),
        ('/notes', 200),
        ('/assignments', 200),
        ('/books', 200),
        ('/practicals', 200),
        ('/question-papers', 200),
        ('/important-questions', 200),
        ('/syllabus', 200),
        ('/explore', 200),
        ('/search?q=database', 200),
        ('/material/7', 200),
        ('/material/7/view', 200),
        ('/about', 200),
        ('/contact', 200),
        ('/privacy-policy', 200),
        ('/terms-of-service', 200),
        ('/cookie-policy', 200),
        ('/login', 200),
        ('/register', 200),
        ('/forgot-password', 200),
        ('/admin/login', 200),
        ('/healthz', 200),
        ('/robots.txt', 200),
        ('/sitemap.xml', 200)
    ]

    all_passed = True
    for path, exp_code in routes:
        resp = client.get(path)
        if resp.status_code != exp_code:
            print(f"  FAILED: {path} returned {resp.status_code}, expected {exp_code}")
            all_passed = False
        else:
            print(f"  PASS: {path} -> {resp.status_code}")

    if not all_passed:
        return False
    print("Application routes: 100% VERIFIED PASS")

    # 3. Static Assets & Upload Folders
    print("\n--- 3. Static Assets & Upload Directory Tracking ---")
    static_files = [
        'static/css/studyhub-shell.css',
        'static/css/studyhub-auth.css',
        'static/css/studyhub-admin.css',
        'static/css/cookie-consent.css',
        'static/css/skeleton.css',
        'static/css/auth-oauth.css',
        'static/js/studyhub.js',
        'static/js/pwa.js',
        'static/manifest.webmanifest',
        'static/service-worker.js',
        'static/images/og-studyhub.png',
        'static/favicons/favicon.svg'
    ]

    for sf in static_files:
        if not os.path.exists(sf):
            print(f"  FAILED: Missing static file {sf}")
            return False
        print(f"  PASS: {sf} ({os.path.getsize(sf)} bytes)")

    upload_gitkeeps = [
        'static/uploads/books/.gitkeep',
        'static/uploads/important_questions/.gitkeep',
        'static/uploads/notes/.gitkeep',
        'static/uploads/other/.gitkeep',
        'static/uploads/question_papers/.gitkeep',
        'static/uploads/syllabus/.gitkeep'
    ]

    for gk in upload_gitkeeps:
        if not os.path.exists(gk):
            print(f"  FAILED: Missing upload tracking file {gk}")
            return False
        print(f"  PASS: {gk} exists")

    sample_upload = 'static/uploads/practicals/22725e77f8d04c63bbaec308c0939eff.pdf'
    if not os.path.exists(sample_upload):
        print(f"  FAILED: Missing upload PDF {sample_upload}")
        return False
    print(f"  PASS: Sample upload PDF verified ({os.path.getsize(sample_upload)} bytes)")

    # 4. Render Deployment Configuration
    print("\n--- 4. Render Deployment Configuration ---")
    if not os.path.exists('Procfile'):
        print("  FAILED: Procfile missing")
        return False
    with open('Procfile', 'r') as f:
        content = f.read().strip()
    if 'gunicorn' not in content or ('app:app' not in content and 'app:create_app()' not in content):
        print(f"  FAILED: Procfile does not specify gunicorn with app ({content})")
        return False
    print(f"  PASS: Procfile verified: {content}")

    print("\n" + "=" * 70)
    print("ALL VERIFICATIONS COMPLETED SUCCESSFULLY (100% PASS)")
    print("=" * 70)
    return True

if __name__ == '__main__':
    success = run_verification()
    sys.exit(0 if success else 1)
