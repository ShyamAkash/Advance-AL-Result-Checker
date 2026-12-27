from __future__ import annotations

import re
import posixpath
from dataclasses import dataclass
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from web import streams
from lxml import etree
from openpyxl import Workbook, load_workbook
from openpyxl.utils.cell import range_boundaries, get_column_letter

SUBJECT = 'INFORMATION & COMMUNICATION TECHNOLOGY'
COLUMNS = ['NIC', 'Student Name', 'District Rank', 'Island Rank', 'Z-Score', 'Subject Stream', 'ICT Grade']
TEMPLATE_RESULTS = ('Index Number', 'District Rank', 'Island Rank', 'Z-Score', 'ICT Grade', 'Subject Stream')
INVALID_ID = 'Invalid ID'


def template_layout(first):
    labels = [text(value).casefold() for value in first]
    if labels[5] == 'nic' or labels[:2] == ['first name', 'last name']:
        return True, True
    # Warn on a shortened first-row NIC instead of treating it as a title.
    if scientific_nic(first[0]):
        return False, False
    if labels[0] and labels[1] and not valid_nic(normalize_nic(first[0])) and scientific_nic(first[5]):
        return True, False
    # A headerless roster has names and a phone in A:C, and the NIC in F.
    roster = bool(labels[0] and labels[1] and not valid_nic(normalize_nic(first[0]))
                  and (valid_nic(normalize_nic(first[5])) or
                       re.fullmatch(r'[+()0-9 .-]{7,}', labels[2])))
    # A short/mistyped number in A1 is still a row, not a heading.
    looks_like_id = bool(re.fullmatch(r'[0-9]{5,}[a-zA-Z]?|[0-9]+[.][0-9]+E[+][0-9]+',
                                      normalize_nic(first[0])))
    return roster, not roster and not looks_like_id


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


def scientific_nic(value):
    """Detect exponential notation stored as text, not an Excel display format."""
    return isinstance(value, str) and bool(re.fullmatch(
        r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)[Ee][+-]?[0-9]+',
        re.sub(r'\s+', '', value)))


def reject_scientific_nics(locations):
    if not locations:
        return
    sample = ', '.join(locations[:5])
    if len(locations) > 5:
        sample += f' and {len(locations)-5} more'
    affected = '1 NIC value uses' if len(locations) == 1 else f'{len(locations)} NIC values use'
    raise ValueError(
        f'Warning. {affected} scientific notation ({sample}). '
        'The original digits may have been lost. Upload blocked to avoid incorrect IDs. '
        'Re-export the original full NIC numbers as text and upload the corrected file. '
        'Changing the format of a rounded value will not restore missing digits.')


