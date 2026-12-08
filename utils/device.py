"""Device description helpers for login session tracking.

Collects best-effort device, OS, and browser details using User-Agent Client Hints
(UA-CH high-entropy client hints and ``Sec-CH-UA-*`` request headers) with
truthful User-Agent fallbacks.

Design guarantees:
- Exact mobile device models (e.g. ``vivo T5x``, ``OPPO K13x``, ``Samsung Galaxy M35``)
  are reported only when explicitly provided by the browser.
- Chrome User-Agent Reduction placeholders (``"K"`` model and reduced ``"Android 10"``)
  are never treated as real hardware or OS versions.
- Device models are never guessed from IP address or screen resolution.
- When exact model data is unavailable, a truthful device class fallback is used
  (``Android Phone``, ``Android Tablet``, ``Windows PC``, ``iPhone``, ``Unknown Device``).
"""

import json
import re
from collections.abc import Mapping


_PLACEHOLDER_MODELS = {
    '',
    'k',
    'unknown',
    'generic',
    'android',
    'mobile',
    'phone',
    'tablet',
    'smartphone',
    'desktop',
    'pc',
    'linux',
    'windows',
    'macintosh',
}

_GREASE_BRAND_MARKERS = (
    'not(a:brand',
    'not/a)brand',
    'not a(brand',
    'not;a=brand',
    'not_a_brand',
)

_BRAND_PRIORITY = (
    ('microsoft edge', 'Edge'),
    ('edge', 'Edge'),
    ('opera', 'Opera'),
    ('samsung internet', 'Samsung Browser'),
    ('brave', 'Brave'),
    ('google chrome', 'Chrome'),
    ('chrome', 'Chrome'),
    ('firefox', 'Firefox'),
    ('safari', 'Safari'),
    ('chromium', 'Chrome'),
)


def _clean_text(value, max_len=120):
    """Strip control characters, angle brackets, and excess whitespace."""
    if not isinstance(value, str):
        return ''
    cleaned = re.sub(r'[\x00-\x1f\x7f<>`]', ' ', value)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].strip()
    return cleaned


def _unquote_ch_value(value):
    """Strip surrounding HTTP Structured Header quotes cleanly."""
    text = _clean_text(value, max_len=256)
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1].strip()
    return text


def _is_placeholder_model(model):
    """Return True if a reported model string is empty or a known UA-reduction placeholder."""
    if not model:
        return True
    normalized = model.strip().lower()
    if normalized in _PLACEHOLDER_MODELS:
        return True
    # Single-character sentinel tokens like Chrome's "K"
    if len(normalized) <= 1:
        return True
    return False


def _sanitize_model(raw_model):
    """Return a clean, non-placeholder device model or None."""
    cleaned = _clean_text(raw_model, max_len=80)
    if _is_placeholder_model(cleaned):
        return None
    return cleaned


def _is_grease_brand(brand):
    lowered = (brand or '').strip().lower()
    if not lowered:
        return True
    if any(marker in lowered for marker in _GREASE_BRAND_MARKERS):
        return True
    return 'not' in lowered and 'brand' in lowered


def _pick_brand_and_version(brand_list):
    """Pick the most informative browser name and version from a UA-CH brand list."""
    parsed_entries = []
    for item in brand_list or []:
        if not isinstance(item, Mapping):
            continue
        brand = _clean_text(str(item.get('brand') or ''), max_len=64)
        version = _clean_text(str(item.get('version') or ''), max_len=32)
        if not brand or _is_grease_brand(brand):
            continue
        parsed_entries.append((brand, version or None))

    if not parsed_entries:
        return None, None

    for needle, canonical in _BRAND_PRIORITY:
        for brand, version in parsed_entries:
            if needle in brand.lower():
                return canonical, version

    first_brand, first_version = parsed_entries[0]
    return first_brand, first_version


def _parse_sec_ch_brand_header(header_value):
    """Parse ``Sec-CH-UA`` or ``Sec-CH-UA-Full-Version-List`` structured header values."""
    if not header_value or not isinstance(header_value, str):
        return []
    entries = []
    for part in header_value.split(','):
        match = re.match(r'\s*"([^"]+)"\s*;\s*v="([^"]*)"', part)
        if match:
            entries.append({'brand': match.group(1), 'version': match.group(2)})
    return entries


def _parse_sec_ch_mobile(header_value):
    """Parse ``Sec-CH-UA-Mobile`` structured boolean (?1 / ?0)."""
    if isinstance(header_value, bool):
        return header_value
    if not isinstance(header_value, str):
        return None
    text = header_value.strip()
    if text == '?1' or text.lower() == 'true':
        return True
    if text == '?0' or text.lower() == 'false':
        return False
    return None


