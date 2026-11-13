# Advance AL Result Checker — ICT

Windows desktop application for checking Sri Lankan G.C.E. A/L ICT results from NIC numbers. The subject is fixed to **INFORMATION & COMMUNICATION TECHNOLOGY**. CAPTCHA completion remains manual in Chrome.

## Install and run

Install Python 3.10 or newer with Tkinter, plus Google Chrome. In CMD, open the project folder and run:

```bat
py -m pip install -r requirements.txt
py checker.py
```

No virtual environment is required.

## Input

Use an `.xlsx` or `.xlsm` workbook. Put NIC numbers in column A of its first worksheet, starting at A1, or include an optional `NIC` header. Other columns are ignored. Blank rows are ignored; invalid NICs are skipped and logged. Store NICs with leading zeros as Excel text so Excel does not discard those zeros.

Select the exam year and CAPTCHA timeout, then start. Complete and submit each CAPTCHA in Chrome. Skip Current skips one NIC; Stop ends the run safely.

## Output and autosave

One `results_<timestamp>.xlsx` file is created beside the input workbook. It is updated after each processed NIC and always contains exactly:

| NIC | Student Name | District Rank | Island Rank | Z-Score | Subject Stream | ICT Grade |
| --- | --- | --- | --- | --- | --- | --- |

The input file is not overwritten. Results include filters, a frozen header, and readable column widths. Missing fields stay blank and are reported in the run log. An unreadable student name or missing ICT grade is counted as an incomplete result, rather than a successful result.

Saved results remain available if Chrome closes or the job stops. The app waits for the worker to finish before closing. Saves replace the prior workbook only after a new workbook is fully written. If Excel locks the output file, close that file; the app reports the save error and preserves the previous saved copy.

Automatic resume and retry are not implemented: keep the saved results when restarting a job. Opening a saved results workbook as new input processes its NICs again.

## Tests

```bat
py -m unittest -v test_checker
```

Tests use temporary Excel files and mocked browser interactions. They cover input handling, grade parsing, incomplete results, autosave, save failures, browser failures, and app shutdown. They do not submit CAPTCHAs or access real candidate results.

Run `checker.py` from the project root. The `Legacy` folder contains the original implementation.
