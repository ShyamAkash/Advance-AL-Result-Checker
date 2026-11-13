# Results

A minimal FastAPI app for shared Sri Lankan A/L ICT result checking. Admins upload files; users complete unfinished files. The interface follows Quiz Helper’s dark palette: charcoal surfaces, muted grey borders, white text and orange-red rounded buttons.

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

- **User password:** opens `/`. Users can continue incomplete/partial files, manually verify CAPTCHA, view saved and completed results, and download Excel files at any stage. They cannot upload files or change admin settings.
- **Admin password:** opens `/admin`. Admins can upload Excel files, view all files and results, download updated workbooks, delete files after confirmation, retry an Excel sync, and enable or disable the official-page section for everyone. Admin actions are enforced by the API, not only by hidden buttons.
- The passwords must differ. Every login has its own signed session; every open tab also has its own worker ID. Older browser-only workspaces are no longer the source of shared progress.

## Input and migration

Admins upload `.xlsx` or `.xlsm` files, up to 3 MB and 10,000 nonblank NIC rows. NICs come from column A of the first worksheet. Each upload is checked separately: if A1 normalizes to a valid NIC (12 digits, or 9 digits followed by V/X), row 1 is included as data; otherwise row 1 is treated as a title/header and NICs start at A2. This decision is saved as `result_files.has_title_row` and reused for every workbook update and download. Blank NIC rows are ignored for assignments and retained in the workbook. Result cells B:G in NIC rows must be unmerged. Store NICs with leading zeros as Excel text.

Existing files already in the database are automatically marked `has_title_row = true` when the new column is added on the first database request after redeployment. The migration is idempotent: later restarts keep the saved flags on new headerless uploads. **No manual SQL queries are required.**

An existing completed or partially completed workbook can also be uploaded to carry previous work into Neon. In a titled workbook, the result headers B:G must match the names below (A1 may retain the original title). A headerless workbook reads the same seven columns from row 1:

| NIC | Student Name | District Rank | Island Rank | Z-Score | Subject Stream | ICT Grade |
| --- | --- | --- | --- | --- | --- | --- |

For a NIC-only workbook, the result fields start blank. The subject is always `INFORMATION & COMMUNICATION TECHNOLOGY` and cannot be edited.

## Shared assignments and progress

- Files and results are stored in PostgreSQL. Progress refreshes from the server every two seconds while the page is visible.
- A transaction claims one NIC with `FOR UPDATE SKIP LOCKED`. Only one worker can hold an unexpired assignment for that NIC within the file.
- Duplicate NIC rows share one work item. Workbook updates preserve the original row positions and duplicate rows; file progress counts distinct NICs.
- Claims last five minutes and renew every thirty seconds while the client is available. Disconnects eventually free the claim. Expired or replaced lease tokens cannot save results, even if the old client submits late.
- Skipping releases the assignment and defers it for thirty seconds. Partial results and service errors are deferred for two minutes before retrying. If all remaining NICs are leased or deferred, the page shows `No available NICs.`
- A partial response merges nonempty fields with previously saved fields; it does not erase values already collected. All six requested result fields must be present for a complete record.
- Invalid NICs are terminal and remain labelled `Invalid NIC`. File progress counts completed and invalid records as processed. Admins can inspect the invalid rows and upload corrected source data if needed.
- **In progress** lists files that still need work. **Completed** lists fully processed files for both roles. Each file has **Data** and **Download Excel** actions; partial files also have **Continue**.
- Admin file lists include **Delete** in both tabs. It asks for confirmation naming the file and explaining that deletion is permanent. Cancel sends no deletion request. Confirm removes the uploaded workbook, older stored snapshots for that file, and its database results, row mappings and assignments. Users cannot delete files.
- If Blob cleanup fails, the API reports an error and keeps the database record so an admin can retry deletion. A per-file lock prevents concurrent saves from recreating deleted workbooks. Workers viewing a deleted file return to the file list on refresh.
- **Data** opens a results view without claiming a NIC. Use **Filled**, **Completed** or **All NICs** to filter the table, with pagination for larger files.
- The CAPTCHA page shows **Current data** below the controls: live completed/partial/invalid/remaining counts plus the file's saved rows. It refreshes every two seconds and immediately after a save. Downloads remain available before the file is complete.

## Database and Excel storage

The uploaded workbook is saved in private Vercel Blob storage. Results are committed to Neon first, then written back to **the same uploaded Blob pathname**. There is no separate regenerated result workbook. Existing deployments switch back to the uploaded workbook on the next save, Sync or Excel download.

Only result values in B:G of the first worksheet are replaced. NIC cells, existing title/header labels, blank rows, duplicate rows and other worksheets remain in place. For files marked as having a title/header, empty, unmerged header cells are filled with the seven output column names. Headerless files keep the first student in row 1; no title row is inserted, and results are written into B1:G1 for that student. The implementation patches the worksheet XML inside the Excel ZIP instead of recreating the workbook, preserving styles, widths, heights, number formats, drawings, macros and other workbook parts. `.xlsm` files retain their extension and macro content. Values from the results service are written as literal text.

A PostgreSQL per-file row lock serializes Blob updates and their revision bookkeeping so concurrent saves cannot overwrite newer results. The lock covers only saving, never manual CAPTCHA completion. Private Blob reads use Vercel's documented `cache=0` option to read the latest overwrite rather than a stale CDN copy.

A Blob failure does not roll back a saved database result. Admins see `Excel pending` and can select **Sync**. Excel downloads first attempt to sync the stored workbook and retain its uploaded filename and formatting. If the Blob write fails but the workbook can still be read, the download patches that workbook with the latest consistent database results in memory and returns it with `X-Excel-Synced: false`. The stored Blob remains pending for a later retry. If the workbook cannot be read, the app reports that error. All completed data stays in Neon.

## Manual CAPTCHA

The app makes one normal HTTP request to the official results API for each human-completed CAPTCHA. It does not automate CAPTCHA solving. The official HTTP flow was verified with a manually completed challenge during earlier implementation.

Use **CAPTCHA** to verify inside the app. **Official page** and the Chrome-helper section are hidden by default. An admin can enable **Official page** with the checkbox at the top of `/admin`. This setting is saved in PostgreSQL, applies to all users, and updates on the next refresh; disabling it switches open helper panels back to CAPTCHA. The helper download is also disabled while the setting is off.

When the option is enabled, the official-page flow is:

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

The integration suite creates and removes an isolated schema. It tests simultaneous claims, duplicate NICs, repeated requests, lease expiry, stale writers, heartbeats, partial merges, terminal invalid records, shared completion status, and serialized overwrites of the uploaded workbook, preservation of formatting and other Excel ZIP parts, recovery after Blob failure, saved/completed row filters, completed-file browsing, persistence of the admin setting, per-file title detection, first-row results in headerless workbooks, upgrades from the previous database schema, cascading deletion, cleanup failure recovery, and deletion racing a workbook save. Frontend tests cover confirmation, cancellation and role restrictions. It never uses the app's `DATABASE_URL` as a test fallback.

The old desktop app remains available separately:

```bat
py -m pip install -r requirements-desktop.txt
py checker.py
```
