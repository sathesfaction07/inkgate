"""Faults found by reading the code and using the program, after the first tests all passed."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from blurb_gen.cli import main
from blurb_gen.config import Settings
from blurb_gen.core.gate import objective_defects
from blurb_gen.core.guidelines import Guidelines
from blurb_gen.core.pipeline import Pipeline, summarise
from blurb_gen.io import load_cases, write_csv
from blurb_gen.models import Case, Classification, Decision, Status
from blurb_gen.providers import llm
from blurb_gen.providers.rules import RuleProvider
from blurb_gen.templates.registry import TemplateRegistry
from blurb_gen.templates.render import render

DATA = Path(__file__).resolve().parents[2] / "data"


@pytest.fixture
def shipped() -> Settings:
    return Settings(
        templates_path=DATA / "templates.yaml", guidelines_path=DATA / "guidelines.yaml"
    )


def case(**changed) -> Case:
    fields = {
        "case_id": "C-1", "merchant_name": "Acme", "product_id": "SKU-1",
        "decision": Decision.REJECT, "reason": "missing_docs: no test report",
    }
    return Case(**{**fields, **changed})


class Chooses(RuleProvider):
    """A model that picks this template, whatever the case says."""

    name = "model"

    def __init__(self, template_id: str, decision: Decision) -> None:
        self.answer = Classification(
            template_id=template_id, decision=decision, confidence=99, source="model"
        )

    def classify(self, case, templates):
        return self.answer


class Replies(llm.LlmProvider):
    """An LLM provider whose model gives these replies in turn. An exception is raised."""

    name = "model"

    def __init__(self, *replies) -> None:
        self.replies = list(replies)
        self.asked: list[str] = []

    def is_available(self) -> bool:
        return True

    def _call(self, system: str, user: str) -> str:
        self.asked.append(user)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


CHOICE = json.dumps(
    {"template_id": "reject_missing_documentation", "decision": "reject", "confidence": 95}
)


class TestTheModelMayNotChangeTheDecision:
    def test_a_rejected_merchant_is_never_told_approved(self, shipped):
        model = Chooses("approve_standard", Decision.APPROVE)
        blurb = Pipeline(shipped, provider=model).generate(case())
        assert blurb.status is Status.FAILED
        assert blurb.text == ""
        assert "the decision is 'reject'" in blurb.error

    def test_a_guessed_decision_is_never_ready(self, shipped):
        model = Chooses("approve_standard", Decision.APPROVE)
        blurb = Pipeline(shipped, provider=model).generate(case(decision=None))
        assert blurb.status is Status.NEEDS_REVIEW
        assert "guessed" in " ".join(blurb.issues)


class TestTheModelsReplies:
    @pytest.mark.parametrize("score", ['"high"', "NaN", "true", "null"])
    def test_a_score_that_is_no_number_falls_back_to_the_rules(self, shipped, score):
        model = Replies(CHOICE, f'{{"score": {score}}}')
        blurb = Pipeline(shipped, provider=model).generate(case())
        assert blurb.scored_by == "rules"
        assert blurb.status is Status.READY

    def test_the_word_false_does_not_pass_a_criterion(self, shipped):
        reply = {"score": 90, "criteria": [{"criterion": "tone", "passed": "false"}]}
        model = Replies(CHOICE, json.dumps(reply))
        assert not Pipeline(shipped, provider=model).generate(case()).criteria[0].passed

    def test_a_reply_that_is_a_list_is_not_a_crash(self, shipped):
        blurb = Pipeline(shipped, provider=Replies("[1]", "[2]")).generate(case())
        assert blurb.classification_source == blurb.scored_by == "rules"

    def test_a_failed_call_is_named_on_the_message(self, shipped):
        model = Replies(RuntimeError("no credentials"), RuntimeError("no credentials"))
        issues = " ".join(Pipeline(shipped, provider=model).generate(case()).issues)
        assert "chose no template (RuntimeError: no credentials)" in issues
        assert "gave no score (RuntimeError: no credentials)" in issues

    def test_an_approval_is_not_judged_for_lacking_a_way_to_contest_it(self, shipped):
        choice = {"template_id": "approve_standard", "decision": "approve", "confidence": 95}
        model = Replies(json.dumps(choice), '{"score": 90}')
        Pipeline(shipped, provider=model).generate(case(decision=Decision.APPROVE))
        assert "recourse" not in model.asked[1]


class TestEmptyFields:
    def test_a_missing_name_fails_instead_of_greeting_merchant(self, shipped, tmp_path):
        (tmp_path / "c.csv").write_text(
            "case_id,merchant_name,product_id,decision,reason\nC-1,,SKU-1,approve,\n"
        )
        blurb = Pipeline(shipped).generate(load_cases(tmp_path / "c.csv")[0])
        assert blurb.status is Status.FAILED
        assert "merchant_name" in blurb.error

    def test_asking_for_more_information_says_what_is_needed(self, shipped):
        pipeline = Pipeline(shipped)
        told = pipeline.generate(case(decision=Decision.NEED_INFO, reason="a photo of the label"))
        assert "a photo of the label" in told.text
        untold = pipeline.generate(case(decision=Decision.NEED_INFO, reason=""))
        assert untold.status is Status.FAILED

    def test_an_unknown_decision_is_named(self, shipped, tmp_path):
        (tmp_path / "c.csv").write_text("case_id,decision\nC-1,rejected\n")
        blurb = Pipeline(shipped).generate(load_cases(tmp_path / "c.csv")[0])
        assert "unknown decision 'rejected'" in blurb.error


class TestInternalCodes:
    def test_the_code_chooses_the_template_and_is_not_shown(self, shipped):
        blurb = Pipeline(shipped).generate(case())
        assert blurb.template_id == "reject_missing_documentation"
        assert "What we found: no test report" in blurb.text

    def test_a_code_in_the_middle_is_stopped(self, shipped):
        blurb = Pipeline(shipped).generate(case(reason="closed as missing_docs by the team"))
        assert blurb.status is Status.NEEDS_REVIEW
        assert "internal code" in " ".join(blurb.issues)

    def test_a_product_id_with_an_underscore_is_not_a_code(self, shipped):
        assert Pipeline(shipped).generate(case(product_id="sku_1")).status is Status.READY


class TestReadingTheText:
    @pytest.mark.parametrize(
        "text", ["and we\nguarantee it", "and we  guarantee it", "and we **guarantee** it",
                 "and WE\u00a0GUARANTEE it", "and we guar\u200bantee it"],
    )
    def test_a_banned_phrase_is_found_however_it_is_laid_out(self, registry, guidelines, text):
        defects = objective_defects(text, registry.all()[0], guidelines)
        assert any("banned" in d for d in defects)

    def test_a_marker_inside_another_word_does_not_count(self, shipped):
        guidelines = Guidelines.load(shipped.guidelines_path)
        template = TemplateRegistry.load(shipped.templates_path).get("approve_standard")
        report = RuleProvider().score("The Delhi office approved it.", template, guidelines)
        assert "has_greeting" in report.failed_criteria

    def test_unexpired_is_not_expired(self, shipped):
        registry = TemplateRegistry.load(shipped.templates_path)
        assert registry.select(Decision.REJECT, "the unexpired certificate is for a toy") is None

    def test_text_that_arrives_in_a_value_is_not_filled_in(self, registry):
        template = registry.get("reject_missing_docs")
        values = {"merchant_name": "{reason}", "product_id": "SKU-1", "reason": "secret"}
        assert "Hello {reason}," in render(template, values)


class TestTracing:
    def test_changed_wording_shows_even_if_the_version_was_not_raised(self, registry):
        template = registry.all()[0]
        changed = template.model_copy(update={"body": template.body + " More."})
        assert changed.version == template.version
        assert changed.fingerprint != template.fingerprint

    def test_a_repeated_or_missing_case_id_needs_a_look(self, shipped):
        cases = [case(), case(), case(case_id="UNKNOWN"), case(case_id="C-2")]
        found = [b.status.value for b in Pipeline(shipped).generate_batch(cases)]
        assert found == ["needs_review", "needs_review", "needs_review", "ready"]

    def test_the_mean_leaves_out_messages_that_were_never_written(self, shipped):
        blurbs = Pipeline(shipped).generate_batch([case(), case(case_id="C-2", product_id="")])
        assert summarise(blurbs)["mean_quality"] == 100.0

    def test_a_spreadsheet_does_not_run_a_case_id(self, shipped, tmp_path):
        blurb = Pipeline(shipped).generate(case(case_id="=1+1"))
        write_csv([blurb], tmp_path / "b.csv")
        assert "\n'=1+1," in (tmp_path / "b.csv").read_text(encoding="utf-8-sig")


class TestCommands:
    def run(self, *args: str, **env: str):
        files = ["--templates", str(DATA / "templates.yaml"),
                 "--guidelines", str(DATA / "guidelines.yaml")]
        return CliRunner().invoke(main, [*args, *files], env=env)

    def test_show_criteria_survives_a_case_with_no_template(self):
        result = self.run("generate", "--case-id", "B", "--decision", "reject", "--show-criteria")
        assert isinstance(result.exception, SystemExit)
        assert "no template matched" in result.output

    def test_a_missing_file_is_one_line(self):
        result = self.run("batch", "nope.csv")
        assert isinstance(result.exception, SystemExit)
        assert "Error: input not found" in result.output

    def test_an_unknown_provider_setting_is_refused(self):
        result = self.run("generate", "--case-id", "B", "--decision", "reject", BG_PROVIDER="gpt")
        assert isinstance(result.exception, SystemExit)
        assert "provider" in result.output
