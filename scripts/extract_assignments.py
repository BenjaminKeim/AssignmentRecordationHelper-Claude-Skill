#!/usr/bin/env python3
"""
extract_assignments.py — Extract inventor names and execution dates from patent
assignment PDFs and compare against ADS inventor list.

Outputs JSON to stdout for Claude to process and render as an Assignment Center table.
Also saves signature-page images to the output directory for any assignments where
the date cannot be read from the text layer (scanned pages, handwritten dates).
"""

import os
import sys
import re
import json
import argparse
import tempfile
import unicodedata
from pathlib import Path

# ── Optional imports (handled gracefully) ──────────────────────────────────────

try:
    import pdfplumber
    HAS_PDFPLUMBER = True
except ImportError:
    HAS_PDFPLUMBER = False

try:
    import PyPDF2
    HAS_PYPDF2 = True
except ImportError:
    HAS_PYPDF2 = False

try:
    import pypdfium2 as pdfium
    HAS_PDFIUM = True
except ImportError:
    HAS_PDFIUM = False

import xml.etree.ElementTree as ET


# ── XFA extraction (ADS) ──────────────────────────────────────────────────────

def _is_xfa_form(pdf_path: str) -> bool:
    if not HAS_PYPDF2:
        return False
    try:
        with open(pdf_path, 'rb') as f:
            reader = PyPDF2.PdfReader(f)
            root = reader.trailer['/Root']
            if hasattr(root, 'get_object'):
                root = root.get_object()
            if '/AcroForm' not in root:
                return False
            acroform = root['/AcroForm']
            if hasattr(acroform, 'get_object'):
                acroform = acroform.get_object()
            return '/XFA' in acroform
    except Exception:
        return False


def _extract_xfa_datasets_xml(pdf_path: str) -> str | None:
    try:
        with open(pdf_path, 'rb') as f:
            reader = PyPDF2.PdfReader(f)
            acroform = reader.trailer['/Root']['/AcroForm']
            if hasattr(acroform, 'get_object'):
                acroform = acroform.get_object()
            xfa = acroform.get('/XFA')
            if xfa is None:
                return None
            if hasattr(xfa, 'get_object'):
                xfa = xfa.get_object()
            items = list(xfa)
            for i in range(0, len(items) - 1, 2):
                if str(items[i]) == 'datasets':
                    stream = items[i + 1]
                    if hasattr(stream, 'get_object'):
                        stream = stream.get_object()
                    return stream.get_data().decode('utf-8', errors='replace')
    except Exception:
        return None


def _localname(elem) -> str:
    tag = elem.tag
    return tag.split('}', 1)[1] if '}' in tag else tag


def _find_all(elem, name: str) -> list:
    return [child for child in elem.iter() if _localname(child) == name]


def _find_first(elem, name: str):
    results = _find_all(elem, name)
    return results[0] if results else None


def _text_of(elem, name: str) -> str:
    child = _find_first(elem, name) if elem is not None else None
    return (child.text or '').strip() if child is not None else ''


def extract_ads_inventors_xfa(pdf_path: str) -> list[str] | None:
    xml_str = _extract_xfa_datasets_xml(pdf_path)
    if not xml_str:
        return None
    try:
        root = ET.fromstring(xml_str)
    except ET.ParseError:
        return None
    inventors = []
    for block in _find_all(root, 'sfApplicantInformation'):
        name_elem = _find_first(block, 'sfApplicantName')
        first = _text_of(name_elem, 'firstName')
        middle = _text_of(name_elem, 'middleName')
        last = _text_of(name_elem, 'lastName')
        if last:
            given = ' '.join(p for p in [first, middle] if p)
            inventors.append(f"{last}, {given}" if given else last)
    return inventors if inventors else None


