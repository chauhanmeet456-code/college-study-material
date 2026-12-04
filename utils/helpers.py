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


_IMAGE_SIGNATURES = {
    'png': ('image/png', lambda header: header.startswith(b'\x89PNG\r\n\x1a\n')),
    'jpg': ('image/jpeg', lambda header: header.startswith(b'\xff\xd8\xff')),
    'jpeg': ('image/jpeg', lambda header: header.startswith(b'\xff\xd8\xff')),
    'gif': ('image/gif', lambda header: header.startswith((b'GIF87a', b'GIF89a'))),
    'webp': (
        'image/webp',
        lambda header: len(header) >= 12 and header[:4] == b'RIFF' and header[8:12] == b'WEBP',
    ),
}


def validate_image_upload(file_storage, max_bytes=None):
    """Validate an uploaded image file by extension, size, MIME, and magic bytes.

    Returns ``(safe_filename, content_type, file_size)`` or raises ``ValueError``.
    """
    if not file_storage or not getattr(file_storage, 'filename', ''):
        raise ValueError('No file selected.')

    raw_name = secure_filename(file_storage.filename)
    if '.' not in raw_name:
        raise ValueError('Invalid file type. Please upload a PNG, JPG, GIF, or WebP image.')
    ext = raw_name.rsplit('.', 1)[1].lower()
    if ext not in Config.ALLOWED_IMAGE_EXTENSIONS or ext not in _IMAGE_SIGNATURES:
        raise ValueError('Invalid file type. Please upload a PNG, JPG, GIF, or WebP image.')

    mimetype = str(getattr(file_storage, 'mimetype', '') or '').strip().lower()
    if mimetype and not mimetype.startswith('image/'):
        raise ValueError('Invalid image MIME type.')

    limit = max_bytes if max_bytes is not None else getattr(
        Config, 'PROFILE_IMAGE_MAX_BYTES', 5 * 1024 * 1024
    )
    stream = file_storage.stream
    stream.seek(0)
    header = stream.read(16)
    expected_mime, matcher = _IMAGE_SIGNATURES[ext]
    if not header or not matcher(header):
        raise ValueError('The uploaded file is not a valid image.')

    total_size = len(header)
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        total_size += len(chunk)
        if total_size > limit:
            stream.seek(0)
            max_mb = max(1, limit // (1024 * 1024))
            raise ValueError(f'Profile photo must be {max_mb} MB or smaller.')

    stream.seek(0)
    return generate_safe_filename(raw_name), expected_mime, total_size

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