def _worksheet_xml(archive, title=None):
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    workbook = etree.fromstring(archive.read('xl/workbook.xml'), parser)
    sheets = workbook.findall('s:sheets/s:sheet', ns)
    selected = sheets[0] if title is None else next(sheet for sheet in sheets if sheet.get('name') == title)
    sheet_id = selected.get(
        '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
    relationships = etree.fromstring(archive.read('xl/_rels/workbook.xml.rels'), parser)
    target = next(item.get('Target') for item in relationships if item.get('Id') == sheet_id)
    path = target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/'+target)
    return path, etree.fromstring(archive.read(path), parser)


def _merged_ranges(sheet):
    return [range_boundaries(item.get('ref')) for item in sheet.findall(
        '{*}mergeCells/{*}mergeCell')]


@dataclass(frozen=True)
class WorkbookImport:
    records: list[dict]
    has_title_row: bool
    missing_rows: tuple[int, ...] = ()


def without_invalid_note(note):
    return ' | '.join(part for part in note.split(' | ') if part.casefold() != INVALID_ID.casefold())


def _stream_record(row, stream, defaults, formula_slots):
    record = dict(zip(streams.FIELDS, map(text, row[1:13])))
    record['NIC'] = normalize_nic(row[2])
    record['Subject Stream'] = stream
    for slot, default in enumerate(defaults.get(stream, ()), 1):
        label = f'Subject {slot}'
        if not record[label] or str(slot) in formula_slots:
            record[label] = default
            record['_defaults'] = record.get('_defaults', '') + str(slot)
    record.setdefault('_defaults', '')
    record['Result Note'] = text(row[13])
    if INVALID_ID.casefold() in record['Result Note'].casefold().split(' | '):
        record['_invalid'] = True
    return record


def _formula_slots(row):
    # Only the two subject defaults may be replaced by a different official subject.
    return ''.join(str(slot) for slot, letter in enumerate(('F', 'H'), 1)
                   if row.find(f"{{*}}c[@r='{letter}{row.get('r')}']/{{*}}f") is not None)


def _has_unassigned(book):
    if 'Unassigned' not in book.sheetnames:
        return False
    header = next(book['Unassigned'].iter_rows(max_row=1, max_col=15, values_only=True), ())
    return header == (*streams.HEADERS, 'Result Note', 'Subject Stream')


def _import_streams(book, sheets, content):
    defaults = streams.defaults(book)
    seen = {}
    records = []
    scientific = []
    with ZipFile(BytesIO(content)) as archive:
        for sheet in sheets:
            stream = streams.STREAMS[sheet.title.casefold()]
            _, xml = _worksheet_xml(archive, sheet.title)
            merges = _merged_ranges(xml)
            rows = {int(row.get('r')): row for row in xml.find('{*}sheetData')}
            for number, row in streams.student_rows(sheet):
                if scientific_nic(row[2]):
                    scientific.append(f'{sheet.title}!C{number}')
                    continue
                if any(a <= 14 and c >= 2 and b <= number <= d for a, b, c, d in merges):
                    raise ValueError(f'Unmerge result cells in {sheet.title} row {number}.')
                record = _stream_record(row, stream, defaults, _formula_slots(rows[number]))
                nic = record['NIC']
                if valid_nic(nic) and seen.setdefault(nic, stream) != stream:
                    raise ValueError(f'{stream} row {number} repeats a NIC from {seen[nic]}. Check the stream.')
                records.append(record)
                if len(records) > MAX_ROWS:
                    raise ValueError(f'Import up to {MAX_ROWS:,} students at a time.')
    # Reports can contain pending records whose stream is still unknown.
    if _has_unassigned(book):
        for number, row in enumerate(book['Unassigned'].iter_rows(min_row=2, max_col=15, values_only=True), 2):
            if scientific_nic(row[2]):
                scientific.append(f'Unassigned!C{number}')
                continue
            if not text(row[2]):
                continue
            record = _stream_record(row, text(row[14]), {}, ())
            if record['NIC'] in seen:
                raise ValueError('Check repeated NICs on the Unassigned sheet.')
            records.append(record)
            if len(records) > MAX_ROWS:
                raise ValueError(f'Import up to {MAX_ROWS:,} students at a time.')
    reject_scientific_nics(scientific)
    if not records:
        raise ValueError('Enter student NICs in column C, starting in row 2 of a stream sheet.')
    return WorkbookImport(records, True)


def import_workbook(content: bytes) -> WorkbookImport:
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError('The workbook must be smaller than 3 MB.')
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 30 * 1024 * 1024:
                raise ValueError('This workbook expands beyond the supported size.')
            _, sheet_xml = _worksheet_xml(archive)
            merges = _merged_ranges(sheet_xml)
        book = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except (BadZipFile, KeyError, OSError) as exc:
        raise ValueError('Upload an .xlsx or .xlsm workbook.') from exc
    try:
        stream_sheets = streams.sheets(book)
        if stream_sheets:
            return _import_streams(book, stream_sheets, content)
        records = []
        missing_rows = []
        sheet = book.worksheets[0]
        first = next(sheet.iter_rows(min_row=1, max_row=1, max_col=13, values_only=True))
        roster, has_title_row = template_layout(first)
        start_row = 2 if has_title_row else 1
        scientific = []
        for index, row in enumerate(sheet.iter_rows(min_row=start_row, max_col=13, values_only=True), start_row):
            nic_col = 5 if roster else 0
            if scientific_nic(row[nic_col]):
                scientific.append(f'{sheet.title}!{get_column_letter(nic_col+1)}{index}')
                continue
            nic = normalize_nic(row[nic_col])
            if not nic and not (roster and any(text(v) for v in row[:5])):
                if any(text(v) for v in row):
                    missing_rows.append(index)
                continue
            first_output, last_output = (7, 13) if roster else (2, 7)
            if any(left <= last_output and right >= first_output and top <= index <= bottom
                   for left, top, right, bottom in merges):
                raise ValueError(f'Unmerge result cells in columns {get_column_letter(first_output)}:{get_column_letter(last_output)} in NIC rows.')
            record = {'NIC': nic}
            if roster:
                record['Student Name'] = ' '.join(text(v) for v in row[:2] if text(v))
                record.update(zip(TEMPLATE_RESULTS, map(text, row[6:12])))
                if text(row[12]).casefold() == INVALID_ID.casefold():
                    record['_invalid'] = True
            else:
                record.update(zip(COLUMNS[1:], map(text, row[1:7])))
            records.append(record)
            if len(records) > MAX_ROWS:
                raise ValueError(f'Import up to {MAX_ROWS:,} NICs at a time.')
        reject_scientific_nics(scientific)
        if not records:
            raise ValueError('No student rows in the workbook.' if roster else 'No NICs in column A.')
        return WorkbookImport(records=records, has_title_row=has_title_row, missing_rows=tuple(missing_rows))
    finally:
        book.close()


def import_records(content: bytes) -> list[dict]:
    return import_workbook(content).records


def import_nics(content: bytes) -> list[str]:
    return [record['NIC'] for record in import_records(content)]


def text(value) -> str:
    return '' if value is None else str(value).strip()


def subject_key(value: str) -> str:
    return streams.subject_key(value)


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
    grade, subjects, no_ict = streams.read_subjects(data.get('subjectResults') or [])
    values = {
        'NIC': nic, 'Student Name': field('name', 'Name'),
        'District Rank': field('districtRank', 'District Rank'),
        'Island Rank': field('islandRank', 'Island Rank'),
        'Z-Score': field('zScore', 'Z-Score'),
        'Subject Stream': field('stream', 'Subject Stream'), 'ICT Grade': grade,
    }
    if not any(values[column] for column in COLUMNS[1:]) and not any(mark for _, mark in subjects):
        raise ValueError('No readable student result was returned. Complete a fresh CAPTCHA and retry.')
    index_number = field('indexNo', 'Index Number') or text(data.get('indexNumber')) or text(data.get('index'))
    if index_number:
        values['Index Number'] = index_number
    district = field('district', 'District') or field('districtName', 'District Name') or extras.get('exam district', '')
    if district:
        values['District'] = district.title() if district.isupper() else district
    if no_ict:
        values['Result Note'] = streams.NO_ICT
    for slot, (name, mark) in enumerate(subjects[:3], 1):
        values[f'Subject {slot}'] = name
        values[f'Mark {slot}'] = mark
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


def _sheet_writer(sheet):
    ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    tag = lambda name: '{'+ns['s']+'}'+name
    data = sheet.find('s:sheetData', ns)
    rows = {int(row.get('r')): row for row in data}
    merges = _merged_ranges(sheet)

    def merged(column, row):
        return any(a <= column <= c and b <= row <= d for a, b, c, d in merges)

    def write(row_number, column, value, numeric=False):
        row = rows.get(row_number)
        if row is None:
            row = etree.Element(tag('row'), r=str(row_number))
            following = next((r for r in data if int(r.get('r')) > row_number), None)
            if following is None: data.append(row)
            else: data.insert(data.index(following), row)
            rows[row_number] = row
        address = get_column_letter(column)+str(row_number)
        cell = next((c for c in row if c.tag == tag('c') and c.get('r') == address), None)
        if cell is None:
            cell = etree.Element(tag('c'), r=address)
            following = next((c for c in row if c.tag == tag('c') and
                range_boundaries(c.get('r'))[0] > column), None)
            if following is None:
                following = next((c for c in row if c.tag != tag('c')), None)
            if following is None: row.append(cell)
            else: row.insert(row.index(following), cell)
            row.attrib.pop('spans', None)
        # Keep style indices and cell metadata; replace only the value.
        for child in list(cell):
            if child.tag in {tag('f'), tag('v'), tag('is')}: cell.remove(child)
        cell.attrib.pop('t', None)
        if numeric:
            etree.SubElement(cell, tag('v')).text = text(value)
        elif value:
            cell.set('t', 'inlineStr')
            inline = etree.Element(tag('is'))
            node = etree.SubElement(inline, tag('t'))
            node.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
            node.text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]', '', text(value))[:32000]
            cell.insert(0, inline)

    return rows, merged, write


