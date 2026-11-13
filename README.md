# ictfromabc · A/L Results Desk

A FastAPI web app deployable to Vercel. Import NICs from Excel, complete a manual hCaptcha for each lookup, review progress, and export an organised ICT results sheet. The desktop application is retained as `checker.py`.

The official HTTP API was tested successfully on 13 November 2026 using a human-completed CAPTCHA from the official result page. It returned a structured student result without Selenium. That test confirms API retrieval; it does not guarantee that hCaptcha will accept every future deployment domain or that the service will remain unchanged.

## Deploy to Vercel

1. Import this GitHub repository into Vercel. Use the repository root as the Root Directory.
2. Select **FastAPI** if framework detection does not select it automatically. Leave Build Command and Output Directory at their framework defaults. `app.py` is the entrypoint; `vercel.json` configures a 60-second function limit.
3. Add a private **APP_PASSWORD** in the project's Environment Variables. Use a long password. Vercel deployments reject protected API requests until it is configured.
4. Deploy and sign in with that password. No database or browser automation service is required.
5. Upload a workbook and complete a manual CAPTCHA for the first student. If verification is rejected on your deployed domain, choose **Use official page** and install the included Chrome helper.

Dependencies are installed from `requirements.txt`. Web requests do not import Selenium, CustomTkinter or pandas.

### Environment variables

| Variable | Purpose |
| --- | --- |
| `APP_PASSWORD` | Required on Vercel. Protects the workspace APIs with an eight-hour signed session cookie. |
| `EXAM_YEAR` | Defaults to `2025`, the year offered by the official A/L service during testing. A different value only works if the official service supports and returns that year. |
| `HCAPTCHA_SITEKEY` | Optional override if the official results site changes its public key. Your own unrelated hCaptcha key cannot authorise the Department's API. |

No credentials belong in Git. `.env.example` contains placeholders only. For local development, set variables in your shell or use Uvicorn's optional environment-file support; `.env` files are ignored by Git.

## Local CMD setup — no virtual environment

```bat
py -m pip install -r requirements.txt
py -m uvicorn app:app --reload
```

Open `http://127.0.0.1:8000`. Local development works without a password unless `APP_PASSWORD` is set. Node is not required to run the application; `package.json` and `dev_server.py` also support development preview tooling.

## Workflow

- Upload an `.xlsx` or `.xlsm` workbook, up to 3 MB and 10,000 NIC entries. Only column A of the first worksheet is read. A `NIC` header is optional; blank rows are ignored.
- Store NICs with leading zeros as Excel text. Numbers already truncated by Excel cannot be reconstructed.
- Start checking and complete the CAPTCHA manually, then select **Fetch result**. The app processes one student per request and can advance to the next student automatically.
- Progress saves after every result in **IndexedDB in your current browser**. Reloading restores it; select Start/Continue to resume pending students. Clearing browser data removes these local records.
- **Download backup** saves a JSON snapshot. **Restore backup** resumes on another browser/device. Verification tokens and passwords are not included. There is no server-side or cross-device database synchronisation.
- Search or filter the result table, retry unfinished students, skip a student, or recheck a result. Completed lookups update matching duplicate NICs so they do not require repeated CAPTCHA completion.
- A response for a different NIC or exam year is rejected. Missing requested values remain blank and are flagged as incomplete.
- **Export Excel** always writes exactly these seven columns, in order:

| NIC | Student Name | District Rank | Island Rank | Z-Score | Subject Stream | ICT Grade |
| --- | --- | --- | --- | --- | --- | --- |

Exports include filters, a frozen header, and readable column widths. Status and diagnostic messages remain in the dashboard and backup, not the Excel columns.

## CAPTCHA and the Chrome helper

**Verify here** renders the public hCaptcha widget used by the official site. It is not an automated CAPTCHA solver. The widget rendered successfully in the local web preview; acceptance on the deployed Vercel domain still requires a manual test. Each token is used for one lookup and is never saved to browser storage or backups.

If verification cannot be completed on the app's domain:

1. Choose **About the Chrome helper** and download the ZIP from the signed-in web app.
2. Extract it. Open `chrome://extensions`, enable Developer mode, select **Load unpacked**, and choose the extracted `ict-results-helper` folder. The source is also in `extension/` in this repository.
3. Open the helper's toolbar popup and pair your exact `https://<project>.vercel.app` workspace origin. For local development, `http://localhost` and `http://127.0.0.1` are supported. Reload the workspace after installing or pairing.
4. Choose **Use official page**, then **Prepare official page**. The helper fills the current NIC on the official A/L form.
5. Complete that page's CAPTCHA yourself. **Do not press the official Submit button**, because it would consume the one-use token.
6. Return to the dashboard and select **Fetch verified result** promptly. If the token expires, prepare the official page again and complete a new CAPTCHA.

The helper only accepts requests from the single origin paired in its popup. It reads the manually generated token from the official form and relays it to your FastAPI backend for the normal official API request. It does not solve challenges, forge tokens, or alter CAPTCHA validation. Custom domains require adding the exact domain to the helper's dashboard content-script matches and popup validation before loading it.

## Validation

```bat
py -m unittest -v test_web
node --test test_frontend.cjs
```

The backend tests use temporary Excel files and mocked official responses; the frontend tests cover backup validation, duplicate updates and error recovery. Browser QA covered upload, search, skip/retry, saved-state restoration, CAPTCHA rendering and a downloaded Excel export. No real candidate result or verification token is committed to this repository. The unpacked Chrome helper is provided as a fallback; its full installed-extension workflow still needs validation on the user's deployed origin.

## Original desktop application

```bat
py -m pip install -r requirements-desktop.txt
py checker.py
py -m unittest -v test_checker
```

The desktop app keeps its original autosaving Excel workflow. The `Legacy` folder contains the original implementation.
