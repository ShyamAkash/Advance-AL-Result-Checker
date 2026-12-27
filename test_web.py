import io
import os
import time
import unittest
import zipfile
from uuid import uuid4
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
import app as server
from web import core, official
from web.store import PostgresStore, LeaseLost, MissingFile, RunBusy, StorageNotConfigured

NIC='200012345678'
RESULT={'year':'2025','name':'Example Student','nic':NIC,'districtRank':'15','islandRank':'120',
        'zScore':'2.3456','stream':'Physical Science','subjectResults':[{'subjectName':core.SUBJECT,'subjectResult':'A'}],'studentInfo':[]}

def workbook(rows):
    book=Workbook()
    for row in rows:book.active.append(row)
    output=io.BytesIO();book.save(output);book.close();return output.getvalue()

class CoreTests(unittest.TestCase):
    def test_title_then_numeric_and_old_nics(self):
        self.assertEqual(core.import_nics(workbook([['Student list'],[200012345678],['912345678v']])),[NIC,'912345678V'])

    def test_header_blanks_leading_zeros_and_extra_columns(self):
        self.assertEqual(core.import_nics(workbook([['NIC','Ignored'],['001234567890','Ignore'],[None,'Ignore'],[' 912-345678v ']])),['001234567890','912345678V'])

    def test_empty_rejected(self):
        with self.assertRaises(ValueError):core.import_nics(workbook([['NIC']]))

    def test_corrupt_rejected(self):
        with self.assertRaises(ValueError):core.import_nics(b'not an excel workbook')

    def test_upload_size_limit(self):
        with patch.object(core,'MAX_UPLOAD_BYTES',10),self.assertRaises(ValueError):core.import_nics(b'x'*11)

    def test_row_limit(self):
        with patch.object(core,'MAX_ROWS',2),self.assertRaises(ValueError):core.import_nics(workbook([['Title'],[NIC],[NIC],[NIC]]))

    def test_detects_layout_for_each_upload(self):
        with_title=core.import_workbook(workbook([['Class list'],[NIC]]))
        without_title=core.import_workbook(workbook([[NIC],['912345678V']]))
        self.assertTrue(with_title.has_title_row);self.assertEqual(len(with_title.records),1)
        self.assertFalse(without_title.has_title_row);self.assertEqual(len(without_title.records),2)
        self.assertTrue(core.import_workbook(workbook([['NIC'],[NIC]])).has_title_row)

    def test_normalized_old_numeric_and_leading_zero_nics_start_in_row_one(self):
        for nic in [200012345678,' 912-345678v ','001234567890']:
            imported=core.import_workbook(workbook([[nic]]))
            self.assertFalse(imported.has_title_row)
            self.assertEqual(imported.records[0]['NIC'],core.normalize_nic(nic))

    def test_blank_first_row_keeps_later_nics(self):
        imported=core.import_workbook(workbook([[None],[NIC]]))
        self.assertTrue(imported.has_title_row);self.assertEqual(imported.records[0]['NIC'],NIC)

    def test_mistyped_first_number_is_not_treated_as_a_heading(self):
        imported=core.import_workbook(workbook([['20001234567'],[NIC]]))
        self.assertFalse(imported.has_title_row)
        self.assertEqual([r['NIC'] for r in imported.records],['20001234567',NIC])

    def test_headerless_first_row_counts_toward_import_limit(self):
        with patch.object(core,'MAX_ROWS',1),self.assertRaises(ValueError):
            core.import_workbook(workbook([[NIC],['912345678V']]))

    def test_existing_values_in_both_layouts_can_resume(self):
        record=[NIC,'Student','15','120','2.3456','Physical Science','A']
        for rows in [[record],[core.COLUMNS,record],[['Class list',*core.COLUMNS[1:]],record]]:
            imported=core.import_workbook(workbook(rows))
            self.assertEqual(imported.records[0]['ICT Grade'],'A')
            self.assertEqual(imported.records[0]['Student Name'],'Student')

    def test_structured_result(self):
        result=core.normalize_result(RESULT,NIC,'2025')
        self.assertEqual(result['status'],'complete')
        self.assertEqual(list(result['values']),core.COLUMNS)
        self.assertEqual(result['values']['ICT Grade'],'A')

    def test_ampersand_and_normalized(self):
        result={**RESULT,'subjectResults':[{'subjectName':'Information AND Communication Technology','subjectResult':'S'}]}
        self.assertEqual(core.normalize_result(result,NIC,'2025')['values']['ICT Grade'],'S')

    def test_no_other_subject_grade(self):
        result=core.normalize_result({**RESULT,'subjectResults':[{'subjectName':'GENERAL INFORMATION TECHNOLOGY','subjectResult':'A'}]},NIC,'2025')
        self.assertEqual(result['status'],'partial')
        self.assertEqual(result['values']['ICT Grade'],'')

    def test_wrong_nic_rejected(self):
        with self.assertRaises(ValueError):core.normalize_result({**RESULT,'nic':'912345678V'},NIC,'2025')

    def test_2026_result_must_match_workbook_year(self):
        data = {**RESULT, 'year': '2026'}
        self.assertEqual(core.normalize_result(data, NIC, '2026')['status'], 'complete')
        with self.assertRaises(ValueError):
            core.normalize_result(RESULT, NIC, '2026')
        with self.assertRaises(ValueError):
            core.normalize_result(data, NIC, '2025')

    def test_wrong_year_rejected(self):
        with self.assertRaises(ValueError):core.normalize_result(RESULT,NIC,'2024')

    def test_missing_year_rejected(self):
        with self.assertRaises(ValueError):core.normalize_result({**RESULT,'year':None},NIC,'2025')

    def test_upstream_error(self):
        with self.assertRaises(ValueError):core.normalize_result({'errMsge':'Invalid CAPTCHA'},NIC,'2025')

    def test_student_info_fallback(self):
        result={**RESULT,'zScore':None,'studentInfo':[{'param':'Z-Score','value':'1.2000'}]}
        self.assertEqual(core.normalize_result(result,NIC,'2025')['values']['Z-Score'],'1.2000')

    def test_export_exact_schema_text_nic_and_no_formula(self):
        data=core.export_workbook([{'NIC':'001234567890','Student Name':'=HYPERLINK("bad")','ICT Grade':'A','extra':'ignored'}])
        book=load_workbook(io.BytesIO(data));self.addCleanup(book.close);sheet=book.active
        self.assertEqual([cell.value for cell in sheet[1]],core.COLUMNS)
        self.assertEqual(sheet['A2'].value,'001234567890')
        self.assertEqual(sheet['B2'].data_type,'s')
        self.assertEqual(sheet.freeze_panes,'A2')
        self.assertEqual(sheet.auto_filter.ref,'A1:G2')


