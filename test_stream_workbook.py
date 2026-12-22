import unittest
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

from openpyxl import Workbook, load_workbook

from web import core, streams
from web.store import PostgresStore, clean_data, data_status


def template():
    book = Workbook()
    book.active.title = 'SETTINGS'
    book.active['J2'] = 'Maths'
    book.active['L2'] = 'Physics'
    for stream in ('Maths', 'Commerce', 'Arts', 'ET', 'BST'):
        sheet = book.create_sheet(stream)
        sheet.append(streams.HEADERS)
        sheet['A2'] = '=ROW()-1'
        sheet['A3'] = '=ROW()-1'
    book['Maths']['F2'] = '=SETTINGS!J2'
    book['Maths']['H2'] = '=SETTINGS!L2'
    book.create_sheet('TOP RANK')['A2'] = '=Maths!J2'
    return book


def save(book):
    out = BytesIO()
    book.save(out)
    return out.getvalue()


class StreamWorkbookTests(unittest.TestCase):
    def test_formula_only_rows_and_summary_sheets_are_ignored(self):
        book = template()
        with self.assertRaisesRegex(ValueError, 'column C'):
            core.import_workbook(save(book))
        book['BST']['C3'] = '912345678V'
        imported = core.import_workbook(save(book))
        self.assertTrue(imported.has_title_row)
        self.assertEqual(len(imported.records), 1)
        self.assertEqual(data_status(imported.records[0]), 'pending')

    def test_grade_mapping_and_numeric_ranks_survive_download(self):
        book = template()
        book['Maths']['C2'] = 200012345678
        book['Arts']['C2'] = 'not valid'
        book['Arts']['M2'] = 1.05
        book['Commerce']['B2'] = 'Missing NIC'
        raw = save(book)
        records = core.import_records(raw)
        item = records[0]
        subjects = [('General English', 'A'), ('Physics', 'B'), (core.SUBJECT, 'C'), ('Combined Mathematics', 'S')]
        result = core.normalize_result({
            'name': 'Student', 'year': 2026, 'indexNo': '0123456', 'district': 'KANDY',
            'districtRank': 9, 'islandRank': 27, 'zScore': -0.102,
            'subjectResults': [{'subjectName': name, 'subjectResult': grade} for name, grade in subjects],
        }, item['NIC'], '2026')
        store = PostgresStore()
        with patch.object(store, 'transaction') as txn:
            conn = txn.return_value.__enter__.return_value
            row = {'nic': item['NIC'], 'data': clean_data(item['NIC'], item)}
            conn.execute.return_value.fetchone.return_value = row
            with patch('web.store.public_item'):
                store.finish(uuid4(), uuid4(), 'owner', uuid4(), result['values'])
            saved = next(call.args[1] for call in conn.execute.call_args_list
                         if 'UPDATE result_items SET data=' in call.args[0])
            self.assertEqual(saved[1], 'complete')
            records[0] = saved[0].obj
        output = core.update_workbook(raw, records)
        updated = load_workbook(BytesIO(output))
        for sheet in book:
            self.assertEqual({c.coordinate: c.value for c in sheet[1] if c.value is not None},
                             {c.coordinate: c.value for c in updated[sheet.title][1] if c.value is not None})
        self.assertEqual([c.value for c in updated['Maths'][2]], [
            '=ROW()-1', 'Student', 200012345678, '0123456', 'C', '=SETTINGS!J2', 'S',
            '=SETTINGS!L2', 'B', 27, 9, 'Kandy', -0.102])
        self.assertEqual(updated['Arts']['M2'].value, 1.05)
        self.assertEqual(updated['Arts']['N2'].value, 'Invalid ID')
        self.assertEqual(updated['Commerce']['N2'].value, 'Invalid ID')
        self.assertEqual(updated['TOP RANK']['A2'].value, '=Maths!J2')
        self.assertEqual(data_status(core.import_records(output)[0]), 'complete')
        self.assertEqual(core.update_workbook(output, records), output)

    def test_preselected_subject_and_saved_mark_are_preserved(self):
        book = template()
        sheet = book['Commerce']
        sheet['C3'] = '912345678V'
        sheet['F3'] = 'Business Studies'
        sheet['G3'] = 'A'
        raw = save(book)
        record = core.import_records(raw)[0]
        self.assertEqual(data_status(record), 'partial')
        streams.fill_results(record, {'Subject 1': 'Accounting', 'Mark 1': 'B',
                                      'Subject 2': 'Business Studies', 'Mark 2': 'C'})
        updated = load_workbook(BytesIO(core.update_workbook(raw, [record])))
        self.assertEqual([cell.value for cell in updated['Commerce'][3][5:9]],
                         ['Business Studies', 'A', 'Accounting', 'B'])

    def test_conflicting_streams_report_the_second_row(self):
        book = template()
        book['Maths']['C2'] = book['ET']['C3'] = '912345678V'
        with self.assertRaisesRegex(ValueError, 'ET row 3'):
            core.import_workbook(save(book))

    def test_unlisted_subject_replaces_only_the_unmatched_default(self):
        book = template()
        book['Maths']['C2'] = '912345678V'
        raw = save(book)
        record = core.import_records(raw)[0]
        result = core.normalize_result({'year': 2026, 'subjectResults': [
            {'subjectName': 'Applied Subject (Theory)', 'subjectResult': 'C'},
            {'subjectName': 'COMBINED MATHEMATICS', 'subjectResult': 'S'},
            {'subjectName': core.SUBJECT, 'subjectResult': 'B'},
        ]}, record['NIC'], '2026')['values']
        streams.fill_results(record, result)
        sheet = load_workbook(BytesIO(core.update_workbook(raw, [record])))['Maths']
        self.assertEqual([sheet.cell(2, i).value for i in range(5, 10)],
                         ['B', '=SETTINGS!J2', 'S', 'Applied Subject (Theory)', 'C'])
        self.assertIsNone(sheet['N2'].value)

    def test_non_ict_third_subject_survives_save_download_and_reimport(self):
        book = template()
        book['Arts']['C2'] = '912345678V'
        book['Arts']['N2'] = 'Existing note'
        raw = save(book)
        data = clean_data('912345678V', core.import_records(raw)[0])
        subjects = [('GENERAL ENGLISH', 'A'), ('ECONOMICS', 'B'), ('HISTORY', 'A'),
                    ('COMMON GENERAL TEST', '68'), ('French (Advanced)', 'C')]
        result = core.normalize_result({'year': 2026, 'subjectResults': [
            {'subjectName': name, 'subjectResult': grade} for name, grade in subjects
        ]}, data['NIC'], '2026')['values']
        streams.fill_results(data, result)
        saved = clean_data(data['NIC'], data)
        self.assertEqual(data_status(saved), 'complete')
        output = core.update_workbook(raw, [saved])
        sheet = load_workbook(BytesIO(output))['Arts']
        self.assertEqual([sheet.cell(2, i).value for i in range(5, 10)],
                         [None, 'Economics', 'B', 'HISTORY', 'A'])
        self.assertEqual(sheet['N2'].value, 'Existing note | No ICT | French (Advanced) (C)')
        self.assertEqual(data_status(core.import_records(output)[0]), 'complete')
        self.assertEqual(core.update_workbook(output, [saved]), output)

    def test_unconfirmed_ict_absence_does_not_mark_row_complete(self):
        subjects = [('ECONOMICS', 'B'), ('PHYSICS', 'A'), ('GENERAL ENGLISH', 'C')]
        for entries in (subjects, subjects + [('ECONOMICS', 'B')],
                        subjects + [('CHEMISTRY', 'S'), (core.SUBJECT, '')]):
            values = core.normalize_result({'year': 2026, 'subjectResults': [
                {'subjectName': name, 'subjectResult': grade} for name, grade in entries
            ]}, '912345678V', '2026')['values']
            self.assertNotIn('Result Note', values)
