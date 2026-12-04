import os
import html
import ipaddress
import logging
import re
from urllib.parse import urlsplit

from flask import current_app, request, url_for

_seo_logger = logging.getLogger('studyhub.seo')
_logged_seo_states = set()


PUBLIC_ENDPOINTS = {
    'main.index',
    'main.subjects',
    'main.subject_details',
    'main.material_details',
    'main.notes_page',
    'main.assignments_page',
    'main.books_page',
    'main.practicals_page',
    'main.question_papers_page',
    'main.important_questions_page',
    'main.syllabus_page',
    'main.search',
    'main.about',
    'main.cookie_policy',
    'main.privacy_policy',
    'main.terms_of_service',
    'main.contact',
}

PAGE_DESCRIPTIONS = {
    'main.index': (
        'Access college study materials, notes, assignments, books, practicals '
        'and question papers in one place with StudyHub.'
    ),
    'main.subjects': 'Browse StudyHub subjects and find relevant course materials.',
    'main.notes_page': 'Browse notes and study resources available on StudyHub.',
    'main.assignments_page': 'Find assignments and coursework resources on StudyHub.',
    'main.books_page': 'Browse books and recommended reading available on StudyHub.',
    'main.practicals_page': 'Find practicals and lab resources on StudyHub.',
    'main.question_papers_page': 'Browse question papers and exam preparation resources.',
    'main.important_questions_page': 'Review important questions and exam preparation materials.',
    'main.syllabus_page': 'Browse course syllabus and curriculum resources on StudyHub.',
    'main.search': 'Search StudyHub for notes, books, assignments, and other study materials.',
    'main.about': 'Learn about StudyHub and its college study material resources.',
    'main.cookie_policy': 'Learn how StudyHub uses necessary and optional cookies.',
    'main.privacy_policy': (
        'Learn what account, login, and study activity information StudyHub '
        'processes, why it is used, and how to contact us about your data.'
    ),
    'main.terms_of_service': (
        'Read the terms for using StudyHub accounts, study resources, '
        'user-provided content, and platform features.'
    ),
    'main.contact': 'Contact StudyHub for help with study materials and your account.',
    'auth.login': 'Sign in to your StudyHub account to access your study materials.',
    'auth.register': 'Create a StudyHub account to access notes, books, and course resources.',
    'auth.forgot_password': 'Request help resetting the password for your StudyHub account.',
    'auth.reset_password': 'Set a new password for your StudyHub account.',
}


def _public_origin():
    configured_public = current_app.config.get('PUBLIC_BASE_URL')
    if isinstance(configured_public, str) and configured_public.strip():
        configured = configured_public.strip()
    elif configured_public not in (None, ''):
        return ''
    else:
        render_url = (
            current_app.config.get('RENDER_EXTERNAL_URL')
            or os.getenv('RENDER_EXTERNAL_URL', '')
        )
        if isinstance(render_url, str) and render_url.strip():
            configured = render_url.strip()
        elif current_app.config.get('IS_RENDER'):
            configured = 'https://college-study-material.onrender.com'
        else:
            return ''

    if not isinstance(configured, str):
        return ''
    configured = configured.strip()
    if not configured:
        return ''

    try:
        parsed = urlsplit(configured)
        port = parsed.port
    except ValueError:
        return ''
    if (
        not parsed.netloc
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ('', '/')
    ):
        return ''

    hostname = parsed.hostname.lower()
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None

    if parsed.scheme == 'http':
        is_loopback_origin = hostname == 'localhost' or (
            address is not None and address.is_loopback
        )
        try:
            request_address = ipaddress.ip_address(request.remote_addr or '')
            is_local_request = request_address.is_loopback
        except ValueError:
            is_local_request = False
        request_hostname = ''
        try:
            request_hostname = urlsplit(
                '//' + request.host
            ).hostname or ''
            request_address = ipaddress.ip_address(request_hostname)
            is_local_host = request_address.is_loopback
        except ValueError:
            is_local_host = request_hostname.lower() == 'localhost'
        if (
            not is_loopback_origin
            or not (
                current_app.testing
                or current_app.debug
                or (is_local_request and is_local_host)
            )
        ):
            return ''
        if not (current_app.testing or current_app.debug):
            return ''
    elif parsed.scheme != 'https':
        return ''

    if parsed.scheme == 'https' and (
        hostname == 'localhost'
        or hostname.endswith((
            '.localhost', '.local', '.test', '.invalid', '.internal',
            '.intranet', '.lan', '.home', '.corp', '.private', '.intra',
        ))
        or (hostname.endswith('.example') and not current_app.testing)
        or (address is not None and (
            address.is_private or address.is_loopback or address.is_reserved
        ))
        or (address is None and '.' not in hostname)
    ):
        return ''

    normalized_host = f'[{hostname}]' if ':' in hostname else hostname
    return parsed.scheme + '://' + normalized_host + (
        f':{port}' if port is not None else ''
    )


