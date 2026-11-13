from __future__ import annotations

import re
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook

SUBJECT = 'INFORMATION & COMMUNICATION TECHNOLOGY'
COLUMNS = ['NIC', 'Student Name', 'District Rank', 'Island Rank', 'Z-Score', 'Subject Stream', 'ICT Grade']
MAX_ROWS = 10000
MAX_UPLOAD_BYTES = 3 * 1024 * 1024


def normalize_nic(value) -> str:
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = re.sub(r'[\s-]+', '', str(value)).upper()
    return re.sub(r'\.0+$', '', text) if re.fullmatch(r'\d+\.0+', text) else text


def valid_nic(value: str) -> bool:
    return bool(re.fullmatch(r'(?:[0-9]{12}|[0-9]{9}[VX])', value))


def import_records(content: bytes) -> list[dict]:
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError('The workbook must be smaller than 3 MB.')
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 30 * 1024 * 1024:
                raise ValueError('This workbook expands beyond the supported size.')
        book = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except (BadZipFile, KeyError, OSError) as exc:
        raise ValueError('Upload an .xlsx or .xlsm workbook.') from exc
    try:
        records = []
        first = True
        full_header = False
        for row in book.worksheets[0].iter_rows(min_col=1, max_col=7, values_only=True):
            nic = normalize_nic(row[0])
            if not nic:
                continue
            if first and nic in {'NIC', 'NICNUMBER', 'NICNUMBERS'}:
                full_header = [str(value or '').strip() for value in row] == COLUMNS
                first = False
                continue
            first = False
            record = {column: '' for column in COLUMNS}
            record['NIC'] = nic
            if full_header:
                record.update({column: text(row[index]) for index, column in enumerate(COLUMNS[1:], 1)})
            records.append(record)
            if len(records) > MAX_ROWS:
                raise ValueError(f'Import up to {MAX_ROWS:,} NICs at a time.')
        if not records:
            raise ValueError('No NICs in column A.')
        return records
    finally:
        book.close()


def import_nics(content: bytes) -> list[str]:
    return [record['NIC'] for record in import_records(content)]


def text(value) -> str:
    return '' if value is None else str(value).strip()


def subject_key(value: str) -> str:
    return re.sub(r'[^A-Z0-9]+', ' ', value.upper().replace('&', ' AND ')).strip()


def normalize_result(data: dict, nic: str, exam_year: str) -> dict:
    if not isinstance(data, dict):
        raise ValueError('The results service returned an unexpected response.')
    if data.get('errMsge') or data.get('error'):
        raise ValueError(text(data.get('errMsge') or data['error']))
    returned_nic = normalize_nic(data.get('nic'))
    if returned_nic and returned_nic != nic:
        raise ValueError('The service returned a different NIC. No result was saved.')
    returned_year = re.search(r'\b(?:19|20)[0-9]{2}\b', text(data.get('year')))
    if not returned_year or returned_year.group() != exam_year:
        raise ValueError('The official service returned a different exam year. No result was saved.')
    extras = {text(item.get('param')).lower(): text(item.get('value'))
              for item in data.get('studentInfo') or [] if isinstance(item, dict)}
    def field(key, label):
        return text(data.get(key)) or extras.get(label.lower(), '')
    grade = ''
    for item in data.get('subjectResults') or []:
        if isinstance(item, dict) and subject_key(text(item.get('subjectName'))) == subject_key(SUBJECT):
            grade = text(item.get('subjectResult'))
            break
    values = {
        'NIC': nic, 'Student Name': field('name', 'Name'),
        'District Rank': field('districtRank', 'District Rank'),
        'Island Rank': field('islandRank', 'Island Rank'),
        'Z-Score': field('zScore', 'Z-Score'),
        'Subject Stream': field('stream', 'Subject Stream'), 'ICT Grade': grade,
    }
    if not any(values[column] for column in COLUMNS[1:]):
        raise ValueError('No readable student result was returned. Complete a fresh CAPTCHA and retry.')
    missing = [column for column in COLUMNS[1:] if not values[column]]
    return {'values': values, 'status': 'partial' if missing else 'complete',
            'note': 'Unavailable: ' + ', '.join(missing) if missing else ''}


def export_workbook(rows: list[dict]) -> bytes:
    if len(rows) > MAX_ROWS:
        raise ValueError('Too many rows to export.')
    book = Workbook()
    sheet = book.active
    sheet.title = 'ICT Results'
    sheet.append(COLUMNS)
    for row in rows:
        sheet.append([''] * len(COLUMNS))
        for index, column in enumerate(COLUMNS, 1):
            cell = sheet.cell(sheet.max_row, index)
            cell.value = text(row.get(column))[:32000]
            # Keep NICs and externally supplied values as text, never formulas.
            cell.data_type = 's'
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    for letter, width in zip('ABCDEFG', [19, 40, 17, 17, 15, 29, 15]):
        sheet.column_dimensions[letter].width = width
    from openpyxl.styles import Font, PatternFill, Alignment
    for cell in sheet[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='FF0000')
        cell.alignment = Alignment(vertical='center')
    sheet.row_dimensions[1].height = 27
    output = BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()
