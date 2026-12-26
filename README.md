# Results

A minimal FastAPI app for shared Sri Lankan A/L ICT result checking. Admins upload files; users complete unfinished files.

## setup

Set these environment variables, then deploy or redeploy:

| Variable | Required value |
| --- | --- |
| `APP_PASSWORD` | The password for users who check results. |
| `ADMIN_PASSWORD` | A different password for admins. Enter it in the same login form to open `/admin`. |
| `DATABASE_URL` | A Neon PostgreSQL pooled connection string, normally with `-pooler` in the hostname and `sslmode=require`. |
| `BLOB_READ_WRITE_TOKEN` | A token for a **private Vercel Blob store** linked to the project. |
| `SUPERADMIN_PASSWORD` | A third, different password for `/superadmin`. Required for monitoring and OneDrive management. |
| `ONEDRIVE_TOKEN_KEY` | Required only for OneDrive. A Fernet key encrypting connection credentials in Neon. |
| `SESSION_SECRET` | Optional independent, long random session-signing secret. |
| `EXAM_YEAR` | Defaults to `2026` for new files. Each file keeps its selected year. Lookups accept only results matching that year. |
| `HCAPTCHA_SITEKEY` | Optional override only if the official results page changes its public key. An unrelated hCaptcha key will not authorise the official API. |

The app creates its tables from `web/schema.sql` on the first database request. The database role needs permission to create those tables and indexes. No credentials are included in Git.

The required Neon and Blob credentials were not available in the implementation environment. PostgreSQL concurrency was tested against a real local PostgreSQL engine; cloud storage calls were tested with the official SDK mocked. Configure the values above and validate the first upload on your deployment.

## Roles

- **User password:** opens `/`. Users can continue incomplete/partial files, manually verify CAPTCHA, view saved and completed results, and download Excel files at any stage. They cannot upload files or change admin settings.
- **Admin password:** opens `/admin`. Admins can upload CSV or Excel files, view all files and results, download updated workbooks, delete files after confirmation, and retry an Excel sync. Admin actions are enforced by the API, not only by hidden buttons.
- **Superadmin password:** opens `/superadmin`, manages Microsoft connections and workbook links, views live monitoring, and inherits admin file controls.
- The passwords must differ. Every login has its own signed session; every open tab also has its own worker ID. Older browser-only workspaces are no longer the source of shared progress.

## Input and migration

For a roster CSV, keep the header row. The importer reads only `id_number` and `district`, even if the columns move. It ignores the internal `id`, names, contact details and all other fields. Student names come from exam results and appear in title case in column B. The supplied district goes in column L, including on invalid ID rows. If the district is blank, the result can supply it.

Simple UTF-8 CSV lists also work with a NIC in column A and an optional district in column B. An ID or NIC heading is optional. Keep leading zeros and preserve the full NIC as text. If NIC cells contain scientific notation text, the upload preview warns with the affected row locations and the upload is blocked before any file or student records are saved. Re-export the full IDs from the original source. A numeric Excel cell that still contains the full integer is accepted even if it displays in scientific notation. Blank IDs are skipped. Repeated NICs use the first nonblank district. The limits are 3 MB and 10,000 student rows.

CSV uploads produce only an .xlsx workbook using the 2026 template. Results are grouped by stream in CSV order on Maths (including NON), Commerce, Arts, ET and BST. TOP RANK and SETTINGS are preserved. Invalid IDs appear below the Maths results in light red rows with the ID in column C and `Invalid ID` in column N. Pending IDs and results with unrecognized streams stay in Data under All NICs until a supported stream is available. The database retains the list. Blob stores the generated workbook. No schema change is required.

For the 2026 template, enter NICs in column C from row 2 on Maths, Commerce, Arts, ET or BST. Row 1 contains the titles. The app fills empty name, index, ICT, subject, grade, rank, district and Z-score cells. It preserves the Count and subject formulas, TOP RANK and SETTINGS. Invalid IDs are marked in N because M holds the Z-score. Empty formula rows are skipped.

