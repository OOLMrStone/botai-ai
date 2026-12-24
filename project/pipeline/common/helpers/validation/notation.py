"""Narrow encoding checks; no prompt loading and no mathematical judgement."""
import re

_SCRIPT = re.compile(r'[²³¹ˣ⁰-⁹⁺⁻⁼⁽⁾ⁿ₀-₉]')


_FRACTION = re.compile(r'\([^()\n]{1,2000}\)\s*/\s*\([^()\n]{1,2000}\)')
_BRACKET_PIECES = re.compile(r'[⎡-⎦⎧-⎭]|^\s*[┌│└](?=\s*(?:\$|\\[\[(]))')
_SINGLE_LEFT_BRACKET = re.compile(r'(?:\\(?:left|[bB]igg?l?)\b\s*)?(?:\[|\\?\{|\\lbrack|\\lbrace)')
_MATH_FENCES = (('$$', '$$'), ('$', '$'), (r'\(', r'\)'), (r'\[', r'\]'))


def math_notation_errors(text: str) -> list[str]:
    """Detect only explicit scripts and parenthesized composite slash fractions.

    Simple ASCII mathematics, prose and uncertainty markers remain valid. This
    is not a general TeX validator: source transcription is never normalized.
    """
    errors = []
    if _SCRIPT.search(text):
        errors.append('$: unicode_math_script: encode visible scripts as TeX, preserving their scope')
    if _FRACTION.search(text):
        errors.append('$: composite_slash_fraction: encode the visible fraction as TeX without changing its terms')
    return errors


# Match only a detached right brace at the start of a formula.
# A set ending in a brace or a right delimiter on an array is not a fragment.
_DETACHED_IMPLICATION = re.compile(
    r'(?:\$|\\[([])\s*\\(?:\}|rbrace(?![A-Za-z]))'
    r'(?:\s|\\(?:[ ,;:!]|q?quad(?![A-Za-z])))*'
    r'\\(?:Rightarrow|Longrightarrow|implies)(?![A-Za-z])'
)


def detached_implication(text: str) -> bool:
    return _DETACHED_IMPLICATION.search(text) is not None


def split_group_bracket(text: str) -> bool:
    """Find explicit fragments of a multi-line bracket, not its visual shape."""
    if _BRACKET_PIECES.search(text):
        return True
    value = text.strip()
    for opener, closer in _MATH_FENCES:
        if value.startswith(opener) and value.endswith(closer):
            value = value[len(opener):-len(closer)].strip()
            break
    return _SINGLE_LEFT_BRACKET.fullmatch(value) is not None


def transcript_errors(text: str) -> list[str]:
    """Validate the transcript before layout, including fragment replacement boundaries."""
    lines = [line for line in text.splitlines() if line.strip()]
    errors = math_notation_errors(text)
    if not lines or len(lines) > 2000 or len(text) > 200_000 or any(len(line) > 16000 for line in lines):
        errors.append('$.ocr: transcript_bounds: transcript must fit the layout limits')
    return errors

