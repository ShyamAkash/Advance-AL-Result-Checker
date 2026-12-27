"""Import roster or NIC list CSVs and build a stream workbook from saved results."""
import csv
import re
from copy import deepcopy
from functools import lru_cache
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from lxml import etree

from web import core, streams

BLOB_NAME = 'csv-results.xlsx'
# The ZIP comment distinguishes cached workbooks made before invalid rows were exported.
INVALID_ROWS_VERSION = b'csv-results-invalid-rows-v1'
HEADINGS = {'ID', 'IDS', 'IDNO', 'IDNUMBER', 'IDNUMBERS', 'NIC', 'NICS', 'NICNO',
            'NICNUMBER', 'NICNUMBERS', 'NATIONALIDENTITYCARD', 'NATIONALIDENTITYCARDNUMBER'}


def is_generated(file):
    # Only the server selects the blob name. Uploaded Excel files use original.xlsx or .xlsm.
    return file.get('source_path', '').endswith('/' + BLOB_NAME)


@lru_cache(maxsize=1)
def template():
    return Path(__file__).with_name('al_results_2026.xlsx').read_bytes()


def _columns(row):
    """Prefer the roster's id_number over the unrelated internal id."""
    labels = [re.sub(r'[\s._-]', '', cell).upper() for cell in row]
    district = labels.index('DISTRICT') if 'DISTRICT' in labels else None
    if labels.count('DISTRICT') > 1 or labels.count('IDNUMBER') > 1:
        raise ValueError('Use a single id_number column and a single district column.')
    if 'IDNUMBER' in labels:
        return labels.index('IDNUMBER'), district, True
    if {'SOURCECODE', 'FIRSTNAME', 'LASTNAME', 'PHONENUMBER'} & set(labels):
        raise ValueError('The roster is missing id_number. The internal id cannot be used as a NIC.')
    if labels[0] in HEADINGS:
        return 0, district, True
    if district is not None:
        raise ValueError('Include an id_number or NIC heading for the ID column.')
    return 0, 1 if len(row) == 2 else None, False


def read_ids(content):
    if len(content) > core.MAX_UPLOAD_BYTES:
        raise ValueError('The CSV must be at most 3 MB.')
    encoding = 'utf-16' if content.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    try:
        text = content.decode(encoding)
    except UnicodeDecodeError:
        raise ValueError('Save the CSV as UTF-8 and upload it again.') from None
    if '\x00' in text:
        raise ValueError('Upload a CSV containing IDs in column A.')
    first = next((line for line in StringIO(text, newline='') if line.strip()), '')
    separator = re.search(r'[,;\t]', first)
    delimiter = separator.group() if separator else ','
    scientific = []
    ids = {}
    id_col = district_col = None
    count = 0
    missing_rows = []
    try:
        reader = csv.reader(StringIO(text, newline=''), delimiter=delimiter, strict=True)
        for row in reader:
            if not row or not any(cell.strip() for cell in row):
                continue
            if id_col is None:
                id_col, district_col, header = _columns(row)
                if header:
                    continue
            nic = core.normalize_nic(row[id_col]) if id_col < len(row) else ''
            if not nic:
                missing_rows.append(reader.line_num)
                continue
            if core.scientific_nic(row[id_col]):
                scientific.append(f'CSV line {reader.line_num}')
                continue
            if len(nic) > 128:
                raise ValueError('Check the ID column. An ID is longer than 128 characters.')
            district = row[district_col].strip() if district_col is not None and district_col < len(row) else ''
            if len(district) > 128:
                raise ValueError('Check the district column. A district is longer than 128 characters.')
            count += 1
            if count > core.MAX_ROWS:
                raise ValueError(f'Import up to {core.MAX_ROWS:,} NICs at a time.')
            # Keep the first nonblank district without moving duplicate IDs.
            ids[nic] = ids.get(nic) or district
    except csv.Error:
        raise ValueError('Check the CSV formatting and quotation marks.') from None
    core.reject_scientific_nics(scientific)
    if not ids:
        raise ValueError('Enter NICs in the id_number column or upload a NIC list.')
    records = [{**dict.fromkeys(streams.FIELDS, ''), 'NIC': nic, 'Subject Stream': '',
                'District': district, '_csv_district': district, 'Result Note': '', '_defaults': ''}
               for nic, district in ids.items()]
    return core.WorkbookImport(records, True, tuple(missing_rows))


