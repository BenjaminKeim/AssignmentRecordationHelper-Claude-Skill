"""
Unit tests for extract_assignments.py — synthetic data only, no real names/dockets.

Run with:
    python -X utf8 -m pytest tests/test_extract_assignments.py
or standalone:
    python -X utf8 tests/test_extract_assignments.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import extract_assignments as ea  # noqa: E402


# ── Boundary detection ────────────────────────────────────────────────────────

def test_boundaries_three_page_assignments():
    pages = [
        (0, "PATENT ASSIGNMENT\nI A Smith (“ASSIGNOR”)...\nPage 1 of 3"),
        (1, "PATENT ASSIGNMENT\n...continued...\nPage 2 of 3"),
        (2, "PATENT ASSIGNMENT\nSignature\nPage 3 of 3"),
        (3, "PATENT ASSIGNMENT\nI B Jones (“ASSIGNOR”)...\nPage 1 of 3"),
        (4, "PATENT ASSIGNMENT\n...continued...\nPage 2 of 3"),
        (5, "PATENT ASSIGNMENT\nSignature\nPage 3 of 3"),
    ]
    assert ea.detect_assignment_boundaries(pages) == [(0, 2), (3, 5)]


def test_boundaries_one_page_assignments():
    pages = [
        (0, "PATENT ASSIGNMENT\nI A Smith (“ASSIGNOR”) ...\nPage 1 of 1"),
        (1, "PATENT ASSIGNMENT\nI B Jones (“ASSIGNOR”) ...\nPage 1 of 1"),
    ]
    assert ea.detect_assignment_boundaries(pages) == [(0, 0), (1, 1)]


def test_boundaries_fallback_to_assignor_intro():
    pages = [
        (0, "PATENT ASSIGNMENT\nI Alice Cooper (“ASSIGNOR”) ..."),
        (1, "...continued signature page..."),
        (2, "PATENT ASSIGNMENT\nI Bob Dylan (“ASSIGNOR”) ..."),
        (3, "...continued signature page..."),
    ]
    assert ea.detect_assignment_boundaries(pages) == [(0, 1), (2, 3)]


def test_boundaries_single_doc_no_markers():
    assert ea.detect_assignment_boundaries([(0, "random"), (1, "more")]) == [(0, 1)]


def test_boundaries_empty():
    assert ea.detect_assignment_boundaries([]) == []


# ── Name extraction ───────────────────────────────────────────────────────────

def test_page1_name_with_middle_initial():
    assert ea.extract_assignor_from_page1(
        'I John A. Smith (“ASSIGNOR”) am the original inventor'
    ) == 'John A. Smith'


def test_page1_name_with_particle():
    assert ea.extract_assignor_from_page1(
        'I Maria del Carmen Garcia (“ASSIGNOR”) am'
    ) == 'Maria del Carmen Garcia'


def test_page1_name_comma_citizen_form():
    assert ea.extract_assignor_from_page1(
        'I, Robert Jones, a citizen of the United States'
    ) == 'Robert Jones'


def test_printed_name_above_label():
    assert ea.extract_printed_name(
        "John A. Smith\nPrinted Name in English Printed Name in Native Language"
    ) == 'John A. Smith'


def test_printed_name_does_not_grab_label():
    # Regression: must not return "Printed Name in Native Language"
    result = ea.extract_printed_name(
        "Jane Doe\nPrinted Name in English Printed Name in Native Language\n(if other than English)"
    )
    assert result == 'Jane Doe'


def test_printed_name_colon_form():
    assert ea.extract_printed_name("Printed Name: Jane Q. Public\nDate: 1/1/2025") == 'Jane Q. Public'


# ── Date parsing ──────────────────────────────────────────────────────────────

def _date(s):
    _, parsed, _ = ea.find_date_in_text(s)
    return ea.format_date(parsed) if parsed else None


def test_date_spelled_month():
    assert _date("Dated: January 15, 2026") == "01/15/2026"


def test_date_day_of_month():
    assert _date("Executed this 3rd day of March, 2025") == "03/03/2025"


def test_date_day_month_year():
    assert _date("15 February 2024") == "02/15/2024"


def test_date_iso():
    assert _date("2025-09-04") == "09/04/2025"


def test_date_unambiguous_ddmm():
    assert _date("Date 25/12/2025") == "12/25/2025"


def test_date_word_boundary_no_false_dated():
    # "Updated" contains "dated" — must not be treated as a date label
    assert _date("Updated yesterday, no real date here") is None


# ── Name matching ─────────────────────────────────────────────────────────────

def test_match_full_name():
    matched, score = ea.match_to_ads("John A. Smith", ["Smith, John A.", "Doe, Jane"])
    assert matched == "Smith, John A."
    assert score >= 0.9


def test_match_no_inventors():
    assert ea.match_to_ads("Anyone", []) == (None, 0.0)


def test_match_diacritics_normalized():
    matched, score = ea.match_to_ads("José Müller", ["Muller, Jose"])
    assert matched == "Muller, Jose"
    assert score >= 0.9


if __name__ == '__main__':
    # Standalone runner (no pytest required)
    fns = [v for k, v in sorted(globals().items()) if k.startswith('test_') and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS  {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL  {fn.__name__}: {e}")
        except Exception as e:
            failed += 1
            print(f"ERROR {fn.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
