# Results

A minimal FastAPI app for shared Sri Lankan A/L ICT result checking. Admins upload files; users complete unfinished files. The interface uses red, black and white.

## Vercel setup

Import this repository with the **FastAPI** framework and `app.py` entrypoint. Set these environment variables, then deploy or redeploy:

| Variable | Required value |
| --- | --- |
| `APP_PASSWORD` | The password for users who check results. |
| `ADMIN_PASSWORD` | A different password for admins. Enter it in the same login form to open `/admin`. |
| `DATABASE_URL` | A Neon PostgreSQL pooled connection string, normally with `-pooler` in the hostname and `sslmode=require`. |
| `BLOB_READ_WRITE_TOKEN` | A token for a **private Vercel Blob store** linked to the project. |
| `SESSION_SECRET` | Optional independent, long random session-signing secret. |
| `EXAM_YEAR` | Optional; defaults to `2025`, the official service's year during testing. |
| `HCAPTCHA_SITEKEY` | Optional override only if the official results page changes its public key. An unrelated hCaptcha key will not authorise the official API. |

The app creates its tables from `web/schema.sql` on the first database request. The database role needs permission to create those tables and indexes. No credentials are included in Git.

The required Neon and Blob credentials were not available in the implementation environment. PostgreSQL concurrency was tested against a real local PostgreSQL engine; cloud storage calls were tested with the official SDK mocked. Configure the values above and validate the first upload on your deployment.

## Roles

- **User password:** opens `/`. Users see only incomplete/partial files and can request a NIC, manually verify CAPTCHA and save the result. They cannot upload files, download originals, export files or access admin result tables.
- **Admin password:** opens `/admin`. Admins can upload Excel files, view all files and results, download originals and current result workbooks, and retry an Excel sync. Admin actions are enforced by the API, not only by hidden buttons.
- The passwords must differ. Every login has its own signed session; every open tab also has its own worker ID. Older browser-only workspaces are no longer the source of shared progress.

## Input and migration

Admins upload `.xlsx` or `.xlsm` files, up to 3 MB and 10,000 nonblank NIC rows. NICs come from column A of the first worksheet, with or without a NIC header. Blank rows are ignored. Store NICs with leading zeros as Excel text.

An existing completed or partially completed workbook can also be uploaded to carry previous work into Neon. Its header must contain these exact seven columns in order:

| NIC | Student Name | District Rank | Island Rank | Z-Score | Subject Stream | ICT Grade |
| --- | --- | --- | --- | --- | --- | --- |

For a NIC-only workbook, the result fields start blank. The subject is always `INFORMATION & COMMUNICATION TECHNOLOGY` and cannot be edited.

## Shared assignments and progress

- Files and results are stored in PostgreSQL. Progress refreshes from the server every two seconds while the page is visible.
- A transaction claims one NIC with `FOR UPDATE SKIP LOCKED`. Only one worker can hold an unexpired assignment for that NIC within the file.
- Duplicate NIC rows share one work item. Exports preserve the original row order and duplicate rows; file progress counts distinct NICs.
- Claims last five minutes and renew every thirty seconds while the client is available. Disconnects eventually free the claim. Expired or replaced lease tokens cannot save results, even if the old client submits late.
- Skipping releases the assignment and defers it for thirty seconds. Partial results and service errors are deferred for two minutes before retrying. If all remaining NICs are leased or deferred, the page shows `No available NICs.`
- A partial response merges nonempty fields with previously saved fields; it does not erase values already collected. All six requested result fields must be present for a complete record.
- Invalid NICs are terminal and remain labelled `Invalid NIC`. File progress counts completed and invalid records as processed. Admins can inspect the invalid rows and upload corrected source data if needed.
- Fully processed files disappear from the user file list but remain visible to admins.

## Database and Excel storage

The original uploaded workbook is saved unchanged in private Vercel Blob storage before its file record is committed. Results are committed to Neon before producing the Excel snapshot.

A current seven-column result workbook is saved to private Blob storage after each result. Immutable upload paths plus a monotonically increasing database pointer prevent an older concurrent upload from replacing a newer snapshot. The previous result snapshot is removed after the newer pointer commits; the original upload is retained.

A Blob failure does not roll back a saved database result. Admins see `Excel pending` and can select **Sync**. Excel downloads always generate a consistent workbook from database results, even if the stored Blob snapshot is behind. Exports have filters, a frozen header, and red/black/white formatting.

## Manual CAPTCHA

The app makes one normal HTTP request to the official results API for each human-completed CAPTCHA. It does not automate CAPTCHA solving. The official HTTP flow was verified with a manually completed challenge during earlier implementation.

Use **CAPTCHA** to verify inside the app. If verification is unavailable on the deployed domain, use **Official page** and the included Chrome helper:

1. Download the helper from **Helper**, extract it, and load the folder with **Load unpacked** at `chrome://extensions` in Developer mode.
2. Pair the exact workspace origin in the helper popup. Reload the workspace.
3. Select **Open official page**, complete its CAPTCHA manually, and leave the official Submit button untouched.
4. Return to the app and select **Fetch** before the token expires.

The helper accepts requests only from the paired origin. It does not store verification tokens. NIC-related error payloads are classified before HTTP error handling, including invalid-NIC responses returned with HTTP 500. CAPTCHA errors and real service outages remain separate errors.

## Local development — no virtual environment

```bat
py -m pip install -r requirements.txt
set APP_PASSWORD=your-user-password
set ADMIN_PASSWORD=your-different-admin-password
set DATABASE_URL=your-neon-connection-string
set BLOB_READ_WRITE_TOKEN=your-private-blob-token
py -m uvicorn app:app --reload
```

Open `http://127.0.0.1:8000`. A real database and private Blob store are required; the production app has no in-memory storage fallback.

## Tests

```bat
py -m unittest -v test_web
node --test test_frontend.cjs
```

For the PostgreSQL integration tests, set `TEST_DATABASE_URL` to a PostgreSQL test connection and run:

```bat
py -m unittest -v test_store
```

The integration suite creates and removes an isolated schema. It tests simultaneous claims, duplicate NICs, repeated requests, lease expiry, stale writers, heartbeats, partial merges, terminal invalid records, shared completion status, and concurrent Excel snapshot ordering. It never uses the app's `DATABASE_URL` as a test fallback.

The old desktop app remains available separately:

```bat
py -m pip install -r requirements-desktop.txt
py checker.py
```
