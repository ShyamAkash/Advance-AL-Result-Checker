"""Column and subject mapping for the multi-sheet A/L results template."""
import re

STREAMS = {name.casefold(): name for name in ('Maths', 'Commerce', 'Arts', 'ET', 'BST')}
HEADERS = ('Count', 'Name', 'NIC', 'Index', 'ICT', 'Subject 1', 'Mark 1',
           'Subject 2', 'Mark 2', 'Island Rank', 'District Rank', 'District', 'Z-Score')
FIELDS = ('Student Name', 'NIC', 'Index Number', 'ICT Grade', 'Subject 1', 'Mark 1',
          'Subject 2', 'Mark 2', 'Island Rank', 'District Rank', 'District', 'Z-Score')
RESULT_FIELDS = ('Index Number', 'ICT Grade', 'Mark 1', 'Mark 2', 'Island Rank',
                 'District Rank', 'District', 'Z-Score')
NO_ICT = 'No ICT'
ICT_NAMES = {'ICT', 'INFORMATION AND COMMUNICATION TECHNOLOGY'}
EXCLUDED = {'GENERAL ENGLISH', 'GENERAL INFORMATION TECHNOLOGY', 'GIT',
            'COMMON GENERAL TEST', 'COMMON GENERAL PAPER', 'GENERAL COMMON TEST'}
DEFAULT_SUBJECTS = {'Maths': ('Maths', 'Physics'), 'ET': ('ET', 'SFT'), 'BST': ('BST', 'SFT')}
ALIASES = {
    'COMBINED MATHEMATICS': 'Maths', 'COMBINED MATHS': 'Maths', 'MATHS': 'Maths',
    'PHYSICS': 'Physics', 'ENGINEERING TECHNOLOGY': 'ET', 'ET': 'ET',
    'BIO SYSTEMS TECHNOLOGY': 'BST', 'BIOSYSTEMS TECHNOLOGY': 'BST',
    'BIO SYSTEM TECHNOLOGY': 'BST', 'BIOSYSTEM TECHNOLOGY': 'BST', 'BST': 'BST',
    'SCIENCE FOR TECHNOLOGY': 'SFT', 'SFT': 'SFT', 'ACCOUNTING': 'Accounting',
    'ECONOMICS': 'Economics', 'BUSINESS STUDIES': 'Business Studies',
    'POLITICAL SCIENCE': 'Political Science', 'GEOGRAPHY': 'Geography',
    'LOGIC AND SCIENTIFIC METHOD': 'Logic', 'COMMUNICATION AND MEDIA STUDIES': 'Media',
}


def sheets(book):
    candidates = []
    for sheet in book.worksheets:
        if sheet.title.casefold() not in STREAMS:
            continue
        first = next(sheet.iter_rows(max_row=1, max_col=13, values_only=True), ())
        labels = tuple(str(value or '').strip().casefold() for value in first)
        candidates.append((sheet, labels))
    expected = tuple(value.casefold() for value in HEADERS)
    if not any(labels[:3] == expected[:3] for _, labels in candidates):
        return []
    for sheet, labels in candidates:
        if labels != expected:
            raise ValueError(f'Check the A through M column titles in row 1 of {sheet.title}.')
    return [sheet for sheet, _ in candidates]


def defaults(book):
    subjects = DEFAULT_SUBJECTS.copy()
    if 'SETTINGS' in book.sheetnames:
        settings = next(book['SETTINGS'].iter_rows(min_row=2, max_row=2, max_col=20, values_only=True), ())
        for stream, offset in [('Maths', 9), ('ET', 13), ('BST', 17)]:
            if settings and settings[offset] and settings[offset+2]:
                subjects[stream] = (str(settings[offset]).strip(), str(settings[offset+2]).strip())
    return subjects


def student_rows(sheet, *, max_col=14):
    # Count and the two subject formulas can exist on every unused table row.
    for number, row in enumerate(sheet.iter_rows(min_row=2, max_col=max_col, values_only=True), 2):
        if any(row[i] is not None and str(row[i]).strip() for i in (1, 2, 3, 4, 6, 8, 9, 10, 11, 12)):
            yield number, row


