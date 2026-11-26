"""Parse the NatGas Central Daily Fundamentals Report PDF into a structured
payload + persist to `daily_fundamentals` table.

Two extraction paths:

1. **Text-PDF regex path** (legacy): pypdf extracts text → regexes pull
   structured fields. Used when NatGas Central serves a text-based PDF (the
   original site downloads).

2. **Image-PDF vision path** (2026-05-22): when NatGas Central removes user
   downloads and the user has to print-to-PDF from the browser, the result
   is a fully image-based PDF (no text layer). We fall back to converting
   each page to JPEG via `pdftoppm` and using the Claude Agent SDK with the
   Read tool — Claude's native vision processes the images and returns
   structured JSON.

Selection: regex first (cheap, fast). If fewer than 4 structured fields
extracted, fall back to vision.

The schema returned is identical across both paths; downstream consumers
(advisor, intraday tool) don't need to care which path produced the data.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import tempfile
from datetime import date, datetime
from io import BytesIO
from typing import Any

from pypdf import PdfReader

from ..db import execute, fetchone

log = logging.getLogger(__name__)


def extract_text(pdf_bytes: bytes) -> str:
    """Extract plain text from the PDF. Returns empty string on failure."""
    try:
        reader = PdfReader(BytesIO(pdf_bytes))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as e:
        log.warning("pypdf extract failed: %s", e)
        return ""


def _find_float(text: str, pattern: str, group: int = 1) -> float | None:
    """Run pattern, return float of `group`. Returns None if not found / unparsable."""
    m = re.search(pattern, text, re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    raw = m.group(group).replace(",", "").strip()
    try:
        return float(raw)
    except ValueError:
        return None


def _find_int(text: str, pattern: str, group: int = 1) -> int | None:
    f = _find_float(text, pattern, group)
    return int(f) if f is not None else None


def _parse_data_date(text: str) -> str | None:
    """Try to find 'Data Date: Apr 30, 2026' or similar.

    pypdf occasionally inserts stray spaces inside words during PDF text
    extraction (e.g. 'May 01, 2026' becomes 'M ay 01, 2026' on certain PDFs).
    The capture group allows internal whitespace inside the month name and
    strips it before parsing.
    """
    m = re.search(
        r"Data\s+Date[:\s]+([A-Za-z][A-Za-z\s]*?)\s+(\d{1,2}),?\s+(\d{4})",
        text,
    )
    if not m:
        return None
    month = m.group(1).replace(" ", "").strip()
    day = m.group(2)
    year = m.group(3)
    raw = f"{month} {day} {year}"
    for fmt in ("%b %d %Y", "%B %d %Y"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_outlook(text: str, label: str) -> dict[str, Any]:
    """Parse a single 'Next 1-3 Months / 6 Months / 12 Months' block:
       BEARISH 58% confidence (or BULLISH / NEUTRAL).

    Tricky: each outlook block lists 'Bear / Neutral / Bull' as gauge labels
    BEFORE the actual ALL-CAPS verdict, so we must match only ALL-CAPS verdicts
    (case-sensitive) to avoid capturing the gauge label.
    """
    # Accept ASCII '-', unicode minus '−', em/en dash, etc. between the digits.
    label_pattern = label.replace("-", r"[\-‐-―−]")
    section_re = (
        r"Next\s+" + label_pattern
        + r"\s+(?:Months?|Month)?[\s\S]{0,1000}?\b(BULLISH|BEARISH|NEUTRAL)\b"
        + r"[\s\S]{0,80}?(\d+)\s*%\s*confidence"
    )
    # Case-SENSITIVE: only match the all-caps verdict (the gauge labels are mixed-case)
    m = re.search(section_re, text)
    if not m:
        return {"bias": None, "confidence_pct": None}
    return {
        "bias": m.group(1).upper(),
        "confidence_pct": int(m.group(2)),
    }


# Forward curve: pattern looks like "May 2026 $2.559" repeated
_FWD_CURVE_RE = re.compile(
    r"((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w*\s+\d{4})\s*\$?([\d.]+)",
    re.IGNORECASE,
)


def _parse_forward_curve(text: str) -> list[dict[str, Any]]:
    """Find the 'Forward Curve (Next 6 Months)' block and parse month/price pairs."""
    block_re = re.compile(
        r"Forward Curve[^.]*?(?:Next \d+ Months?|Curve)[\s\S]{0,800}",
        re.IGNORECASE,
    )
    m = block_re.search(text)
    block = m.group(0) if m else text  # fallback: scan whole doc
    pairs = []
    for mm in _FWD_CURVE_RE.finditer(block):
        try:
            pairs.append({"month": mm.group(1).strip(), "price": float(mm.group(2))})
        except ValueError:
            continue
        if len(pairs) >= 6:
            break
    return pairs


def parse_natgas_central_pdf(text: str) -> dict[str, Any]:
    """Best-effort structured extraction. Missing fields = None; never raises."""
    if not text:
        return {}

    out: dict[str, Any] = {
        "report_date":           _parse_data_date(text),
        "production_bcf_d":      _find_float(text, r"Production\s*\(Initial\)\s*([\d.,]+)\s*BCF/d"),
        "lng_exports_bcf_d":     _find_float(text, r"LNG\s+Exports\s+([\d.,]+)\s*BCF/d"),
        "total_supply_bcf":      _find_float(text, r"Total\s+Supply\s+([\d.,]+)\s*BCF"),
        "total_demand_bcf":      _find_float(text, r"Total\s+Demand\s+([\d.,]+)\s*BCF"),
        "powerburn_bcf_d":       _find_float(text, r"(?:Power\s*Burn|POWER\s+CURRENT)\s*[\s\S]{0,30}?([\d.,]+)\s*BCF"),
        "storage_level_bcf":     _find_int(text,   r"Storage[\s\S]{0,100}?CURRENT\s*([\d.,]+)\s*BCF"),
        "storage_vs_5yr_bcf":    _find_int(text,   r"VS\s+5[\-‐-―]YR\s+AVG\s*([\d.,]+)\s*BCF"),
        "front_month_price":    _find_float(text, r"FRONT\s+MONTH\s*\$?([\d.]+)"),
        "front_next_spread":     _find_float(text, r"FRONT[\-‐-―]NEXT\s+SPREAD\s*([\d.]+)"),
        "ttf_price":             _find_float(text, r"Dutch\s+TTF[\s\S]{0,30}?TTF=F\s*([\d.]+)"),
        "forward_curve":         _parse_forward_curve(text),
        "outlook_1_3m":          _parse_outlook(text, "1-3"),
        "outlook_6m":            _parse_outlook(text, "6"),
        "outlook_12m":           _parse_outlook(text, "12"),
    }
    return out


# ─── Vision-based extraction (image-PDF fallback) ────────────────────────────

# Pages and the fields each carries. The image-based PDF from the browser print
# follows the same multi-page layout as the original; if NatGas Central ever
# changes the layout, update these page numbers.
_VISION_PAGE_PROMPTS: list[tuple[str, str]] = [
    ("01",
     "Read {path}. NatGas Central Daily Report — page 1. Page 1 contains the four "
     "headline metric cards (Production, LNG Exports, Total Supply, Total Demand), "
     "the Data Date header, AND at the BOTTOM the 'Next 1-3 Months' outlook gauge "
     "with a BULLISH/BEARISH/NEUTRAL label and confidence %. Return ONLY this JSON "
     "(no markdown fence, no extra commentary):\n"
     '{"report_date": "YYYY-MM-DD", "production_bcf_d": float, "lng_exports_bcf_d": float, '
     '"total_supply_bcf": float, "total_demand_bcf": float, '
     '"outlook_1_3m": {"bias": "BULLISH|BEARISH|NEUTRAL", "confidence_pct": int}}\n'
     "Numbers appear as '107.0 BCF/d', '111.2 BCF'. Read the gauge's confidence % "
     "carefully — it's small text under the dial. Use null if a field isn't visible. "
     "Just the JSON object."),
    ("02",
     "Read {path}. NatGas Central report — page 2 contains BOTH the 'Next 3-6 Months' "
     "AND the 'Next 6-12 Months' outlook sections, each with a semicircular gauge "
     "(BULLISH = green, BEARISH = red, NEUTRAL = yellow) and a confidence percentage "
     "below the gauge label. The 3-6 Months section is in the upper half of the page, "
     "the 6-12 Months section is in the lower half. Return ONLY this JSON:\n"
     '{"outlook_6m": {"bias": "BULLISH|BEARISH|NEUTRAL", "confidence_pct": int}, '
     '"outlook_12m": {"bias": "BULLISH|BEARISH|NEUTRAL", "confidence_pct": int}, '
     '"commentary_p2": "all prose commentary visible on this page (bullets + paragraphs from both sections)"}\n'
     "outlook_6m maps to 'Next 3-6 Months'. outlook_12m maps to 'Next 6-12 Months'. "
     "Read each confidence percentage precisely. Just the JSON object."),
    ("06",
     "Read {path}. NatGas Central report — Storage section. Return ONLY:\n"
     '{"storage_level_bcf": int, "storage_vs_5yr_bcf": int}\n'
     "Values labeled CURRENT and VS 5-YR AVG. Preserve sign (negative if below 5yr avg, "
     "positive if above). Just the JSON."),
    ("08",
     "Read {path}. NatGas Central report — Power Burn section. Return ONLY:\n"
     '{"powerburn_bcf_d": float}\n'
     "Value labeled CURRENT under 'Power Burn' header (e.g. '29.30 BCF/d'). Just the JSON."),
    ("10",
     "Read {path}. NatGas Central report — International Markets + Natural Gas Futures Analysis. "
     "Return ONLY:\n"
     '{"front_month_price": float, "front_next_spread": float, "ttf_price": float, '
     '"forward_curve": [{"month": "Mon YYYY", "price": float}, ...]}\n'
     "ttf_price is the Dutch TTF first numeric column from the International Markets table row. "
     "forward_curve is the 'Forward Curve (Next 6 Months)' panel with month + price cards. "
     "Just the JSON."),
]


def _extract_json_block(text: str) -> dict | None:
    """Pull the JSON object out of the agent's final text (markdown-fenced or bare)."""
    txt = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, re.DOTALL)
    if m:
        candidate = m.group(1)
    elif txt.startswith("{") and txt.endswith("}"):
        candidate = txt
    else:
        i, j = txt.find("{"), txt.rfind("}")
        candidate = txt[i:j + 1] if i >= 0 and j > i else ""
    if not candidate:
        return None
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        return None


