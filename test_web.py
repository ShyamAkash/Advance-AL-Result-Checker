import io
import os
import time
import unittest
import zipfile
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

import app as server
from web import core

NIC = '200012345678'
RESULT = {'examination':'G.C.E. A/L','year':'2025','name':'Example Student','nic':NIC,
          'districtRank':'15','islandRank':'120','zScore':'2.3456','stream':'Physical Science',
          'subjectResults':[{'subjectName':core.SUBJECT,'subjectResult':'A'}], 'studentInfo':[]}


def workbook(rows):
    book=Workbook()
    for row in rows: book.active.append(row)
    output=io.BytesIO();book.save(output);book.close();return output.getvalue()


class CoreTests(unittest.TestCase):
    def test_headerless_numeric_and_old_nics(self):
        self.assertEqual(core.import_nics(workbook([[200012345678],['912345678v']])),[NIC,'912345678V'])

    def test_optional_header_blanks_leading_zeros_and_extra_columns(self):
        self.assertEqual(core.import_nics(workbook([['NIC','Ignored'],['001234567890','Ignore'],[None,'Ignore'],[' 912-345678v ']])),['001234567890','912345678V'])

    def test_empty_rejected(self):
        with self.assertRaises(ValueError):core.import_nics(workbook([['NIC']]))

    def test_corrupt_rejected(self):
        with self.assertRaises(ValueError):core.import_nics(b'not an excel workbook')

    def test_upload_size_limit(self):
        with patch.object(core,'MAX_UPLOAD_BYTES',10),self.assertRaises(ValueError):core.import_nics(b'x'*11)

    def test_row_limit(self):
        with patch.object(core,'MAX_ROWS',2),self.assertRaises(ValueError):core.import_nics(workbook([[NIC],[NIC],[NIC]]))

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


class ApiTests(unittest.TestCase):
    def setUp(self):
        env=patch.dict(os.environ,{'APP_PASSWORD':'','VERCEL':''});env.start();self.addCleanup(env.stop)
        self.client=TestClient(server.app)
        self.addCleanup(self.client.close)

    def payload(self,**changes):return {'nic':NIC,'year':'2025','captcha_token':'human-test-token',**changes}

    def test_home_and_assets(self):
        self.assertEqual(self.client.get('/').status_code,200)
        for path in ['app.js','style.css','favicon.svg']:self.assertEqual(self.client.get('/static/'+path).status_code,200)

    def test_config_does_not_expose_password(self):
        with patch.dict(os.environ,{'APP_PASSWORD':'private-test-password'}):
            response=self.client.get('/api/config')
            self.assertNotIn('private-test-password',response.text)
            self.assertFalse(response.json()['signed_in'])

    def test_lookup_calls_official_once(self):
        fetch=AsyncMock(return_value=RESULT)
        with patch.object(server,'fetch_official',fetch):response=self.client.post('/api/lookup',json=self.payload())
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['values']['ICT Grade'],'A')
        fetch.assert_awaited_once_with(NIC,'human-test-token')
        self.assertEqual(response.headers['cache-control'],'no-store')

    def test_lookup_normalizes_nic(self):
        with patch.object(server,'fetch_official',AsyncMock(return_value=RESULT)):
            self.assertEqual(self.client.post('/api/lookup',json=self.payload(nic='2000-12345678')).status_code,200)

    def test_invalid_nic_never_calls_service(self):
        with patch.object(server,'fetch_official',AsyncMock()) as fetch:
            self.assertEqual(self.client.post('/api/lookup',json=self.payload(nic='invalid')).status_code,400)
            fetch.assert_not_awaited()

    def test_missing_captcha_rejected(self):
        self.assertEqual(self.client.post('/api/lookup',json=self.payload(captcha_token='')).status_code,422)

    def test_upstream_timeout(self):
        with patch.object(server,'fetch_official',AsyncMock(side_effect=httpx.ReadTimeout('timeout'))):
            self.assertEqual(self.client.post('/api/lookup',json=self.payload()).status_code,504)

    def test_captcha_http_error_does_not_leak_token(self):
        request=httpx.Request('GET','https://result.doenets.lk/?token=human-test-token')
        error=httpx.HTTPStatusError('bad',request=request,response=httpx.Response(403,request=request))
        with patch.object(server,'fetch_official',AsyncMock(side_effect=error)):
            response=self.client.post('/api/lookup',json=self.payload())
        self.assertEqual(response.status_code,422)
        self.assertNotIn('human-test-token',response.text)

    def test_mismatched_year_returns_no_result(self):
        with patch.object(server,'fetch_official',AsyncMock(return_value=RESULT)):
            response=self.client.post('/api/lookup',json=self.payload(year='2024'))
        self.assertEqual(response.status_code,422)
        self.assertNotIn('Example Student',response.text)

    def test_import_file(self):
        response=self.client.post('/api/import',files={'file':('nics.xlsx',workbook([['NIC'],[NIC],['bad']]))})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['rows'],[{'nic':NIC,'valid':True},{'nic':'BAD','valid':False}])

    def test_import_unsupported_file(self):
        self.assertEqual(self.client.post('/api/import',files={'file':('file.xls',b'bad')}).status_code,400)

    def test_export_download(self):
        response=self.client.post('/api/export',json={'rows':[{'NIC':NIC}],'year':'2025'})
        self.assertEqual(response.status_code,200)
        self.assertIn('ICT_Results_2025.xlsx',response.headers['content-disposition'])
        book=load_workbook(io.BytesIO(response.content));self.addCleanup(book.close)
        self.assertEqual(book.active['A2'].value,NIC)

    def test_extension_zip_contents(self):
        response=self.client.get('/api/helper-extension.zip')
        self.assertEqual(response.status_code,200)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertIn('ict-results-helper/manifest.json',archive.namelist())
            self.assertIn('ict-results-helper/official.js',archive.namelist())

    def test_password_gate_login_logout(self):
        with patch.dict(os.environ,{'APP_PASSWORD':'private-test-password'}):
            self.assertEqual(self.client.post('/api/export',json={'rows':[]}).status_code,401)
            self.assertEqual(self.client.post('/api/session',json={'password':'wrong'}).status_code,401)
            self.assertEqual(self.client.post('/api/session',json={'password':'private-test-password'}).status_code,200)
            self.assertEqual(self.client.post('/api/export',json={'rows':[]}).status_code,200)
            self.client.delete('/api/session')
            self.assertEqual(self.client.post('/api/export',json={'rows':[]}).status_code,401)

    def test_expired_or_tampered_cookie(self):
        with patch.dict(os.environ,{'APP_PASSWORD':'private-test-password'}):
            for value in [server.session_token(int(time.time())-10),'9999999999.tampered']:
                self.client.cookies.clear();self.client.cookies.set('ict_session',value)
                self.assertEqual(self.client.post('/api/export',json={'rows':[]}).status_code,401)

    def test_deployment_requires_password_configuration(self):
        with patch.dict(os.environ,{'VERCEL':'1','APP_PASSWORD':''}):
            self.assertFalse(self.client.get('/api/config').json()['configured'])
            self.assertEqual(self.client.post('/api/export',json={'rows':[]}).status_code,503)

    def test_no_arbitrary_upstream_url(self):
        with patch.object(server,'fetch_official',AsyncMock(return_value=RESULT)) as fetch:
            response=self.client.post('/api/lookup',json={**self.payload(),'url':'https://example.com'})
        self.assertEqual(response.status_code,200)
        fetch.assert_awaited_once_with(NIC,'human-test-token')


if __name__=='__main__':unittest.main(verbosity=2)
