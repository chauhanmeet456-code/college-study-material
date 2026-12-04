"""Pre-audit baseline script for StudyHub.
Captures SQLite database file sizes, table counts, row counts, integrity checks,
and uploaded files inventory for pre/post audit comparison without modifying any files.
"""
import os
import sys
import sqlite3
import hashlib
import json

root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
os.chdir(root_dir)

def file_md5(path):
    h = hashlib.md5()
    with open(path, 'rb') as f:
        while chunk := f.read(8192):
            h.update(chunk)
    return h.hexdigest()

baseline = {
    "databases": {},
    "uploads": {}
}

# 1. Databases in instance/
instance_dir = os.path.join(root_dir, 'instance')
if os.path.exists(instance_dir):
    for f in os.listdir(instance_dir):
        fpath = os.path.join(instance_dir, f)
        if os.path.isfile(fpath):
            info = {
                "size_bytes": os.path.getsize(fpath),
                "md5": file_md5(fpath)
            }
            if f.endswith('.sqlite') or f.endswith('.db'):
                try:
                    conn = sqlite3.connect(fpath)
                    cur = conn.cursor()
                    cur.execute("PRAGMA integrity_check;")
                    integrity = cur.fetchall()
                    info["integrity"] = integrity[0][0] if integrity else "unknown"
                    
                    cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name;")
                    tables = [r[0] for r in cur.fetchall()]
                    info["table_count"] = len(tables)
                    counts = {}
                    for t in tables:
                        try:
                            cur.execute(f'SELECT COUNT(*) FROM "{t}";')
                            counts[t] = cur.fetchone()[0]
                        except Exception as e:
                            counts[t] = str(e)
                    info["tables"] = counts
                    conn.close()
                except Exception as e:
                    info["sqlite_error"] = str(e)
            baseline["databases"][f] = info

# 2. Uploads in static/uploads
uploads_dir = os.path.join(root_dir, 'static', 'uploads')
total_upload_files = 0
total_upload_bytes = 0
upload_breakdown = {}
if os.path.exists(uploads_dir):
    for root, dirs, files in os.walk(uploads_dir):
        rel_dir = os.path.relpath(root, uploads_dir)
        upload_breakdown[rel_dir] = len(files)
        total_upload_files += len(files)
        for fname in files:
            p = os.path.join(root, fname)
            total_upload_bytes += os.path.getsize(p)

baseline["uploads"] = {
    "total_files": total_upload_files,
    "total_bytes": total_upload_bytes,
    "breakdown": upload_breakdown
}

out_path = os.path.join(root_dir, 'scripts', 'pre_audit_baseline.json')
with open(out_path, 'w', encoding='utf-8') as f:
    json.dump(baseline, f, indent=2)

print("Baseline captured successfully!")
print(f"Databases found: {list(baseline['databases'].keys())}")
if 'college_study.sqlite' in baseline['databases']:
    cs = baseline['databases']['college_study.sqlite']
    print(f"college_study.sqlite: {cs['size_bytes']:,} bytes | Tables: {cs['table_count']} | Integrity: {cs['integrity']}")
    print("Table Counts:")
    for t, c in cs.get('tables', {}).items():
        print(f"  {t}: {c}")

print(f"\nUploads: {total_upload_files} files, {total_upload_bytes:,} bytes across {len(upload_breakdown)} directories")
