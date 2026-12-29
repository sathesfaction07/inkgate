import logging
from collections import Counter

from ..config import Settings
from ..models import Blurb, Case, Decision, Status
from ..providers import get_provider
from ..providers.base import Provider
from ..providers.rules import RuleProvider
from ..templates.registry import TemplateRegistry
from ..templates.render import MissingVariablesError, render
from .gate import decide_status, objective_defects
from .guidelines import Guidelines

logger = logging.getLogger("blurb_gen")


class Pipeline:
    def __init__(
        self,
        cfg: Settings,
        registry: TemplateRegistry | None = None,
        guidelines: Guidelines | None = None,
        provider: Provider | None = None,
    ) -> None:
        self.cfg = cfg
        self.registry = registry or TemplateRegistry.load(cfg.templates_path)
        self.guidelines = guidelines or Guidelines.load(cfg.guidelines_path)
        self.provider = provider or get_provider(cfg.provider, cfg)
        self.fallback = RuleProvider()

    def generate(self, case: Case) -> Blurb:
        def failed(error: str, **known) -> Blurb:
            return Blurb(case_id=case.case_id, status=Status.FAILED, error=error, **known)

        if case.unknown_decision:
            return failed(
                f"unknown decision '{case.unknown_decision}'. "
                f"Use one of: {', '.join(d.value for d in Decision)}"
            )
        is_rules = self.provider.name == self.fallback.name
        warnings: list[str] = []
        classification = self.provider.classify(case, self.registry.all())
        if classification is None and not is_rules:
            classification = self.fallback.classify(case, self.registry.all())
            if classification is not None:
                warnings.append(self._fell_back("chose no template"))
        if classification is None:
            return failed("no template matched this case")

        template = self.registry.get(classification.template_id)
        if template is None:
            return failed(
                f"provider chose unknown template '{classification.template_id}'",
                decision=case.decision,
                classification_source=classification.source,
            )

        known = {
            "template_id": template.id,
            "template_version": template.version,
            "template_fingerprint": template.fingerprint,
            "guidelines_version": self.guidelines.version,
            # The decision is the case's own. A model only chooses among the wordings for it.
            "decision": case.decision or template.applies_to.decision,
            "classification_confidence": classification.confidence,
            "classification_source": classification.source,
        }
        if case.decision and template.applies_to.decision is not case.decision:
            return failed(
                f"provider chose '{template.id}', which announces "
                f"'{template.applies_to.decision.value}', but the decision is "
                f"'{case.decision.value}'",
                **known,
            )
        # Things that a person has to look at, whatever the scores say.
        must_check: list[str] = []
        if case.decision is None:
            must_check.append(
                f"the case has no decision; {classification.source} guessed "
                f"'{template.applies_to.decision.value}'"
            )

        try:
            text = render(template, case.variables())
        except MissingVariablesError as exc:
            return failed(str(exc), **known)

        report = self.provider.score(text, template, self.guidelines)
        if report is None:
            report = self.fallback.score(text, template, self.guidelines)
            warnings.append(self._fell_back("gave no score"))

        defects = objective_defects(text, template, self.guidelines, self._codes())
        status, issues = decide_status(
            confidence=classification.confidence,
            report=report,
            defects=defects + must_check,
            confidence_threshold=self.cfg.confidence_threshold,
            quality_threshold=self.cfg.quality_threshold,
        )
        return Blurb(
            case_id=case.case_id,
            status=status,
            text=text,
            quality_score=report.score,
            scored_by=report.scored_by,
            criteria=report.criteria,
            issues=issues + warnings,
            **known,
        )

    def _fell_back(self, what: str) -> str:
        reason = getattr(self.provider, "last_error", "")
        because = f" ({reason})" if reason else ""
        return f"provider '{self.provider.name}' {what}{because}, fell back to rules"

    def _codes(self) -> frozenset[str]:
        """The reason codes templates are chosen by. They are ours, not the merchant's."""
        reasons = (r for t in self.registry.all() for r in t.applies_to.reasons)
        return frozenset(r for r in reasons if "_" in r)

    def generate_batch(self, cases: list[Case]) -> list[Blurb]:
        results: list[Blurb] = []
        times = Counter(case.case_id for case in cases)
        for case in cases:
            try:
                blurb = self.generate(case)
            except Exception as exc:
                logger.error("case %s failed: %s", case.case_id, exc)
                blurb = Blurb(
                    case_id=case.case_id,
                    status=Status.FAILED,
                    error=f"{type(exc).__name__}: {exc}",
                )
            problem = ""
            if case.case_id == "UNKNOWN":
                problem = "the case has no id, so this message can't be traced"
            elif times[case.case_id] > 1:
                problem = f"case id '{case.case_id}' appears {times[case.case_id]} times"
            if problem:
                blurb.issues.append(problem)
                if blurb.status is Status.READY:
                    blurb.status = Status.NEEDS_REVIEW
            results.append(blurb)
        return results


def summarise(blurbs: list[Blurb]) -> dict[str, object]:
    written = [b for b in blurbs if b.text]
    return {
        "total": len(blurbs),
        "ready": sum(1 for b in blurbs if b.status is Status.READY),
        "needs_review": sum(1 for b in blurbs if b.status is Status.NEEDS_REVIEW),
        "failed": sum(1 for b in blurbs if b.status is Status.FAILED),
        "mean_quality": (
            round(sum(b.quality_score for b in written) / len(written), 1) if written else None
        ),
        "templates_used": sorted({b.template_id for b in blurbs if b.template_id}),
    }
