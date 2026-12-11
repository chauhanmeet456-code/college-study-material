"""Bilingual (English / Gujarati) copy and Quick Action catalog for StudyHub notifications."""

SUPPORTED_LANGUAGES = ('en', 'gu')
DEFAULT_LANGUAGE = 'en'

CATEGORY_LABELS = {
    'en': {
        'subject': 'New Subject',
        'material': 'Study Material',
        'notes': 'Notes',
        'book': 'Book',
        'assignment': 'Assignment',
        'practical': 'Practical',
        'announcement': 'Announcement',
        'registration': 'Student Registration',
        'user_login': 'Security & Login',
        'message': 'Contact Message',
        'b2_failure': 'B2 Cleanup Alert',
        'b2_success': 'B2 Cleanup Success',
        'scheduled': 'Scheduled Notice',
        'system': 'System Update',
    },
    'gu': {
        'subject': 'નવો વિષય',
        'material': 'અભ્યાસ સામગ્રી',
        'notes': 'નોટ્સ',
        'book': 'પુસ્તક',
        'assignment': 'અસાઇનમેન્ટ',
        'practical': 'પ્રેક્ટિકલ',
        'announcement': 'જાહેરાત',
        'registration': 'વિદ્યાર્થી નોંધણી',
        'user_login': 'સુરક્ષા અને લોગિન',
        'message': 'સંપર્ક સંદેશ',
        'b2_failure': 'B2 સફાઈ ચેતવણી',
        'b2_success': 'B2 સફાઈ પૂર્ણ',
        'scheduled': 'શેડ્યૂલ સૂચના',
        'system': 'સિસ્ટમ અપડેટ',
    },
}

QUICK_ACTIONS = {
    'en': {
        'registration': [{'action': 'open', 'title': 'View Student'}],
        'user_login': [{'action': 'open', 'title': 'Open Dashboard'}],
        'contact': [{'action': 'open', 'title': 'View Contact'}],
        'subject': [{'action': 'open', 'title': 'View Subject'}],
        'material': [{'action': 'open', 'title': 'View Material'}],
        'notes': [{'action': 'open', 'title': 'View Material'}],
        'book': [{'action': 'open', 'title': 'View Material'}],
        'b2_failure': [{'action': 'open', 'title': 'Manage B2 Cleanup'}],
        'b2_success': [{'action': 'open', 'title': 'Manage B2 Cleanup'}],
        'announcement': [{'action': 'open', 'title': 'Open Dashboard'}],
        'scheduled': [{'action': 'open', 'title': 'Open Dashboard'}],
    },
    'gu': {
        'registration': [{'action': 'open', 'title': 'વિદ્યાર્થી જુઓ'}],
        'user_login': [{'action': 'open', 'title': 'ડેશબોર્ડ ખોલો'}],
        'contact': [{'action': 'open', 'title': 'સંદેશ જુઓ'}],
        'subject': [{'action': 'open', 'title': 'વિષય જુઓ'}],
        'material': [{'action': 'open', 'title': 'સામગ્રી જુઓ'}],
        'notes': [{'action': 'open', 'title': 'સામગ્રી જુઓ'}],
        'book': [{'action': 'open', 'title': 'સામગ્રી જુઓ'}],
        'b2_failure': [{'action': 'open', 'title': 'B2 સફાઈ મેનેજ કરો'}],
        'b2_success': [{'action': 'open', 'title': 'B2 સફાઈ મેનેજ કરો'}],
        'announcement': [{'action': 'open', 'title': 'ડેશબોર્ડ ખોલો'}],
        'scheduled': [{'action': 'open', 'title': 'ડેશબોર્ડ ખોલો'}],
    },
}


def normalize_language(raw_lang):
    code = str(raw_lang or DEFAULT_LANGUAGE).strip().lower()
    if code in SUPPORTED_LANGUAGES:
        return code
    return DEFAULT_LANGUAGE


def get_category_label(category, lang='en'):
    loc = normalize_language(lang)
    key = str(category or 'system').strip().lower()
    return CATEGORY_LABELS[loc].get(key, CATEGORY_LABELS['en'].get(key, 'Notification'))


def get_quick_actions(event_key, lang='en'):
    loc = normalize_language(lang)
    key = str(event_key or '').strip().lower()
    actions = QUICK_ACTIONS[loc].get(key) or QUICK_ACTIONS['en'].get(key)
    if not actions:
        return QUICK_ACTIONS[loc]['announcement']
    return [dict(item) for item in actions]


def format_subject_copy(subject_name, subject_code='', lang='en', is_admin=False):
    loc = normalize_language(lang)
    code_suffix = f' ({subject_code})' if subject_code else ''
    if loc == 'gu':
        title = 'વિષય પ્રકાશિત' if is_admin else 'નવો વિષય પ્રકાશિત'
        body = f'{subject_name}{code_suffix} હવે StudyHub પર ઉપલબ્ધ છે — નોટ્સ અને સામગ્રી જુઓ.'
        return title, body
    title = 'Subject Published' if is_admin else 'New Subject Published'
    body = f'{subject_name}{code_suffix} is now live — explore notes and resources on StudyHub.'
    return title, body