async def _run_agent_query(prompt: str, max_attempts: int = 2) -> dict | None:
    """One-shot agent query (Read tool only) → parsed JSON dict, or None on failure.

    Retries up to `max_attempts` times on transport-level subprocess crashes
    (claude_agent_sdk's bundled CLI occasionally exits with code 1 mid-stream;
    a fresh subprocess almost always recovers).
    """
    # Imports kept inside the function so the legacy regex path doesn't pay the
    # claude-agent-sdk import cost unless we actually need vision.
    from claude_agent_sdk import (
        AssistantMessage,
        ClaudeAgentOptions,
        TextBlock,
        query,
    )

    options = ClaudeAgentOptions(
        model="claude-sonnet-4-6",
        max_turns=3,
        allowed_tools=["Read"],
        cwd="/var/www/api/claude-sdk-agent",
    )

    for attempt in range(1, max_attempts + 1):
        final_text = ""
        try:
            async for msg in query(prompt=prompt, options=options):
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock):
                            final_text = block.text
        except Exception as e:
            log.warning("vision agent query attempt %d/%d failed: %s: %s",
                        attempt, max_attempts, type(e).__name__, e)
            if attempt < max_attempts:
                continue
            return None
        parsed = _extract_json_block(final_text)
        if parsed is not None:
            # Diagnostic: if any required field is null/UNKNOWN, log the raw response
            # so we can see what Claude actually saw on the image.
            for v in parsed.values():
                if isinstance(v, dict) and (v.get("bias") in (None, "UNKNOWN") or v.get("confidence_pct") is None):
                    log.warning("vision query returned null/UNKNOWN — raw response (first 600 chars): %s",
                                final_text[:600].replace("\n", " "))
                    break
            return parsed
        # Got text but couldn't parse JSON — retry once
        log.warning("vision agent query attempt %d/%d: no JSON in response (got %d chars): %s",
                    attempt, max_attempts, len(final_text), final_text[:300].replace("\n", " "))
        if attempt >= max_attempts:
            return None
    return None


