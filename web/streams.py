"""Column and subject mapping for the multi-sheet A/L results template."""
import re

STREAMS = {name.casefold(): name for name in ('Maths', 'Commerce', 'Arts', 'ET', 'BST')}
HEADERS = ('Count', 'Name', 'NIC', 'Index', 'ICT', 'Subject 1', 'Mark 1',
           'Subject 2', 'Mark 2', 'Island Rank', 'District Rank', 'District', 'Z-Score')
FIELDS = ('Student Name', 'NIC', 'Index Number', 'ICT Grade', 'Subject 1', 'Mark 1',
          'Subject 2', 'Mark 2', 'Island Rank', 'District Rank', 'District', 'Z-Score')
RESULT_FIELDS = ('Index Number', 'ICT Grade', 'Mark 1', 'Mark 2', 'Island Rank',
                 'District Rank', 'District', 'Z-Score')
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


def student_rows(sheet):
    # Count and the two subject formulas can exist on every unused table row.
    for number, row in enumerate(sheet.iter_rows(min_row=2, max_col=14, values_only=True), 2):
        if any(row[i] is not None and str(row[i]).strip() for i in (1, 2, 3, 4, 6, 8, 9, 10, 11, 12)):
            yield number, row


def subject_key(name):
    return re.sub(r'[^A-Z0-9]+', ' ', name.upper().replace('&', ' AND ')).strip()


def subject_label(name):
    return ALIASES.get(subject_key(name), name.strip())


def other_subjects(items):
    pairs = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get('subjectName') or '').strip()
        key = subject_key(name)
        if not key or key in {'ICT', 'INFORMATION AND COMMUNICATION TECHNOLOGY',
                              'GENERAL ENGLISH', 'GENERAL INFORMATION TECHNOLOGY',
                              'COMMON GENERAL TEST', 'COMMON GENERAL PAPER', 'GENERAL COMMON TEST'}:
            continue
        pairs.append((subject_label(name), str(item.get('subjectResult') or '').strip()))
    return pairs


def fill_results(data, result):
    """Match grades to the sheet's subject labels even when the service reverses them."""
    for field in ('Student Name', 'Index Number', 'ICT Grade', 'Island Rank', 'District Rank', 'District', 'Z-Score'):
        if not data.get(field) and result.get(field):
            data[field] = str(result[field]).strip()[:32000]
    for slot in (1, 2):
        name = result.get(f'Subject {slot}')
        if not name:
            continue
        label = subject_label(name)
        match = next((i for i in (1, 2)
                      if subject_label(data.get(f'Subject {i}', '')).casefold() == label.casefold()), None)
        if match is None:
            match = next((i for i in (1, 2) if not data.get(f'Subject {i}') and not data.get(f'Mark {i}')), None)
        if match:
            data[f'Subject {match}'] = data.get(f'Subject {match}') or label[:32000]
            if not data.get(f'Mark {match}'):
                data[f'Mark {match}'] = str(result.get(f'Mark {slot}') or '').strip()[:32000]
    return data
