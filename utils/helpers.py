from werkzeug.utils import secure_filename
from flask import abort, request
from config import Config


def positive_query_int(name, default=1):
    """Parse a positive integer query argument or return a controlled 400."""
    raw_value = request.args.get(name)
    if raw_value is None:
        return default
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        abort(400, description="Query parameter '{}' must be a positive integer.".format(name))
    if value < 1:
        abort(400, description="Query parameter '{}' must be a positive integer.".format(name))
    return value


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in Config.ALLOWED_EXTENSIONS

def allowed_image_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in Config.ALLOWED_IMAGE_EXTENSIONS

def is_video_file(filename):
    if '.' not in filename:
        return False
    ext = filename.rsplit('.', 1)[1].lower()
    return ext in {'mp4', 'webm', 'ogg', 'avi', 'mov', 'wmv', 'flv', 'mkv'}

def generate_safe_filename(filename):
    filename = secure_filename(filename)
    import uuid
    ext = filename.rsplit('.', 1)[1].lower() if '.' in filename else ''
    return f"{uuid.uuid4().hex}.{ext}"

def get_category_subdir(category_name):
    mapping = {
        'Notes': 'notes',
        'Assignment': 'assignments',
        'Book': 'books',
        'Practical': 'practicals',
        'Question Paper': 'question_papers',
        'Important Question': 'important_questions',
        'Syllabus': 'syllabus',
        'Other': 'other'
    }
    return mapping.get(category_name, 'other')

def format_file_size(size_bytes):
    if size_bytes is None:
        return '0 B'
    try:
        size = float(size_bytes)
    except (TypeError, ValueError):
        return 'N/A'
    for unit in ['B', 'KB', 'MB', 'GB']:
        if size < 1024.0:
            return f"{size:.1f} {unit}" if unit != 'B' else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} TB"

def get_pdf_page_count(filepath):
    """Return the total page count of a PDF file, or None if unavailable."""
    if not filepath:
        return None
    import os
    if not os.path.isfile(filepath):
        return None
    try:
        import re
        with open(filepath, 'rb') as f:
            data = f.read(1024 * 1024)
            m = re.search(rb'/Type\s*/Pages.*?/Count\s+(\d+)', data, re.DOTALL)
            if m:
                return int(m.group(1))
            pages = re.findall(rb'/Type\s*/Page\b', data)
            if pages:
                return len(pages)
    except Exception:
        pass
    return None
