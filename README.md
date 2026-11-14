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
| `SUPERADMIN_PASSWORD` | A third, different password for `/superadmin`. Required for monitoring and OneDrive management. |
| `SESSION_SECRET` | Optional independent, long random session-signing secret. |
| `EXAM_YEAR` | Optional; defaults to `2025`, the official service's year during testing. |
| `HCAPTCHA_SITEKEY` | Optional override only if the official results page changes its public key. An unrelated hCaptcha key will not authorise the official API. |

The app creates its tables from `web/schema.sql` on the first database request. The database role needs permission to create those tables and indexes. No credentials are included in Git.

The required Neon and Blob credentials were not available in the implementation environment. PostgreSQL concurrency was tested against a real local PostgreSQL engine; cloud storage calls were tested with the official SDK mocked. Configure the values above and validate the first upload on your deployment.

## Roles

- **User password:** opens `/`. Users can continue incomplete/partial files, manually verify CAPTCHA, view saved and completed results, and download Excel files at any stage. They cannot upload files or change admin settings.
- **Admin password:** opens `/admin`. Admins can upload Excel files, view all files and results, download updated workbooks, delete files after confirmation, retry an Excel sync, and enable or disable the official-page section for everyone. Admin actions are enforced by the API, not only by hidden buttons.
- **Superadmin password:** opens `/superadmin`, manages Microsoft connections and workbook links, views live monitoring, and inherits admin file controls.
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
- **In progress** lists files that still need work. **Completed** lists fully processed files for all roles. Each file has **Data** and **Download Excel** actions; partial files also have **Continue**.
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
py -m unittest -v test_web test_superadmin
node --test test_frontend.cjs
```

For the PostgreSQL integration tests, set `TEST_DATABASE_URL` to a PostgreSQL test connection and run:

```bat
py -m unittest -v test_store test_superadmin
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

## Connect OneDrive for Business / SharePoint

1. Register a **Web** application in Microsoft Entra. Use organizational accounts (single tenant or organizations) and add the exact redirect URI `https://YOUR-DEPLOYMENT/api/superadmin/onedrive/callback`.
2. Add delegated Microsoft Graph permissions `Files.ReadWrite` and `User.Read`. MSAL also requests the standard sign-in and offline-access scopes. Grant tenant consent if your organization requires it. This is delegated access, not application-wide access.
3. Set `MS_CLIENT_ID`, `MS_CLIENT_SECRET` (the secret **value**), `MS_TENANT_ID` (`organizations` or your tenant ID), and `MS_REDIRECT_URI` in Vercel.
4. Generate an encryption key with `py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` after installing requirements. Set its output as `ONEDRIVE_TOKEN_KEY`. Keep it separately from the database and do not commit it. Replacing it requires reconnecting Microsoft accounts.
5. Sign in using the superadmin password, select **Connect Microsoft**, and complete Microsoft's sign-in and consent screen. Then select the connected account, paste an editable `.xlsx` OneDrive/SharePoint sharing link, choose the exam year, and add the workbook. The Microsoft account must have edit access. Adding the link redeems its sharing invitation for that account so subsequent writes can access it. Connecting does not expand access granted by the owner or tenant.

Use a dedicated account containing only the result workbooks. `Files.ReadWrite` is broader than the selected file: Microsoft's permission is not restricted to the workbook linked in this interface. The backend exposes no arbitrary Graph proxy to admins or users. MSAL handles authorization-code validation and PKCE. A short-lived, single-use encrypted OAuth flow is bound to the initiating superadmin session. Cached tokens are encrypted in Neon; refresh and token-cache rotation are serialized across server instances. Configure application/platform logging to avoid collecting OAuth callback query strings. Secrets and provider error bodies are never returned in dashboard responses.

Supported live workbooks are **OneDrive for Business and SharePoint `.xlsx` files**. Personal/consumer OneDrive is explicitly rejected: the supported Excel session workflow is organizational, and replacing whole personal-drive workbooks during coediting risks overwriting other edits. Personal OneDrive support is not included in this implementation. See Microsoft's [Excel API overview](https://learn.microsoft.com/en-us/graph/api/resources/excel?view=graph-rest-1.0) and [Excel range updates](https://learn.microsoft.com/en-us/graph/api/range-update?view=graph-rest-1.0).

A linked workbook is imported once, its title-row decision saved, and a private Blob copy retained for downloads and recovery. Each saved result is committed to Neon and the Blob copy, then pushed to the linked workbook using value-only B:G range updates. Existing formatting and other columns are preserved. Nonempty app results are authoritative for those result cells; blank app fields do not erase independently populated cells. This is outgoing synchronization after app saves, not a bidirectional subscription: later manual workbook edits are not imported automatically into the app.

Keep the NIC list and row layout fixed while users work. The app checks the NIC sequence on every pending sync and rechecks targeted NIC rows immediately before writing. Microsoft does not provide an atomic compare-and-write operation for a worksheet range; moving rows concurrently between that check and write can still race. For layout changes, stop work and import the revised workbook as a new file. Up to 20 separated changed-row groups (250 consecutive rows per request) are supported in one sync; contiguous result sheets are recommended. Writes for one file are serialized. A partially failed sync is safe to retry; already matching cells are skipped. **Sync** and Excel downloads retry pending writes. No polling path performs background cloud writes or requires a continuously running server.

Disconnect asks for confirmation, removes the app's encrypted credential cache and disables linked-file synchronization. It retains saved results and Blob downloads. It does not revoke Microsoft's consent; the account owner can additionally revoke the app in Microsoft's account/organization settings. Reconnecting the same account restores its existing workbook links; select **Sync** to publish pending results. Deleting a linked file after the usual confirmation removes only the app's database/Blob copy; it never deletes the original OneDrive workbook.

The schema migration in `web/schema.sql` creates the monitoring and Microsoft tables automatically. **No manual SQL is required.** Live Microsoft consent and workbook writes require your app registration and were not tested against a real account in the development environment. Automated tests use recorded-shape mocked Graph responses and an isolated real PostgreSQL database.


## Session privacy and upgrade fixes

The database schema initializes cleanly on an empty database and upgrades existing deployments automatically; no manual SQL is needed. Personal API keys are kept only in the encrypted server-side record for the active login session. They are not saved or restored through browser storage. Older browser-stored keys are removed when the updated page loads or the session changes. Signing out deletes that session's encrypted key; expired/revoked keys are also cleaned up on subsequent session activity. Enter a key again after signing in with a new session.

Superadmin permission switches use the settings returned by the server after saving. They are temporarily disabled while a save is pending, stale polls cannot overwrite a newer save, and the overview refreshes their state. These changes do not modify the provider's solving or request logic.