def absolute_public_url(path):
    origin = _public_origin()
    if not origin or not isinstance(path, str) or not path.startswith('/'):
        return ''
    return origin + path


def build_seo_context():
    endpoint = request.endpoint or ''
    is_public = endpoint in PUBLIC_ENDPOINTS
    is_indexable = is_public and endpoint != 'main.search'

    if is_public:
        try:
            path = url_for(endpoint, **(request.view_args or {}))
        except (TypeError, ValueError):
            path = url_for('main.index')
    else:
        path = url_for('main.index')

    image_filename = 'images/og-studyhub.png'
    image_path = url_for('static', filename=image_filename)
    image_file = os.path.join(
        current_app.static_folder or '',
        image_filename.replace('/', os.sep),
    )
    origin = _public_origin()
    image_exists = os.path.isfile(image_file)
    image_url = (
        origin + image_path
        if origin and is_public and image_exists
        else ''
    )

    state_key = (endpoint, is_public, origin, image_exists, image_url)
    if is_public and (not origin or not image_exists or not image_url):
        _seo_logger.warning(
            'SEO metadata incomplete endpoint=%s public_page=%s public_origin=%s og_image_exists=%s og_image_url=%s',
            endpoint or 'none',
            is_public,
            origin or 'none',
            image_exists,
            image_url or 'none',
        )
    else:
        if state_key not in _logged_seo_states:
            if len(_logged_seo_states) >= 128:
                _logged_seo_states.clear()
            _logged_seo_states.add(state_key)
            _seo_logger.info(
                'SEO metadata diagnostics endpoint=%s public_page=%s public_origin=%s og_image_exists=%s og_image_url=%s',
                endpoint or 'none',
                is_public,
                origin or 'none',
                image_exists,
                image_url or 'none',
            )
        _seo_logger.debug(
            'SEO metadata context endpoint=%s public_page=%s public_origin=%s og_image_exists=%s og_image_url=%s',
            endpoint or 'none',
            is_public,
            origin or 'none',
            image_exists,
            image_url or 'none',
        )

    return {
        'is_public_page': is_public,
        'is_indexable_page': is_indexable,
        'canonical_url': origin + path if origin and is_public else '',
        'og_image_url': image_url,
        'og_image_secure_url': image_url if image_url.startswith('https://') else '',
        'og_image_type': 'image/png',
        'og_image_width': '1200',
        'og_image_height': '630',
        'og_image_alt': 'StudyHub - college study materials and course resources',
        'default_meta_description': PAGE_DESCRIPTIONS.get(
            endpoint,
            'Explore college study materials and course resources on StudyHub.',
        ),
    }


def clean_meta_description(value, limit=300):
    text = html.unescape(str(value or ''))
    text = re.sub(r'<[^>]*>', ' ', text)
    text = ' '.join(text.split())
    return text[:limit]