For the previous six-column input layout, upload the student roster as an .xlsx or .xlsm workbook with the first six columns filled. On the first worksheet, A through F hold first name, last name, phone number, school, district and NIC. G through L hold index number, district rank, island rank, Z-Score, ICT grade and stream. The app keeps existing results and fills missing cells. A student with a missing, malformed or rejected NIC receives `Invalid ID` in M. Empty spacer rows stay blank. Store NICs with leading zeros as Excel text. The limits are 3 MB and 10,000 student rows.

Existing files already in the database are automatically marked `has_title_row = true` when the new column is added on the first database request after redeployment. The migration is idempotent: later restarts keep the saved flags on new headerless uploads. **No manual SQL queries are required.**

An existing completed or partially completed workbook can also be uploaded to carry previous work into Neon. In older files with NICs in column A, columns B:G are read in the fixed output order below, even if their headings are blank, use different capitalization/spacing, or have custom labels. A1 may retain a class title. A headerless workbook reads the same seven columns from row 1:

| NIC | Student Name | District Rank | Island Rank | Z-Score | Subject Stream | ICT Grade |
| --- | --- | --- | --- | --- | --- | --- |

Uploads immediately show counts of complete and partial records. Complete records are not offered for checking again; partial records retain every existing nonempty field. A fully processed upload opens in the Completed tab. For a NIC-only workbook, the result fields start blank. The subject is always `INFORMATION & COMMUNICATION TECHNOLOGY` and cannot be edited.

## Shared assignments and progress

- Files and results are stored in PostgreSQL. Progress refreshes from the server every two seconds while the page is visible.
- Each file allows one active tab. Concurrent files require distinct personal API keys saved to the respective sessions. A missing key or the configured common key makes a run exclusive, even if someone pastes the common key into the personal key field. Conflicts return HTTP 409 with `key_busy` or `run_busy`. Downloads remain available.
- Stop active work in all tabs of the same login before replacing or removing its key. Back, logout, file deletion and completion release reservations. Stop releases the reservation after the current batch finishes. Disconnected runs expire after five minutes without renewal.
- PostgreSQL migrates `result_active_run` on startup. The nullable `id` column and unique index preserve compatibility with the previous single-run version. After a rollback, that version can start a file once all newer reservations finish or expire. No manual migration is required.
- Within that run a transaction claims each NIC with `FOR UPDATE SKIP LOCKED`.
- Duplicate NIC rows share one work item. Workbook updates preserve the original row positions and duplicate rows; file progress counts distinct NICs.
- Claims last five minutes and renew every thirty seconds while the client is available. Disconnects eventually free the claim. Expired or replaced lease tokens cannot save results, even if the old client submits late.
- Skipping releases the assignment and defers it for thirty seconds. Partial results and service errors are deferred for two minutes before retrying. If all remaining NICs are leased or deferred, the page shows `No available NICs.`
- A partial response merges nonempty fields with previously saved fields; it does not erase values already collected. All six requested result fields must be present for a complete record.
- Invalid NICs are terminal and remain labelled `Invalid NIC`. File progress counts completed and invalid records as processed. Admins can inspect the invalid rows and upload corrected source data if needed.
- **In progress** lists files that still need work. **Completed** lists fully processed files for all roles. Each file has **Data** and **Download Excel** actions; partial files also have **Continue**.
- Confirming **Delete** moves the file into the superadmin recycle bin. Its records, mappings and staff history remain in Neon. Active assignments end immediately. Restore makes the file available again. There is no automatic permanent purge of database records.
- The Database page lists same-year duplicate NICs and the files containing them. Imports and work assignments reuse compatible completed results from active files in the same year. Existing values and roster districts are preserved. A reused copy records its source file ID. Reused copies do not become independent sources.
- The audit log records uploads, downloads, exports, staff assignments, deletions, restores, reuse and Blob expiry from deployment onward. A short session label and role identify the login. Shared passwords cannot verify the identity behind a staff name.
- ICT comparison groups by NIC over two or three consecutive exam years. F, S, C, B and A each advance one step. Net steps compare the first and last selected years. Missing grades and conflicting grades are flagged separately. The comparison export includes all matching pages.
- **Data** opens a results view without claiming a NIC. Use **Filled**, **Completed** or **All NICs** to filter the table, with pagination for larger files.
- The CAPTCHA page shows **Current data** below the controls: live completed/partial/invalid/remaining counts plus the file's saved rows. It refreshes every two seconds and immediately after a save. Downloads remain available before the file is complete.