def sanitize_device_hints(raw_hints):
    """Validate and normalize untrusted JSON/dict client hints from the browser.

    Never reads IP addresses or screen dimensions; malformed values are safely
    discarded.
    """
    if not raw_hints:
        return {}

    if isinstance(raw_hints, str):
        if len(raw_hints) > 4096:
            return {}
        try:
            raw_hints = json.loads(raw_hints)
        except (TypeError, ValueError):
            return {}

    if not isinstance(raw_hints, Mapping):
        return {}

    sanitized = {}

    model = _sanitize_model(raw_hints.get('model'))
    if model:
        sanitized['model'] = model

    platform = _unquote_ch_value(raw_hints.get('platform'))
    if platform:
        sanitized['platform'] = platform[:48]

    platform_version = _unquote_ch_value(raw_hints.get('platformVersion'))
    if platform_version and re.match(r'^[0-9]+(?:\.[0-9]+)*$', platform_version):
        sanitized['platformVersion'] = platform_version[:32]

    if isinstance(raw_hints.get('mobile'), bool):
        sanitized['mobile'] = raw_hints['mobile']

    raw_brands = raw_hints.get('fullVersionList')
    if not isinstance(raw_brands, list):
        raw_brands = raw_hints.get('brands')
    if isinstance(raw_brands, list):
        clean_brands = []
        for entry in raw_brands[:12]:
            if not isinstance(entry, Mapping):
                continue
            brand = _clean_text(entry.get('brand'), max_len=64)
            version = _clean_text(entry.get('version'), max_len=32)
            if brand:
                clean_brands.append({'brand': brand, 'version': version})
        if clean_brands:
            sanitized['fullVersionList'] = clean_brands

    return sanitized


def _is_reduced_android_ua(user_agent):
    """Detect Chrome reduced Android User-Agent strings (e.g. 'Android 10; K')."""
    if not user_agent:
        return False
    ua = user_agent.lower()
    if 'android 10; k' in ua:
        return True
    if 'android 10' in ua and ('chrome/' in ua or 'edga/' in ua or 'opr/' in ua):
        chrome_match = re.search(r'chrome/(\d+)', ua)
        if chrome_match and int(chrome_match.group(1)) >= 107:
            return True
    return False


def parse_browser_details(user_agent, client_hints=None, headers=None):
    """Return ``(browser_name, browser_version)`` preferring UA-CH fullVersionList."""
    hints = client_hints if isinstance(client_hints, Mapping) else {}
    hdrs = headers if (headers is not None and hasattr(headers, 'get')) else {}

    ch_brands = hints.get('fullVersionList') or []
    if not ch_brands and hdrs:
        ch_brands = (
            _parse_sec_ch_brand_header(hdrs.get('Sec-CH-UA-Full-Version-List', ''))
            or _parse_sec_ch_brand_header(hdrs.get('Sec-CH-UA', ''))
        )
    ch_name, ch_ver = _pick_brand_and_version(ch_brands)
    if ch_name:
        return ch_name, ch_ver

    if not user_agent:
        return 'Unknown Browser', None

    ua = user_agent.lower()
    patterns = (
        ('edgios/', 'Edge', r'edgios/([\d.]+)'),
        ('edga/', 'Edge', r'edga/([\d.]+)'),
        ('edg/', 'Edge', r'edg/([\d.]+)'),
        ('edge/', 'Edge', r'edge/([\d.]+)'),
        ('opr/', 'Opera', r'opr/([\d.]+)'),
        ('opios/', 'Opera', r'opios/([\d.]+)'),
        ('opera mini', 'Opera Mini', None),
        ('samsungbrowser/', 'Samsung Browser', r'samsungbrowser/([\d.]+)'),
        ('ucbrowser/', 'UC Browser', r'ucbrowser/([\d.]+)'),
        ('crios/', 'Chrome', r'crios/([\d.]+)'),
        ('fxios/', 'Firefox', r'fxios/([\d.]+)'),
        ('firefox/', 'Firefox', r'firefox/([\d.]+)'),
        ('focus/', 'Firefox', r'focus/([\d.]+)'),
        ('chrome/', 'Chrome', r'chrome/([\d.]+)'),
        ('chromium/', 'Chrome', r'chromium/([\d.]+)'),
    )
    for token, name, version_re in patterns:
        if token in ua:
            ver = None
            if version_re:
                m = re.search(version_re, ua)
                if m:
                    ver = m.group(1)
            return name, ver

    if 'safari/' in ua:
        m = re.search(r'version/([\d.]+)', ua)
        return 'Safari', m.group(1) if m else None
    if 'msie' in ua or 'trident/' in ua:
        return 'Internet Explorer', None
    if 'bot' in ua or 'crawl' in ua or 'spider' in ua or 'headless' in ua:
        return 'Automated Agent', None
    return 'Unknown Browser', None