class WorkbookUpdateTests(unittest.TestCase):
    def test_first_row_nic_is_imported_instead_of_skipped(self):
        self.assertEqual(core.import_nics(workbook([[NIC],['912345678V']])), [NIC,'912345678V'])

    def test_styles_layout_blank_rows_duplicates_and_other_parts_survive(self):
        from openpyxl.styles import Font, PatternFill, Border, Side, Alignment
        book=Workbook();sheet=book.active;sheet.title='Students'
        sheet.append(['Student list']);sheet.append(['001234567890']);sheet.append([None,'Keep blank row'])
        sheet.append(['912345678V']);sheet.append(['001234567890'])
        sheet['H2']='=SUM(1,2)';sheet['B2'].font=Font(name='Arial',bold=True,size=16)
        sheet['B2'].fill=PatternFill('solid',fgColor='AA0000')
        sheet['B2'].border=Border(bottom=Side(style='thick'));sheet['B2'].alignment=Alignment(wrap_text=True)
        sheet['E2'].number_format='0.0000';sheet['A2'].number_format='@'
        sheet.row_dimensions[2].height=42;sheet.column_dimensions['B'].width=43
        sheet.freeze_panes='B2';sheet.auto_filter.ref='A1:H5';sheet.print_options.horizontalCentered=True
        sheet.merge_cells('I1:J1');sheet['I1']='Retain merge'
        extra=book.create_sheet('Notes');extra['A1']='=Students!H2';book.active=1
        output=io.BytesIO();book.save(output);book.close();original=output.getvalue()
        # Unknown extension and macro parts must also survive byte-for-byte.
        output=io.BytesIO(original)
        with zipfile.ZipFile(output,'a') as z:z.writestr('xl/vbaProject.bin',b'unchanged-macro');z.writestr('customXml/item1.xml',b'<custom>untouched</custom>')
        original=output.getvalue()
        updated=core.update_workbook(original,[{'NIC':'001234567890','Student Name':'=Untrusted()','Z-Score':'2.7000','ICT Grade':'A'}, {'NIC':'912345678V','Student Name':'Other'}])
        with zipfile.ZipFile(io.BytesIO(original)) as before, zipfile.ZipFile(io.BytesIO(updated)) as after:
            self.assertEqual(before.namelist(),after.namelist())
            for name in before.namelist():
                if name!='xl/worksheets/sheet1.xml': self.assertEqual(before.read(name),after.read(name),name)
        result=load_workbook(io.BytesIO(updated));self.addCleanup(result.close);sheet=result['Students']
        self.assertEqual(sheet['A1'].value,'Student list');self.assertEqual(sheet['B1'].value,'Student Name')
        self.assertEqual(sheet['A2'].value,'001234567890');self.assertEqual(sheet['A2'].number_format,'@')
        self.assertEqual(sheet['B2'].value,'=Untrusted()');self.assertEqual(sheet['B2'].data_type,'s')
        self.assertEqual(sheet['B2'].font.name,'Arial');self.assertEqual(sheet['B2'].font.sz,16)
        self.assertTrue(sheet['B2'].alignment.wrap_text);self.assertEqual(sheet['B2'].border.bottom.style,'thick')
        self.assertEqual(sheet['B2'].fill.fgColor.rgb,'00AA0000');self.assertEqual(sheet['E2'].number_format,'0.0000')
        self.assertEqual(sheet['B3'].value,'Keep blank row');self.assertEqual(sheet['B4'].value,'Other')
        self.assertEqual(sheet['B5'].value,'=Untrusted()');self.assertEqual(sheet['H2'].value,'=SUM(1,2)')
        self.assertEqual(sheet.row_dimensions[2].height,42);self.assertEqual(sheet.column_dimensions['B'].width,43)
        self.assertEqual(sheet.freeze_panes,'B2');self.assertEqual(sheet.auto_filter.ref,'A1:H5')
        self.assertTrue(sheet.print_options.horizontalCentered);self.assertIn('I1:J1',sheet.merged_cells)
        self.assertEqual(result.active.title,'Notes');self.assertEqual(result['Notes']['A1'].value,'=Students!H2')

    def test_headerless_updates_row_one_without_inserting_headers(self):
        from openpyxl.styles import Font
        book=Workbook();sheet=book.active;sheet.append(['001234567890']);sheet.append([None,'Keep blank row']);sheet.append([NIC]);sheet.append(['001234567890'])
        sheet['B1'].font=Font(bold=True,name='Arial');sheet.row_dimensions[1].height=42
        sheet.column_dimensions['B'].width=43;book.create_sheet('Notes')['A1']='Keep notes'
        data=io.BytesIO();book.save(data);book.close()
        rows=[{'NIC':'001234567890','Student Name':'First Student','ICT Grade':'A'},{'NIC':NIC,'Student Name':'Second Student'}]
        updated=core.update_workbook(data.getvalue(),rows,has_title_row=False)
        result=load_workbook(io.BytesIO(updated));self.addCleanup(result.close);sheet=result.active
        self.assertEqual(sheet.max_row,4);self.assertEqual(sheet['A1'].value,'001234567890')
        self.assertEqual(sheet['B1'].value,'First Student');self.assertEqual(sheet['G1'].value,'A')
        self.assertTrue(sheet['B1'].font.bold);self.assertEqual(sheet.row_dimensions[1].height,42)
        self.assertEqual(sheet.column_dimensions['B'].width,43);self.assertEqual(sheet['B2'].value,'Keep blank row')
        self.assertEqual(sheet['B3'].value,'Second Student');self.assertEqual(sheet['B4'].value,'First Student')
        self.assertEqual(result['Notes']['A1'].value,'Keep notes')
        imported=core.import_workbook(updated)
        self.assertFalse(imported.has_title_row);self.assertEqual(imported.records[0]['ICT Grade'],'A')

    def test_stored_title_flag_is_used_even_when_a1_looks_like_a_nic(self):
        original=workbook([[NIC],['912345678V']])
        updated=core.update_workbook(original,[{'NIC':NIC,'Student Name':'Do not write into title'},{'NIC':'912345678V','Student Name':'Student'}],has_title_row=True)
        book=load_workbook(io.BytesIO(updated));self.addCleanup(book.close)
        self.assertEqual(book.active['A1'].value,NIC);self.assertEqual(book.active['B1'].value,'Student Name')
        self.assertEqual(book.active['B2'].value,'Student')

    def test_first_row_result_merges_are_rejected_for_headerless_files(self):
        book=Workbook();book.active.append([NIC]);book.active.merge_cells('B1:C1')
        data=io.BytesIO();book.save(data);book.close()
        with self.assertRaisesRegex(ValueError,'Unmerge result cells'):
            core.import_workbook(data.getvalue())

    def test_merged_title_is_preserved(self):
        book=Workbook();book.active.merge_cells('A1:G1');book.active['A1']='Class list';book.active['A2']=NIC
        data=io.BytesIO();book.save(data);book.close()
        result=load_workbook(io.BytesIO(core.update_workbook(data.getvalue(),[{'NIC':NIC,'ICT Grade':'A'}])))
        self.addCleanup(result.close);self.assertEqual(result.active['A1'].value,'Class list')
        self.assertIn('A1:G1',result.active.merged_cells);self.assertEqual(result.active['G2'].value,'A')

    def test_merged_result_cells_rejected_before_overwriting_workbook(self):
        book=Workbook();book.active.append(['NIC']);book.active.append([NIC]);book.active.merge_cells('B2:C2')
        data=io.BytesIO();book.save(data);book.close()
        with self.assertRaisesRegex(ValueError,'Unmerge result cells'):
            core.import_records(data.getvalue())
        with self.assertRaisesRegex(ValueError,'Unmerge result cells'):
            core.update_workbook(data.getvalue(),[{'NIC':NIC,'Student Name':'Student'}])