def subject_key(name):
    return re.sub(r'[^A-Z0-9]+', ' ', name.upper().replace('&', ' AND ')).strip()


def stream_name(value):
    key = subject_key(value or '').removesuffix(' STREAM')
    if key in {'NON', 'MATH', 'MATHS', 'MATHEMATICS', 'PHYSICAL SCIENCE', 'PHYSICAL SCIENCES'}:
        return 'Maths'
    if key == 'ART':
        return 'Arts'
    return STREAMS.get(ALIASES.get(key, key).casefold())


def subject_label(name):
    return ALIASES.get(subject_key(name), name.strip())


def read_subjects(items):
    """Keep the official spelling of subjects without a workbook abbreviation."""
    grade = ''
    has_ict = False
    subjects = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get('subjectName') or '').strip()
        key = subject_key(name)
        mark = str(item.get('subjectResult') or '').strip()
        if key in ICT_NAMES:
            has_ict = True
            grade = grade or mark
        elif name and key not in EXCLUDED:
            label = subject_label(name)
            identity = subject_key(label) or label.casefold()
            if identity not in subjects or not subjects[identity][1]:
                subjects[identity] = (label, mark)
    # A partial response or an ICT entry with a blank grade cannot establish absence.
    return grade, list(subjects.values()), not has_ict and len(subjects) == 3


def append_note(current, extra):
    parts = current.split(' | ') if current else []
    for part in extra.split(' | '):
        if part and part not in parts:
            parts.append(part)
    return ' | '.join(parts)


def no_ict(data):
    return not data.get('ICT Grade') and NO_ICT in data.get('Result Note', '').split(' | ')


def fill_results(data, result):
    """Reserve matching slots before allocating previously unseen subjects."""
    # CSV rows start without a worksheet. Excel rows keep their assigned stream.
    if result.get('Subject Stream') and not stream_name(data.get('Subject Stream')):
        raw = result['Subject Stream'].strip()
        data['Subject Stream'] = stream_name(raw) or raw[:32000]
        if not data.get('Subject 1') and not data.get('Subject 2'):
            for slot, label in enumerate(DEFAULT_SUBJECTS.get(data['Subject Stream'], ()), 1):
                data[f'Subject {slot}'] = label
                data['_defaults'] = data.get('_defaults', '') + str(slot)

    for field in ('Student Name', 'Index Number', 'ICT Grade', 'Island Rank', 'District Rank', 'District', 'Z-Score'):
        if not data.get(field) and result.get(field):
            data[field] = str(result[field]).strip()[:32000]
            if field == 'Student Name' and '_csv_district' in data:
                data[field] = data[field].title()

    note = append_note(data.get('Result Note', ''), result.get('Result Note', ''))
    subjects = {}
    for slot in (1, 2, 3):
        name = result.get(f'Subject {slot}')
        if name:
            label = subject_label(name)
            subjects[label.casefold()] = (label, str(result.get(f'Mark {slot}') or '').strip())

    free = []
    for slot in (1, 2):
        name = data.get(f'Subject {slot}', '')
        mark = f'Mark {slot}'
        match = subjects.pop(subject_label(name).casefold(), None)
        if match:
            data[mark] = data.get(mark) or match[1][:32000]
        elif not data.get(mark) and (not name or str(slot) in data.get('_defaults', '')):
            free.append(slot)

    for label, grade in subjects.values():
        if free:
            slot = free.pop(0)
            data[f'Subject {slot}'] = label[:32000]
            data[f'Mark {slot}'] = grade[:32000]
            data['_defaults'] = data.get('_defaults', '').replace(str(slot), '')
        else:
            # The template has only two non-ICT subject columns.
            note = append_note(note, f'{label} ({grade})' if grade else label)
    if note:
        data['Result Note'] = note[:32000]
    return data