def parse_browser(user_agent):
    """Return a short browser name from a User-Agent string."""
    browser_name, _ = parse_browser_details(user_agent)
    return browser_name


def parse_os_details(user_agent, client_hints=None, headers=None):
    """Return ``(os_label, os_version)`` using UA-CH platform/version when valid."""
    hints = client_hints if isinstance(client_hints, Mapping) else {}
    hdrs = headers if (headers is not None and hasattr(headers, 'get')) else {}

    platform = hints.get('platform') or _unquote_ch_value(hdrs.get('Sec-CH-UA-Platform', ''))
    platform_version = (
        hints.get('platformVersion')
        or _unquote_ch_value(hdrs.get('Sec-CH-UA-Platform-Version', ''))
    )
    ua_lower = (user_agent or '').lower()

    if platform:
        plat_l = platform.lower()
        if plat_l == 'android':
            major = platform_version.split('.', 1)[0] if platform_version else ''
            if major.isdigit() and int(major) > 0:
                return f'Android {major}', platform_version
            return 'Android', None
        if plat_l == 'windows':
            major = platform_version.split('.', 1)[0] if platform_version else ''
            if major.isdigit():
                if int(major) >= 13:
                    return 'Windows 11', platform_version
                if int(major) >= 1:
                    return 'Windows 10', platform_version
            return 'Windows 10/11', platform_version or None
        if plat_l in ('macos', 'mac os x', 'mac os'):
            major = '.'.join(platform_version.split('.')[:2]) if platform_version else ''
            return (f'macOS {major}' if major else 'macOS'), platform_version or None
        if plat_l == 'ios':
            return ('iOS', platform_version or None)
        if plat_l in ('chromeos', 'chrome os'):
            return 'ChromeOS', platform_version or None
        if plat_l == 'linux':
            return 'Linux', None

    if not user_agent:
        return 'Unknown OS', None

    if 'bot' in ua_lower or 'crawl' in ua_lower or 'spider' in ua_lower:
        return 'Automated Agent', None
    if 'ipad' in ua_lower:
        m = re.search(r'cpu os ([\d_]+)', ua_lower)
        ver = m.group(1).replace('_', '.') if m else None
        return (f'iPadOS {ver}' if ver else 'iPadOS'), ver
    if 'iphone os' in ua_lower or 'ios/' in ua_lower or 'iphone' in ua_lower or (
        'like mac os' in ua_lower and 'android' not in ua_lower
    ):
        m = re.search(r'iphone os ([\d_]+)', ua_lower)
        ver = m.group(1).replace('_', '.') if m else None
        return (f'iOS {ver}' if ver else 'iOS'), ver
    if 'android' in ua_lower:
        if _is_reduced_android_ua(user_agent):
            # Chrome UA Reduction freezes UA at "Android 10; K"; do not trust it.
            return 'Android', None
        match = re.search(r'android\s?([\d.]+)', ua_lower)
        if match:
            return f'Android {match.group(1)}', match.group(1)
        return 'Android', None
    if 'windows nt 10.0' in ua_lower or 'windows nt 11' in ua_lower:
        return 'Windows 10/11', None
    if 'windows nt 6.3' in ua_lower:
        return 'Windows 8.1', '8.1'
    if 'windows nt 6.2' in ua_lower:
        return 'Windows 8', '8'
    if 'windows nt 6.1' in ua_lower:
        return 'Windows 7', '7'
    if 'windows' in ua_lower:
        return 'Windows', None
    if 'mac os x' in ua_lower or 'macos' in ua_lower:
        return 'macOS', None
    if 'cros' in ua_lower:
        return 'ChromeOS', None
    if 'linux' in ua_lower or 'x11' in ua_lower:
        return 'Linux', None
    return 'Unknown OS', None


def parse_os(user_agent):
    """Return a short operating system description."""
    os_label, _ = parse_os_details(user_agent)
    return os_label


