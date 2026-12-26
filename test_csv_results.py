import unittest
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import load_workbook

import app as server
import test_web
from web import core, csv_results, store, streams


def saved(nic, title, subjects=('PHYSICS', 'COMBINED MATHEMATICS')):
    data = store.clean_data(nic, csv_results.read_ids(nic.encode()).records[0])
    raw = dict(year='2026', stream=title, name='Student', indexNo='0012345',
               district='COLOMBO', islandRank='21', districtRank='7', zScore='-0.1234',
               subjectResults=[dict(subjectName=name, subjectResult=grade)
                               for name, grade in zip((*subjects, core.SUBJECT), 'BCA')])
    streams.fill_results(data, core.normalize_result(raw, nic, '2026')['values'])
    return store.clean_data(nic, data)


class CSVResultsTests(unittest.TestCase):
    def test_recovered_row_does_not_import_as_invalid_again(self):
        record=saved('200012345678','Maths')
        original=csv_results.render([dict(record,_invalid=True)])
        self.assertTrue(core.import_records(original)[0]['_invalid'])
        record['Result Note']='Keep this note'
        recovered=core.import_records(core.update_workbook(original,[record]))[0]
        self.assertNotIn('_invalid',recovered)
        self.assertEqual(recovered['Result Note'],'Keep this note')
        self.assertEqual(recovered['ICT Grade'],'A')

    def test_roster_imports_only_nic_and_district(self):
        raw = (b'source_code,id,first_name,last_name,id_number,phone_number,whatsapp_number,telegram_number,district,school\n'
               b'123,12345,Ignored,Names,012345678901,111,222,333, Galle ,Unused\n'
               b'123,12346,Ignored,Names,,444,555,666,Kandy,Unused\n'
               b',12347,Ignored,Names,123456789V,777,888,999,Matara,Unused\n')
        imported = csv_results.read_ids(raw)
        self.assertEqual(imported.missing_rows, (3,))
        rows = imported.records
        self.assertEqual([r['NIC'] for r in rows], ['012345678901', '123456789V'])
        self.assertEqual([r['District'] for r in rows], ['Galle', 'Matara'])
        for row in rows:
            self.assertEqual({v for v in row.values() if v}, {row['NIC'], row['District']})
            self.assertEqual(store.data_status(store.clean_data(row['NIC'], row)), 'pending')
        record = store.clean_data(rows[0]['NIC'], rows[0])
        result = saved(record['NIC'], 'NON')
        result['Student Name'] = 'A. B. kAMAL DE SILVA'
        streams.fill_results(record, result)
        self.assertEqual(record['Student Name'], 'A. B. Kamal De Silva')
        self.assertEqual(store.data_status(record), 'complete')
        record = store.clean_data(record['NIC'], record)
        output = csv_results.render([record, dict(rows[1], _invalid=True)])
        sheet = load_workbook(BytesIO(output))['Maths']
        self.assertEqual([sheet[k].value for k in ('B2', 'C2', 'L2')],
                         ['A. B. Kamal De Silva', '012345678901', 'Galle'])
        self.assertEqual([sheet[k].value for k in ('C3', 'L3', 'N3')],
                         ['123456789V', 'Matara', 'Invalid ID'])
        self.assertEqual(sheet['L3'].fill.fgColor.rgb, 'FFFFC7CE')

    def test_reordered_roster_and_district_fallback(self):
        raw = ('\ufeffDistrict;id;ID_NUMBER;first_name\n'
               ';10000;012345678901;Ignored\n'
               'Kandy;10001;012345678901;Ignored\n'
               'Galle;10002;012345678901;Ignored\n'
               ';10003;123456789V;Ignored\n')
        a, b = csv_results.read_ids(raw.encode()).records
        self.assertEqual(a['District'], 'Kandy')
        streams.fill_results(b, {'Subject Stream': 'Commerce', 'District': 'Colombo',
                                 'Student Name': 'EXAMPLE NAME'})
        sheet = load_workbook(BytesIO(csv_results.render([b])))['Commerce']
        self.assertEqual(sheet['L2'].value, 'Colombo')
        self.assertEqual(sheet['B2'].value, 'Example Name')

    def test_roster_does_not_fall_back_to_internal_id(self):
        for header in (b'source_code,id,district', b'id,id_number,id_number,district',
                       b'id_number,district,district'):
            with self.subTest(header=header), self.assertRaises(ValueError):
                csv_results.read_ids(header + b'\n123,123456789012,Kandy\n')

    def test_simple_two_column_csv(self):
        for header in (b'', b'NIC,District\n'):
            row, = csv_results.read_ids(header + b'012345678901,Galle\n').records
            self.assertEqual(row['District'], 'Galle')
            self.assertEqual(store.data_status(row), 'pending')

    def test_column_a_only_header_bom_blanks_and_duplicates(self):
        text = '\ufeff\nNIC No.,ignored\r\n"012345678v",Arts\r\n,123456789012\n012345678V\n1234-5678-9012'
        rows = csv_results.read_ids(text.encode()).records
        self.assertEqual([r['NIC'] for r in rows], ['012345678V', '123456789012'])
        self.assertTrue(all(store.data_status(r) == 'pending' for r in rows))
        self.assertEqual(csv_results.render(rows), csv_results.template())
        rows = csv_results.read_ids('bad;ignore\n012345678X;ignore'.encode('utf-16')).records
        self.assertEqual([r['NIC'] for r in rows], ['BAD', '012345678X'])

    def test_empty_malformed_and_limits(self):
        for value in (b'', b'IDs\n\n', b'ID\n"broken', b'\x00', b'\x80',
                      b'1' * (core.MAX_UPLOAD_BYTES + 1), b'1\n' * (core.MAX_ROWS + 1)):
            with self.subTest(size=len(value)), self.assertRaises(ValueError):
                csv_results.read_ids(value)

    def test_stream_tables_and_template_features(self):
        cases = [('ARTS', 'Arts', ('GEOGRAPHY', 'DRAMA AND THEATRE')),
                 ('NON', 'Maths', ('PHYSICS', 'COMBINED MATHEMATICS')),
                 ('BIO SYSTEMS TECHNOLOGY', 'BST', ('SCIENCE FOR TECHNOLOGY', 'BST')),
                 ('COMMERCE', 'Commerce', ('ECONOMICS', 'ACCOUNTING')),
                 ('Engineering Technology', 'ET', ('SCIENCE FOR TECHNOLOGY', 'ET'))]
        rows = [saved(str(100000000000 + i), title, subjects)
                for i, (title, _, subjects) in enumerate(cases)]
        output = csv_results.render(rows)
        book = load_workbook(BytesIO(output))
        self.assertEqual(book.sheetnames, ['Maths', 'Commerce', 'Arts', 'ET', 'BST', 'TOP RANK', 'SETTINGS'])
        for record, (_, title, _) in zip(rows, cases):
            sheet = book[title]
            self.assertEqual(store.data_status(record), 'complete')
            self.assertEqual(tuple(c.value for c in sheet[1]), streams.HEADERS)
            self.assertEqual(sheet['A2'].data_type, 'f')
            self.assertEqual([sheet[k+'2'].value for k in 'BCDEJKLM'],
                             ['Student', record['NIC'], '0012345', 'A', 21, 7, 'Colombo', -0.1234])
            if title in streams.DEFAULT_SUBJECTS:
                self.assertEqual([sheet[k+'2'].data_type for k in 'FH'], ['f', 'f'])
                self.assertEqual([sheet[k+'2'].value for k in 'GI'], ['C', 'B'])
        self.assertEqual(book['Arts']['H2'].value, 'DRAMA AND THEATRE')
        with ZipFile(BytesIO(output)) as actual, ZipFile(BytesIO(csv_results.template())) as original:
            for key in original.namelist():
                if key not in {f'xl/worksheets/sheet{i}.xml' for i in range(1, 6)}:
                    self.assertEqual(actual.read(key), original.read(key), key)

    def test_routed_results_keep_csv_order_before_invalid_ids(self):
        pending = saved('100000000001', '')
        self.assertEqual(store.data_status(pending), 'partial')
        rows = [pending, saved('100000000002', 'NON STREAM'),
                dict(saved('100000000003', 'ET'), _invalid=True),
                saved('100000000004', 'Unknown'), saved('BAD', 'Arts')]
        output = csv_results.render(rows)
        self.assertEqual([r['NIC'] for r in core.import_records(output)], ['100000000002', '100000000003', 'BAD'])
        sheet = load_workbook(BytesIO(output))['Maths']
        self.assertIsNone(sheet['C2'].fill.patternType)
        for number, nic in [(3, '100000000003'), (4, 'BAD')]:
            self.assertEqual(sheet[f'C{number}'].value, nic)
            self.assertEqual(sheet[f'N{number}'].value, 'Invalid ID')
            self.assertTrue(all(sheet[f'{col}{number}'].value is None for col in 'BDEGIJKLM'))
            self.assertTrue(all(sheet[f'{col}{number}'].data_type == 'f' for col in 'AFH'))
            for cell in sheet[number][:14]:
                self.assertEqual(cell.fill.patternType, 'solid')
                self.assertEqual(cell.fill.fgColor.rgb, 'FFFFC7CE')
        streams.fill_results(pending, {'Subject Stream': 'Physical Science'})
        self.assertEqual([r['NIC'] for r in core.import_records(csv_results.render(rows))],
                         ['100000000001', '100000000002', '100000000003', 'BAD'])

    def test_unassigned_report_is_editable_after_reupload(self):
        original = csv_results.render([{'NIC':'200012345678','District':'Galle'}],report=True)
        row = core.import_records(original)[0]
        self.assertEqual(row['NIC'],'200012345678')
        updated = core.update_workbook(original, [saved(row['NIC'],'NON')])
        record = core.import_records(updated)[0]
        self.assertEqual(record['District'],'Galle')
        self.assertEqual(record['Subject Stream'],'Maths')
        self.assertEqual(store.data_status(record),'complete')
        exported = csv_results.render([record],report=True)
        book = load_workbook(BytesIO(exported))
        self.assertEqual(book['Maths']['C2'].value,row['NIC'])
        self.assertNotIn('Unassigned',book.sheetnames)
        book.close()

    def test_database_report_preserves_partial_fields_and_literal_text(self):
        row={'NIC':'200012345678','Student Name':'=Untrusted','Subject Stream':'Arts',
             'Subject 2':'Music','Mark 2':'B','Result Note':'=Example','Z-Score':'0'}
        book=load_workbook(BytesIO(csv_results.render([row],report=True)))
        sheet=book['Arts']
        self.assertEqual(sheet['B2'].data_type,'s')
        self.assertEqual(sheet['N2'].data_type,'s')
        self.assertIsNone(sheet['F2'].value)
        self.assertEqual(sheet['H2'].value,'Music')
        self.assertEqual(sheet['I2'].value,'B')
        self.assertEqual(sheet['M2'].value,0)
        book.close()

    def test_invalid_only_and_expansion(self):
        rows = csv_results.read_ids(b'NIC\n=1+1\nBAD\nBAD\n').records
        rows.extend({'NIC': str(i)} for i in range(499))
        output = csv_results.render(rows)
        sheet = load_workbook(BytesIO(output))['Maths']
        self.assertEqual(sheet['C2'].data_type, 's')
        self.assertEqual(sheet['C2'].value, '=1+1')
        self.assertEqual(sheet['C502'].value, '498')
        self.assertEqual(sheet['N502'].value, 'Invalid ID')
        self.assertEqual(sheet['N502'].fill.fgColor.rgb, 'FFFFC7CE')
        self.assertEqual(sheet.tables['tblMaths'].ref, 'A1:M502')
        records = core.import_records(output)
        self.assertEqual(len(records), 501)
        self.assertTrue(all(r.get('_invalid') for r in records))

    def test_unknown_stream_can_be_resolved_later(self):
        record = saved('100000000005', 'UNKNOWN')
        self.assertEqual(csv_results.render([record]), csv_results.template())
        streams.fill_results(record, {'Subject Stream': 'NON'})
        self.assertEqual(record['Subject Stream'], 'Maths')

    def test_no_ict_and_literal_text(self):
        record = saved('100000000005', 'NON', ('CHEMISTRY', 'PHYSICS', 'COMBINED MATHEMATICS'))
        record['Student Name'] = '=1+1'
        sheet = load_workbook(BytesIO(csv_results.render([record])))['Maths']
        self.assertEqual(sheet['B2'].data_type, 's')
        self.assertIsNone(sheet['E2'].value)
        self.assertEqual(sheet['N2'].value, 'No ICT | CHEMISTRY (B)')

    def test_table_expands_beyond_500(self):
        record = saved('100000000000', 'NON')
        output = csv_results.render([dict(record, NIC=str(100000000000+i)) for i in range(501)])
        sheet = load_workbook(BytesIO(output))['Maths']
        self.assertEqual(sheet.tables['tblMaths'].ref, 'A1:M502')
        self.assertEqual(sheet.tables['tblMaths'].autoFilter.ref, 'A1:M502')
        self.assertEqual(sheet['C502'].value, '100000000500')
        self.assertEqual(sheet['A502'].value, sheet['A2'].value)
        self.assertIn('C2:C502', [str(v.sqref) for v in sheet.data_validations.dataValidation])


