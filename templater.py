#!/usr/bin/env python3
"""
normalize_templates.py

Collapse rendered CRM messages back to their templates by stripping variable content.
Input:  plain text file, one message per line (RO / RU / EN mix).
Output: top 50 templates by frequency, printed to stdout.

Usage:
    python normalize_templates.py messages.txt
    python normalize_templates.py messages.txt --top 100
    python normalize_templates.py messages.txt --show-examples
"""

import argparse
import hashlib
import re
import sys
from collections import Counter, defaultdict


# ---------------------------------------------------------------------------
# Normalization rules — order matters. More specific patterns run first.
# ---------------------------------------------------------------------------

# Currency amounts: "405 MDL", "405MDL", "405.50 lei", "1,234.56 EUR", "€50", "$100"
# Covers MDL, EUR, USD, RON, RUB, lei, with optional decimal (. or ,) and thousands separators
CURRENCY_RE = re.compile(
    r"""
    (?:
        # Symbol-prefixed: $100, €50, ₽1000, €1,234.56
        [€$₽£]\s?\d{1,3}(?:[.,\s]\d{3})*(?:[.,]\d{1,2})?
        |
        # Number followed by currency code/word.
        # Allow EITHER: digits with thousands separators, OR a plain run of digits.
        (?:\d{1,3}(?:[.,\s]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)
        \s?
        (?:MDL|EUR|USD|RON|RUB|lei|руб\.?|рублей|dollars?|euro)
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Percentages: "5%", "12.5 %", "20 процентов"
PERCENT_RE = re.compile(r"\d+(?:[.,]\d+)?\s?(?:%|процент(?:ов|а)?|percent)", re.IGNORECASE)

# Card last-4 digits: "****1234", "**** 1234", "•••• 1234", "xxxx1234"
CARD_RE = re.compile(r"(?:\*{2,}|•{2,}|x{2,}|X{2,}|\.{2,})\s?\d{4}")

# Phone numbers: "+373 60 123 456", "+373601234567", "060123456"
PHONE_RE = re.compile(r"\+?\d{1,3}?[\s\-]?\(?\d{2,4}\)?[\s\-]?\d{3}[\s\-]?\d{3,4}")

# IBAN (MD, RO, etc.): 2 letters + up to 32 alphanumerics
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b")

# Dates: 2026-04-22, 22.04.2026, 22/04/2026, 22-04-2026
DATE_RE = re.compile(
    r"\b(?:\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}[./-]\d{1,2}[./-]\d{1,2})\b"
)

# Times: 14:30, 09:45:12
TIME_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")

# Month names in RO / RU / EN — used for "15 noiembrie", "15 ноября", "November 15"
MONTH_WORDS = (
    # Romanian
    r"ianuarie|februarie|martie|aprilie|mai|iunie|iulie|august|"
    r"septembrie|octombrie|noiembrie|decembrie|"
    # Russian (genitive form, as it appears in dates)
    r"января|февраля|марта|апреля|мая|июня|июля|августа|"
    r"сентября|октября|ноября|декабря|"
    # English
    r"january|february|march|april|may|june|july|august|"
    r"september|october|november|december|"
    # Abbreviations
    r"ian|feb|mar|apr|iun|iul|aug|sep|oct|nov|noi|dec"
)
DATE_WORD_RE = re.compile(
    rf"\b\d{{1,2}}\s+(?:{MONTH_WORDS})\b(?:\s+\d{{2,4}})?",
    re.IGNORECASE,
)
# Also catch bare month names referenced alone: "în noiembrie", "в ноябре"
MONTH_ALONE_RE = re.compile(rf"\b(?:{MONTH_WORDS})\b", re.IGNORECASE)

# Transaction / reference IDs: 8+ character run of letters AND digits with no separators.
# MUST contain at least one letter AND one digit. Pure digit runs are NOT IDs (they're
# amounts, phones, or counts — handled by other passes).
# This runs BEFORE PHONE_RE so that IDs like "TXN987654321ABC" are not half-eaten
# by the phone regex.
TXID_RE = re.compile(r"\b(?=\w*[A-Za-z])(?=\w*\d)[A-Za-z0-9]{8,}\b")

# URLs
URL_RE = re.compile(r"https?://\S+|www\.\S+")

# Email addresses
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")

# Merchant names in quotes: "Linella MDL 344", «Kaufland», 'Orange', „foo"
# Built from a chars list to sidestep quote-escaping in the source.
_QUOTE_CHARS = "\"'«»„“”"
_QUOTE_CLASS = "[" + re.escape(_QUOTE_CHARS) + "]"
_QUOTE_NEGATED = "[^" + re.escape(_QUOTE_CHARS) + "]{2,60}"
QUOTED_RE = re.compile(_QUOTE_CLASS + "(" + _QUOTE_NEGATED + ")" + _QUOTE_CLASS)

# Greeting + first name: "Hi, Marius", "Dragă Ana", "Bună ziua, Ion", "Здравствуйте, Иван"
# The greeting is case-insensitive; the name MUST start with a capital letter.
# This prevents lowercase verbs (e.g., "Salut, confirmăm...") from being captured as names.
# We use (?i:...) group-level flag on the greeting only — not the name.
GREETING_NAME_RE = re.compile(
    r"""
    \b
    (?i:
      Hi|Hello|Dear|Dragă|Draga|Bună(?:\s+ziua)?|Buna(?:\s+ziua)?|Salut|
      Stimate|Stimată|Здравствуйте|Привет|Уважаемый|Уважаемая
    )
    [\s,]+
    (?P<name>[A-ZĂÂÎȘȚА-ЯЁ][a-zăâîșțа-яё]+)
    """,
    re.VERBOSE,
)

# Greeting without a name attached ("Salut, confirmăm..." / "Bună, plata ta..." — the comma
# leads into sentence content, not a vocative). We still want to normalize the greeting
# itself when followed by a comma, so that both "Salut, X" and "Salut, Y" align.
# Runs AFTER GREETING_NAME_RE so named-vocative form wins when it matches.
GREETING_ONLY_RE = re.compile(
    r"""
    \b
    (Hi|Hello|Dear|Dragă|Draga|Bună(?:\s+ziua)?|Buna(?:\s+ziua)?|Salut|
     Stimate|Stimată|Здравствуйте|Привет|Уважаемый|Уважаемая)
    (?=[\s,])
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Generic capitalized name after "la", "for", "pentru" — merchant/person after preposition
# "plătind cu cardul la Linella" → "la {merchant}"
# Conservative: only triggers on known prepositions, single capitalized word
PREP_NAME_RE = re.compile(
    r"""
    \b(la|for|pentru|от|для|в\s+магазине|at)\s+
    ([A-ZĂÂÎȘȚА-ЯЁ][\wăâîșțА-яё]{2,}(?:\s+[A-ZĂÂÎȘȚА-ЯЁ][\wăâîșțА-яё]+){0,2})
    """,
    re.VERBOSE,
)

# Addresses: "Str. Pușkin", "Str. Vlaicu Pârcălab", "bd. Moscova", "ул. Пушкина"
# Captures the street prefix + 1–3 capitalized tokens.
ADDRESS_RE = re.compile(
    r"""
    \b
    (?:str\.?|strada|bd\.?|bulevardul|șos\.?|șoseaua|ул\.?|улица|пр\.?|проспект)
    \s+
    [A-ZĂÂÎȘȚА-ЯЁ][\wăâîșțа-яё]+
    (?:\s+[A-ZĂÂÎȘȚА-ЯЁ][\wăâîșțа-яё]+){0,2}
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Bare numbers that survived everything else (transaction amounts without currency, counts, etc.)
# Runs LAST so it doesn't eat digits inside structured patterns above.
BARE_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")


# ---------------------------------------------------------------------------
# Normalization pipeline
# ---------------------------------------------------------------------------

def normalize(message: str) -> str:
    """Collapse a rendered message to its template form.

    Order is deliberate. Earlier passes consume tokens that later passes would
    otherwise mis-identify. The ordering below was validated against a mixed
    RO / RU / EN banking corpus — do not reorder casually.
    """
    s = message.strip()

    # --- Pass 1: unambiguous structural tokens (URLs, emails, IBANs, cards) ---
    # These patterns have strong anchors and can't be confused with other content.
    s = URL_RE.sub("{url}", s)
    s = EMAIL_RE.sub("{email}", s)
    s = IBAN_RE.sub("{iban}", s)
    s = CARD_RE.sub("{card}", s)

    # --- Pass 2: transaction IDs BEFORE phones ---
    # TXID_RE requires both letters and digits, so it won't eat phone numbers.
    # But PHONE_RE would eat the digit-runs inside TXIDs if it ran first.
    s = TXID_RE.sub("{id}", s)
    s = PHONE_RE.sub("{phone}", s)

    # --- Pass 3: numeric structured tokens ---
    s = CURRENCY_RE.sub("{amount}", s)
    s = PERCENT_RE.sub("{pct}", s)
    s = DATE_RE.sub("{date}", s)
    s = DATE_WORD_RE.sub("{date}", s)
    s = TIME_RE.sub("{time}", s)

    # --- Pass 4: named-vocative greeting (captures "Salut, Marius" but NOT "Salut, confirmăm") ---
    # The replacement normalizes to "{greeting}, {name}" so that gendered variants
    # (Stimate vs Stimată, Уважаемый vs Уважаемая) collapse to one template.
    s = GREETING_NAME_RE.sub("{greeting}, {name}", s)

    # --- Pass 5: greeting without a name attached ---
    # Handles "Salut, confirmăm..." and collapses to "{greeting}, confirmăm..."
    s = GREETING_ONLY_RE.sub("{greeting}", s)

    # --- Pass 6: merchant names ---
    s = QUOTED_RE.sub("{merchant}", s)
    s = PREP_NAME_RE.sub(lambda m: f"{m.group(1)} {{merchant}}", s)

    # --- Pass 7: addresses and month names ---
    s = ADDRESS_RE.sub("{address}", s)
    s = MONTH_ALONE_RE.sub("{month}", s)

    # --- Pass 8: bare numbers (catch-all, runs last) ---
    s = BARE_NUMBER_RE.sub("{n}", s)

    # Collapse whitespace
    s = re.sub(r"\s+", " ", s).strip()

    return s


def template_hash(template: str) -> str:
    """Stable 8-char hash for deduplication and joining back to scores."""
    return hashlib.sha256(template.encode("utf-8")).hexdigest()[:8]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="Collapse rendered CRM messages to templates and rank by frequency."
    )
    parser.add_argument("input", help="Path to plain text file, one message per line.")
    parser.add_argument("--top", type=int, default=50, help="How many templates to show (default: 50).")
    parser.add_argument(
        "--show-examples",
        action="store_true",
        help="Print one rendered example under each template.",
    )
    args = parser.parse_args()

    try:
        with open(args.input, "r", encoding="utf-8") as f:
            messages = [line.strip() for line in f if line.strip()]
    except FileNotFoundError:
        print(f"ERROR: file not found: {args.input}", file=sys.stderr)
        return 1
    except UnicodeDecodeError:
        print(f"ERROR: {args.input} is not UTF-8. Re-save as UTF-8 and retry.", file=sys.stderr)
        return 1

    if not messages:
        print("ERROR: input file is empty.", file=sys.stderr)
        return 1

    counter: Counter = Counter()
    examples: dict = defaultdict(str)

    for msg in messages:
        tpl = normalize(msg)
        counter[tpl] += 1
        # Keep the first example we see for each template
        if tpl not in examples:
            examples[tpl] = msg

    total = sum(counter.values())
    unique = len(counter)
    compression = total / unique if unique else 0

    print("=" * 80)
    print(f"Total messages:       {total:>8,}")
    print(f"Unique templates:     {unique:>8,}")
    print(f"Compression ratio:    {compression:>8.1f}x")
    print(f"Coverage of top {args.top}:  ", end="")
    top_volume = sum(c for _, c in counter.most_common(args.top))
    print(f"{top_volume / total * 100:>7.1f}% of all messages")
    print("=" * 80)
    print()

    for rank, (tpl, count) in enumerate(counter.most_common(args.top), start=1):
        pct = count / total * 100
        h = template_hash(tpl)
        print(f"#{rank:<3} [{h}]  {count:>6,}  ({pct:5.2f}%)")
        print(f"      {tpl}")
        if args.show_examples:
            print(f"      └─ example: {examples[tpl]}")
        print()

    return 0


if __name__ == "__main__":
    sys.exit(main())