async def extract_via_vision_async(pdf_bytes: bytes) -> dict[str, Any]:
    """Convert each critical page to JPEG via pdftoppm, then have the Claude Agent
    SDK read the images (native vision) and aggregate the structured fields.

    Returns the same dict shape as parse_natgas_central_pdf() plus a
    `commentary_text` field aggregated from the per-page prose.

    Falls back to {} on any error so the caller can decide what to do.
    """
    try:
        with tempfile.TemporaryDirectory(prefix="natgas_vision_") as tmpdir:
            pdf_path = os.path.join(tmpdir, "input.pdf")
            with open(pdf_path, "wb") as f:
                f.write(pdf_bytes)

            # Render at 150 DPI — high enough for confident OCR of small text
            # (gauge confidence %, table values) while keeping each JPEG well
            # under the agent SDK's 1MB stdio buffer.
            proc = subprocess.run(
                ["pdftoppm", "-jpeg", "-r", "150", "-jpegopt", "quality=85",
                 pdf_path, os.path.join(tmpdir, "page")],
                capture_output=True, timeout=90,
            )
            if proc.returncode != 0:
                log.warning("pdftoppm failed (rc=%s): %s", proc.returncode,
                            proc.stderr.decode("utf-8", "ignore")[:500])
                return {}

            aggregated: dict[str, Any] = {}
            commentary_chunks: list[str] = []

            for page_label, prompt_tpl in _VISION_PAGE_PROMPTS:
                page_path = os.path.join(tmpdir, f"page-{page_label}.jpg")
                if not os.path.exists(page_path):
                    log.debug("page %s missing — skipping", page_label)
                    continue
                # NB: .replace() (not .format()) because the prompt templates
                # contain JSON `{}` literals that would break str.format().
                prompt = prompt_tpl.replace("{path}", page_path)
                result = await _run_agent_query(prompt)
                if not result:
                    log.warning("vision extraction returned no JSON for page %s", page_label)
                    continue
                # Per-page diagnostic — log what we got (sans commentary)
                slim = {k: v for k, v in result.items() if not k.startswith("commentary")}
                log.info("vision page %s extracted: %s", page_label, json.dumps(slim, default=str))
                # Strip per-page commentary keys, aggregate into one
                for k in ("commentary_p2", "commentary_p3", "commentary_text"):
                    chunk = result.pop(k, None)
                    if chunk:
                        commentary_chunks.append(chunk)
                aggregated.update(result)

            if commentary_chunks:
                aggregated["commentary_text"] = "\n\n".join(commentary_chunks)
            return aggregated
    except Exception as e:
        log.exception("vision extraction failed: %s: %s", type(e).__name__, e)
        return {}


