"""Vercel build step: install a pinned, checksum-verified Linux rclone binary."""
from __future__ import annotations
import hashlib
import io
import os
from pathlib import Path
import urllib.request
import zipfile

VERSION='1.76.0'
ARCHIVE=f'rclone-v{VERSION}-linux-amd64.zip'
SHA256='b00f00b3266c3764413afe599d3ec316f6f43b3e0ea8a0bc1d186d2133e46df7'
DEST=Path(__file__).resolve().parents[1]/'vendor'/'rclone'


def install(data: bytes, destination=DEST):
    if hashlib.sha256(data).hexdigest()!=SHA256:
        raise ValueError('rclone download checksum mismatch.')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        binary=archive.read(f'rclone-v{VERSION}-linux-amd64/rclone')
    destination.parent.mkdir(parents=True,exist_ok=True)
    destination.write_bytes(binary)
    destination.chmod(0o755)
    return destination


def main():
    sources=[f'https://github.com/rclone/rclone/releases/download/v{VERSION}/{ARCHIVE}',
             f'https://downloads.rclone.org/v{VERSION}/{ARCHIVE}']
    for source in sources:
        try:
            request=urllib.request.Request(source,headers={'User-Agent':'results-workbook-build'})
            with urllib.request.urlopen(request,timeout=90) as response:
                data=response.read(100*1024*1024+1)
            if len(data)>100*1024*1024:
                raise ValueError('rclone archive exceeds size limit.')
            install(data)
            print(f'Installed verified rclone {VERSION}.')
            return
        except Exception:
            continue
    raise SystemExit('Could not install the verified rclone release. Build stopped.')


if __name__=='__main__':main()