class AuthAndApiTests(unittest.TestCase):
    def setUp(self):
        env=patch.dict(os.environ,{'APP_PASSWORD':'test-user-password','ADMIN_PASSWORD':'test-admin-password','VERCEL':''})
        env.start();self.addCleanup(env.stop)
        self.store=MagicMock(spec=PostgresStore)
        self.blobs=MagicMock()
        self.blobs.put.return_value={'url':'https://test.private.blob.vercel-storage.com/test','pathname':'test'}
        self.file_id=uuid4();self.item_id=uuid4();self.worker=uuid4();self.token=uuid4()
        self.info={'id':str(self.file_id),'name':'test.xlsx','exam_year':'2025','total':1,'done':0,'remaining':1,'revision':0,'excel_synced':True}
        self.item={'id':str(self.item_id),'nic':NIC,'values':{c:'' for c in core.COLUMNS},'status':'pending','note':'','lease_token':str(self.token),'lease_until':None}
        self.store.get_file.return_value=self.info
        self.store.list_files.return_value=[self.info]
        self.store.claim.return_value=self.item
        self.store.lease.return_value=self.item
        self.store.finish.return_value={**self.item,'values':core.normalize_result(RESULT,NIC,'2025')['values'],'status':'complete'}
        self.store.create_file.return_value=self.info
        self.store.rows.return_value=[]
        self.store.get_nonecap_settings.return_value={'nonecap_enabled':False,'nonecap_user_keys_allowed':False}
        self.store.snapshot.return_value=({'revision':0,'excel_revision':0,'exam_year':'2025'},[])
        server.app.dependency_overrides[server.get_store]=lambda:self.store
        server.app.dependency_overrides[server.get_blobs]=lambda:self.blobs
        self.addCleanup(server.app.dependency_overrides.clear)
        self.client=TestClient(server.app,raise_server_exceptions=False);self.addCleanup(self.client.close)
        snap=patch.object(server,'try_snapshot',return_value=True);snap.start();self.addCleanup(snap.stop)

    def signin(self,admin=False):
        return self.client.post('/api/session',json={'password':'test-admin-password' if admin else 'test-user-password'})

    def assignment(self,**extra):
        return {'worker_id':str(self.worker),'item_id':str(self.item_id),'lease_token':str(self.token),**extra}

    def test_delete_requires_admin_and_confirmation(self):
        url=f'/api/admin/files/{self.file_id}'
        self.assertEqual(self.client.request('DELETE',url,json={'confirmed':True}).status_code,401)
        self.signin();self.assertEqual(self.client.request('DELETE',url,json={'confirmed':True}).status_code,403)
        self.signin(True)
        self.assertEqual(self.client.delete(url).status_code,422)
        self.assertEqual(self.client.request('DELETE',url,json={'confirmed':False}).status_code,400)
        self.assertEqual(self.client.request('DELETE',url,json={'confirmed':'true'}).status_code,422)
        self.store.delete_file.assert_not_called();self.blobs.delete_file.assert_not_called()

    def test_confirmed_admin_delete_moves_to_bin_without_touching_blob(self):
        self.signin(True)
        with patch.object(server.history,'recycle') as recycle:
            response=self.client.request('DELETE',f'/api/admin/files/{self.file_id}',json={'confirmed':True})
            self.assertEqual(response.status_code,200)
            recycle.assert_called_once_with(self.store,self.file_id)
        self.blobs.delete_file.assert_not_called()
        self.store.delete_file.assert_not_called()

    def test_delete_of_missing_file_returns_not_found(self):
        self.signin(True)
        with patch.object(server.history,'recycle',side_effect=MissingFile()):
            response=self.client.request('DELETE',f'/api/admin/files/{self.file_id}',json={'confirmed':True})
            self.assertEqual(response.status_code,404)
        self.blobs.delete_file.assert_not_called()

    def test_password_selects_role(self):
        self.assertEqual(self.signin().json()['redirect'],'/')
        self.assertEqual(self.client.get('/api/config').json()['role'],'user')
        self.assertEqual(self.signin(True).json()['redirect'],'/admin')
        self.assertEqual(self.client.get('/api/config').json()['role'],'admin')

    def test_wrong_or_equal_passwords_rejected(self):
        self.assertEqual(self.client.post('/api/session',json={'password':'wrong'}).status_code,401)
        with patch.dict(os.environ,{'ADMIN_PASSWORD':'test-user-password'}):self.assertEqual(self.signin().status_code,503)

    def test_no_password_bypass_in_local_mode(self):
        with patch.dict(os.environ,{'APP_PASSWORD':'','ADMIN_PASSWORD':''}):
            self.assertEqual(self.client.get('/api/files').status_code,503)
            self.assertIsNone(self.client.get('/api/config').json()['role'])

    def test_anonymous_cannot_read_or_upload(self):
        self.assertEqual(self.client.get('/api/files').status_code,401)
        self.assertEqual(self.client.post('/api/admin/files',files={'file':('test.xlsx',workbook([['NIC'],[NIC]]))}).status_code,401)

    def test_user_cannot_upload_download_original_or_read_rows(self):
        self.signin()
        for path in [f'/api/admin/files/{self.file_id}/original',f'/api/admin/files/{self.file_id}/excel',f'/api/admin/files/{self.file_id}/rows']:
            self.assertEqual(self.client.get(path).status_code,403)
        self.assertEqual(self.client.post('/api/admin/files',files={'file':('test.xlsx',workbook([['NIC'],[NIC]]))}).status_code,403)
        self.blobs.put.assert_not_called()

    def test_old_client_import_and_arbitrary_export_removed(self):
        self.signin()
        self.assertEqual(self.client.post('/api/import').status_code,404)
        self.assertEqual(self.client.post('/api/export',json={'rows':[]}).status_code,404)
        self.assertEqual(self.client.post('/api/lookup',json={}).status_code,404)

    def test_user_list_excludes_completed_by_store_role(self):
        self.signin();self.client.get('/api/files');self.store.list_files.assert_called_with(admin=False,completed=False)
        self.signin(True);self.client.get('/api/files');self.store.list_files.assert_called_with(admin=True,completed=False)

    def test_new_uploads_use_the_configured_year_and_allow_older_files(self):
        self.signin(True)
        with patch.dict(os.environ):
            os.environ.pop('EXAM_YEAR', None)
            for setting, selected, expected in [(None, None, '2026'), (None, '2025', '2025'),
                                                ('2025', None, '2025'), ('2025', '2026', '2026')]:
                if setting:
                    os.environ['EXAM_YEAR'] = setting
                self.assertEqual(self.client.get('/api/config').json()['year'], setting or '2026')
                response = self.client.post('/api/admin/files', files={'file': ('class.xlsx', workbook([[NIC]]))},
                                            data={'year': selected} if selected else {})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(self.store.create_file.call_args.args[2], expected)

    def test_admin_upload_saved_to_blob_and_database(self):
        self.signin(True);data=workbook([['NIC'],[NIC]])
        response=self.client.post('/api/admin/files',files={'file':('test.xlsx',data)},data={'year':'2025'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.blobs.put.call_args.args[1],data)
        self.assertTrue(self.blobs.put.call_args.args[0].startswith('uploads/'))
        self.assertEqual(self.store.create_file.call_args.args[-1][0]['NIC'],NIC)
        self.assertTrue(self.store.create_file.call_args.kwargs['has_title_row'])

    def test_headerless_upload_saves_its_detected_layout_and_first_nic(self):
        self.signin(True)
        response=self.client.post('/api/admin/files',files={'file':('without-header.xlsx',workbook([[NIC],['912345678V']]))})
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(self.store.create_file.call_args.kwargs['has_title_row'])
        self.assertEqual([row['NIC'] for row in self.store.create_file.call_args.args[-1]],[NIC,'912345678V'])

    def test_headerless_partial_download_uses_the_stored_layout(self):
        self.signin()
        self.store.metadata.return_value={'has_title_row':False,'name':'Class.xlsx','source_url':'https://test/private'}
        self.blobs.get.return_value=workbook([[NIC],['912345678V']])
        self.store.snapshot.return_value=({},[{'NIC':NIC,'Student Name':'First Student','ICT Grade':'A'},{'NIC':'912345678V'}])
        with patch.object(server,'try_snapshot',return_value=False):
            response=self.client.get(f'/api/files/{self.file_id}/excel')
        self.assertEqual(response.status_code,200,response.text)
        book=load_workbook(io.BytesIO(response.content));self.addCleanup(book.close)
        self.assertEqual(book.active['A1'].value,NIC);self.assertEqual(book.active['B1'].value,'First Student')
        self.assertEqual(book.active['G1'].value,'A');self.assertEqual(book.active['A2'].value,'912345678V')

    def test_failed_blob_upload_does_not_create_database_file(self):
        self.signin(True);self.blobs.put.side_effect=RuntimeError('no Blob')
        response=self.client.post('/api/admin/files',files={'file':('test.xlsx',workbook([['NIC'],[NIC]]))})
        self.assertEqual(response.status_code,503);self.store.create_file.assert_not_called()

    def test_failed_database_insert_cleans_only_new_upload(self):
        import psycopg
        self.signin(True);self.store.create_file.side_effect=psycopg.OperationalError('secret database URL')
        response=self.client.post('/api/admin/files',files={'file':('test.xlsx',workbook([['NIC'],[NIC]]))})
        self.assertEqual(response.status_code,503);self.assertNotIn('secret database URL',response.text)
        self.blobs.delete.assert_called_once_with('test')

    def test_excel_download_reads_updated_blob_with_original_filename(self):
        self.signin(True);data=workbook([['NIC'],[NIC]])
        self.store.metadata.return_value={'has_title_row':True,'name':'Class results.xlsm','source_url':'https://test/private','source_path':'private'}
        self.blobs.get.return_value=data
        response=self.client.get(f'/api/admin/files/{self.file_id}/excel')
        self.assertEqual(response.status_code,200,response.text);self.assertEqual(response.content,data)
        self.assertIn('Class%20results.xlsm',response.headers['content-disposition'])
        self.assertIn('macroEnabled',response.headers['content-type'])
        self.blobs.get.assert_called_once_with('https://test/private')

    def test_partial_download_survives_blob_sync_failure_and_retains_format(self):
        self.signin()
        book=Workbook();book.active.append(['Class list']);book.active.append([NIC])
        book.active.column_dimensions['B'].width=43;book.create_sheet('Notes')['A1']='Keep me'
        template=io.BytesIO();book.save(template);book.close()
        self.blobs.get.return_value=template.getvalue()
        self.store.metadata.return_value={'has_title_row':True,'name':'Class.xlsx','source_url':'https://test/private','source_path':'private'}
        self.store.snapshot.return_value=({},[{'NIC':NIC,'Student Name':'Saved Student','ICT Grade':'A'}])
        with patch.object(server,'try_snapshot',return_value=False):
            response=self.client.get(f'/api/files/{self.file_id}/excel')
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers['x-excel-synced'],'false')
        result=load_workbook(io.BytesIO(response.content));self.addCleanup(result.close)
        self.assertEqual(result.active['B2'].value,'Saved Student');self.assertEqual(result.active['G2'].value,'A')
        self.assertIsNone(result.active['C2'].value);self.assertEqual(result.active.column_dimensions['B'].width,43)
        self.assertEqual(result['Notes']['A1'].value,'Keep me')

    def test_user_can_download_partial_excel_without_admin_access(self):
        self.signin();data=workbook([['NIC'],[NIC,'Saved Student']])
        self.store.metadata.return_value={'has_title_row':True,'name':'partial.xlsx','source_url':'https://test/private','source_path':'private'}
        self.blobs.get.return_value=data
        response=self.client.get(f'/api/files/{self.file_id}/excel')
        self.assertEqual(response.status_code,200,response.text);self.assertEqual(response.content,data)
        self.assertIn('partial.xlsx',response.headers['content-disposition'])

    def test_missing_blob_rebuilds_saved_rows(self):
        self.signin()
        file={'has_title_row':True,'name':'partial.xlsx','source_url':'https://test/private'}
        self.store.metadata.return_value=file
        self.store.snapshot.return_value=(file,[{'NIC':NIC}])
        self.blobs.get.side_effect=RuntimeError('offline')
        response=self.client.get(f'/api/files/{self.file_id}/excel')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers['X-Reconstructed'],'true')
        self.assertEqual(core.import_nics(response.content),[NIC])

    def test_download_still_reports_a_missing_blob(self):
        self.signin();self.store.metadata.return_value={'has_title_row':True,'name':'partial.xlsx','source_url':'https://test/private'}
        self.blobs.get.side_effect=RuntimeError('offline')
        self.assertEqual(self.client.get(f'/api/files/{self.file_id}/excel').status_code,503)

    def test_users_can_browse_completed_files(self):
        self.signin();response=self.client.get('/api/files?completed=true')
        self.assertEqual(response.status_code,200);self.store.list_files.assert_called_with(admin=False,completed=True)

    def test_users_can_read_saved_and_completed_rows_with_exact_pagination(self):
        self.signin();self.store.rows.return_value=[self.item]*51
        response=self.client.get(f'/api/files/{self.file_id}/rows?view=complete')
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(len(response.json()['rows']),50);self.assertTrue(response.json()['has_more'])
        self.store.rows.assert_called_with(self.file_id,0,51,view='complete',search='')
        self.store.rows.return_value=[self.item]
        response=self.client.get(f'/api/files/{self.file_id}/rows?offset=50&view=saved')
        self.assertEqual(len(response.json()['rows']),1);self.assertFalse(response.json()['has_more'])
        self.store.rows.assert_called_with(self.file_id,50,51,view='saved',search='')

    def test_rows_reject_invalid_filters_and_offsets(self):
        self.signin()
        for query in ['view=other','offset=-1','offset=10001']:
            self.assertEqual(self.client.get(f'/api/files/{self.file_id}/rows?'+query).status_code,422)
        self.store.rows.assert_not_called()

    def test_new_shared_views_require_signin(self):
        for path in [f'/api/files/{self.file_id}/rows',f'/api/files/{self.file_id}/excel']:
            self.assertEqual(self.client.get(path).status_code,401)

    def test_official_helper_and_settings_removed(self):
        self.signin(True)
        self.assertEqual(self.client.get('/api/settings').status_code,404)
        self.assertEqual(self.client.put('/api/admin/settings',json={}).status_code,404)
        self.assertEqual(self.client.get('/api/helper-extension.zip').status_code,404)

    def test_claim_only_requires_worker(self):
        self.signin()
        self.store.claim.return_value=self.item
        response=self.client.post(f'/api/files/{self.file_id}/claim',json={'worker_id':str(self.worker)})
        self.assertEqual(response.status_code,200,response.text)
        self.assertNotIn('staff_name',self.store.claim.call_args.kwargs)

    def test_missing_workbook_download_returns_not_found(self):
        self.signin(True);self.store.metadata.side_effect=MissingFile()
        self.assertEqual(self.client.get(f'/api/admin/files/{self.file_id}/excel').status_code,404)
        self.blobs.get.assert_not_called()

    def test_separate_logins_have_separate_worker_owners(self):
        self.signin();self.client.post(f'/api/files/{self.file_id}/claim',json={'worker_id':str(self.worker)});first=self.store.claim.call_args.args[1]
        self.signin();self.client.post(f'/api/files/{self.file_id}/claim',json={'worker_id':str(self.worker)});second=self.store.claim.call_args.args[1]
        self.assertNotEqual(first,second)

    def test_busy_file_returns_conflict_and_stop_is_session_scoped(self):
        self.signin()
        self.store.claim.side_effect=RunBusy()
        url=f'/api/files/{self.file_id}'
        payload={'worker_id':str(self.worker)}
        response=self.client.post(url+'/claim',json=payload)
        self.assertEqual(response.status_code,409)
        self.assertEqual(response.json()['error_kind'],'run_busy')
        self.assertIn('already running',response.json()['detail'])
        self.store.stop_run.return_value=False
        self.assertEqual(self.client.post(url+'/stop',json=payload).json(),{'stopped':False})
        self.assertEqual(self.store.stop_run.call_args.args,self.store.claim.call_args.args)

    def test_lease_failure_does_not_consume_captcha(self):
        self.signin();self.store.lease.side_effect=LeaseLost()
        with patch.object(server,'fetch_official',AsyncMock()) as fetch:
            response=self.client.post(f'/api/files/{self.file_id}/lookup',json=self.assignment(captcha_token='human-token'))
        self.assertEqual(response.status_code,409);fetch.assert_not_awaited()

    def test_lookup_uses_assigned_nic_and_saves_only_result_data(self):
        self.signin();parsed=core.normalize_result(RESULT,NIC,'2025')
        with patch.object(server,'fetch_official',AsyncMock(return_value=parsed)) as fetch:
            response=self.client.post(f'/api/files/{self.file_id}/lookup',json=self.assignment(captcha_token='human-token',nic='912345678V'))
        self.assertEqual(response.status_code,200,response.text);fetch.assert_awaited_once_with(NIC,'human-token','2025')
        self.assertNotIn('human-token',str(self.store.finish.call_args))

    def test_lookup_starts_sync_for_a_linked_workbook_after_saving(self):
        self.signin()
        parsed = core.normalize_result(RESULT, NIC, '2025')

        def sync_saved_workbook(store, file_id):
            self.store.finish.assert_called_once()
            return True

        for connected in (False, True):
            self.info['onedrive_connected'] = connected
            self.store.finish.reset_mock()
            with self.subTest(connected=connected), \
                 patch.object(server, 'fetch_official', AsyncMock(return_value=parsed)), \
                 patch.object(server.onedrive, 'sync', side_effect=sync_saved_workbook) as sync:
                response = self.client.post(f'/api/files/{self.file_id}/lookup',
                                            json=self.assignment(captcha_token='human-token'))
            self.assertEqual(response.status_code, 200, response.text)
            if connected:
                sync.assert_called_once_with(self.store, self.file_id)
            else:
                sync.assert_not_called()

    def test_invalid_nic_saved_as_invalid_and_shown_specifically(self):
        self.signin();self.store.finish.return_value={**self.item,'status':'invalid'}
        with patch.object(server,'fetch_official',AsyncMock(side_effect=OfficialError('invalid','Invalid NIC.'))):
            response=self.client.post(f'/api/files/{self.file_id}/lookup',json=self.assignment(captcha_token='human-token'))
        self.assertEqual(response.status_code,200,response.text);self.assertEqual(response.json()['message'],'Invalid NIC.')
        self.assertTrue(self.store.finish.call_args.args[-1])

    def test_manual_lookup_preserves_row_on_transport_or_total_timeout(self):
        import asyncio
        self.signin()

        async def stalled(*args):
            await asyncio.sleep(30)

        for fetch in [AsyncMock(side_effect=official.OfficialTimeout()), stalled]:
            with self.subTest(fetch=fetch), patch.object(server, 'fetch_official', fetch), patch.object(server, 'MANUAL_LOOKUP_TIMEOUT_SECONDS', 0.02):
                response = self.client.post(f'/api/files/{self.file_id}/lookup', json=self.assignment(captcha_token='human-token'))
                self.assertEqual(response.status_code, 504)
                self.store.finish.assert_not_called()
                self.blobs.put.assert_not_called()

    def test_bad_captcha_keeps_assignment_and_does_not_write_result(self):
        self.signin()
        with patch.object(server,'fetch_official',AsyncMock(side_effect=OfficialError('captcha','Complete a fresh CAPTCHA.'))):
            response=self.client.post(f'/api/files/{self.file_id}/lookup',json=self.assignment(captcha_token='human-token'))
        self.assertEqual(response.status_code,422);self.store.finish.assert_not_called()

    def test_service_outage_not_mislabelled_invalid(self):
        self.signin()
        detail = 'DoE HTTP 503 Service Unavailable. The results service returned an unsuccessful HTTP response.'
        with patch.object(server,'fetch_official',AsyncMock(side_effect=OfficialError('unavailable',detail,503))):
            response=self.client.post(f'/api/files/{self.file_id}/lookup',json=self.assignment(captcha_token='human-token'))
        self.assertEqual(response.status_code,502);self.assertNotIn('Invalid NIC',response.text)
        self.assertFalse(self.store.finish.call_args.args[-1])
        self.assertEqual(response.json()['detail'], detail)
        self.assertEqual(self.store.finish.call_args.args[-2], detail)

    def test_manual_timeout_reports_upstream_status_without_saving_result(self):
        self.signin()
        detail = 'DoE HTTP 408 Request Timeout. Results service timed out.'
        with patch.object(server,'fetch_official',AsyncMock(side_effect=official.OfficialTimeout(detail,408))):
            response=self.client.post(f'/api/files/{self.file_id}/lookup',json=self.assignment(captcha_token='human-token'))
        self.assertEqual(response.status_code,504)
        self.assertEqual(response.json()['detail'],detail)
        self.store.finish.assert_not_called()

    def test_status_responses_uncached(self):
        self.signin();self.assertEqual(self.client.get('/api/files').headers['cache-control'],'no-store')

    def test_user_cookie_cannot_be_promoted_to_admin(self):
        self.signin();cookie=self.client.cookies.get('ict_session');encoded,signature=cookie.split('.')
        import base64,json
        data=json.loads(base64.urlsafe_b64decode(encoded+'='*(-len(encoded)%4)));data['role']='admin'
        altered=base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip('=')+'.'+signature
        self.client.cookies.clear();self.client.cookies.set('ict_session',altered)
        self.assertEqual(self.client.get('/api/files').status_code,401)

    def test_session_expiry_and_logout(self):
        self.client.cookies.set('ict_session',server.sign_session('admin',expiry=int(time.time())-5))
        self.assertEqual(self.client.get('/api/files').status_code,401)
        self.client.cookies.clear();self.signin();self.client.delete('/api/session')
        self.assertEqual(self.client.get('/api/files').status_code,401)