## Database and Excel storage

Production uploads use a private Vercel Blob for four hours. A delayed Vercel Queue message requests cleanup. A background sweep on the file list and overview also handles older uploads and retries, including files in the recycle bin. Previews never initiate Blob expiry. Older uploads become eligible based on their original creation time. Delivery or storage failures can delay removal.

Neon retains the file ID, filename, year, staff, original row order, per-file NICs and saved result data. After Blob expiry, downloads rebuild a standard .xlsx report, including the Unassigned sheet when needed. Custom layouts, unrelated columns, macros and embedded objects are not reconstructed. Keep independent originals when those matter. Expiry never removes OneDrive originals.

Until Blob expiry, the app updates the uploaded workbook in place.

In the student roster, the app preserves A through F and patches results in G through L and invalid ID notes in M. Older NIC-first files use B through G for results. NIC cells, existing title/header labels, blank rows, duplicate rows and other worksheets remain in place. For legacy files marked as having a title/header, empty, unmerged header cells are filled with the seven output column names. Headerless files keep the first student in row 1; no title row is inserted, and results are written into B1:G1 for that student. The implementation patches the worksheet XML inside the Excel ZIP instead of recreating the workbook, preserving styles, widths, heights, number formats, drawings, macros and other workbook parts. `.xlsm` files retain their extension and macro content. Values from the results service are written as literal text.

A PostgreSQL per-file row lock serializes Blob updates and their revision bookkeeping so concurrent saves cannot overwrite newer results. The lock covers only saving, never manual CAPTCHA completion. Private Blob reads use Vercel's documented `cache=0` option to read the latest overwrite rather than a stale CDN copy.

A Blob failure does not roll back a saved database result. Admins see `Excel pending` and can select **Sync**. Excel downloads first attempt to sync the stored workbook and retain its uploaded filename and formatting. If the Blob write fails but the workbook can still be read, the download patches that workbook with the latest consistent database results in memory and returns it with `X-Excel-Synced: false`. The stored Blob remains pending for a later retry. If the workbook cannot be read, the app reports that error. All completed data stays in Neon.

## Staff and results database

Continue prompts for a staff member name. Starting work requires a name, including batch starts. Opening Data or downloading a workbook does not. Names are self-reported. The database records each name once per file, ignoring case and extra spaces. New contributors keep earlier names intact. Admins can supply an optional name when uploading completed workbooks.

Superadmins can open **Database** at `/superadmin/data`. Expand **All files** to select workbooks or add staff to an existing file. Choose any combination of staff, year, stream, district, ICT grade, status, rank limits and search text. Apply updates the table and statistics. Click a column heading to sort. Refresh loads new results.

**Export Excel** uses all matching records across every page. To export whole files, reset the filters, select a staff member or several files, then apply. A staff match includes the entire file. Selecting files and a staff member together returns their intersection. Each file contributes one record per saved NIC. The same NIC in two files counts twice, while the distinct ID metric excludes invalid records and counts each ID once. ICT pass rate uses A, B, C and S over A, B, C, S and F. Invalid records are excluded from grade, rank and Z-score statistics.

The combined workbook retains the five stream sheets, TOP RANK and SETTINGS. Invalid IDs are highlighted on Maths. Records without a recognized stream appear on an extra Unassigned sheet when needed. File and staff details stay in the database. Uploading a completed template imports the results from each stream into PostgreSQL. Fully resolved files go directly to Completed. Partly filled files retain saved values.

