"""Run once on your computer: sign in through rclone and export a connection file.
No Azure registration is required. This script never uploads your credentials.
"""
from __future__ import annotations
import json
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    binary=shutil.which('rclone')
    if not binary:
        raise SystemExit('Install rclone from https://rclone.org/downloads/ and run this script again.')
    print('Sign in to Microsoft and choose your OneDrive when prompted.')
    print('For My files, choose OneDrive Personal or Business. For a SharePoint library, choose the site by name or URL.')
    with tempfile.TemporaryDirectory(prefix='results-onedrive-') as folder:
        config=Path(folder)/'rclone.conf'
        # Reconnect opens the interactive drive selector. Config create takes defaults.
        config.write_text('[results]\ntype = onedrive\n', encoding='utf-8')
        result=subprocess.run([binary,'config','reconnect','results:','--config',str(config)],check=False)
        if result.returncode:
            raise SystemExit('Connection cancelled or unavailable. No file exported.')
        result=subprocess.run([binary,'config','dump','--config',str(config)],capture_output=True,text=True,check=True)
        remote=json.loads(result.stdout).get('results')
        if not remote or remote.get('type')!='onedrive' or not remote.get('drive_id'):
            raise SystemExit('OneDrive setup was not completed. Run this script again.')
        allowed={'type','token','drive_id','drive_type','root_folder_id','region'}
        output=Path.cwd()/'onedrive-connection.json'
        if output.exists() and input('Replace existing onedrive-connection.json? [y/N] ').strip().lower()!='y':
            raise SystemExit('Export cancelled.')
        output.write_text(json.dumps({'remote':{k:v for k,v in remote.items() if k in allowed}},indent=2),encoding='utf-8')
        output.chmod(0o600)
    print('Upload onedrive-connection.json in the superadmin OneDrive connection form.')
    print('This file contains account credentials. Delete it after connecting; never share or commit it.')


if __name__=='__main__':main()