def _extend(archive, patches, title, xml, rows, last):
    original = max(rows)
    if last <= original:
        return
    sheet_data = xml.find('{*}sheetData')
    # Structured references in the last blank row work unchanged in the new rows.
    for number in range(original + 1, last + 1):
        row = deepcopy(rows[original])
        row.set('r', str(number))
        for cell in row.findall('{*}c'):
            cell.set('r', re.sub(r'\d+$', str(number), cell.get('r')))
        sheet_data.append(row)
        rows[number] = row
    for node in xml.iterfind('.//*[@sqref]'):
        node.set('sqref', re.sub(fr'(?<=[A-Z]){original}\b', str(last), node.get('sqref')))
    for path in archive.namelist():
        if not path.startswith('xl/tables/table') or not path.endswith('.xml'):
            continue
        table = etree.fromstring(archive.read(path))
        if table.get('name') == 'tbl' + title:
            for node in (table, table.find('{*}autoFilter')):
                node.set('ref', f'A1:M{last}')
            patches[path] = etree.tostring(table, encoding='utf-8')
            return
    raise ValueError(f'Missing Excel table for {title}.')


def _extend_rank_filter(archive, patches, count):
    # The template's dynamic array already uses structured references, but its
    # filter and the corresponding hidden name end at row 5001.
    if count <= 5000:
        return
    path, xml = core._worksheet_xml(archive, 'TOP RANK')
    xml.find('{*}autoFilter').set('ref', f'A1:J{count + 1}')
    xml.find('{*}ignoredErrors/{*}ignoredError').set('sqref', f'A2:J{count + 1}')
    patches[path] = etree.tostring(xml, encoding='utf-8')
    book = etree.fromstring(archive.read('xl/workbook.xml'))
    for name in book.findall('{*}definedNames/{*}definedName'):
        if name.get('name') == '_xlnm._FilterDatabase' and name.text.startswith("'TOP RANK'!"):
            name.text = f"'TOP RANK'!$A$1:$J${count + 1}"
    patches['xl/workbook.xml'] = etree.tostring(book, encoding='utf-8')


def _invalid_style(archive, patches):
    """Add one shared red fill without changing the template's existing style IDs."""
    path = 'xl/styles.xml'
    styles = etree.fromstring(archive.read(path))
    ns = '{' + etree.QName(styles).namespace + '}'
    fills = styles.find('{*}fills')
    fill = etree.SubElement(fills, ns + 'fill')
    pattern = etree.SubElement(fill, ns + 'patternFill', patternType='solid')
    etree.SubElement(pattern, ns + 'fgColor', rgb='FFFFC7CE')
    fills.set('count', str(len(fills)))
    formats = styles.find('{*}cellXfs')
    style = deepcopy(formats[0])
    style.set('fillId', str(len(fills) - 1))
    style.set('applyFill', '1')
    formats.append(style)
    formats.set('count', str(len(formats)))
    patches[path] = etree.tostring(styles, encoding='utf-8')
    return str(len(formats) - 1)


def _write_invalid(rows, write, number, record, style, report=False):
    # Keep the Count and subject formulas. They display blanks without a name.
    values = {3: record['NIC'], 12: record.get('_csv_district', ''), 14: core.INVALID_ID}
    if report:
        values.update({i: record.get(field, '') for i, field in enumerate(streams.FIELDS, 2)})
        values[14] = streams.append_note(core.INVALID_ID, record.get('Result Note', ''))
    for col in range(2, 15):
        if col not in (6, 8) or (report and values.get(col)):
            write(number, col, values.get(col, ''))
    for cell in rows[number].findall('{*}c'):
        cell.set('s', style)