class BlobSdkTests(unittest.TestCase):
    def test_upload_and_download_are_private(self):
        from web.blobs import VercelBlobs
        import web.blobs as module
        with patch.dict(os.environ,{'BLOB_READ_WRITE_TOKEN':'test-token'}), patch.object(module,'put_blob') as put, patch.object(module,'get_blob') as get:
            put.return_value=type('Blob',(),{'url':'https://test/private','pathname':'private'})()
            get.return_value=type('Download',(),{'body':b'workbook'})()
            blobs=VercelBlobs();self.assertEqual(blobs.put('private',b'workbook')['pathname'],'private')
            self.assertEqual(put.call_args.kwargs['access'],'private')
            self.assertEqual(blobs.get('private'),b'workbook')
            get.assert_called_once_with('private',access='private')
            blobs.put('private',b'updated',overwrite=True)
            self.assertTrue(put.call_args.kwargs['allow_overwrite'])
            self.assertFalse(put.call_args.kwargs['add_random_suffix'])
            blobs.get('https://test.private.blob.vercel-storage.com/file.xlsx?version=1')
            get.assert_called_with('https://test.private.blob.vercel-storage.com/file.xlsx?version=1&cache=0',access='private')

    def test_delete_removes_only_one_files_objects_in_bounded_batches(self):
        from types import SimpleNamespace
        from web.blobs import VercelBlobs
        import web.blobs as module
        id=uuid4();prefix=f'results/{id}/';source=f'uploads/{id}/original.xlsx'
        snapshots=[SimpleNamespace(pathname=prefix+str(i)+'.xlsx') for i in range(1001)]
        def listing(*,prefix):
            if prefix.startswith('uploads/'):
                return iter([SimpleNamespace(pathname=source),SimpleNamespace(pathname='uploads/another-file/original.xlsx')])
            return iter(snapshots)
        with patch.dict(os.environ,{'BLOB_READ_WRITE_TOKEN':'test-token'}),patch.object(module,'query_blobs',side_effect=listing) as query,patch.object(module,'delete_blob') as delete:
            VercelBlobs().delete_file(id,[source,source,prefix+'0.xlsx'])
            self.assertEqual([call.kwargs['prefix'] for call in query.call_args_list],[f'uploads/{id}/',prefix])
            batches=[call.args[0] for call in delete.call_args_list]
            self.assertEqual([len(batch) for batch in batches],[1000,2])
            targets=[path for batch in batches for path in batch]
            self.assertEqual(len(targets),len(set(targets)));self.assertIn(source,targets)
            self.assertNotIn('uploads/another-file/original.xlsx',targets)

    def test_missing_token_blocks_blob_operations(self):
        from web.blobs import VercelBlobs
        with patch.dict(os.environ,{'BLOB_READ_WRITE_TOKEN':''}),self.assertRaises(StorageNotConfigured):VercelBlobs().put('test',b'data')


