"""Regression tests for potentially truncated identity numbers at upload time."""
import io
import unittest
from openpyxl import Workbook
import test_web
from web import core, csv_results, streams


class ScientificNICImportTests(unittest.TestCase):
    def test_roster_csv_reports_affected_rows_only_in_id_column(self):
        data = (b'user_id,id_number,phone_number,district\n'
                b'1,2.12345E+11,555,Galle\n'
                b'2,001234567890,2.55555E+11,Kandy\n'
                b'3,"2.78901e+11",555,Matara\n')
        with self.assertRaisesRegex(ValueError, r'2 NIC values use scientific notation \(CSV line 2, CSV line 4\)'):
            csv_results.read_ids(data)

    def test_headerless_csv_first_id(self):
        with self.assertRaisesRegex(ValueError, r'1 NIC value uses scientific notation \(CSV line 1\)'):
            csv_results.read_ids(b'2.12345E+11,Galle\n')

    def test_csv_valid_nics_and_other_columns_remain_unchanged(self):
        data = (b'id_number,phone_number,district\n'
                b'001234567890,2.11111E+9,Galle\n'
                b'912345678v,3.22222E+9,Kandy\n'
                b'BAD,4.33333E+9,Matara\n')
        records = csv_results.read_ids(data).records
        self.assertEqual([r['NIC'] for r in records], ['001234567890', '912345678V', 'BAD'])
        self.assertFalse(core.valid_nic(records[-1]['NIC']))

    def test_nic_text_in_legacy_and_headerless_excel(self):
        for rows, location in (
            ([['NIC'], ['2.12345E+11'], ['001234567890']], 'A2'),
            ([['2.12345E+11'], ['001234567890']], 'A1'),
            ([['First Name', 'Last Name', 'Phone', 'Other', 'Other', 'NIC'],
              ['First', 'Last', '123456789', '', '', '2.12345E+11']], 'F2'),
            ([['First', 'Last', None, '', '', '2.12345E+11']], 'F1'),
        ):
            with self.subTest(location=location), self.assertRaisesRegex(
                    ValueError, f'scientific notation .*Sheet!{location}'):
                core.import_workbook(test_web.workbook(rows))

    def test_stream_excel_with_existing_invalid_note(self):
        book = Workbook()
        sheet = book.active
        sheet.title = 'Maths'
        sheet.append(streams.HEADERS)
        sheet['C2'] = '2.12345E+11'
        sheet['N2'] = 'Invalid ID'
        sheet = book.create_sheet('Arts')
        sheet.append(streams.HEADERS)
        sheet['C2'] = '2.23456e+11'
        output = io.BytesIO()
        book.save(output)
        book.close()
        with self.assertRaisesRegex(ValueError, r'2 NIC values use scientific notation \(Maths!C2, Arts!C2\)'):
            core.import_workbook(output.getvalue())

    def test_excel_full_numeric_id_with_scientific_display_is_valid(self):
        book = Workbook()
        sheet = book.active
        sheet.append(['NIC'])
        sheet['A2'] = 200012345678
        sheet['A2'].number_format = '0.00000E+00'
        sheet['A3'] = '001234567890'
        output = io.BytesIO()
        book.save(output)
        book.close()
        self.assertEqual(core.import_nics(output.getvalue()), ['200012345678', '001234567890'])

    def test_scientific_text_detection_handles_case_whitespace_and_sign(self):
        for text in ('2.12345E+11', ' 2.12345e11 ', '2.1 E +11', '2E-3', '.3e12'):
            with self.subTest(text=text):
                self.assertTrue(core.scientific_nic(text))
        for value in ('001234567890', '912345678V', 'BAD', 200012345678, 200012345678.0):
            with self.subTest(value=value):
                self.assertFalse(core.scientific_nic(value))


class ScientificNICApiTests(unittest.TestCase):
    setUp = test_web.AuthAndApiTests.setUp
    signin = test_web.AuthAndApiTests.signin

    def test_preview_and_upload_warn_without_creating_any_records(self):
        self.signin(True)
        cases = (
            ('list.csv', b'NIC,District\n2.12345E+11,Galle\n001234567890,Kandy', 'CSV line 2'),
            ('list.xlsx', test_web.workbook([['2.12345E+11'], ['001234567890']]), 'Sheet!A1'),
        )
        for name, data, location in cases:
            for endpoint in ('/api/admin/files/preview', '/api/admin/files'):
                with self.subTest(name=name, endpoint=endpoint):
                    response = self.client.post(endpoint, files={'file': (name, data)})
                    self.assertEqual(response.status_code, 400, response.text)
                    detail = response.json()['detail']
                    self.assertIn('Warning.', detail)
                    self.assertIn('Upload blocked', detail)
                    self.assertIn(location, detail)
        self.blobs.put.assert_not_called()
        self.store.create_file.assert_not_called()
        self.store.initialize.assert_not_called()

    def test_valid_csv_still_uploads_after_warning(self):
        self.signin(True)
        valid = b'NIC,District\n001234567890,Galle\n'
        for endpoint in ('/api/admin/files/preview', '/api/admin/files'):
            result = self.client.post(endpoint, files={'file': ('list.csv', valid)})
            self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.store.create_file.call_args.args[-1][0]['NIC'], '001234567890')


if __name__ == '__main__':
    unittest.main()
