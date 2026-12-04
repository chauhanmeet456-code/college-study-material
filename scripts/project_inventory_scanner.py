"""Comprehensive project inventory scanner for StudyHub.
Scans every folder and file, including hidden files and nested directories.
Determines file type, size, role, references, and categorization.
"""
import os
import sys
import json
import mimetypes

root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
os.chdir(root_dir)

IGNORE_DIRS = {'.git', 'venv', '__pycache__', '.pytest_cache'}

inventory = []

for dirpath, dirnames, filenames in os.walk(root_dir):
    # Filter out ignored dirs
    parts = os.path.relpath(dirpath, root_dir).split(os.sep)
    if any(p in IGNORE_DIRS for p in parts):
        continue

    for f in filenames:
        if f.endswith('.pyc'):
            continue
        full_path = os.path.join(dirpath, f)
        rel_path = os.path.relpath(full_path, root_dir).replace('\\', '/')
        size = os.path.getsize(full_path)
        ext = os.path.splitext(f)[1].lower()

        # Classification heuristics
        classification = "REQUIRED"
        purpose = ""

        if rel_path.startswith('instance/'):
            classification = "USER DATA"
            purpose = "Local SQLite database and instance runtime state"
        elif rel_path.startswith('static/uploads/'):
            classification = "USER DATA"
            purpose = "Uploaded student material PDF or profile avatar"
        elif rel_path.startswith('docs/') or rel_path.endswith('.md'):
            classification = "DOCUMENTATION"
            purpose = "Project documentation, architecture guide, or audit record"
        elif rel_path.startswith('tests/'):
            classification = "ACTIVE SUPPORT"
            purpose = "Automated test suite (pytest)"
        elif rel_path.startswith('scripts/'):
            classification = "ACTIVE SUPPORT"
            purpose = "Maintenance, verification, and migration tooling"
        elif rel_path.startswith('backups/'):
            classification = "USER DATA"
            purpose = "Protected backup snapshot"
        elif rel_path.startswith('scratch/'):
            classification = "TEMPORARY"
            purpose = "Scratch test runner artifacts or temporary browser captures"
        elif rel_path in {'pytest.ini', 'Procfile', 'requirements.txt', '.env.example', '.gitignore', 'package.json'}:
            classification = "ACTIVE SUPPORT"
            purpose = "Environment, build, runner, or deployment configuration"
        elif rel_path in {'.env'}:
            classification = "ACTIVE SUPPORT"
            purpose = "Local environment secrets and configuration"
        elif rel_path.startswith('templates/'):
            classification = "REQUIRED"
            purpose = "Jinja2 HTML UI template"
        elif rel_path.startswith('static/'):
            classification = "REQUIRED"
            purpose = "Frontend static asset (CSS, JS, image, icon, worker)"
        elif rel_path.startswith('models/') or rel_path.startswith('routes/') or rel_path.startswith('utils/'):
            classification = "REQUIRED"
            purpose = "Application backend code (models, blueprints, utilities)"
        elif rel_path in {'app.py', 'config.py', 'init_sqlite.py', 'init_postgres.py', 'migrate_to_postgres.py', 'migrate_materials_to_b2.py'}:
            classification = "REQUIRED"
            purpose = "Core application entry point or DB initialization module"
        else:
            classification = "UNCERTAIN"
            purpose = "Root or auxiliary file"

        inventory.append({
            "path": rel_path,
            "filename": f,
            "extension": ext,
            "size_bytes": size,
            "classification": classification,
            "purpose": purpose
        })

summary = {
    "total_files": len(inventory),
    "by_classification": {},
    "by_extension": {}
}

for item in inventory:
    c = item["classification"]
    summary["by_classification"][c] = summary["by_classification"].get(c, 0) + 1
    ext = item["extension"] or "(no ext)"
    summary["by_extension"][ext] = summary["by_extension"].get(ext, 0) + 1

with open('scripts/project_inventory.json', 'w', encoding='utf-8') as f:
    json.dump({"summary": summary, "files": inventory}, f, indent=2)

print(f"Total files scanned: {len(inventory)}")
print("Breakdown by classification:")
for k, v in sorted(summary["by_classification"].items()):
    print(f"  {k}: {v}")

print("\nBreakdown by top extensions:")
for k, v in sorted(summary["by_extension"].items(), key=lambda x: x[1], reverse=True)[:10]:
    print(f"  {k}: {v}")
