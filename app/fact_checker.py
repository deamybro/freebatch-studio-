"""Automated script fact-checking, claim auditing, and source-citation formatter.

Works fully inside the app on any device (desktop, mobile browser, VPS, or APK):
  - When Google AI is configured, ``GoogleAIClient.fact_check_script()`` uses
    Gemini (with Google Search grounding when supported, falling back cleanly
    to structured audit mode) to extract claims, verify dates/numbers/history,
    flag estimates or oversimplifications, and gather real source links.
  - When offline or unconfigured, ``audit_script_locally()`` runs a fast
    zero-network heuristic check flagging unattributed stats and superlatives.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_STAT_CLAIM_RE = re.compile(
    r"(?:[^.!?\n]*\b(?:\d+(?:[.,]\d+)?%|\$[\d,.]+[KMBkmb]?|\b(?:1[5-9]\d{2}|20\d{2})\b|"
    r"million|billion|trillion|studies? show|research shows|scientists say|"
    r"experts say|proven that|always|never|largest in the world|most fit)\b[^.!?\n]*[.!?]?)",
    re.IGNORECASE,
)

_VALID_VERDICTS = frozenset({
    "verified", "partially_true", "disputed", "unverified", "estimate",
})

_VALID_OVERALL = frozenset({
    "verified", "needs_review", "fiction_or_opinion",
})


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def build_fact_check_prompt(
    *,
    title: str,
    script: str,
    style_preset: str = "auto",
    language: str = "en",
) -> str:
    """Build a strict, citation-honest verification prompt for Gemini."""
    return f"""You are a rigorous documentary fact-checker and timeline editor.
Audit the factual claims inside the video script below.

RULES:
- Check dates, numbers, percentages, historical timelines, scientific claims, and comparisons.
- Flag oversimplifications, missing context, or misleading framing (do not rewrite a complex
  historical or scientific story into a false simple myth).
- NEVER invent fake studies, fake URLs, or fake sources. If you cannot verify a claim,
  mark its verdict as "unverified" or "estimate".
- If the script is purely original fiction/storytelling with no real-world factual claims,
  return overall_status = "fiction_or_opinion" and claims = [].
- Respond in {language} as strict JSON matching this structure:
{{
  "overall_status": "verified" | "needs_review" | "fiction_or_opinion",
  "summary": "1-2 concise sentences summarizing accuracy and any edits needed.",
  "claims": [
    {{
      "claim": "Exact short claim quoted or summarized from the script",
      "verdict": "verified" | "partially_true" | "disputed" | "unverified" | "estimate",
      "correction": "Concrete safer wording or correction if needed, else empty string",
      "evidence_note": "Brief explanation of what is verified or missing"
    }}
  ]
}}

STYLE: {style_preset}
TITLE: {title}

SCRIPT:
{script[:24000]}
"""


def extract_grounding_sources(response: dict[str, Any]) -> list[dict[str, str]]:
    """Extract deduplicated real web citations from Gemini Search grounding metadata."""
    sources: list[dict[str, str]] = []
    seen: set[str] = set()
    for candidate in response.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        meta = candidate.get("groundingMetadata") or {}
        if not isinstance(meta, dict):
            continue
        for chunk in meta.get("groundingChunks") or []:
            if not isinstance(chunk, dict):
                continue
            web = chunk.get("web") or {}
            if not isinstance(web, dict):
                continue
            url = str(web.get("uri") or web.get("url") or "").strip()
            title = str(web.get("title") or url).strip()
            if not url or not url.startswith(("https://", "http://")):
                continue
            if url in seen:
                continue
            seen.add(url)
            sources.append({"title": title[:160], "url": url[:500]})
    return sources[:20]


def normalize_fact_check_report(
    raw_text: str,
    *,
    sources: list[dict[str, str]] | None = None,
    grounded: bool = False,
    model: str = "",
) -> dict[str, Any]:
    """Parse and sanitize model JSON into a guaranteed safe report dict."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start : end + 1]
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("fact-check result must be a JSON object")

    raw_claims = data.get("claims") or []
    claims: list[dict[str, str]] = []
    for item in raw_claims[:25]:
        if not isinstance(item, dict):
            continue
        claim_text = str(item.get("claim") or "").strip()[:300]
        if not claim_text:
            continue
        verdict = str(item.get("verdict") or "unverified").strip().lower()
        if verdict not in _VALID_VERDICTS:
            verdict = "unverified"
        claims.append({
            "claim": claim_text,
            "verdict": verdict,
            "correction": str(item.get("correction") or "").strip()[:400],
            "evidence_note": str(item.get("evidence_note") or "").strip()[:400],
        })

    overall = str(data.get("overall_status") or "").strip().lower()
    if overall not in _VALID_OVERALL:
        if any(c["verdict"] in {"partially_true", "disputed", "unverified"} for c in claims):
            overall = "needs_review"
        elif claims:
            overall = "verified"
        else:
            overall = "fiction_or_opinion"

    safe_sources = [
        {"title": str(s.get("title") or s.get("url") or "")[:160], "url": str(s.get("url") or "")[:500]}
        for s in (sources or [])
        if isinstance(s, dict) and str(s.get("url") or "").startswith(("https://", "http://"))
    ]
    return {
        "overall_status": overall,
        "summary": str(data.get("summary") or "").strip()[:600]
        or ("No major factual issues flagged." if overall == "verified" else "Review flagged claims before publishing."),
        "claims": claims,
        "sources": safe_sources,
        "grounded": bool(grounded),
        "model": str(model or "")[:120],
        "checked_at": _now_iso(),
    }