def extract_ads_inventors_text(pdf_path: str) -> list[str]:
    text = extract_full_text(pdf_path)
    # Look for "Last, First [Middle]" patterns near inventor/applicant sections
    inventors = []
    in_section = False
    for line in text.split('\n'):
        line = line.strip()
        if re.search(r'\b(?:inventor|applicant)\b', line, re.I):
            in_section = True
        if in_section:
            m = re.match(r'^([A-Z][a-zA-Z\-\']+),\s+([A-Z][a-zA-Z\s\.\-]+)$', line)
            if m:
                inventors.append(f"{m.group(1)}, {m.group(2).strip()}")
    return inventors


def extract_ads_inventors(pdf_path: str) -> list[str]:
    if _is_xfa_form(pdf_path):
        result = extract_ads_inventors_xfa(pdf_path)
        if result:
            return result
    return extract_ads_inventors_text(pdf_path)


# ── PDF text extraction ───────────────────────────────────────────────────────

def extract_page_texts(pdf_path: str) -> list[tuple[int, str]]:
    """Return [(page_index, text), ...] for the entire PDF."""
    if HAS_PDFPLUMBER:
        try:
            with pdfplumber.open(pdf_path) as pdf:
                return [(i, p.extract_text() or '') for i, p in enumerate(pdf.pages)]
        except Exception:
            pass
    if HAS_PYPDF2:
        try:
            with open(pdf_path, 'rb') as f:
                reader = PyPDF2.PdfReader(f)
                return [(i, page.extract_text() or '') for i, page in enumerate(reader.pages)]
        except Exception:
            pass
    return []


def extract_full_text(pdf_path: str) -> str:
    pages = extract_page_texts(pdf_path)
    return '\n'.join(t for _, t in pages)


# ── Assignment boundary detection ─────────────────────────────────────────────

# "Page 1 of N" appears (usually in a footer) on the first page of each assignment.
# Allow OCR confusables (l, I, i) for the leading "1". Search the WHOLE page, not
# just the top — these markers live at the bottom.
_PAGE_MARKER_RE = re.compile(r'Page\s+([\dlIi]{1,3})\s+of\s+(\d{1,3})', re.I)

# The defining parenthetical "(“ASSIGNOR”)" / ("ASSIGNOR") appears once per
# assignment, on its first page — a reliable fallback start signal.
_ASSIGNOR_DEF_RE = re.compile(r'\(\s*["“‘\']?\s*ASSIGNOR', re.I)

# "I, Name" or "I Name" opening clause (with or without the comma).
_INTRO_RE = re.compile(r'\bI[,]?\s+[A-Z][a-zA-Z]', re.M)


def _page_one_total(text: str) -> int | None:
    """If this page contains a 'Page 1 of N' marker, return N; else None."""
    for m in _PAGE_MARKER_RE.finditer(text):
        num = m.group(1).lower().replace('l', '1').replace('i', '1')
        try:
            if int(num) == 1:
                return int(m.group(2))
        except ValueError:
            continue
    return None


def detect_assignment_boundaries(page_texts: list[tuple[int, str]]) -> list[tuple[int, int]]:
    """
    Detect where each individual assignment starts in a combined PDF.
    Returns [(start_page_idx, end_page_idx_inclusive), ...].

    Strategy (most to least reliable):
      1. "Page 1 of N" footer markers — exact per-assignment starts, and N bounds the span.
      2. The ("ASSIGNOR") definition / "I, Name" opener near the top of a page.
      3. No markers at all → treat the whole PDF as a single assignment.
    """
    n = len(page_texts)
    if n == 0:
        return []

    # ── 1. Page-count markers ────────────────────────────────────────────────
    totals: dict[int, int] = {}
    for i, (_, text) in enumerate(page_texts):
        tot = _page_one_total(text)
        if tot is not None:
            totals[i] = tot

    starts = sorted(totals)

    # ── 2. Fallback: assignor-definition parenthetical or "I, Name" intro ─────
    if not starts:
        for i, (_, text) in enumerate(page_texts):
            head = text[:800]
            if _ASSIGNOR_DEF_RE.search(head) or _INTRO_RE.search(head):
                starts.append(i)

    # ── 3. Last resort: one assignment spanning the whole document ───────────
    if not starts:
        return [(0, n - 1)]

    boundaries = []
    for j, start in enumerate(starts):
        end_by_next = starts[j + 1] - 1 if j + 1 < len(starts) else n - 1
        # If we know the page count, use it to bound the span (guards against a
        # mis-scanned footer that would otherwise merge two assignments).
        if start in totals and totals[start] >= 1:
            end_by_count = start + totals[start] - 1
            end = min(end_by_next, end_by_count)
        else:
            end = end_by_next
        boundaries.append((start, min(end, n - 1)))
    return boundaries