def _stream_numeric(col, value):
    return bool(col in (10, 11) and re.fullmatch(r'[0-9]{1,10}', text(value)) or
                col == 13 and re.fullmatch(r'-?[0-9]{1,3}(?:\.[0-9]{1,10})?', text(value)))


def _update_streams(content, sheets, values, defaults):
    patches = {}
    with ZipFile(BytesIO(content)) as archive:
        for sheet in sheets:
            path, xml = _worksheet_xml(archive, sheet.title)
            rows, merged, write = _sheet_writer(xml)
            changed = False
            unassigned = sheet.title == 'Unassigned'
            for number, row in streams.student_rows(sheet, max_col=15 if unassigned else 14):
                nic = normalize_nic(row[2])
                record = values.get(nic)
                if record is None:
                    continue
                replace_defaults = set()
                if record.get('_invalid') or not valid_nic(nic):
                    changes = [(14, streams.append_note(text(row[13]), INVALID_ID))]
                else:
                    # Keep user-entered subject order, including manually reordered subjects.
                    stream = text(row[14]) if unassigned else streams.STREAMS[sheet.title.casefold()]
                    original = _stream_record(row, stream, defaults, _formula_slots(rows[number]))
                    filled = streams.fill_results(original.copy(), record)
                    for slot, col in ((1, 6), (2, 8)):
                        field = f'Subject {slot}'
                        if str(slot) in original.get('_defaults', '') and filled[field] != original[field]:
                            replace_defaults.add(col)
                    changes = [(col, filled[key]) for col, key in enumerate(streams.FIELDS, 2) if col != 3]
                    changes.append((14, without_invalid_note(filled['Result Note'])))
                    if unassigned:
                        changes.append((15, filled['Subject Stream']))
                for col, value in changes:
                    previous = text(row[col-1])
                    if (not value and col != 14) or previous == value or (previous and col != 14 and col not in replace_defaults):
                        continue
                    address = get_column_letter(col) + str(number)
                    if merged(col, number):
                        raise ValueError(f'Unmerge {sheet.title} cell {address}.')
                    if col not in replace_defaults and rows[number].find(f"{{*}}c[@r='{address}']/{{*}}f") is not None:
                        continue
                    write(number, col, value, numeric=_stream_numeric(col, value))
                    changed = True
                    dimension = xml.find('{*}dimension')
                    if dimension is not None:
                        left, top, right, bottom = range_boundaries(dimension.get('ref'))
                        if col > right or number > bottom:
                            dimension.set('ref', f'{get_column_letter(left)}{top}:{get_column_letter(max(right, col))}{max(bottom, number)}')
            if changed:
                patches[path] = etree.tostring(xml, encoding='utf-8')
        if not patches:
            return content
        output = BytesIO()
        with ZipFile(output, 'w') as result:
            result.comment = archive.comment
            for entry in archive.infolist():
                result.writestr(entry, patches[entry.filename] if entry.filename in patches else archive.read(entry))
        return output.getvalue()