def parse_device_type(user_agent, client_hints=None, headers=None):
    """Return device class: Mobile, Tablet, Desktop, Automated Agent, or Unknown Device."""
    hints = client_hints if isinstance(client_hints, Mapping) else {}
    hdrs = headers if (headers is not None and hasattr(headers, 'get')) else {}
    ua = (user_agent or '').lower()

    if 'bot' in ua or 'crawl' in ua or 'spider' in ua:
        return 'Automated Agent'

    mobile_hint = hints.get('mobile')
    if mobile_hint is None and hdrs:
        mobile_hint = _parse_sec_ch_mobile(hdrs.get('Sec-CH-UA-Mobile'))

    platform = (hints.get('platform') or _unquote_ch_value(hdrs.get('Sec-CH-UA-Platform', ''))).lower()

    if 'ipad' in ua or ('android' in ua and 'mobile' not in ua and mobile_hint is not True) or 'tablet' in ua:
        return 'Tablet'
    if mobile_hint is True or 'mobi' in ua or 'iphone' in ua or 'windows phone' in ua:
        return 'Mobile'
    if platform == 'android':
        return 'Tablet' if mobile_hint is False else 'Mobile'
    if mobile_hint is False or platform in ('windows', 'macos', 'mac os x', 'linux', 'chromeos', 'chrome os'):
        return 'Desktop'
    if 'android' in ua:
        return 'Mobile'
    if any(tok in ua for tok in ('windows', 'mac os x', 'macos', 'cros', 'linux', 'x11')):
        return 'Desktop'
    return 'Unknown Device'


def _fallback_device_label(os_label, device_type):
    """Return a truthful device category label when exact model is unavailable."""
    os_l = (os_label or '').lower()
    if device_type == 'Automated Agent' or os_l == 'automated agent':
        return 'Automated Agent'
    if os_l.startswith('ios'):
        return 'iPhone'
    if os_l.startswith('ipados'):
        return 'iPad'
    if os_l.startswith('android'):
        return 'Android Tablet' if device_type == 'Tablet' else 'Android Phone'
    if os_l.startswith('windows'):
        return 'Windows PC'
    if os_l.startswith('macos'):
        return 'Mac'
    if os_l.startswith('chromeos'):
        return 'Chromebook'
    if os_l.startswith('linux'):
        return 'Linux PC'
    return 'Unknown Device'


def describe_device(user_agent, client_hints=None, headers=None):
    """Return a human-readable label such as 'vivo T5x — Chrome' or 'Android Phone — Chrome'."""
    hints = sanitize_device_hints(client_hints) if client_hints else {}
    hdrs = headers if (headers is not None and hasattr(headers, 'get')) else {}

    browser_name, _ = parse_browser_details(user_agent, client_hints=hints, headers=hdrs)
    os_label, _ = parse_os_details(user_agent, client_hints=hints, headers=hdrs)
    device_type = parse_device_type(user_agent, client_hints=hints, headers=hdrs)

    model = hints.get('model') or _sanitize_model(_unquote_ch_value(hdrs.get('Sec-CH-UA-Model', '')))
    device_label = model or _fallback_device_label(os_label, device_type)

    if device_label == 'Unknown Device' and browser_name == 'Unknown Browser':
        return 'Unknown Device'
    if browser_name == 'Unknown Browser':
        return device_label
    return f'{device_label} \u2014 {browser_name}'


def get_request_device_info(request, client_hints=None):
    """Collect best-effort device details from Flask request headers and UA-CH hints.

    Returns a dict with ``device_name``, ``device_model``, ``device_type``,
    ``browser_name``, ``browser_version``, ``operating_system``, ``os_version``,
    ``original_user_agent``, and ``hint_source``.
    """
    user_agent = _clean_text(request.headers.get('User-Agent', '') or '', max_len=512)
    headers = request.headers
    hints = sanitize_device_hints(client_hints) if client_hints else {}

    header_model = _sanitize_model(_unquote_ch_value(headers.get('Sec-CH-UA-Model', '')))
    header_platform = _unquote_ch_value(headers.get('Sec-CH-UA-Platform', ''))
    header_has_ch = bool(
        header_model
        or header_platform
        or headers.get('Sec-CH-UA-Platform-Version')
        or headers.get('Sec-CH-UA-Full-Version-List')
    )

    device_model = hints.get('model') or header_model
    browser_name, browser_version = parse_browser_details(user_agent, client_hints=hints, headers=headers)
    os_label, os_version = parse_os_details(user_agent, client_hints=hints, headers=headers)
    device_type = parse_device_type(user_agent, client_hints=hints, headers=headers)
    device_name = describe_device(user_agent, client_hints=hints, headers=headers)

    if hints:
        hint_source = 'ua-ch-js'
    elif header_has_ch:
        hint_source = 'ua-ch-header'
    elif user_agent:
        hint_source = 'user-agent'
    else:
        hint_source = 'none'

    return {
        'device_name': device_name,
        'device_model': device_model,
        'device_type': device_type,
        'browser_name': browser_name,
        'browser_version': browser_version,
        'operating_system': os_label,
        'os_version': os_version,
        'original_user_agent': user_agent,
        'hint_source': hint_source,
    }