# ── Name extraction ───────────────────────────────────────────────────────────

def extract_assignor_from_page1(text: str) -> str | None:
    """Extract the assignor name from the opening 'I[,] [Name] ("ASSIGNOR")' clause."""
    # A name token: starts with a capital, allows hyphen/apostrophe/period (initials),
    # OR is a lowercase nobiliary particle (de, del, van, von, der, la, di, bin, al).
    _TOK = r"(?:[A-Z][a-zA-Z\-'.]*|de|del|van|von|der|den|la|le|di|da|bin|al|el)"
    _NAME = rf"([A-Z][a-zA-Z\-'.]*(?:\s+{_TOK}){{0,5}})"
    patterns = [
        # "I Name ("ASSIGNOR")" or "I, Name ("ASSIGNOR")" — the most reliable form
        rf'\bI[,]?\s+{_NAME}\s*\(\s*["“‘\']?\s*ASSIGNOR',
        # "I, Name, a citizen of / residing / hereby ..."
        rf'\bI,\s+{_NAME},?\s+(?:a\s+citizen|a\s+national|residing|an?\s+individual|hereby)',
        # "ASSIGNOR: Name" label
        rf'\bASSIGNOR\s*[:\-]\s*{_NAME}',
        # Permissive: "I, Name,"
        rf'\bI,\s+{_NAME},',
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return re.sub(r'\s+', ' ', m.group(1)).strip()
    return None


def extract_printed_name(text: str) -> str | None:
    """Extract printed/typed name from the signature page."""
    _LABEL_WORDS = {
        'native', 'language', 'english', 'signature', 'printed', 'witness',
        'date', 'assignor', 'assignee', 'inventor', 'name',
    }

    # (pattern, flags) pairs — ordered most-to-least reliable
    patterns = [
        # Bilingual form: name is on the line immediately above "Printed Name in English".
        # Use ^ anchor (re.M) and a character class that allows spaces/periods (for middle
        # initials) but NOT \n, so the capture cannot span across lines.
        (r"^([A-Za-z][a-zA-Z\-'. ]+?)\s*(?=\n\s*Printed\s+Name\s+in\s+English)", re.M),
        # Same line: "Printed Name in English: <name>" (colon-separated, uncommon)
        (r"Printed\s+Name\s+in\s+English\s*:\s*([A-Za-z][a-zA-Z\-' .]+)", re.I),
        # Older forms: "Printed Name: <name>" or "Print Name: <name>"
        (r"Print(?:ed)?\s+Name\s*:\s*([A-Za-z][a-zA-Z\-' .]+)", re.I),
        # All-caps label "PRINTED NAME <name>"
        (r"PRINTED\s+NAME\s+([A-Z][A-Z\-' .]+)", 0),
    ]

    for pat, flags in patterns:
        m = re.search(pat, text, flags)
        if not m:
            continue
        name = m.group(1).strip()
        # Trim trailing spaces from each line (lookahead leaves no newline but may have spaces)
        name = name.rstrip()
        # Stop at 2+ spaces (bilingual column separator) or label keywords mid-string
        name = re.split(r'  +', name)[0].strip()
        if not (3 < len(name) < 60):
            continue
        if re.search(r'\d', name):
            continue
        if set(name.lower().split()) & _LABEL_WORDS:
            continue
        return name
    return None


# ── Date extraction ───────────────────────────────────────────────────────────

MONTH_MAP = {
    'january': 1, 'february': 2, 'march': 3, 'april': 4,
    'may': 5, 'june': 6, 'july': 7, 'august': 8,
    'september': 9, 'october': 10, 'november': 11, 'december': 12,
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'jun': 6,
    'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}

_MONTH_PAT = (
    r'(?:january|february|march|april|may|june|july|august|september|'
    r'october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)'
)


def _try_parse(s: str) -> tuple[tuple[int, int, int] | None, str]:
    """
    Try to parse a date string. Returns ((month, day, year), confidence).
    Confidence: 'high' | 'medium' | 'low' | 'none'
    """
    s = s.strip()

    # "January 15, 2026" or "Jan. 15, 2026"
    m = re.match(
        rf'({_MONTH_PAT})\.?\s+(\d{{1,2}}),?\s+(\d{{4}})', s, re.I
    )
    if m:
        mon = MONTH_MAP.get(m.group(1).lower().rstrip('.'))
        if mon:
            return (mon, int(m.group(2)), int(m.group(3))), 'high'

    # "15 January 2026" or "15. Jan. 2026"
    m = re.match(
        rf'(\d{{1,2}})\.?\s+({_MONTH_PAT})\.?\s+(\d{{4}})', s, re.I
    )
    if m:
        mon = MONTH_MAP.get(m.group(2).lower().rstrip('.'))
        if mon:
            return (mon, int(m.group(1)), int(m.group(3))), 'high'

    # "[this] 15th day of January, 2026" ("this" optional — it's often stripped
    # by the caller's capture group)
    m = re.search(
        rf'(?:this\s+)?(\d{{1,2}})(?:st|nd|rd|th)?\s+day\s+of\s+({_MONTH_PAT}),?\s+(\d{{4}})', s, re.I
    )
    if m:
        mon = MONTH_MAP.get(m.group(2).lower())
        if mon:
            return (mon, int(m.group(1)), int(m.group(3))), 'high'

    # YYYY-MM-DD
    m = re.match(r'(\d{4})[-/](\d{2})[-/](\d{2})', s)
    if m:
        year, mon, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mon <= 12 and 1 <= day <= 31:
            return (mon, day, year), 'high'

    # MM/DD/YYYY or similar (numeric, ambiguous if both parts ≤ 12)
    m = re.match(r'(\d{1,2})[/\-\.](\d{1,2})[/\-\.](\d{4})', s)
    if m:
        a, b, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if a > 12 and b <= 12:
            return (b, a, year), 'high'   # must be DD/MM
        if b > 12 and a <= 12:
            return (a, b, year), 'high'   # must be MM/DD
        if 1 <= a <= 12 and 1 <= b <= 31:
            return (a, b, year), 'medium' # assume MM/DD (US convention)

    return None, 'none'


def find_date_in_text(text: str) -> tuple[str | None, tuple | None, str]:
    """
    Scan signature-page text for an execution date.
    Returns (raw_string, (month, day, year), confidence).
    """
    # Ordered search patterns (most specific first)
    search_patterns = [
        # "Dated: ..." or "Date: ..." label (word-bounded so it won't fire inside
        # "Updated", "Validated", etc.)
        r'\b(?:Dated?|Execution\s+Date)\b\s*[:\.]?\s*(.+?)(?:\n|$)',
        # "signed / executed this ... day of ..."
        r'(?:signed|executed)\s+(?:as\s+of\s+)?(?:this\s+)?(\d{1,2}(?:st|nd|rd|th)?\s+day\s+of\s+' + _MONTH_PAT + r',?\s+\d{4})',
        # "Nth day of Month, Year" without a signed/executed lead-in
        r'((?:\d{1,2})(?:st|nd|rd|th)?\s+day\s+of\s+' + _MONTH_PAT + r',?\s+\d{4})',
        # spelled-out month date
        r'(' + _MONTH_PAT + r'\.?\s+\d{1,2},?\s+\d{4})',
        r'(\d{1,2}\.?\s+' + _MONTH_PAT + r'\.?\s+\d{4})',
        # ISO date YYYY-MM-DD (or with slashes)
        r'(\d{4}[-/]\d{2}[-/]\d{2})',
        # numeric date
        r'(\d{1,2}[/\-\.]\d{1,2}[/\-\.]\d{4})',
    ]

    for pat in search_patterns:
        for m in re.finditer(pat, text, re.I | re.M):
            candidate = m.group(1).strip() if m.lastindex else m.group(0).strip()
            # Try to parse what we matched
            parsed, conf = _try_parse(candidate)
            if parsed and conf != 'none' and 2000 <= parsed[2] <= 2040:
                return candidate, parsed, conf
            # If the label pattern captured extra junk after the date, try to find it within
            inner = re.search(
                r'(' + _MONTH_PAT + r'\.?\s+\d{1,2},?\s+\d{4}'
                r'|\d{1,2}\.?\s+' + _MONTH_PAT + r'\.?\s+\d{4}'
                r'|\d{1,2}[/\-\.]\d{1,2}[/\-\.]\d{4}'
                r'|\d{4}[-/]\d{2}[-/]\d{2})',
                candidate, re.I
            )
            if inner:
                parsed2, conf2 = _try_parse(inner.group(1))
                if parsed2 and conf2 != 'none' and 2000 <= parsed2[2] <= 2040:
                    return inner.group(1), parsed2, conf2

    return None, None, 'none'


def format_date(parsed: tuple[int, int, int]) -> str:
    return f"{parsed[0]:02d}/{parsed[1]:02d}/{parsed[2]}"


# ── Page image rendering ──────────────────────────────────────────────────────

def render_page_to_image(pdf_path: str, page_index: int, output_path: str, dpi: int = 200) -> bool:
    # 200 DPI keeps handwritten dates legible without producing huge images.
    if HAS_PDFIUM:
        doc = None
        try:
            doc = pdfium.PdfDocument(pdf_path)
            page = doc[page_index]
            scale = dpi / 72.0
            bitmap = page.render(scale=scale, rotation=0)
            pil_image = bitmap.to_pil()
            pil_image.save(output_path)
            return True
        except Exception as e:
            print(f"  [warn] pypdfium2 render failed: {e}", file=sys.stderr)
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass

    try:
        from pdf2image import convert_from_path
        images = convert_from_path(
            pdf_path, dpi=dpi, first_page=page_index + 1, last_page=page_index + 1
        )
        if images:
            images[0].save(output_path)
            return True
    except ImportError:
        pass
    except Exception as e:
        print(f"  [warn] pdf2image render failed: {e}", file=sys.stderr)

    return False


# ── Name normalization & matching ─────────────────────────────────────────────

def _normalize(name: str) -> str:
    if not name:
        return ''
    n = unicodedata.normalize('NFKD', name)
    n = n.encode('ascii', 'ignore').decode('ascii')
    n = re.sub(r'[^a-z\s]', '', n.lower())
    return re.sub(r'\s+', ' ', n).strip()


def match_to_ads(name: str, ads_inventors: list[str]) -> tuple[str | None, float]:
    """Find the best-matching ADS inventor for a name from an assignment."""
    if not name or not ads_inventors:
        return None, 0.0
    norm = _normalize(name)
    parts = set(norm.split())
    best, best_score = None, 0.0
    for ads in ads_inventors:
        ads_parts = set(_normalize(ads).split())
        overlap = len(parts & ads_parts)
        score = overlap / max(len(parts), len(ads_parts))
        if score > best_score:
            best_score = score
            best = ads
    return best, round(best_score, 2)


# ── Core processing ───────────────────────────────────────────────────────────

def _new_record(pdf_path: str, page_range: str = '') -> dict:
    """Return an assignment record with every key present (stable shape for callers)."""
    return {
        'source_pdf': pdf_path,
        'page_range': page_range,
        'assignor_page1': None,
        'printed_name': None,
        'best_name': None,
        'date_raw': None,
        'date_formatted': None,
        'date_confidence': 'none',
        'date_source': None,
        'page_image': None,
        'needs_visual_review': False,
        'notes': [],
    }


def process_pdf(pdf_path: str, output_dir: Path, pdf_index: int = 0) -> list[dict]:
    page_texts = extract_page_texts(pdf_path)
    if not page_texts:
        rec = _new_record(pdf_path)
        rec['needs_visual_review'] = True
        rec['notes'].append(
            'Could not extract any text from this PDF — it may be image-only, '
            'encrypted, or corrupt. Open it manually to read the name and date.'
        )
        return [rec]

    boundaries = detect_assignment_boundaries(page_texts)
    results = []

    for assign_idx, (start, end) in enumerate(boundaries):
        a: dict = _new_record(pdf_path, f"{start + 1}–{end + 1}")

        # First page → assignor name
        first_text = page_texts[start][1]
        a['assignor_page1'] = extract_assignor_from_page1(first_text)

        # Last page → printed name + date
        last_text = page_texts[end][1]
        char_count = len(last_text.replace(' ', '').replace('\n', ''))
        is_sparse = char_count < 60  # Likely a scanned page

        a['printed_name'] = extract_printed_name(last_text)
        date_raw, parsed, conf = find_date_in_text(last_text)

        if parsed and conf in ('high', 'medium'):
            a['date_raw'] = date_raw
            a['date_formatted'] = format_date(parsed)
            a['date_confidence'] = conf
            a['date_source'] = 'text'
            if conf == 'medium':
                a['notes'].append(
                    'Numeric date is ambiguous — assumed MM/DD/YYYY (US convention). '
                    'Foreign signers may use DD/MM/YYYY; verify against the rendered image.'
                )
        else:
            a['needs_visual_review'] = True
            a['date_source'] = 'none'
            if is_sparse:
                a['notes'].append('Page appears to be scanned — date must be read from image')
            else:
                a['notes'].append('Date not found in text layer — needs visual review')

        # Also flag sparse pages even when a date was found (may have missed printed name)
        if is_sparse and not a['needs_visual_review']:
            a['needs_visual_review'] = True
            a['notes'].append('Scanned page — verify name and date from image')

        # Render signature page image when needed
        if a['needs_visual_review'] or conf == 'medium':
            img_name = f"sig_{pdf_index}_{assign_idx}.png"
            img_path = output_dir / img_name
            if render_page_to_image(pdf_path, end, str(img_path)):
                a['page_image'] = str(img_path)
            else:
                a['notes'].append('Could not render page image — install pypdfium2 or pdf2image+poppler')

        # Best name: prefer printed name (it's from the actual signing), fall back to page-1 name
        a['best_name'] = a['printed_name'] or a['assignor_page1']
        if not a['best_name']:
            a['notes'].append('Could not extract inventor name from either page')

        results.append(a)

    return results


# ── Auto-detection of ADS vs. assignment ─────────────────────────────────────

def classify_pdf(pdf_path: str) -> str:
    """Return 'ads', 'assignment', or 'unknown'."""
    name = Path(pdf_path).name.lower()

    # Filename hints
    if re.search(r'\bads\b|application.?data.?sheet|pto.?aia.?14', name, re.I):
        return 'ads'
    if re.search(r'assign', name, re.I):
        return 'assignment'

    # Content sniff (first page only for speed)
    pages = extract_page_texts(pdf_path)
    if not pages:
        return 'unknown'

    first = pages[0][1][:800]
    if re.search(r'APPLICATION\s+DATA\s+SHEET|sfApplicantInformation|PTO/AIA/14', first, re.I):
        return 'ads'
    if _is_xfa_form(pdf_path):
        return 'ads'
    if re.search(r'PATENT\s+ASSIGNMENT|DEED\s+OF\s+ASSIGNMENT|\bASSIGNOR\b', first, re.I):
        return 'assignment'

    return 'unknown'


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description='Extract assignment data for USPTO Assignment Center'
    )
    parser.add_argument('--ads', metavar='ADS_PDF', help='Path to ADS PDF (optional)')
    parser.add_argument(
        '--output-dir', metavar='DIR',
        help='Directory for output images and JSON (default: temp directory)'
    )
    parser.add_argument(
        'pdfs', nargs='+', metavar='PDF',
        help='Assignment PDF path(s); or all PDFs if --ads not specified (will auto-classify)'
    )
    args = parser.parse_args()

    # Dependencies check
    missing = []
    if not HAS_PDFPLUMBER:
        missing.append('pdfplumber')
    if not HAS_PYPDF2:
        missing.append('PyPDF2')
    if missing:
        print(
            json.dumps({'error': f"Missing required packages: {', '.join(missing)}. "
                        f"Install with: pip install {' '.join(missing)} --break-system-packages"}),
            flush=True
        )
        sys.exit(1)

    # Output directory
    output_dir = Path(args.output_dir) if args.output_dir else Path(tempfile.mkdtemp(prefix='assign_'))
    output_dir.mkdir(parents=True, exist_ok=True)

    # Auto-classify if no --ads given
    ads_path = args.ads
    assignment_pdfs = []

    if ads_path:
        # Drop the ADS from the positional list if it was also passed there, so it
        # isn't processed as an assignment too.
        assignment_pdfs = []
        for p in args.pdfs:
            try:
                if os.path.exists(ads_path) and os.path.exists(p) and os.path.samefile(p, ads_path):
                    continue
            except OSError:
                pass
            assignment_pdfs.append(p)
    else:
        for p in args.pdfs:
            kind = classify_pdf(p)
            if kind == 'ads':
                ads_path = p
            else:
                assignment_pdfs.append(p)
        if not assignment_pdfs:
            print(json.dumps({'error': 'No assignment PDFs found — provide at least one assignment PDF'}), flush=True)
            sys.exit(1)

    result = {
        'output_dir': str(output_dir),
        'ads_path': ads_path,
        'ads_inventors': [],
        'assignment_count': 0,
        'assignments': [],
        'missing_packages': [] if HAS_PDFIUM else ['pypdfium2 (optional, for page image rendering)'],
    }

    # ADS
    if ads_path:
        result['ads_inventors'] = extract_ads_inventors(ads_path)

    # Assignments
    for pdf_idx, pdf_path in enumerate(assignment_pdfs):
        assignments = process_pdf(pdf_path, output_dir, pdf_idx)
        result['assignments'].extend(assignments)

    result['assignment_count'] = len(result['assignments'])

    # ADS name matching
    for a in result['assignments']:
        if result['ads_inventors'] and a.get('best_name'):
            matched, score = match_to_ads(a['best_name'], result['ads_inventors'])
            a['ads_match'] = matched
            a['ads_match_score'] = score
            # Thresholds mirror SKILL.md: >=0.6 confident, 0.3-0.6 weak, <0.3 none.
            if score < 0.3:
                a['notes'].append(
                    f"Name does NOT match any ADS inventor (closest: {matched}, score {score:.0%}) — verify"
                )
            elif score < 0.6:
                a['notes'].append(
                    f"Weak ADS match (closest: {matched}, score {score:.0%}) — verify name"
                )
        else:
            a['ads_match'] = None
            a['ads_match_score'] = None

    # Save JSON
    out_json = output_dir / 'assignments.json'
    out_json.write_text(json.dumps(result, indent=2), encoding='utf-8')
    result['json_path'] = str(out_json)

    print(json.dumps(result, indent=2), flush=True)
    print(f"\nOutput directory: {output_dir}", file=sys.stderr)


if __name__ == '__main__':
    main()