Startup creates the staff table and indexes automatically. The old display preference is unused on existing databases. No manual SQL or new secrets are needed. Reload open tabs after deploying to use the updated start form.

## Manual CAPTCHA

Complete the CAPTCHA inside the app and select Fetch. Invalid IDs, CAPTCHA failures and service outages are reported separately.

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
py -m unittest -v test_web test_superadmin
node --test test_frontend.cjs
```

For the PostgreSQL integration tests, set `TEST_DATABASE_URL` to a PostgreSQL test connection and run:

```bat
py -m unittest -v test_store test_superadmin test_session_privacy test_rclone
```

The integration suite creates and removes an isolated schema. It tests simultaneous claims, duplicate NICs, repeated requests, lease expiry, stale writers, heartbeats, partial merges, terminal invalid records, shared completion status, and serialized overwrites of the uploaded workbook, preservation of formatting and other Excel ZIP parts, recovery after Blob failure, saved/completed row filters, completed-file browsing, persistence of the admin setting, per-file title detection, first-row results in headerless workbooks, upgrades from the previous database schema, cascading deletion, cleanup failure recovery, and deletion racing a workbook save. Frontend tests cover confirmation, cancellation and role restrictions. It never uses the app's `DATABASE_URL` as a test fallback.

The old desktop app remains available separately:

```bat
py -m pip install -r requirements-desktop.txt
py checker.py
```

## Superadmin and live monitoring

Set `SUPERADMIN_PASSWORD` to a third, different password and redeploy. Enter it in the normal password form to open `/superadmin`. Superadmin inherits the admin file controls and alone can view monitoring, connect/disconnect Microsoft accounts, and add OneDrive workbook links. Ordinary admin and user API calls to these routes return 403. If the third password is unset, existing user/admin access continues and superadmin is disabled. Password changes invalidate existing signed cookies, even when `SESSION_SECRET` is configured.

The overview refreshes every two seconds and displays active sessions, tabs, per-file session/tab counts, outstanding NIC leases, assigned NICs, progress, errors, Blob/OneDrive save status, Microsoft connections and the latest 200 sessions seen within 24 hours. Signing out revokes that session on the server and releases its assignments. Diagnostic session records are retained for seven days. A tab sends a heartbeat every 15 seconds; it is considered active for 75 seconds after the last heartbeat. A closed or disconnected browser may therefore remain visible briefly; outstanding editing leases can remain for up to five minutes. These are application sessions, not network connections or independently identified people: shared passwords cannot identify unique humans, and multiple logins by one person count separately. Anonymous visitors are not tracked. The dashboard uses hashed display labels, never session cookies, bearer tokens or refresh tokens.

Layouts adapt to phones: file cards, wrapping controls, stacked upload/link forms, touch-sized buttons, responsive monitoring cards, and horizontally scrollable results tables. Password fields use 16px text on phones to prevent automatic iOS zoom.

## OneDrive through rclone on Vercel

The current connector supports personal OneDrive, OneDrive for Business and SharePoint file storage through rclone's registered Microsoft application. You do not need your own Azure subscription, Entra tenant, client ID or client secret. The old Microsoft Excel cell API connection has been replaced for new connections; it is not used for personal drives.

### Deploy

`vercel.json` runs `python tools/install_rclone.py` during the build. This downloads rclone **1.76.0 for Linux AMD64**, verifies the pinned SHA-256 before extracting anything, and includes `vendor/rclone` in the function bundle. A bad or unavailable download stops the build. The binary is never fetched or installed during a user request. The build was exercised locally with the actual verified binary; Vercel production deployment still requires your project credentials/settings.

Keep the existing database and private Blob settings. Set `ONEDRIVE_TOKEN_KEY` once, using the output of:

```bat
py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Changing this key requires reconnecting accounts. The `MS_CLIENT_ID`, `MS_CLIENT_SECRET`, `MS_TENANT_ID` and `MS_REDIRECT_URI` settings are no longer needed for the rclone connection. Database upgrades run automatically; **no manual SQL is required**.

### Connect once as superadmin

