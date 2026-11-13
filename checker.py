from __future__ import annotations

import queue
import re
import threading
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd

try:
    import customtkinter as ctk
    from tkinter import filedialog, messagebox
except ImportError as exc:
    raise SystemExit(
        "CustomTkinter is required. Install dependencies with: "
        "pip install customtkinter selenium pandas openpyxl"
    ) from exc

from selenium import webdriver
from selenium.common.exceptions import (
    InvalidSessionIdException, NoSuchWindowException, TimeoutException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.select import Select
from selenium.webdriver.support.ui import WebDriverWait


RESULTS_PAGE_URL = "https://www.doenets.lk/examresults"
DEFAULT_EXAM_NAME = "G.C.E.(A/L) EXAMINATION"
ICT_SUBJECT_NAME = "INFORMATION & COMMUNICATION TECHNOLOGY"
OUTPUT_COLUMNS = [
    "NIC",
    "Student Name",
    "District Rank",
    "Island Rank",
    "Z-Score",
    "Subject Stream",
    "ICT Grade",
]
DEFAULT_TIMEOUT_SECONDS = 180
THEME_GREEN = "#1D6F5F"
THEME_SURFACE = "#F5F7F7"
THEME_CARD = "#FFFFFF"
THEME_TEXT = "#18332E"


class SkipCurrentRow(Exception):
    """Raised when the user chooses to skip the currently pending NIC."""


class StopRequested(Exception):
    """Raised when the user stops the worker."""


@dataclass(slots=True)
class ScrapeConfig:
    input_path: Path
    exam_year: str
    captcha_timeout: int


def normalize_spaces(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def normalize_subject_key(value: str) -> str:
    cleaned = normalize_spaces(value).upper().replace("&", " AND ")
    cleaned = re.sub(r"[^A-Z0-9]+", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def normalize_nic(value: object) -> str:
    if pd.isna(value):
        return ""

    if isinstance(value, float) and value.is_integer():
        return str(int(value))

    if isinstance(value, int):
        return str(value)

    cleaned = re.sub(r"[\s-]+", "", str(value or "")).upper()

    if re.fullmatch(r"\d+\.0+", cleaned):
        return cleaned.split(".", 1)[0]

    return cleaned


def is_valid_nic(nic: str) -> bool:
    return bool(re.fullmatch(r"(?:\d{9}[VX]|\d{12})", nic))


def normalize_lines(text: str) -> list[str]:
    return [normalize_spaces(line) for line in text.splitlines() if normalize_spaces(line)]


RESULT_LABELS = (
    "Examination", "Year", "Student Name", "Candidate Name", "Name",
    "Index Number", "NIC Number", "District Rank", "Island Rank",
    "Z-Score", "Z Score", "Subject Stream", "Stream", "School Name",
    "School", "District", "Medium",
)


def label_match(line: str, label: str):
    return re.match(rf"^{re.escape(label)}(?:$|\s*[:\-]\s*|\s+)", line, re.IGNORECASE)


def find_labeled_value(lines: list[str], *labels: str) -> str | None:
    for label in labels:
        for index, line in enumerate(lines):
            match = label_match(line, label)
            if not match:
                continue
            suffix = line[match.end():].strip(" :-\t")
            if label.upper() == "DISTRICT" and suffix.upper().startswith("RANK"):
                continue
            if suffix:
                return suffix
            if index + 1 < len(lines):
                next_line = lines[index + 1]
                # A missing value must not consume the following field's label.
                if not any(label_match(next_line, known) for known in RESULT_LABELS):
                    return next_line
    return None


# A/L grades are letters. Numeric subject codes must never become ICT grades.
GRADE_TOKEN_PATTERN = re.compile(r"^(?:[ABCFS]|AB|ABS|ABSENT|WH|WITHHELD)$")
NON_SUBJECT_KEYS = {
    normalize_subject_key("Examination"),
    normalize_subject_key("Year"),
    normalize_subject_key("Name"),
    normalize_subject_key("Candidate Name"),
    normalize_subject_key("Student Name"),
    normalize_subject_key("Index Number"),
    normalize_subject_key("NIC Number"),
    normalize_subject_key("District Rank"),
    normalize_subject_key("Island Rank"),
    normalize_subject_key("Z-Score"),
    normalize_subject_key("Z Score"),
    normalize_subject_key("Subject Stream"),
    normalize_subject_key("School"),
    normalize_subject_key("School Name"),
    normalize_subject_key("District"),
    normalize_subject_key("Medium"),
    normalize_subject_key("G.C.E.(A/L) EXAMINATION"),
}


def extract_grade(candidate: str) -> str | None:
    tokens = normalize_spaces(candidate).strip(" :-").upper().split()
    if not tokens:
        return None

    if GRADE_TOKEN_PATTERN.fullmatch(tokens[-1]):
        return tokens[-1]
    if GRADE_TOKEN_PATTERN.fullmatch(tokens[0]):
        return tokens[0]
    return None


def strip_embedded_grade(candidate: str) -> str:
    cleaned = re.sub(r"^\d{1,3}(?:\s*[-.:)]\s*|\s+)", "", normalize_spaces(candidate))
    tokens = cleaned.strip(" :-").upper().split()
    if not tokens:
        return ""

    if GRADE_TOKEN_PATTERN.fullmatch(tokens[0]):
        tokens = tokens[1:]
    if tokens and GRADE_TOKEN_PATTERN.fullmatch(tokens[-1]):
        tokens = tokens[:-1]
    return " ".join(tokens).strip()


def is_probable_subject_line(candidate: str) -> bool:
    cleaned = normalize_spaces(candidate)
    if not cleaned:
        return False

    if extract_grade(cleaned) == cleaned:
        return False

    key = normalize_subject_key(strip_embedded_grade(cleaned))
    if not key or key in NON_SUBJECT_KEYS:
        return False

    if re.fullmatch(r"[\d.\-]+", cleaned):
        return False

    return bool(re.search(r"[A-Z]", key))


def extract_subject_results(lines: list[str]) -> dict[str, str]:
    subject_results: dict[str, str] = {}
    anchor_index = -1

    for index, line in enumerate(lines):
        if normalize_subject_key(line).startswith(normalize_subject_key("Subject Stream")):
            anchor_index = index

    search_lines = lines[anchor_index + 1 :] if anchor_index >= 0 else lines

    index = 0
    while index < len(search_lines):
        current_line = search_lines[index]
        current_grade = extract_grade(current_line)

        if is_probable_subject_line(current_line):
            subject_text = strip_embedded_grade(current_line)
            subject_key = normalize_subject_key(subject_text)

            if current_grade and subject_key:
                subject_results[subject_key] = current_grade
                index += 1
                continue

            if index + 1 < len(search_lines):
                next_line = search_lines[index + 1]
                next_grade = extract_grade(next_line)
                if next_grade and not is_probable_subject_line(next_line):
                    subject_results[subject_key] = next_grade
                    index += 2
                    continue

        index += 1

    return subject_results


def find_subject_grade(lines: list[str], subject_name: str) -> str | None:
    subject_key = normalize_subject_key(subject_name)
    subject_results = extract_subject_results(lines)

    return subject_results.get(subject_key)


def parse_results(text: str) -> dict[str, str | None]:
    lines = normalize_lines(text)
    return {
        "Student Name": find_labeled_value(lines, "Student Name", "Candidate Name", "Name"),
        "District Rank": find_labeled_value(lines, "District Rank"),
        "Island Rank": find_labeled_value(lines, "Island Rank"),
        "Z-Score": find_labeled_value(lines, "Z-Score", "Z Score"),
        "Subject Stream": find_labeled_value(lines, "Subject Stream", "Stream"),
        "ICT Grade": find_subject_grade(lines, ICT_SUBJECT_NAME),
    }


def load_input_sheet(input_path: Path) -> pd.DataFrame:
    # Read without assuming a header, so A1 can contain the first NIC.
    if input_path.suffix.lower() not in {".xlsx", ".xlsm"}:
        raise ValueError("Select an .xlsx or .xlsm workbook. Convert old .xls files to .xlsx first.")
    raw = pd.read_excel(input_path, header=None, usecols=[0], dtype=object)
    if raw.empty:
        raise ValueError("The first Excel column must contain NIC numbers.")

    nics = raw.iloc[:, 0].map(normalize_nic)
    nics = nics[nics != ""].reset_index(drop=True)
    if not nics.empty and nics.iloc[0] in {
        "NIC", "NICNUMBER", "NICNUMBERS",
    }:
        nics = nics.iloc[1:].reset_index(drop=True)
    if nics.empty:
        raise ValueError("The first Excel column must contain NIC numbers.")

    output = pd.DataFrame(index=range(len(nics)), columns=OUTPUT_COLUMNS, dtype=object)
    output["NIC"] = nics
    return output


def apply_parsed_data(
    df: pd.DataFrame,
    row_index: int,
    parsed: dict[str, str | None],
) -> None:
    for column in OUTPUT_COLUMNS[1:]:
        df.at[row_index, column] = parsed[column]


def save_results(df: pd.DataFrame, output_path: Path) -> None:
    # Replace only after a complete workbook is written; a failed save leaves
    # the previous checkpoint intact. Close the temporary file first on Windows.
    with tempfile.NamedTemporaryFile(
        dir=output_path.parent, prefix=f".{output_path.stem}_", suffix=".xlsx", delete=False,
    ) as temporary:
        temporary_path = Path(temporary.name)
    try:
        with pd.ExcelWriter(temporary_path, engine="openpyxl") as writer:
            writer.book.create_sheet("Results")
            df.to_excel(writer, sheet_name="Results", columns=OUTPUT_COLUMNS, index=False)
            sheet = writer.sheets["Results"]
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for column, width in zip("ABCDEFG", (18, 40, 16, 16, 14, 28, 14)):
                sheet.column_dimensions[column].width = width
        temporary_path.replace(output_path)
    except PermissionError as exc:
        raise PermissionError(
            f"Cannot save {output_path.name}. Close it in Excel and check folder write access."
        ) from exc
    finally:
        temporary_path.unlink(missing_ok=True)


def create_driver() -> webdriver.Chrome:
    options = webdriver.ChromeOptions()
    options.add_experimental_option("excludeSwitches", ["enable-logging"])
    driver = webdriver.Chrome(options=options)
    driver.set_page_load_timeout(30)
    return driver


def open_search_form(driver: webdriver.Chrome, exam_year: str) -> None:
    driver.get(RESULTS_PAGE_URL)
    wait = WebDriverWait(driver, 20)

    select_selector = ".form-control.flex-grow-1.h5"

    def exam_ready(current_driver):
        selects = current_driver.find_elements(By.CSS_SELECTOR, select_selector)
        if not selects:
            return False
        exam_select = Select(selects[0])
        # The API supplies the label, which can include "After Rescrutiny".
        # Wait for that API data before triggering the dependent year dropdown.
        return exam_select if any(
            option.get_attribute("value") == "al" and normalize_spaces(option.text)
            for option in exam_select.options
        ) else False

    wait.until(exam_ready).select_by_value("al")

    def year_ready(current_driver):
        selects = current_driver.find_elements(By.CSS_SELECTOR, select_selector)
        if len(selects) < 2:
            return False
        year_select = Select(selects[1])
        return year_select if any(
            normalize_spaces(option.text) == exam_year
            for option in year_select.options
        ) else False

    wait.until(year_ready).select_by_visible_text(exam_year)

    nic_type_element = wait.until(
        EC.presence_of_element_located((By.CSS_SELECTOR, ".custom-option.form-control"))
    )
    Select(nic_type_element).select_by_value("nic")


def wait_for_results_or_skip(
    driver: webdriver.Chrome,
    timeout_seconds: int,
    stop_event: threading.Event,
    skip_event: threading.Event,
) -> str:
    deadline = time.perf_counter() + timeout_seconds
    wait = WebDriverWait(driver, 1, poll_frequency=0.2)

    while time.perf_counter() < deadline:
        if stop_event.is_set():
            raise StopRequested("Stop requested from the GUI.")

        if skip_event.is_set():
            skip_event.clear()
            raise SkipCurrentRow("Skipped from the GUI while waiting for captcha/submit.")

        try:
            result_card = wait.until(
                EC.visibility_of_element_located(
                    (By.CSS_SELECTOR, ".card.border-info.watermark")
                )
            )
            if result_card.text.strip():
                return result_card.text
        except TimeoutException:
            continue

    raise TimeoutException(
        f"No results card was detected within {timeout_seconds} seconds."
    )


def send_message(worker_queue: queue.Queue, message_type: str, **payload: object) -> None:
    worker_queue.put({"type": message_type, **payload})


def scraping_worker(
    config: ScrapeConfig,
    worker_queue: queue.Queue,
    stop_event: threading.Event,
    skip_event: threading.Event,
) -> None:
    start_time = time.perf_counter()
    driver: webdriver.Chrome | None = None
    output_path: Path | None = None
    saved = False
    total_rows = processed = succeeded = skipped = failed = 0
    terminal_type = "complete"
    terminal_payload: dict[str, object] = {"stopped": False}

    try:
        df = load_input_sheet(config.input_path)
        total_rows = len(df.index)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        output_path = config.input_path.with_name(f"results_{timestamp}.xlsx")
        save_results(df, output_path)
        saved = True
        send_message(
            worker_queue, "status",
            text=f"Loaded {total_rows} NICs. Autosaving results to: {output_path}",
        )

        for row_index, row in df.iterrows():
            if stop_event.is_set():
                raise StopRequested("Stopped. All previously processed NICs have been saved.")

            nic = normalize_nic(row.get("NIC"))
            skip_event.clear()
            send_message(worker_queue, "current", nic=nic)

            if not is_valid_nic(nic):
                skipped += 1
                send_message(worker_queue, "log", text=f"Skipped invalid NIC: {nic}")
            else:
                try:
                    # Delay browser startup until there is a valid NIC to process.
                    if driver is None:
                        driver = create_driver()
                    open_search_form(driver, config.exam_year)
                    if stop_event.is_set():
                        raise StopRequested("Stopped. All previously processed NICs have been saved.")
                    if skip_event.is_set():
                        raise SkipCurrentRow("Skipped while opening the search form.")
                    nic_input = WebDriverWait(driver, 20).until(
                        EC.presence_of_element_located(
                            (By.CSS_SELECTOR, ".form-control.text-center")
                        )
                    )
                    nic_input.clear()
                    nic_input.send_keys(nic)
                    send_message(
                        worker_queue, "log",
                        text=f"NIC {nic}: solve the captcha in Chrome and submit, or press 'Skip Current'.",
                    )
                    raw_text = wait_for_results_or_skip(
                        driver, config.captcha_timeout, stop_event, skip_event,
                    )
                    parsed = parse_results(raw_text)
                    if not any(parsed.values()):
                        raise ValueError("The results card did not contain readable student details.")
                    apply_parsed_data(df, row_index, parsed)
                    missing = [column for column in OUTPUT_COLUMNS[1:] if not parsed[column]]
                    if not parsed["Student Name"] or not parsed["ICT Grade"]:
                        failed += 1
                        send_message(worker_queue, "log", text=f"Incomplete result for {nic}; missing: {', '.join(missing)}")
                    else:
                        succeeded += 1
                        send_message(worker_queue, "log", text=f"Completed {nic} | ICT Grade: {parsed['ICT Grade']}")
                        if missing:
                            send_message(worker_queue, "log", text=f"Unavailable fields for {nic}: {', '.join(missing)}")

                except SkipCurrentRow as exc:
                    skipped += 1
                    send_message(worker_queue, "log", text=f"Skipped {nic}: {exc}")
                except StopRequested:
                    raise
                except (InvalidSessionIdException, NoSuchWindowException) as exc:
                    raise RuntimeError("Chrome was closed or disconnected. Results already saved are available below.") from exc
                except Exception as exc:
                    failed += 1
                    send_message(worker_queue, "log", text=f"Error for {nic}: {exc}")
                    if driver is None:
                        raise RuntimeError("Chrome could not start. Check that Google Chrome is installed and an internet connection is available.") from exc

            # Save before reporting progress, including skipped and failed rows.
            save_results(df, output_path)
            processed += 1
            send_message(
                worker_queue, "progress", processed=processed, total=total_rows,
                succeeded=succeeded, skipped=skipped, failed=failed,
                elapsed=time.perf_counter() - start_time,
            )

    except StopRequested as exc:
        terminal_payload = {"stopped": True, "reason": str(exc)}
    except Exception as exc:
        terminal_type = "fatal"
        terminal_payload = {"text": str(exc)}
        if saved:
            terminal_payload["text"] += f"\n\nLast saved results: {output_path}"
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception as exc:
                send_message(worker_queue, "log", text=f"Chrome cleanup: {exc}")
        # Publish completion only after browser cleanup has finished.
        send_message(
            worker_queue, terminal_type, **terminal_payload,
            output_path=str(output_path) if saved else "",
            processed=processed, total=total_rows, succeeded=succeeded,
            skipped=skipped, failed=failed, elapsed=time.perf_counter() - start_time,
        )


class ScraperApp(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        self.title("AL Results Scraper")
        self.geometry("1080x760")
        self.minsize(980, 700)
        self.configure(fg_color=THEME_SURFACE)

        ctk.set_appearance_mode("light")
        ctk.set_default_color_theme("green")

        self._run_active = False
        self._closing = False
        self.worker_thread: threading.Thread | None = None
        self.worker_queue: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.skip_event = threading.Event()

        self.file_path_var = ctk.StringVar(value="")
        self.exam_year_var = ctk.StringVar(value="2025")
        self.timeout_var = ctk.StringVar(value=str(DEFAULT_TIMEOUT_SECONDS))
        self.current_nic_var = ctk.StringVar(value="Current NIC: -")
        self.progress_var = ctk.DoubleVar(value=0)
        self.progress_label_var = ctk.StringVar(value="0 / 0 processed")
        self.eta_var = ctk.StringVar(value="ETA: --")
        self.summary_var = ctk.StringVar(value="Success: 0 | Skipped: 0 | Failed: 0")

        self._build_layout()
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_layout(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(
            self,
            fg_color=THEME_CARD,
            corner_radius=18,
            border_color="#D8E2DF",
            border_width=1,
        )
        header.grid(row=0, column=0, padx=20, pady=(20, 12), sticky="nsew")
        header.grid_columnconfigure(1, weight=1)

        title = ctk.CTkLabel(
            header,
            text="Advanced AL Results Scraper",
            font=ctk.CTkFont(size=28, weight="bold"),
            text_color=THEME_TEXT,
        )
        title.grid(row=0, column=0, columnspan=2, padx=22, pady=(18, 8), sticky="w")

        subtitle = ctk.CTkLabel(
            header,
            text=(
                "Load NIC numbers from the first Excel column to retrieve ICT grades, "
                "student names, ranks, Z-scores and subject streams."
            ),
            font=ctk.CTkFont(size=14),
            justify="left",
            text_color="#56736D",
            wraplength=880,
        )
        subtitle.grid(row=1, column=0, columnspan=2, padx=22, pady=(0, 16), sticky="w")

        controls = ctk.CTkFrame(self, fg_color="transparent")
        controls.grid(row=1, column=0, padx=20, pady=(0, 20), sticky="nsew")
        controls.grid_columnconfigure(0, weight=0)
        controls.grid_columnconfigure(1, weight=1)
        controls.grid_rowconfigure(1, weight=1)

        settings_card = ctk.CTkFrame(
            controls,
            fg_color=THEME_CARD,
            corner_radius=18,
            border_color="#D8E2DF",
            border_width=1,
            width=340,
        )
        settings_card.grid(row=0, column=0, rowspan=2, padx=(0, 12), sticky="nsew")
        settings_card.grid_columnconfigure(0, weight=1)

        settings_title = ctk.CTkLabel(
            settings_card,
            text="Run Settings",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=THEME_TEXT,
        )
        settings_title.grid(row=0, column=0, padx=18, pady=(18, 12), sticky="w")

        self._build_settings_form(settings_card)

        right_panel = ctk.CTkFrame(controls, fg_color="transparent")
        right_panel.grid(row=0, column=1, rowspan=2, sticky="nsew")
        right_panel.grid_columnconfigure(0, weight=1)
        right_panel.grid_rowconfigure(1, weight=1)

        progress_card = ctk.CTkFrame(
            right_panel,
            fg_color=THEME_CARD,
            corner_radius=18,
            border_color="#D8E2DF",
            border_width=1,
        )
        progress_card.grid(row=0, column=0, sticky="ew")
        progress_card.grid_columnconfigure(0, weight=1)

        progress_title = ctk.CTkLabel(
            progress_card,
            text="Progress",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=THEME_TEXT,
        )
        progress_title.grid(row=0, column=0, padx=18, pady=(18, 10), sticky="w")

        progress_bar = ctk.CTkProgressBar(
            progress_card,
            variable=self.progress_var,
            progress_color=THEME_GREEN,
            height=18,
            corner_radius=10,
        )
        progress_bar.grid(row=1, column=0, padx=18, pady=(0, 10), sticky="ew")

        progress_label = ctk.CTkLabel(
            progress_card,
            textvariable=self.progress_label_var,
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=THEME_TEXT,
        )
        progress_label.grid(row=2, column=0, padx=18, pady=(0, 4), sticky="w")

        eta_label = ctk.CTkLabel(
            progress_card,
            textvariable=self.eta_var,
            font=ctk.CTkFont(size=14),
            text_color="#56736D",
        )
        eta_label.grid(row=3, column=0, padx=18, pady=(0, 4), sticky="w")

        current_label = ctk.CTkLabel(
            progress_card,
            textvariable=self.current_nic_var,
            font=ctk.CTkFont(size=14),
            text_color="#56736D",
        )
        current_label.grid(row=4, column=0, padx=18, pady=(0, 4), sticky="w")

        summary_label = ctk.CTkLabel(
            progress_card,
            textvariable=self.summary_var,
            font=ctk.CTkFont(size=14),
            text_color="#56736D",
        )
        summary_label.grid(row=5, column=0, padx=18, pady=(0, 18), sticky="w")

        log_card = ctk.CTkFrame(
            right_panel,
            fg_color=THEME_CARD,
            corner_radius=18,
            border_color="#D8E2DF",
            border_width=1,
        )
        log_card.grid(row=1, column=0, pady=(12, 0), sticky="nsew")
        log_card.grid_columnconfigure(0, weight=1)
        log_card.grid_rowconfigure(1, weight=1)

        log_title = ctk.CTkLabel(
            log_card,
            text="Run Log",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=THEME_TEXT,
        )
        log_title.grid(row=0, column=0, padx=18, pady=(18, 10), sticky="w")

        self.log_text = ctk.CTkTextbox(
            log_card,
            fg_color="#F8FAFA",
            border_color="#D8E2DF",
            border_width=1,
            corner_radius=14,
            wrap="word",
            font=ctk.CTkFont(family="Consolas", size=13),
        )
        self.log_text.grid(row=1, column=0, padx=18, pady=(0, 18), sticky="nsew")
        self.log_text.insert("end", "Application ready.\n")
        self.log_text.configure(state="disabled")

    def _build_settings_form(self, parent: ctk.CTkFrame) -> None:
        label_color = "#4D6661"

        file_label = ctk.CTkLabel(
            parent,
            text="Excel File",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=label_color,
        )
        file_label.grid(row=1, column=0, padx=18, pady=(4, 6), sticky="w")

        file_frame = ctk.CTkFrame(parent, fg_color="transparent")
        file_frame.grid(row=2, column=0, padx=18, pady=(0, 12), sticky="ew")
        file_frame.grid_columnconfigure(0, weight=1)

        self.file_entry = ctk.CTkEntry(
            file_frame,
            textvariable=self.file_path_var,
            placeholder_text="Select the input Excel file",
            height=40,
            corner_radius=12,
        )
        self.file_entry.grid(row=0, column=0, padx=(0, 8), sticky="ew")

        self.browse_button = ctk.CTkButton(
            file_frame,
            text="Browse",
            command=self.browse_file,
            width=96,
            height=40,
            corner_radius=12,
            fg_color=THEME_GREEN,
            hover_color="#175A4D",
        )
        self.browse_button.grid(row=0, column=1, sticky="e")

        subject_label = ctk.CTkLabel(
            parent,
            text="Subject Name",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=label_color,
        )
        subject_label.grid(row=3, column=0, padx=18, pady=(4, 6), sticky="w")

        subject_value = ctk.CTkLabel(
            parent,
            text=ICT_SUBJECT_NAME,
            font=ctk.CTkFont(size=14),
            text_color=THEME_TEXT,
            justify="left",
            anchor="w",
            wraplength=280,
        )
        subject_value.grid(row=4, column=0, padx=18, pady=(0, 12), sticky="ew")

        compact_row = ctk.CTkFrame(parent, fg_color="transparent")
        compact_row.grid(row=5, column=0, padx=18, pady=(0, 12), sticky="ew")
        compact_row.grid_columnconfigure(0, weight=1)
        compact_row.grid_columnconfigure(1, weight=1)

        year_label = ctk.CTkLabel(
            compact_row,
            text="Exam Year",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=label_color,
        )
        year_label.grid(row=0, column=0, padx=(0, 6), pady=(0, 6), sticky="w")

        timeout_label = ctk.CTkLabel(
            compact_row,
            text="Captcha Timeout (s)",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=label_color,
        )
        timeout_label.grid(row=0, column=1, padx=(6, 0), pady=(0, 6), sticky="w")

        self.year_entry = ctk.CTkEntry(
            compact_row,
            textvariable=self.exam_year_var,
            height=40,
            corner_radius=12,
        )
        self.year_entry.grid(row=1, column=0, padx=(0, 6), sticky="ew")

        self.timeout_entry = ctk.CTkEntry(
            compact_row,
            textvariable=self.timeout_var,
            height=40,
            corner_radius=12,
        )
        self.timeout_entry.grid(row=1, column=1, padx=(6, 0), sticky="ew")

        helper = ctk.CTkLabel(
            parent,
            text=(
                "Put NIC numbers in column A, with or without a NIC header. "
                "Blank rows are ignored. Invalid NICs are skipped and logged; "
                "their result cells remain blank."
            ),
            font=ctk.CTkFont(size=13),
            justify="left",
            wraplength=280,
            text_color="#6A827D",
        )
        helper.grid(row=6, column=0, padx=18, pady=(0, 18), sticky="w")

        actions = ctk.CTkFrame(parent, fg_color="transparent")
        actions.grid(row=7, column=0, padx=18, pady=(0, 18), sticky="ew")
        actions.grid_columnconfigure(0, weight=1)
        actions.grid_columnconfigure(1, weight=1)
        actions.grid_columnconfigure(2, weight=1)

        self.start_button = ctk.CTkButton(
            actions,
            text="Start Scraping",
            command=self.start_scraping,
            height=42,
            corner_radius=12,
            fg_color=THEME_GREEN,
            hover_color="#175A4D",
        )
        self.start_button.grid(row=0, column=0, padx=(0, 6), sticky="ew")

        self.stop_button = ctk.CTkButton(
            actions,
            text="Stop",
            command=self.stop_scraping,
            state="disabled",
            height=42,
            corner_radius=12,
            fg_color="#C75450",
            hover_color="#AA4341",
        )
        self.stop_button.grid(row=0, column=1, padx=6, sticky="ew")

        self.skip_button = ctk.CTkButton(
            actions,
            text="Skip Current",
            command=self.skip_current,
            state="disabled",
            height=42,
            corner_radius=12,
            fg_color="#D2A63F",
            hover_color="#B78B29",
        )
        self.skip_button.grid(row=0, column=2, padx=(6, 0), sticky="ew")

    def browse_file(self) -> None:
        selected_file = filedialog.askopenfilename(
            title="Select Excel file",
            filetypes=[("Excel workbooks", "*.xlsx *.xlsm")],
        )
        if selected_file:
            self.file_path_var.set(selected_file)

    def append_log(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{timestamp}] {message}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def start_scraping(self) -> None:
        if self._closing:
            return
        if self._run_active or (self.worker_thread and self.worker_thread.is_alive()):
            messagebox.showinfo("Scraper Running", "A scraping job is already in progress.")
            return

        file_path = Path(self.file_path_var.get().strip())
        exam_year = self.exam_year_var.get().strip()

        try:
            captcha_timeout = int(self.timeout_var.get().strip())
        except ValueError:
            messagebox.showerror("Invalid Timeout", "Captcha timeout must be a whole number.")
            return

        if not file_path.is_file() or file_path.suffix.lower() not in {".xlsx", ".xlsm"}:
            messagebox.showerror("Missing File", "Select an .xlsx or .xlsm workbook before starting.")
            return

        if not exam_year.isdigit():
            messagebox.showerror("Invalid Year", "Exam year must be numeric.")
            return

        if captcha_timeout <= 0:
            messagebox.showerror(
                "Invalid Timeout",
                "Captcha timeout must be greater than zero seconds.",
            )
            return

        config = ScrapeConfig(
            input_path=file_path,
            exam_year=exam_year,
            captcha_timeout=captcha_timeout,
        )

        self.worker_queue = queue.Queue()
        self.stop_event.clear()
        self.skip_event.clear()
        self.progress_var.set(0)
        self.progress_label_var.set("0 / 0 processed")
        self.eta_var.set("ETA: --")
        self.summary_var.set("Success: 0 | Skipped: 0 | Failed: 0")
        self.current_nic_var.set("Current NIC: -")
        self.append_log(
            f"Starting run for {ICT_SUBJECT_NAME}."
        )

        self.set_running_state(True)
        self.worker_thread = threading.Thread(
            target=scraping_worker,
            args=(config, self.worker_queue, self.stop_event, self.skip_event),
            daemon=False,
        )
        self.worker_thread.start()
        self.after(150, self.process_worker_messages)

    def set_running_state(self, is_running: bool) -> None:
        self._run_active = is_running
        running_state = "disabled" if is_running or self._closing else "normal"
        control_state = "normal" if is_running and not self._closing else "disabled"

        self.start_button.configure(state=running_state)
        self.file_entry.configure(state=running_state)
        self.browse_button.configure(state=running_state)
        self.year_entry.configure(state=running_state)
        self.timeout_entry.configure(state=running_state)
        self.stop_button.configure(state=control_state)
        self.skip_button.configure(state=control_state)

    def stop_scraping(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            self.stop_event.set()
            self.append_log("Stop requested. Finishing the current browser action and saving results.")

    def skip_current(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            self.skip_event.set()
            self.append_log("Skip requested for the current NIC.")

    def process_worker_messages(self) -> None:
        try:
            while True:
                message = self.worker_queue.get_nowait()
                message_type = message["type"]

                if message_type == "log":
                    self.append_log(str(message["text"]))

                elif message_type == "status":
                    self.append_log(str(message["text"]))

                elif message_type == "current":
                    self.current_nic_var.set(f"Current NIC: {message['nic']}")

                elif message_type == "progress":
                    self.update_progress(
                        processed=int(message["processed"]),
                        total=int(message["total"]),
                        succeeded=int(message["succeeded"]),
                        skipped=int(message["skipped"]),
                        failed=int(message["failed"]),
                        elapsed=float(message["elapsed"]),
                    )

                elif message_type == "complete":
                    self.finish_run(message)

                elif message_type == "fatal":
                    self.set_running_state(False)
                    self.append_log(f"Fatal error: {message['text']}")
                    if not self._closing:
                        messagebox.showerror("Scraping Failed", str(message["text"]))

        except queue.Empty:
            pass

        # Keep polling until the terminal message is consumed, even if the
        # thread finishes between draining the queue and checking is_alive().
        if self._run_active or not self.worker_queue.empty():
            self.after(150, self.process_worker_messages)

    def update_progress(
        self,
        processed: int,
        total: int,
        succeeded: int,
        skipped: int,
        failed: int,
        elapsed: float,
    ) -> None:
        ratio = (processed / total) if total else 0
        self.progress_var.set(ratio)
        self.progress_label_var.set(f"{processed} / {total} processed")
        self.summary_var.set(
            f"Success: {succeeded} | Skipped: {skipped} | Failed: {failed}"
        )

        if processed > 0 and total > processed:
            average_seconds = elapsed / processed
            remaining_seconds = int(average_seconds * (total - processed))
            minutes, seconds = divmod(remaining_seconds, 60)
            hours, minutes = divmod(minutes, 60)
            if hours:
                self.eta_var.set(f"ETA: {hours}h {minutes}m {seconds}s")
            elif minutes:
                self.eta_var.set(f"ETA: {minutes}m {seconds}s")
            else:
                self.eta_var.set(f"ETA: {seconds}s")
        elif processed == total and total:
            self.eta_var.set("ETA: 0s")
        else:
            self.eta_var.set("ETA: --")

    def finish_run(self, message: dict[str, object]) -> None:
        self.set_running_state(False)
        self.current_nic_var.set("Current NIC: -")
        self.update_progress(
            processed=int(message.get("processed", 0)), total=int(message.get("total", 0)),
            succeeded=int(message.get("succeeded", 0)), skipped=int(message.get("skipped", 0)),
            failed=int(message.get("failed", 0)), elapsed=float(message.get("elapsed", 0)),
        )
        if self._closing:
            return

        output_path = str(message.get("output_path") or "")
        succeeded = int(message.get("succeeded", 0))
        skipped = int(message.get("skipped", 0))
        failed = int(message.get("failed", 0))
        stopped = bool(message.get("stopped"))

        if stopped:
            reason = str(message.get("reason") or "Stopped by user.")
            self.append_log(reason)
            if output_path:
                self.append_log(f"Partial results saved to: {output_path}")
                messagebox.showinfo(
                    "Scraping Stopped",
                    f"{reason}\n\nPartial results saved to:\n{output_path}",
                )
            else:
                messagebox.showinfo("Scraping Stopped", reason)
            return

        self.append_log(
            f"Completed run. Success: {succeeded}, Skipped: {skipped}, Failed: {failed}"
        )
        if output_path:
            self.append_log(f"Results saved to: {output_path}")
            messagebox.showinfo(
                "Scraping Complete",
                f"Run completed successfully.\n\nSaved file:\n{output_path}",
            )

    def on_close(self) -> None:
        if self._closing:
            return
        if self.worker_thread and self.worker_thread.is_alive():
            should_close = messagebox.askyesno(
                "Close Application",
                "A job is running. Stop, finish saving, and close the application?",
            )
            if not should_close:
                return
            self._closing = True
            self.stop_event.set()
            self.set_running_state(True)
            self.append_log("Stopping and waiting for results to finish saving before closing...")
            self.after(100, self._finish_close)
        else:
            self.destroy()

    def _finish_close(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            self.after(100, self._finish_close)
        else:
            self.destroy()


if __name__ == "__main__":
    app = ScraperApp()
    app.mainloop()

