---
name: assignment-recordation
description: Extract inventor names and execution dates from patent assignment PDFs for entry into USPTO Assignment Center. Use when the user provides assignment PDFs (and optionally an ADS) and wants a table of assignor names and execution dates ready to paste into Assignment Center / EPAS.
---

# Assignment Recordation Helper

## Goal

Read one or more executed patent assignment PDFs (and optionally the ADS for that application), extract each inventor's name and execution date, and present a clean table the user can copy-paste into USPTO Assignment Center (EPAS).

---

## Step 1 — Identify the Inputs

The user will typically provide:
- **One or more assignment PDFs** — either a single combined PDF with all inventors, or separate per-inventor PDFs, or a folder containing them.
- **ADS PDF** (optional but recommended) — used to cross-check inventor names. This is the PTO/AIA/14 form.

If the user gives a folder path, list the PDFs in it. The script will auto-classify ADS vs. assignment by content, but ask the user to confirm if classification is ambiguous.

If only assignment PDFs are provided (no ADS), the skill still works — it just skips the ADS cross-check.

---

## Step 2 — Install Dependencies

Install if not already present:

```powershell
pip install pdfplumber PyPDF2 --break-system-packages
```

For page image rendering (needed when dates are handwritten or pages are scanned):

```powershell
pip install pypdfium2 --break-system-packages
```

If `pypdfium2` install fails (wheel not available for this Python version), fall back to:

```powershell
pip install pdf2image --break-system-packages
```

Note: `pdf2image` requires poppler on the system PATH. On Windows, poppler can be installed via `choco install poppler` or by downloading binaries. `pypdfium2` has no such dependency and is preferred.

---

## Step 3 — Run the Extraction Script

```powershell
$env:PYTHONIOENCODING = "utf-8"
python -X utf8 "C:\Users\Newpo\.claude\skills\assignment-recordation-helper\scripts\extract_assignments.py" `
  [--ads "<ads_pdf_path>"] `
  "<assignment_pdf_1>" ["<assignment_pdf_2>" ...]
```

Or with auto-classification (pass everything together, the script detects the ADS):

```powershell
python -X utf8 "C:\Users\Newpo\.claude\skills\assignment-recordation-helper\scripts\extract_assignments.py" `
  "<pdf_1>" "<pdf_2>" ...
```

The script outputs JSON to stdout and saves signature-page images (PNG) to a temporary directory for any assignments where the date was not found in the text layer (scanned pages, handwritten dates).

---

## Step 4 — Process the Script Output

Parse the JSON. For each entry in `assignments`, you will have:

| Field | Meaning |
|---|---|
| `best_name` | Inventor name (prefer `printed_name`; falls back to `assignor_page1`) |
| `date_formatted` | Execution date in MM/DD/YYYY (Assignment Center format) |
| `date_confidence` | `high`, `medium`, or `none` |
| `needs_visual_review` | `true` if page was scanned or date was not found in text |
| `page_image` | Path to rendered PNG of the signature page (if `needs_visual_review`) |
| `ads_match` | Matching ADS inventor name (null if ADS not provided) |
| `ads_match_score` | 0–1 similarity score |
| `notes` | List of warning strings |

---

## Step 5 — Visual Review of Scanned / Handwritten Dates

For any assignment where `needs_visual_review` is `true` and `page_image` is set:

1. Use the **Read tool** to view the PNG image at `page_image`.
2. Visually read the execution date from the signature page. Look for:
   - A "Date" label with a typed or handwritten date beside/below it
   - A "Dated:" line at the bottom of the page
   - A "this ___ day of ___, 20__" clause
3. Parse the date into MM/DD/YYYY format.
4. If the name is also unclear from the text extraction, read the "Printed Name in English" field from the image.
5. Update the assignment entry with the corrected date and/or name before building the final table.

If `page_image` is null (rendering failed), note to the user that they need to open the PDF manually and check the date for that inventor.

---

## Step 6 — Build and Present the Output Table

Present a Markdown table with one row per assignment:

```
| # | Inventor Name | Execution Date | ADS Match | Notes |
|---|--------------|----------------|-----------|-------|
| 1 | Smith, John A. | 01/15/2026 | ✓ | |
| 2 | Doe, Jane B. | 01/15/2026 | ✓ | |
| 3 | Kim, Soo-Yeon | 01/15/2026 | ⚠ Name mismatch | ADS has "Kim, Soo Yeon" |
```

**ADS Match column:**
- `✓` — matched (score ≥ 0.6)
- `⚠` — partial or weak match (0.3 ≤ score < 0.6); show both names
- `✗` — no match (score < 0.3 or ADS not provided)

**Notes column:** include any flags from `notes` (ambiguous date, scanned page, name discrepancy, etc.).

After the table, add a brief summary:
- Total assignments found
- Number needing manual date verification
- Any ADS mismatches

---

## Edge Cases

**Combined PDF with multiple inventors:** The script detects per-inventor boundaries by looking for "Page 1 of N" headers and "I, [Name]," clauses. If boundary detection fails (no standard headers), the script treats the entire PDF as one assignment. Alert the user and ask them to confirm the count.

**Separate PDFs per inventor:** Pass all paths to the script. Each file is processed independently.

**Date format "this ___ day of ___":** The script handles this. Verify the result looks correct.

**Ambiguous date (e.g., 06/12/2026 could be June 12 or Dec 6):** The script flags these as `medium` confidence and renders the page image. If multiple inventors signed around the same time, the outlier can often be disambiguated contextually — use your judgment and note the assumption in the output.

**Handwritten date:** Always flagged for visual review. Use the Read tool on the rendered image to read it directly.

**Same inventor signed multiple copies:** The `notes` field may flag duplicates. Keep the earliest execution date unless the user specifies otherwise.

**Non-US names / dual-script signatures:** The script extracts the Roman-alphabet portion. If the image shows a Chinese, Korean, or other script alongside a Roman name, the Roman name is what Assignment Center needs.

**Name on page 1 differs from printed name on signature page:** This is a yellow flag. Report both names and let the user decide which to use (typically the printed name on the signature page is authoritative).

---

## Output: Do Not Over-Explain

Present the table and the copy-paste block. Do not reproduce the full raw JSON in the conversation. If the user asks about a specific assignment's details, answer from the JSON data. Do not manually re-read the PDFs after the script has run unless the user asks about a specific passage.