def format_material_copy(title_text, category_name='', subject_name='', lang='en'):
    loc = normalize_language(lang)
    cat_lower = str(category_name or '').strip().lower()
    if loc == 'gu':
        if cat_lower == 'notes':
            push_title = 'નવી નોટ્સ પ્રકાશિત'
        elif cat_lower == 'book':
            push_title = 'નવું પુસ્તક પ્રકાશિત'
        elif cat_lower == 'assignment':
            push_title = 'નવું અસાઇનમેન્ટ પ્રકાશિત'
        elif cat_lower == 'practical':
            push_title = 'નવું પ્રેક્ટિકલ પ્રકાશિત'
        else:
            push_title = 'નવી અભ્યાસ સામગ્રી પ્રકાશિત'
        body = (
            f'{title_text} — {subject_name} હવે StudyHub પર તૈયાર છે.'
            if subject_name
            else f'{title_text} હવે StudyHub પર ઉપલબ્ધ છે.'
        )
        return push_title, body

    if cat_lower == 'notes':
        push_title = 'New Notes Published'
    elif cat_lower == 'book':
        push_title = 'New Book Published'
    elif cat_lower == 'assignment':
        push_title = 'New Assignment Published'
    elif cat_lower == 'practical':
        push_title = 'New Practical Published'
    else:
        push_title = 'New Study Material Published'
    body = (
        f'{title_text} — {subject_name} is ready on StudyHub.'
        if subject_name
        else f'{title_text} is now available on StudyHub.'
    )
    return push_title, body


def format_announcement_copy(headline, lang='en'):
    loc = normalize_language(lang)
    if loc == 'gu':
        return 'StudyHub જાહેરાત', headline or 'મહત્વપૂર્ણ StudyHub અપડેટ'
    return 'StudyHub Announcement', headline or 'Important StudyHub Update'


def format_registration_copy(student_name, lang='en'):
    loc = normalize_language(lang)
    if loc == 'gu':
        return (
            'નવો વિદ્યાર્થી નોંધાયો',
            f'{student_name} StudyHub પર જોડાયા છે. Admin માં વિદ્યાર્થી ખાતું જુઓ.',
        )
    return (
        'New Student Registered',
        f'{student_name} joined StudyHub. Review student accounts in Admin.',
    )


def format_login_copy(student_name, login_method, device_name, lang='en'):
    loc = normalize_language(lang)
    if loc == 'gu':
        method_label = 'Google સાઇન-ઇન' if login_method == 'google' else 'OTP ચકાસણી'
        return (
            'વિદ્યાર્થીએ સાઇન ઇન કર્યું',
            f'{student_name} એ {method_label} દ્વારા {device_name} પર સાઇન ઇન કર્યું.',
        )
    method_label = 'Google Sign-In' if login_method == 'google' else 'OTP Verified'
    return (
        'Student Signed In',
        f'{student_name} signed in via {method_label} on {device_name}.',
    )


def format_contact_copy(sender_name, subject_line, lang='en'):
    loc = normalize_language(lang)
    if loc == 'gu':
        return (
            'નવો સંપર્ક સંદેશ',
            f'{sender_name} તરફથી સંદેશ: {subject_line}',
        )
    return (
        'New Contact Message',
        f'{sender_name} sent a message: {subject_line}',
    )


def format_b2_failure_copy(attempt, retryable=True, lang='en'):
    loc = normalize_language(lang)
    if loc == 'gu':
        note = (
            'આપોઆપ ફરી પ્રયાસ શેડ્યૂલ કર્યો છે.'
            if retryable
            else 'મહત્તમ પ્રયાસો પૂર્ણ; મેન્યુઅલ તપાસ જરૂરી છે.'
        )
        return (
            'B2 સફાઈ નિષ્ફળ',
            f'પ્રયાસ {int(attempt)} માં ક્લાઉડ સ્ટોરેજ સફાઈ નિષ્ફળ ગઈ. {note}',
        )
    note = (
        'Automatic retry scheduled.'
        if retryable
        else 'Maximum retries reached; manual retry needed.'
    )
    return (
        'B2 Cleanup Failure',
        f'Cloud storage cleanup failed on attempt {int(attempt)}. {note}',
    )


def format_b2_success_copy(deleted_count, lang='en'):
    loc = normalize_language(lang)
    count = max(1, int(deleted_count))
    if loc == 'gu':
        return (
            'B2 સફાઈ પૂર્ણ',
            f'{count} કતારબદ્ધ ક્લાઉડ ફાઇલ સફળતાપૂર્વક દૂર થઈ.',
        )
    noun = 'file' if count == 1 else 'files'
    return (
        'B2 Cleanup Completed',
        f'{count} queued cloud storage {noun} removed cleanly.',
    )
