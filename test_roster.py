import io
import unittest
from unittest.mock import patch
from openpyxl import Workbook, load_workbook
from web.core import TEMPLATE_RESULTS, import_workbook, normalize_result, update_workbook
from web.store import PostgresStore, data_status

HEADERS = ['First Name', 'Last Name', 'Phone Number', 'School', 'District', 'NIC',
           'Index Number', 'District Rank', 'Island Rank', 'Z-Score', 'ICT', 'Stream']
DETAILS = ['First', 'Last', '0770000000', 'School', 'District']
NIC = '200012345678'


def workbook(rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    book.close()
    return out.getvalue()


class RosterTests(unittest.TestCase):
    def test_fill_only_empty_results_and_preserve_original_values(self):
        raw = workbook([HEADERS, [*DETAILS, NIC, '00123', 9, None, None, '=A2', None, 'Keep']])
        imported = import_workbook(raw)
        record = imported.records[0]
        self.assertEqual(data_status(record), 'partial')
        record.update(dict(zip(TEMPLATE_RESULTS, ['999', '99', '75', '1.2500', 'A', 'Arts'])))
        self.assertEqual(data_status(record), 'complete')
        sheet = load_workbook(io.BytesIO(update_workbook(raw, [record]))).active
        self.assertEqual(list(sheet.values)[1], (*DETAILS, NIC, '00123', 9, 75, 1.25, '=A2', 'Arts', 'Keep'))
        self.assertEqual(sheet['K2'].data_type, 'f')

    def test_missing_malformed_and_service_rejected_nics(self):
        raw = workbook([HEADERS, [*DETAILS, None], [], [*DETAILS, 'bad'], [*DETAILS, NIC], [*DETAILS, '912345678V']])
        records = import_workbook(raw).records
        self.assertEqual(len(records), 4)
        self.assertEqual(data_status(records[-1]), 'pending')
        records[2]['_invalid'] = True
        out = update_workbook(raw, records)
        sheet = load_workbook(io.BytesIO(out)).active
        self.assertEqual([sheet.cell(i,13).value for i in range(2,7)],
                         ['Invalid ID', None, 'Invalid ID', 'Invalid ID', None])
        self.assertTrue(import_workbook(out).records[2]['_invalid'])

    def test_missing_nics_keep_separate_database_records(self):
        records = import_workbook(workbook([HEADERS, DETAILS, ['Second', *DETAILS[1:]]])).records
        store = PostgresStore()
        with patch.object(store, 'transaction') as txn, patch.object(store, 'get_file'):
            conn = txn.return_value.__enter__.return_value
            store.create_file('file', 'roster.xlsx', '2025', {'url':'url', 'pathname':'path'}, records)
        calls = conn.cursor.return_value.__enter__.return_value.executemany.call_args_list
        items = calls[0].args[1]
        self.assertEqual(len(items), 2)
        self.assertNotEqual(items[0][2], items[1][2])
        self.assertEqual([r[4].obj['NIC'] for r in items], ['', ''])
        self.assertTrue(all(r[5] == 'invalid' for r in items))
        self.assertEqual([r[2] for r in items], [r[2] for r in calls[1].args[1]])

    def test_headerless_and_service_index_number(self):
        raw = workbook([[*DETAILS, NIC]])
        imported = import_workbook(raw)
        self.assertFalse(imported.has_title_row)
        values = normalize_result({'year':'2025', 'name':'Name', 'indexNo':'0012345'}, NIC, '2025')['values']
        sheet = load_workbook(io.BytesIO(update_workbook(raw, [values], has_title_row=False))).active
        self.assertEqual(sheet['G1'].value, '0012345')