def _count_extracted(d: dict[str, Any]) -> int:
    """Count non-null structured fields (excludes commentary)."""
    n = 0
    for k, v in d.items():
        if k == "commentary_text":
            continue
        if v is None or v == [] or v == "":
            continue
        if isinstance(v, dict):
            if any(vv is not None for vv in v.values()):
                n += 1
        else:
            n += 1
    return n


def save_to_db(
    *,
    instrument: str,
    raw_text: str,
    extracted: dict[str, Any],
    source: str = "natgas_central",
    uploaded_by: str | None = None,
) -> int:
    """Insert a daily_fundamentals row. Returns inserted id (or 0 on error)."""
    report_date_str = extracted.get("report_date")
    if report_date_str:
        try:
            report_date = date.fromisoformat(report_date_str)
        except ValueError:
            report_date = date.today()
    else:
        report_date = date.today()

    # Idempotent-ish: if a row already exists for (instrument, report_date, source),
    # update it rather than insert duplicate. This way users can re-upload the same
    # day's PDF after a correction without polluting the table.
    existing = fetchone(
        "SELECT id FROM daily_fundamentals WHERE instrument = ? AND report_date = ? AND source = ?",
        (instrument, report_date, source),
    )
    extracted_json = json.dumps(extracted, default=str)

    if existing:
        execute(
            "UPDATE daily_fundamentals SET raw_text = ?, extracted_json = ?, "
            "uploaded_at = SYSUTCDATETIME(), uploaded_by = ? WHERE id = ?",
            (raw_text, extracted_json, uploaded_by, int(existing["id"])),
        )
        return int(existing["id"])

    # Insert new row. We can't easily fetch IDENTITY back through our `execute()`
    # helper; just return 0 for new inserts (caller doesn't need it for advisor flow).
    execute(
        "INSERT INTO daily_fundamentals (instrument, report_date, source, raw_text, "
        "extracted_json, uploaded_by) VALUES (?, ?, ?, ?, ?, ?)",
        (instrument, report_date, source, raw_text, extracted_json, uploaded_by),
    )
    return 0