def update_workbook(content: bytes, records: list[dict], *, has_title_row: bool=True) -> bytes:
    """Patch result cells and preserve other OOXML parts.

    Editing the ZIP's worksheet XML avoids reserializing styles, drawings,
    macros, charts and unsupported Excel extensions through openpyxl.
    """
    if len(records) > MAX_ROWS:
        raise ValueError('Too many rows to update.')
    values = {normalize_nic(record['NIC']): record for record in records}
    start_row = 2 if has_title_row else 1
    book = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        stream_sheets = streams.sheets(book)
        if stream_sheets:
            if _has_unassigned(book):
                stream_sheets.append(book['Unassigned'])
            return _update_streams(content, stream_sheets, values, streams.defaults(book))
        worksheet = book.worksheets[0]
        first = next(worksheet.iter_rows(min_row=1, max_row=1, max_col=13, values_only=True))
        roster, _ = template_layout(first)
        positions = []
        for index, row in enumerate(worksheet.iter_rows(min_row=start_row, max_col=13, values_only=True), start_row):
            nic = normalize_nic(row[5 if roster else 0])
            if nic in values and (nic or (roster and any(text(v) for v in row[:5]))):
                positions.append((index, nic, row))
    finally:
        book.close()
    ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    tag = lambda name: '{'+ns['s']+'}'+name
    with ZipFile(BytesIO(content)) as archive:
        path, sheet = _worksheet_xml(archive)
        rows, merged, write = _sheet_writer(sheet)
        # A headerless file keeps its first student in row 1. Never insert a
        # header or redetect the layout when writing saved results.
        if has_title_row and not roster:
            # Retain existing title/header labels, including merged titles.
            first = rows.get(1)
            for column, label in enumerate(COLUMNS, 1):
                address = get_column_letter(column)+'1'
                cell = next((c for c in first if c.get('r') == address), None) if first is not None else None
                if not merged(column, 1) and (cell is None or not any(
                        c.tag in {tag('v'), tag('is'), tag('f')} for c in cell)):
                    write(1, column, label)
        for index, nic, original in positions:
            record = values[nic]
            invalid = record.get('_invalid') or not valid_nic(nic)
            if invalid and text(original[12]) != INVALID_ID:
                if merged(13, index):
                    raise ValueError('Unmerge the invalid ID note cell in column M.')
                write(index, 13, INVALID_ID)
            elif not invalid and text(original[12]).casefold() == INVALID_ID.casefold():
                if not merged(13, index) and rows[index].find(f"s:c[@r='M{index}']/s:f", ns) is None:
                    write(index, 13, '')
            if roster:
                if not invalid:
                    for column, label in enumerate(TEMPLATE_RESULTS, 7):
                        if record.get(label) and not text(original[column-1]):
                            if merged(column, index):
                                raise ValueError('Unmerge result cells in columns G:L.')
                            cell = rows[index].find(f"s:c[@r='{get_column_letter(column)}{index}']/s:f", ns)
                            if cell is None:
                                value = text(record[label])
                                numeric = ((column in (8, 9) and re.fullmatch(r'[0-9]{1,10}', value)) or
                                           (column == 10 and re.fullmatch(r'-?[0-9]{1,3}(?:\.[0-9]{1,10})?', value)))
                                write(index, column, value, numeric=bool(numeric))
                continue
            for column, label in enumerate(COLUMNS[1:], 2):
                if merged(column, index):
                    raise ValueError('Unmerge result cells in columns B:G in NIC rows.')
                write(index, column, values[nic].get(label, ''))
        dimension = sheet.find('s:dimension', ns)
        if dimension is not None:
            left, top, right, bottom = range_boundaries(dimension.get('ref'))
            wrote_note = any(record.get('_invalid') or not valid_nic(nic) for nic, record in values.items())
            last_column = max(right, 13 if roster or wrote_note else 7)
            dimension.set('ref', f'{get_column_letter(min(left, 1))}{min(top, 1)}:{get_column_letter(last_column)}{max(bottom, 1)}')
        output = BytesIO()
        with ZipFile(output, 'w') as result:
            result.comment = archive.comment
            for entry in archive.infolist():
                result.writestr(entry, etree.tostring(sheet, encoding='utf-8') if entry.filename == path else archive.read(entry.filename))
        return output.getvalue()
