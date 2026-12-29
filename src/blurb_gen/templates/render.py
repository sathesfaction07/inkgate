import re
import unicodedata

from .registry import PLACEHOLDER, Template


class MissingVariablesError(Exception):
    def __init__(self, missing: set[str]) -> None:
        self.missing = missing
        super().__init__(f"missing required variables: {sorted(missing)}")


def render(template: Template, variables: dict[str, str]) -> str:
    supplied = {k: v for k, v in variables.items() if v}
    missing = set(template.required_variables) - set(supplied)
    if missing:
        raise MissingVariablesError(missing)

    # One pass, so text that arrives in a value is never itself filled in: a reason that
    # mentions "{product_id}" stays as typed, and the gate then stops it.
    body = PLACEHOLDER.sub(lambda m: supplied.get(m.group(1), m.group(0)), template.body)
    return _tidy(body)


def contains(text: str, phrase: str) -> bool:
    """Whether the phrase is in the text as whole words, however the lines were wrapped.

    Plain `in` missed a phrase split over two lines, and found "hi " in "Delhi ".
    """
    wanted = _plain(phrase).strip()
    if not wanted:
        return False
    before = r"\b" if wanted[0].isalnum() else ""
    after = r"\b" if wanted[-1].isalnum() else ""
    return re.search(before + re.escape(wanted) + after, _plain(text)) is not None


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).replace("\u2019", "'").replace("\u2018", "'")
    # Invisible characters and the asterisks of bold text don't make it another phrase.
    text = re.sub("[\\u200b-\\u200d\\u2060\\ufeff*]", "", text)
    return re.sub(r"\s+", " ", text).lower()


def leftover_placeholders(text: str) -> set[str]:
    return set(PLACEHOLDER.findall(text))


def _tidy(text: str) -> str:
    lines = [line.rstrip() for line in text.strip().splitlines()]
    tidied: list[str] = []
    for line in lines:
        if not line and tidied and not tidied[-1]:
            continue
        tidied.append(line)
    return "\n".join(tidied)
