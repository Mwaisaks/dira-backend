"""Numeric-aware citation coverage check: does every cited amount actually
appear in its source snippet, once this corpus's OCR digit-confusions are
accounted for?

This is the same normalization logic that, applied by hand, found and fixed
31/578 quote-truncation gaps during the 2026-07-30 QA pass -- promoted here
to a standing, reusable control (see pipeline/stages/load.py) instead of a
one-time script.

Confusions handled: comma or period used as a thousands separator; embedded
apostrophes/quotes/whitespace inside a number (mid-digit OCR noise); the
letter-for-digit misreads this corpus's OCR consistently produces -- l/I/r/t
misread as 1, s/S misread as 5, o/O misread as 0, g misread as 8; "In the
circumstances" OCR'd as "ln the circumstances" (handled the same way, since
it's the same l/I confusion, just outside a number).

Deliberately NOT a blind "fold every confusable letter in the whole
snippet" pass -- that corrupts ordinary prose (e.g. the trailing 'r' in
"Number" bleeding into an adjacent digit run and shifting it) and was the
exact failure mode that produced false negatives in the original QA pass.
Folding is scoped to digit-dense tokens only, found via regex before any
folding happens.
"""
import re

_CONFUSABLE_TABLE = str.maketrans(
    {
        "l": "1",
        "I": "1",
        "r": "1",
        "t": "1",
        "s": "5",
        "S": "5",
        "o": "0",
        "O": "0",
        "g": "8",
    }
)
_SEPARATORS = re.compile(r"[,.\s'`‘’]")

# A "number-like token": a maximal run of digits, the confusable letters
# above, and separators -- bounded by any character outside that set, so
# ordinary words (which contain letters outside this set) act as natural
# boundaries and never get folded.
_TOKEN_RE = re.compile(r"[0-9lIrtsSoOg,.\s'`‘’]+")
# A token needs at least one REAL (unfolded) digit to count -- this is what
# keeps pure-letter junk (a stray confusable letter with no digit at all,
# e.g. an isolated "s" or "t") from becoming a bogus "number token", while
# still allowing genuine single-digit values like a table's "0" cell, which
# is common in this corpus's variance tables ("Balance ... 0, Variance ...").
_MIN_REAL_DIGITS_IN_TOKEN = 1


def _normalize_token(token: str) -> str:
    stripped = _SEPARATORS.sub("", token)
    return stripped.translate(_CONFUSABLE_TABLE)


def _raw_number_tokens(text: str) -> list[str]:
    """Raw (un-normalized) digit-dense runs -- folding/stripping is scoped
    to these, never applied to the surrounding prose."""
    return [
        m.group(0)
        for m in _TOKEN_RE.finditer(text)
        if sum(c.isdigit() for c in m.group(0)) >= _MIN_REAL_DIGITS_IN_TOKEN
    ]


def _number_tokens(text: str) -> list[str]:
    return [_normalize_token(raw) for raw in _raw_number_tokens(text)]


def _short_amount_cells(text: str) -> list[str]:
    """For short (<=2 digit) targets: a table row like "1,104 0 1,104" is a
    single digit-dense run with no letters to break it, so it becomes one
    merged token ("1,104 0 1,104" -> "110401104") that a short exact-match
    can never find "0" in. Split each raw run on whitespace to recover the
    individual cells, normalizing (strip separators, fold confusables)
    within each cell only -- never the surrounding prose, which is what
    caused false positives (e.g. "of" -> "0f") when folding was applied
    snippet-wide."""
    cells = []
    for raw in _raw_number_tokens(text):
        for piece in raw.split():
            normalized = _normalize_token(piece)
            if normalized:
                cells.append(normalized)
    return cells


def amount_in_snippet(amount: str, snippet: str, *, normalize: bool = True) -> bool:
    """True if `amount` (a plain digit string, optionally '-'-prefixed for a
    signed variance) is present in `snippet`.

    normalize=True (default): fold OCR digit-confusions before comparing --
    this is the real coverage check.
    normalize=False: literal check (commas/whitespace stripped only, no
    confusable folding) -- used to detect whether a match relied on
    normalization at all (see amount_needed_normalization()).

    Short amounts (<=2 digits) require an exact token match; longer amounts
    use substring containment, since real numbers in this corpus are
    sometimes fused with a trailing confusable letter bled in from an
    adjacent label (e.g. "Kshs." + "170,800" tokenizes as one run because
    the trailing 's' in "Kshs" is itself confusable) -- see module
    docstring.
    """
    target = amount.lstrip("-")
    if not target:
        return True

    if len(target) <= 2:
        # Short amounts (esp. "0") commonly sit as their own cell in a
        # whitespace-separated table row (e.g. "1,104 0 1,104"), which
        # merges into one bigger digit-dense run with no letters to split
        # it. Compare against individual whitespace-split cells (each
        # normalized on its own -- never the surrounding prose) rather
        # than the merged token, and require exact equality either way to
        # avoid a short target spuriously matching as a substring.
        if normalize:
            cells = _short_amount_cells(snippet)
        else:
            cells = [re.sub(r"[,\s]", "", snippet)]
        return any(target == c for c in cells)

    tokens = _number_tokens(snippet) if normalize else [re.sub(r"[,\s]", "", snippet)]
    return any(target in t for t in tokens)


def check_coverage(amounts_kes: list[str], snippet: str) -> tuple[bool, list[str]]:
    """Returns (all_covered, missing_amounts). Vacuously true for an empty
    amounts_kes (non-monetary findings, e.g. missing-register findings)."""
    missing = [a for a in amounts_kes if not amount_in_snippet(a, snippet)]
    return (not missing, missing)


def amount_needed_normalization(amounts_kes: list[str], snippet: str) -> bool:
    """True if the snippet only covers all amounts once OCR-confusion
    normalization is applied -- i.e. it wouldn't pass on a literal
    (comma/whitespace-only-stripped) match. Used as a per-finding
    confidence signal: findings where every amount was a raw literal match
    needed no OCR correction; findings where normalization was required
    depended on the LLM/validator correctly resolving OCR noise.

    Only meaningful when check_coverage() already passed -- if coverage
    fails even with normalization, this doesn't apply.
    """
    covered, _ = check_coverage(amounts_kes, snippet)
    if not covered:
        return False
    raw_covered = all(amount_in_snippet(a, snippet, normalize=False) for a in amounts_kes)
    return not raw_covered