def _unassigned(archive, patches, records):
    """Keep unknown streams out of the five grade tables and their rank formulas."""
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    rel = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    sheet = etree.Element('{'+ns+'}worksheet', nsmap={None:ns})
    body = etree.SubElement(sheet, '{'+ns+'}sheetData')
    # Allocate rows once. Inserting each new row in sorted order is quadratic.
    for number in range(1, len(records)+2):
        etree.SubElement(body, '{'+ns+'}row', r=str(number))
    _, _, write = core._sheet_writer(sheet)
    for col, label in enumerate((*streams.HEADERS, 'Result Note', 'Subject Stream'), 1):
        write(1, col, label)
    for n, record in enumerate(records, 2):
        for col, key in enumerate((*streams.FIELDS,'Result Note','Subject Stream'), 2):
            if record.get(key):
                write(n, col, record[key], numeric=core._stream_numeric(col,record[key]))
    target = 'worksheets/unassigned.xml'
    book = etree.fromstring(patches.get('xl/workbook.xml', archive.read('xl/workbook.xml')))
    sheets = book.find('{*}sheets')
    sid = max(int(node.get('sheetId')) for node in sheets) + 1
    node = etree.SubElement(sheets, '{'+ns+'}sheet', name='Unassigned', sheetId=str(sid))
    node.set('{'+rel+'}id','rIdUnassigned')
    links = etree.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
    etree.SubElement(links, '{'+etree.QName(links).namespace+'}Relationship',
                     Id='rIdUnassigned', Type=rel+'/worksheet', Target=target)
    types = etree.fromstring(archive.read('[Content_Types].xml'))
    etree.SubElement(types, '{'+etree.QName(types).namespace+'}Override',
                     PartName='/xl/'+target,
                     ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml')
    for path, xml in [('xl/workbook.xml', book), ('xl/_rels/workbook.xml.rels', links),
                      ('[Content_Types].xml', types)]:
        patches[path] = etree.tostring(xml, encoding='utf-8')
    return 'xl/'+target, etree.tostring(sheet, encoding='utf-8')


def render(records, *, report=False):
    """Rebuild on each revision so late results land in CSV order without stale rows."""
    grouped = {name: [] for name in streams.STREAMS.values()}
    invalid = []
    unassigned = []
    for record in records:
        if record.get('_invalid') or not core.valid_nic(record['NIC']):
            invalid.append(record)
            continue
        title = streams.stream_name(record.get('Subject Stream'))
        if title:
            grouped[title].append(record)
        elif report:
            unassigned.append(record)
    patches = {}
    with ZipFile(BytesIO(template())) as archive:
        for title, group in grouped.items():
            extra = invalid if title == 'Maths' else []
            if not group and not extra:
                continue
            path, xml = core._worksheet_xml(archive, title)
            rows, _, write = core._sheet_writer(xml)
            _extend(archive, patches, title, xml, rows, len(group) + len(extra) + 1)
            defaults = streams.DEFAULT_SUBJECTS.get(title, ())
            last_column = 'M'
            for number, record in enumerate(group, 2):
                if report:
                    # Preserve saved subject order and marks, including partial pairs.
                    data = {**dict.fromkeys(streams.FIELDS, ''), 'Result Note': '', **record}
                else:
                    # Match by subject even when an earlier partial response lacked a stream.
                    data = core._stream_record([''] * 14, title, streams.DEFAULT_SUBJECTS, ())
                    data['NIC'] = record['NIC']
                    streams.fill_results(data, record)
                    data['Student Name'] = data['Student Name'].title()
                for col, field in enumerate(streams.FIELDS, 2):
                    value = data[field]
                    if not value or (defaults and col in (6, 8) and value == defaults[(col-6)//2]):
                        continue
                    write(number, col, value, numeric=core._stream_numeric(col, value))
                if data['Result Note']:
                    last_column = 'N'
                    write(number, 14, data['Result Note'])
            if extra:
                last_column = 'N'
                style = _invalid_style(archive, patches)
                for number, record in enumerate(extra, len(group) + 2):
                    _write_invalid(rows, write, number, record, style, report)
            xml.find('{*}dimension').set('ref', f'A1:{last_column}{max(rows)}')
            patches[path] = etree.tostring(xml, encoding='utf-8')
        if not patches and not unassigned:
            return template()
        _extend_rank_filter(archive, patches, sum(map(len, grouped.values())))
        output = BytesIO()
        with ZipFile(output, 'w') as result:
            if unassigned:
                path, content = _unassigned(archive, patches, unassigned)
                result.writestr(path, content, compress_type=ZIP_DEFLATED)
            if invalid:
                result.comment = INVALID_ROWS_VERSION
            for entry in archive.infolist():
                result.writestr(entry, patches[entry.filename] if entry.filename in patches else archive.read(entry))
        return output.getvalue()
