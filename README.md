# Assignment Recordation Helper

A Claude Code skill that extracts inventor names and execution dates from executed USPTO patent assignment PDFs, cross-checks them against the ADS, and produces a table ready for entry into [USPTO Assignment Center](https://assignment.uspto.gov).

## What it does

Given one or more executed assignment PDFs (and optionally the ADS for the application), the skill:

1. Detects individual assignment boundaries in combined multi-inventor PDFs
2. Extracts each inventor's printed name from the signature page
3. Extracts the execution date in MM/DD/YYYY format
4. Cross-checks names against the ADS inventor list
5. Renders signature-page images for any dates that are handwritten or on scanned pages, and reads them visually

## Usage

Invoke with `/assignment-recordation` in Claude Code, then provide the file paths:

```
/assignment-recordation
@path/to/Assignments.pdf @path/to/ADS.pdf
```

The ADS is optional but recommended. Without it, name matching is skipped.

## Supported assignment formats

- Combined multi-inventor PDFs (2-page, 3-page, or any page count per inventor)
- Separate per-inventor PDF files
- Bilingual signature pages (English + native script side-by-side)
- Digital text-layer PDFs and scanned/image-only pages
- Handwritten dates (read visually from rendered page images)

## Output

A Markdown table with one row per inventor:

| # | Inventor Name | Execution Date | ADS Match | Notes |
|---|--------------|----------------|-----------|-------|
| 1 | Smith, John A. | 01/15/2026 | ✓ | |
| 2 | Garcia, Maria del Carmen | 01/15/2026 | ✓ | |
| 3 | Hoffmann, Klaus | 01/14/2026 | ✓ | Numeric date ambiguous — verify |

## Limitations

- **Handwritten dates** require the visual review step — the script renders the signature page as an image, which Claude reads. The extracted date is only as accurate as the handwriting.
- **Ambiguous numeric dates** (e.g., `06/12/2026`) are assumed MM/DD/YYYY (US convention) and flagged for verification. Foreign signers often use DD/MM/YYYY.

## Files

```
scripts/extract_assignments.py   — PDF extraction engine (outputs JSON)
SKILL.md                         — Skill instructions for Claude
requirements.txt                 — Python dependencies
tests/test_extract_assignments.py — Unit tests (synthetic data, no PII)
```

## Running tests

```
python -X utf8 -m pytest tests/
```
