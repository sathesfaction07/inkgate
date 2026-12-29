import re

from ..models import QualityReport, Status
from ..templates.registry import Template
from ..templates.render import contains, leftover_placeholders
from .guidelines import Guidelines

INTERNAL_CODE = re.compile(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b")


def objective_defects(
    text: str,
    template: Template,
    guidelines: Guidelines,
    internal_codes: frozenset[str] = frozenset(),
) -> list[str]:
    defects: list[str] = []

    leftover = leftover_placeholders(text)
    if leftover:
        defects.append(f"unfilled placeholders remain: {sorted(leftover)}")

    for phrase in guidelines.banned_phrases:
        if contains(text, phrase):
            defects.append(f"banned phrase present: '{phrase}'")

    codes = sorted(set(INTERNAL_CODE.findall(text)) & internal_codes)
    if codes:
        defects.append(f"internal code shown to the merchant: {codes}")

    if not text.strip():
        defects.append("rendered text is empty")

    if len(text) > template.length.max_chars:
        defects.append(
            f"length {len(text)} exceeds template maximum {template.length.max_chars}"
        )

    return defects


def decide_status(
    confidence: float,
    report: QualityReport,
    defects: list[str],
    confidence_threshold: float,
    quality_threshold: float,
) -> tuple[Status, list[str]]:
    issues = list(report.issues)
    status = Status.READY

    for defect in defects:
        if defect not in issues:
            issues.append(defect)

    if defects:
        status = Status.NEEDS_REVIEW

    if confidence < confidence_threshold:
        status = Status.NEEDS_REVIEW
        issues.append(
            f"classification confidence {confidence:.0f} below threshold "
            f"{confidence_threshold:.0f}"
        )

    if report.score < quality_threshold:
        status = Status.NEEDS_REVIEW
        issues.append(
            f"quality score {report.score:.0f} below threshold {quality_threshold:.0f}"
        )

    return status, issues