def audit_script_locally(title: str, script: str) -> dict[str, Any]:
    """Zero-network fallback audit highlighting stats/dates needing verification."""
    text = (script or "").strip()
    if not text:
        return {
            "overall_status": "fiction_or_opinion",
            "summary": "No spoken script supplied to audit.",
            "claims": [],
            "sources": [],
            "grounded": False,
            "model": "local-heuristic",
            "checked_at": _now_iso(),
        }
    matches: list[dict[str, str]] = []
    seen: set[str] = set()
    for m in _STAT_CLAIM_RE.finditer(text):
        snippet = " ".join(m.group(0).split()).strip()[:260]
        key = snippet.lower()
        if not snippet or key in seen:
            continue
        seen.add(key)
        matches.append({
            "claim": snippet,
            "verdict": "unverified",
            "correction": "Verify this number/date/claim against a primary source or label it as an estimate.",
            "evidence_note": "Flagged offline by local heuristic checker (no web search performed).",
        })
        if len(matches) >= 12:
            break
    if not matches:
        return {
            "overall_status": "fiction_or_opinion",
            "summary": f"No obvious numeric/dated factual claims detected in '{title}'.",
            "claims": [],
            "sources": [],
            "grounded": False,
            "model": "local-heuristic",
            "checked_at": _now_iso(),
        }
    return {
        "overall_status": "needs_review",
        "summary": f"Found {len(matches)} claim(s) containing numbers, dates, or superlatives. Run online fact-check or verify sources before publishing.",
        "claims": matches,
        "sources": [],
        "grounded": False,
        "model": "local-heuristic",
        "checked_at": _now_iso(),
    }


def format_sources_txt(report: dict[str, Any], title: str) -> str:
    """Format a clean description-ready ``sources.txt`` credits/verification sheet."""
    lines = [
        f"Sources & Fact-Check Notes — {title}",
        f"Status: {report.get('overall_status', 'unverified')} "
        f"(grounded: {'yes' if report.get('grounded') else 'no'}, checked: {report.get('checked_at', '')})",
        "",
    ]
    summary = str(report.get("summary") or "").strip()
    if summary:
        lines.extend([summary, ""])
    claims = report.get("claims") or []
    if claims:
        lines.append("Reviewed Claims:")
        for idx, item in enumerate(claims, start=1):
            lines.append(f"  {idx}. [{item.get('verdict', 'unverified').upper()}] {item.get('claim', '')}")
            if item.get("correction"):
                lines.append(f"     Suggested wording: {item['correction']}")
            if item.get("evidence_note"):
                lines.append(f"     Note: {item['evidence_note']}")
        lines.append("")
    sources = report.get("sources") or []
    if sources:
        lines.append("Referenced Sources:")
        for item in sources:
            lines.append(f"  - {item.get('title', item.get('url', ''))}: {item.get('url', '')}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_sources_txt(report: dict[str, Any] | None, title: str, destination: Path) -> Path | None:
    """Write ``sources.txt`` beside ``final.mp4`` when a fact-check report exists."""
    if not report or not isinstance(report, dict):
        return None
    if not report.get("claims") and not report.get("sources") and not report.get("summary"):
        return None
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(format_sources_txt(report, title), encoding="utf-8")
    return destination