def parse_and_save(
    pdf_bytes: bytes,
    *,
    instrument: str = "NATURALGAS",
    uploaded_by: str | None = None,
) -> dict[str, Any]:
    """Full pipeline: bytes → text → structured → DB. Returns the structured dict
    plus a `raw_text_len` field so the caller can sanity-check extraction worked.

    If the parser fails to extract `report_date` from the PDF text, fall back
    to today's date in the response so the UI doesn't show "null". The DB save
    already does this fallback for the `report_date` column.
    """
    raw_text = extract_text(pdf_bytes)
    if not raw_text:
        return {"error": "pdf_extract_failed", "raw_text_len": 0}
    extracted = parse_natgas_central_pdf(raw_text)
    save_to_db(
        instrument=instrument,
        raw_text=raw_text,
        extracted=extracted,
        uploaded_by=uploaded_by,
    )
    if not extracted.get("report_date"):
        extracted["report_date"] = date.today().isoformat()
    extracted["raw_text_len"] = len(raw_text)
    return extracted


async def parse_and_save_async(
    pdf_bytes: bytes,
    *,
    instrument: str = "NATURALGAS",
    uploaded_by: str | None = None,
) -> dict[str, Any]:
    """Async pipeline with vision fallback. Use this from FastAPI endpoints.

    Flow:
      1. pypdf text extraction → regex parse (legacy text-PDF path)
      2. If < 4 structured fields extracted, fall back to vision (image-PDF path)
      3. Persist whichever result is richer; commentary_text becomes raw_text
         for the advisor's prose reads.
    """
    raw_text = extract_text(pdf_bytes)
    extracted = parse_natgas_central_pdf(raw_text) if raw_text else {}

    if _count_extracted(extracted) < 4:
        log.info("Regex extraction yielded only %d fields (raw_text=%d chars) — "
                 "trying vision fallback", _count_extracted(extracted), len(raw_text))
        vision_result = await extract_via_vision_async(pdf_bytes)
        if _count_extracted(vision_result) > _count_extracted(extracted):
            extracted = vision_result
            # If we have vision-extracted commentary, treat it as the raw_text
            # for the advisor (which reads raw_text for prose nuance).
            if extracted.get("commentary_text"):
                raw_text = extracted["commentary_text"]
            log.info("Vision extraction succeeded: %d fields", _count_extracted(extracted))
        else:
            log.warning("Vision extraction did not improve over regex (%d vs %d) — "
                        "keeping regex result", _count_extracted(vision_result),
                        _count_extracted(extracted))

    save_to_db(
        instrument=instrument,
        raw_text=raw_text,
        extracted=extracted,
        uploaded_by=uploaded_by,
    )
    if not extracted.get("report_date"):
        extracted["report_date"] = date.today().isoformat()
    extracted["raw_text_len"] = len(raw_text)
    return extracted


def get_latest(instrument: str, source: str = "natgas_central") -> dict[str, Any] | None:
    """Fetch the most recent daily_fundamentals row for this instrument."""
    row = fetchone(
        "SELECT TOP 1 instrument, report_date, source, raw_text, extracted_json, "
        "uploaded_at FROM daily_fundamentals "
        "WHERE instrument = ? AND source = ? ORDER BY report_date DESC, uploaded_at DESC",
        (instrument, source),
    )
    if not row:
        return None
    extracted = {}
    if row.get("extracted_json"):
        try:
            extracted = json.loads(row["extracted_json"])
        except json.JSONDecodeError:
            extracted = {}
    return {
        "instrument": row["instrument"],
        "report_date": row["report_date"].isoformat() if row.get("report_date") else None,
        "source": row["source"],
        "raw_text": row.get("raw_text") or "",
        "extracted": extracted,
        "uploaded_at": row["uploaded_at"].isoformat() if row.get("uploaded_at") else None,
    }


__all__ = [
    "extract_text", "parse_natgas_central_pdf", "save_to_db",
    "parse_and_save", "parse_and_save_async",
    "extract_via_vision_async", "get_latest",
]
