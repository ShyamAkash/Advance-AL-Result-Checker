from __future__ import annotations
import os
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from vercel.blob.sync import put_blob, get_blob, delete_blob
from web.store import StorageNotConfigured

XLSM_TYPE = 'application/vnd.ms-excel.sheet.macroEnabled.12'
XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


class VercelBlobs:
    def ready(self):
        if not os.environ.get('BLOB_READ_WRITE_TOKEN'):
            raise StorageNotConfigured('Set BLOB_READ_WRITE_TOKEN.')

    def put(self, path, content, content_type=XLSX_TYPE, *, overwrite=False):
        self.ready()
        blob = put_blob(path, content, access='private', content_type=content_type, add_random_suffix=False,
                        allow_overwrite=overwrite, cache_control_max_age=60)
        return {'url': blob.url, 'pathname': blob.pathname}

    def get(self, path):
        self.ready()
        # The Python SDK accepts delivery URLs but has no use_cache option.
        # Vercel documents cache=0 as the consistent private-read equivalent.
        parts = urlsplit(path)
        if parts.scheme == 'https':
            query = [(k, v) for k, v in parse_qsl(parts.query) if k != 'cache']
            path = urlunsplit(parts._replace(query=urlencode(query+[('cache', '0')])))
        return get_blob(path, access='private').body

    def delete(self, path):
        self.ready()
        delete_blob(path)