class CSVApiTests(unittest.TestCase):
    setUp = test_web.AuthAndApiTests.setUp
    signin = test_web.AuthAndApiTests.signin

    def test_previously_synced_csv_with_invalid_rows_refreshes_once(self):
        path = 'uploads/id/csv-results.xlsx'
        file = dict(source_path=path, source_url='private', excel_path=path, name='Class.xlsx',
                    revision=2, excel_revision=2)
        self.store.workbook_update.return_value.__enter__.return_value = (
            file, [{'NIC': '012345678901', '_invalid': True}], None)
        self.blobs.get.return_value = csv_results.template()
        server.publish_snapshot(self.store, self.blobs, self.file_id)
        content = self.blobs.put.call_args.args[1]
        sheet = load_workbook(BytesIO(content))['Maths']
        self.assertEqual(sheet['C2'].value, '012345678901')
        self.assertEqual(sheet['N2'].value, 'Invalid ID')
        self.blobs.get.return_value = content
        server.publish_snapshot(self.store, self.blobs, self.file_id)
        self.blobs.put.assert_called_once()

    def test_upload_and_publish(self):
        self.signin(True)
        response = self.client.post('/api/admin/files', files={'file': ('Class.CSV', b'012345678901\n')})
        self.assertEqual(response.status_code, 200, response.text)
        path, content, mime = self.blobs.put.call_args.args
        self.assertEqual((content, mime), (csv_results.template(), server.XLSX_TYPE))
        self.assertEqual(self.store.create_file.call_args.args[1], 'Class.xlsx')
        self.assertEqual(self.store.create_file.call_args.args[-1][0]['NIC'], '012345678901')
        file = dict(source_path=path, name='Class.xlsx', revision=1, excel_revision=0)
        self.store.workbook_update.return_value.__enter__.return_value = (
            file, [saved('012345678901', 'NON')], None)
        server.publish_snapshot(self.store, self.blobs, self.file_id)
        self.blobs.get.assert_not_called()
        self.assertTrue(self.blobs.put.call_args.kwargs['overwrite'])
        output = self.blobs.put.call_args.args[1]
        self.assertEqual(load_workbook(BytesIO(output))['Maths']['C2'].value, '012345678901')

    def test_partial_download_without_blob(self):
        self.signin()
        self.store.metadata.return_value = dict(source_path='uploads/id/csv-results.xlsx', name='Class.xlsx')
        self.store.snapshot.return_value = ({}, [saved('012345678901', 'Arts'), {'NIC': '012345678902'}])
        with patch.object(server, 'try_snapshot', return_value=False):
            response = self.client.get(f'/api/files/{self.file_id}/excel')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Class.xlsx', response.headers['content-disposition'])
        self.assertEqual([r['NIC'] for r in core.import_records(response.content)], ['012345678901'])
