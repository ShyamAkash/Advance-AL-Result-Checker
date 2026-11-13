from __future__ import annotations
import os
from vercel.blob.sync import put_blob, get_blob, delete_blob
from web.store import StorageNotConfigured

XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


class VercelBlobs:
    def ready(self):
        if not os.environ.get('BLOB_READ_WRITE_TOKEN'):
            raise StorageNotConfigured('Set BLOB_READ_WRITE_TOKEN.')

    def put(self, path, content, content_type=XLSX_TYPE):
        self.ready()
        blob = put_blob(path, content, access='private', content_type=content_type, add_random_suffix=False)
        return {'url': blob.url, 'pathname': blob.pathname}

    def get(self, path):
        self.ready()
        return get_blob(path, access='private').body

    def delete(self, path):
        self.ready()
        delete_blob(path)