1. Install [rclone](https://rclone.org/downloads/) on your computer (1.76.0 recommended) and make it available in CMD. No Python virtual environment is needed.
2. Open **Superadmin → OneDrive → Connect OneDrive**, download **setup**, and run `py connect_onedrive.py` in CMD. Complete Microsoft's normal sign-in/consent and choose your OneDrive when prompted.
3. Upload the resulting `onedrive-connection.json` in that same dialog. Only superadmin can connect/disconnect accounts or add workbook links. The uploaded file contains credentials: do not share or commit it, and delete the local export after connecting. Credentials are stored encrypted in Neon and never returned by the dashboard.
4. Select the connection, enter a relative workbook path such as `Classes/2026.xlsx` (or an accessible Microsoft sharing link), select the exam year, and add it. `.xlsx` and `.xlsm`, the existing 3 MB limit, first-sheet rule, stored title-row flag and partial/completed import recognition all apply.
5. Your computer may then be turned off. File transfers and credential refresh run inside Vercel requests.

Use a dedicated results account. rclone's Microsoft consent grants broader file access than the workbooks selected in this interface. The server exposes no generic rclone commands, local-file remote, RC server, arbitrary provider or alternate token URL. Connection imports are restricted to a single whitelisted OneDrive configuration. Child processes receive no database, app-password or other provider secrets.

The connected account needs edit access to the workbook. The app resolves sharing links through Microsoft Graph and transfers the workbook using its file ID.

### Saving and concurrency

Results commit to Neon and the app attempts to update the private Blob workbook. The server starts a OneDrive sync in the background after responding to a saved result, batch, or new workbook link. While a signed-in browser is open, progress polling retries pending connected files with a delay after errors. **Sync** retries immediately. The database serializes cloud publishers across tabs and Vercel instances. If a background attempt ends early, the file stays pending for the next retry.

Each transfer downloads the latest workbook, checks the stored NIC sequence and title-row layout, patches only the first worksheet's result values using the existing XML-preserving updater, and uploads the workbook in place. Formatting, other worksheets, drawings and macros are retained. Nonempty app fields are authoritative; blank app fields preserve existing remote values. Later manual remote edits are not automatically imported into Neon. Do not rearrange NICs or add/remove students while the file is being processed.

The app sends one Microsoft Graph content update by workbook ID with the downloaded eTag in `If-Match`. Conflicts leave the file pending. If another result commits during a transfer, the app records the revision it sent and keeps the newer revision pending. Cloud I/O does not hold the file's result-save row lock. Per-connection locks protect token refresh and rotation. Temporary rclone configs use mode 0600 and are removed after use.

If OneDrive locks a workbook, close it in Excel or Excel for web. Saved results stay queued, and the app retries at or after Microsoft's retry interval while a signed-in tab is open.

Existing Entra-linked accounts display **Reconnect required**. Import a new connection for the same verified drive to restore its existing file links and keep all saved results. Disconnect asks for confirmation, removes credentials, and preserves saved results/downloads. Deleting a linked file removes the app's database/Blob copy and does not delete the original OneDrive workbook.

### Verification limits

The actual pinned rclone executable and local transfers, malformed-config rejection, secret isolation, migration, partial/completed imports, revision races and conflict handling were tested. Microsoft account consent and live cloud reads/writes require your account and have not been exercised here; validate the first linked workbook after deployment before processing a full class.

## Session privacy and upgrade fixes

The database schema initializes cleanly on an empty database and upgrades existing deployments automatically; no manual SQL is needed. Personal API keys are kept only in the encrypted server-side record for the active login session. They are not saved or restored through browser storage. Older browser-stored keys are removed when the updated page loads or the session changes. Signing out deletes that session's encrypted key; expired/revoked keys are also cleaned up on subsequent session activity. Enter a key again after signing in with a new session.

Superadmin permission switches use the settings returned by the server after saving. They are temporarily disabled while a save is pending, stale polls cannot overwrite a newer save, and the overview refreshes their state. These changes do not modify the provider's solving or request logic.