OfficialError=official.OfficialError
class OfficialTests(unittest.IsolatedAsyncioTestCase):
    async def request(self,status,payload):
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(status,json=payload)),trust_env=False)
        with patch.object(official.httpx,'AsyncClient',return_value=client):
            return await official.fetch_official(NIC,'human-token','2025')

    async def test_http_500_with_invalid_nic_payload(self):
        with self.assertRaises(OfficialError) as error:await self.request(500,{'errMsge':'Invalid NIC Number'})
        self.assertEqual(error.exception.kind,'invalid')

    async def test_ambiguous_errors_and_outages_are_not_terminal(self):
        for code,message in [(500,'Candidate details not found'),(200,'No results found for this NIC'),
                             (500,'No matching records found'),(429,'Invalid NIC'),(503,'Invalid NIC'),
                             (500,'Invalid result format'),(403,'Invalid NIC'),(200,'Invalid NIC service')]:
            with self.subTest(code=code,message=message),self.assertRaises(OfficialError) as error:
                await self.request(code,{'message':message})
            self.assertEqual(error.exception.kind,'unavailable')

    async def test_captcha_error_is_not_invalid_nic(self):
        with self.assertRaises(OfficialError) as error:await self.request(403,{'errMsge':'Invalid CAPTCHA token for NIC'})
        self.assertEqual(error.exception.kind,'captcha')

    async def test_generic_500_remains_service_error(self):
        with self.assertRaises(OfficialError) as error:await self.request(500,{'message':'Internal server error'})
        self.assertEqual(error.exception.kind,'unavailable')

    async def test_outage_mentions_results_not_misclassified(self):
        with self.assertRaises(OfficialError) as error:await self.request(503,{'message':'Result service temporarily unavailable; no records found'})
        self.assertEqual(error.exception.kind,'unavailable')

    async def test_gateway_timeout_is_retryable_even_with_generic_error_body(self):
        for status in (408, 504):
            with self.subTest(status=status), self.assertRaises(official.OfficialTimeout):
                await self.request(status, {'message': 'Gateway error'})

    async def test_good_json_result(self):
        self.assertEqual((await self.request(200,RESULT))['values']['ICT Grade'],'A')

    async def test_wrong_nic_result_rejected(self):
        with self.assertRaises(OfficialError):await self.request(200,{**RESULT,'nic':'912345678V'})


if __name__=='__main__':unittest.main(verbosity=2)
