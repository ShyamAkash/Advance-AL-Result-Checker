import queue
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
from openpyxl import load_workbook

import checker as app

EXPECTED = ['NIC', 'Student Name', 'District Rank', 'Island Rank', 'Z-Score', 'Subject Stream', 'ICT Grade']
RESULT = '''Candidate Name: Example Student
District Rank: 15
Island Rank: 120
Z-Score: 2.3456
Subject Stream: Physical Science
COMBINED MATHEMATICS B
INFORMATION & COMMUNICATION TECHNOLOGY A
PHYSICS C
'''

class InputAndExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'input.xlsx'

    def write(self, rows):
        pd.DataFrame(rows).to_excel(self.path, header=False, index=False)
        return app.load_input_sheet(self.path)

    def test_headerless_preserves_first_nic(self):
        df = self.write([[200012345678], [200112345678]])
        self.assertEqual(list(df.columns), EXPECTED)
        self.assertEqual(df.NIC.tolist(), ['200012345678', '200112345678'])

    def test_header_blanks_old_nics_numeric_duplicates_and_other_columns(self):
        df = self.write([['NIC', 'ignored'], ['001234567890', 'ignored'], [None, 'ignored'], [' 912-345678v '], [200012345678.0], ['001234567890']])
        self.assertEqual(df.NIC.tolist(), ['001234567890', '912345678V', '200012345678', '001234567890'])
        self.assertEqual(list(df.columns), EXPECTED)

    def test_header_alias(self):
        self.assertEqual(self.write([['NIC Number'], ['912345678V']]).NIC.tolist(), ['912345678V'])

    def test_empty_and_header_only_rejected(self):
        for rows in [[], [['NIC']], [[None]]]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.write(rows)

    def test_ict_parser_and_export(self):
        df = self.write([['001234567890'], ['912345678V']])
        parsed = app.parse_results(RESULT)
        self.assertEqual(parsed, {'Student Name':'Example Student', 'District Rank':'15', 'Island Rank':'120', 'Z-Score':'2.3456', 'Subject Stream':'Physical Science', 'ICT Grade':'A'})
        app.apply_parsed_data(df, 0, parsed)
        # Even if callers carry internal metadata, exports must have exactly seven columns.
        df['internal status'] = 'done'
        out = self.path.with_name('output.xlsx')
        app.save_results(df, out)
        book = load_workbook(out)
        self.addCleanup(book.close)
        values = list(book.active.values)
        self.assertEqual(list(values[0]), EXPECTED)
        self.assertEqual(values[1], ('001234567890', 'Example Student', '15', '120', '2.3456', 'Physical Science', 'A'))
        self.assertEqual(values[2], ('912345678V', None, None, None, None, None, None))
        self.assertEqual(book.active['A2'].data_type, 's')

    def test_separate_line_grade_and_and_spelling(self):
        result = RESULT.replace('INFORMATION & COMMUNICATION TECHNOLOGY A', 'INFORMATION AND COMMUNICATION TECHNOLOGY\nA')
        self.assertEqual(app.parse_results(result)['ICT Grade'], 'A')

    def test_does_not_use_another_subject_grade(self):
        self.assertIsNone(app.parse_results(RESULT.replace('INFORMATION & COMMUNICATION TECHNOLOGY A\n', ''))['ICT Grade'])

    def run_worker(self, outcomes):
        df = self.write([['NIC'], ['200012345678'], ['invalid'], ['912345678V']])
        driver = Mock()
        patches = {
            'create_driver': Mock(return_value=driver),
            'open_search_form': Mock(),
            'WebDriverWait': Mock(return_value=types.SimpleNamespace(until=lambda condition: Mock())),
            'wait_for_results_or_skip': Mock(side_effect=outcomes),
        }
        for name, replacement in patches.items():
            handle = patch.object(app, name, replacement)
            handle.start()
            self.addCleanup(handle.stop)
        messages = queue.Queue()
        app.scraping_worker(app.ScrapeConfig(self.path, '2025', 180), messages, threading.Event(), threading.Event())
        all_messages = list(messages.queue)
        complete = next(m for m in all_messages if m['type'] == 'complete')
        result = pd.read_excel(complete['output_path'], dtype=str)
        self.assertEqual(list(result.columns), EXPECTED)
        self.assertEqual(result.NIC.tolist(), df.NIC.tolist())
        driver.quit.assert_called_once()
        return result, complete, all_messages

    def test_completed_worker(self):
        result, done, _ = self.run_worker([RESULT, RESULT])
        self.assertEqual((done['succeeded'], done['skipped'], done['failed']), (2, 1, 0))
        self.assertEqual(result['ICT Grade'].tolist()[::2], ['A', 'A'])
        self.assertTrue(result.iloc[1, 1:].isna().all())

    def test_failed_row_keeps_nic_and_schema(self):
        result, done, _ = self.run_worker([RESULT, RuntimeError('test failure')])
        self.assertEqual(done['failed'], 1)
        self.assertTrue(result.iloc[2, 1:].isna().all())

    def test_skipped_row_keeps_nic_and_schema(self):
        result, done, _ = self.run_worker([app.SkipCurrentRow('test skip'), RESULT])
        self.assertEqual(done['skipped'], 2)
        self.assertTrue(result.iloc[0, 1:].isna().all())

    def test_stopped_worker_saves_partial_schema(self):
        result, done, _ = self.run_worker([RESULT, app.StopRequested('test stop')])
        self.assertTrue(done['stopped'])
        self.assertEqual(result.iloc[0]['ICT Grade'], 'A')
        self.assertTrue(result.iloc[2, 1:].isna().all())
        self.assertIn('results_', done['output_path'])
        self.assertEqual(done['processed'], 2)

    def test_numeric_subject_code_is_not_a_grade(self):
        for row in ['20 INFORMATION & COMMUNICATION TECHNOLOGY A', '20 - INFORMATION & COMMUNICATION TECHNOLOGY A', '20 INFORMATION & COMMUNICATION TECHNOLOGY\nA']:
            with self.subTest(row=row):
                text = RESULT.replace('INFORMATION & COMMUNICATION TECHNOLOGY A', row)
                self.assertEqual(app.parse_results(text)['ICT Grade'], 'A')

    def test_missing_value_does_not_consume_next_label(self):
        parsed = app.parse_results('Candidate Name\nDistrict Rank: 15\nSubject Stream: Physical Science')
        self.assertIsNone(parsed['Student Name'])
        self.assertEqual(parsed['District Rank'], '15')

    def test_no_guessing_grade_from_unrelated_metadata(self):
        text = 'Subject Stream: Physical Science\nINFORMATION & COMMUNICATION TECHNOLOGY\nDistrict Rank\n15'
        self.assertIsNone(app.parse_results(text)['ICT Grade'])

    def test_no_guessing_grade_from_next_subject(self):
        text = 'Subject Stream: Physical Science\nINFORMATION & COMMUNICATION TECHNOLOGY\nPHYSICS A'
        self.assertIsNone(app.parse_results(text)['ICT Grade'])

    def test_partial_subject_name_is_not_ict(self):
        text = 'Subject Stream: Physical Science\nCOMMUNICATION A'
        self.assertIsNone(app.parse_results(text)['ICT Grade'])

    def test_partial_data_is_retained_and_flagged(self):
        text = RESULT.replace('INFORMATION & COMMUNICATION TECHNOLOGY A\n', '')
        result, done, messages = self.run_worker([text, RESULT])
        self.assertEqual(done['failed'], 1)
        self.assertEqual(done['succeeded'], 1)
        self.assertEqual(result.iloc[0]['Student Name'], 'Example Student')
        self.assertTrue(any('Incomplete result' in m.get('text', '') for m in messages))

    def test_unreadable_card_is_not_success(self):
        result, done, _ = self.run_worker(['This card contains no student fields', RESULT])
        self.assertEqual(done['failed'], 1)
        self.assertEqual(done['succeeded'], 1)
        self.assertTrue(result.iloc[0, 1:].isna().all())

    def test_autosave_is_readable_before_next_student(self):
        calls = []
        def inspect_checkpoint(*args):
            if calls:
                path = next(self.path.parent.glob('results_*.xlsx'))
                existing = pd.read_excel(path, dtype=str)
                self.assertEqual(existing.iloc[0]['ICT Grade'], 'A')
            calls.append(True)
            return RESULT
        self.run_worker(inspect_checkpoint)
        self.assertEqual(len(calls), 2)

    def test_atomic_save_preserves_previous_file_on_write_failure(self):
        df = self.write([['200012345678']])
        output = self.path.with_name('output.xlsx')
        app.save_results(df, output)
        original = output.read_bytes()
        with patch.object(pd.DataFrame, 'to_excel', side_effect=RuntimeError('disk write failed')):
            with self.assertRaisesRegex(RuntimeError, 'disk write failed'):
                app.save_results(df, output)
        self.assertEqual(output.read_bytes(), original)
        self.assertEqual(list(self.path.parent.glob('.output_*.xlsx')), [])

    def test_excel_lock_keeps_previous_file(self):
        df = self.write([['200012345678']])
        output = self.path.with_name('output.xlsx')
        app.save_results(df, output)
        original = output.read_bytes()
        with patch.object(Path, 'replace', side_effect=PermissionError('locked')):
            with self.assertRaisesRegex(PermissionError, 'Close it in Excel'):
                app.save_results(df, output)
        self.assertEqual(output.read_bytes(), original)

    def test_saved_sheet_has_filters_and_frozen_header(self):
        df = self.write([['200012345678']])
        output = self.path.with_name('output.xlsx')
        app.save_results(df, output)
        book = load_workbook(output)
        self.addCleanup(book.close)
        self.assertEqual(book.active.freeze_panes, 'A2')
        self.assertEqual(book.active.auto_filter.ref, 'A1:G2')

    def worker_with_driver(self, driver, *, startup_error=None):
        if not self.path.exists():
            self.write([['200012345678'], ['912345678V']])
        messages = queue.Queue()
        with patch.object(app, 'create_driver', side_effect=startup_error, return_value=driver), patch.object(app, 'open_search_form'), patch.object(app, 'WebDriverWait', return_value=Mock()), patch.object(app, 'wait_for_results_or_skip', side_effect=[RESULT, app.NoSuchWindowException('closed')]):
            app.scraping_worker(app.ScrapeConfig(self.path, '2025', 180), messages, threading.Event(), threading.Event())
        return list(messages.queue)

    def test_closed_browser_stops_batch_and_keeps_prior_result(self):
        messages = self.worker_with_driver(Mock())
        self.assertEqual(messages[-1]['type'], 'fatal')
        self.assertIn('Chrome was closed', messages[-1]['text'])
        output = pd.read_excel(messages[-1]['output_path'], dtype=str)
        self.assertEqual(output.iloc[0]['ICT Grade'], 'A')
        self.assertTrue(output.iloc[1, 1:].isna().all())

    def test_quit_failure_still_publishes_terminal_message(self):
        driver = Mock()
        driver.quit.side_effect = RuntimeError('cleanup failed')
        messages = self.worker_with_driver(driver)
        self.assertEqual(messages[-1]['type'], 'fatal')
        self.assertTrue(any('Chrome cleanup:' in m.get('text', '') for m in messages))

    def test_startup_failure_preserves_nic_list_and_reports_once(self):
        messages = self.worker_with_driver(None, startup_error=RuntimeError('no Chrome'))
        self.assertEqual(len([m for m in messages if m['type'] == 'fatal']), 1)
        self.assertIn('Chrome could not start', messages[-1]['text'])
        self.assertTrue(Path(messages[-1]['output_path']).is_file())

    def test_invalid_only_sheet_does_not_start_chrome(self):
        self.write([['invalid']])
        messages = queue.Queue()
        with patch.object(app, 'create_driver') as create:
            app.scraping_worker(app.ScrapeConfig(self.path, '2025', 180), messages, threading.Event(), threading.Event())
        create.assert_not_called()
        self.assertEqual(list(messages.queue)[-1]['skipped'], 1)

    def test_unsupported_workbook_has_clear_error(self):
        with self.assertRaisesRegex(ValueError, 'Convert old .xls'):
            app.load_input_sheet(self.path.with_suffix('.xls'))

    def test_input_is_not_overwritten(self):
        self.write([['200012345678']])
        original = self.path.read_bytes()
        self.worker_with_driver(Mock())
        self.assertEqual(self.path.read_bytes(), original)


class LifecycleTests(unittest.TestCase):
    def test_final_message_polling_continues_after_worker_exits(self):
        fake = types.SimpleNamespace(worker_queue=queue.Queue(), _run_active=True, after=Mock())
        fake.process_worker_messages = Mock()
        app.ScraperApp.process_worker_messages(fake)
        fake.after.assert_called_once_with(150, fake.process_worker_messages)

    def test_close_waits_for_worker(self):
        thread = Mock()
        thread.is_alive.return_value = True
        fake = types.SimpleNamespace(_closing=False, worker_thread=thread, stop_event=threading.Event(), set_running_state=Mock(), append_log=Mock(), after=Mock(), destroy=Mock(), _finish_close=Mock())
        with patch.object(app.messagebox, 'askyesno', return_value=True):
            app.ScraperApp.on_close(fake)
        self.assertTrue(fake.stop_event.is_set())
        fake.destroy.assert_not_called()
        fake.after.assert_called_once_with(100, fake._finish_close)
        thread.is_alive.return_value = False
        app.ScraperApp._finish_close(fake)
        fake.destroy.assert_called_once()


if __name__ == '__main__':
    unittest.main(verbosity=2)
