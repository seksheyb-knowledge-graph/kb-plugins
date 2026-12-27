#!/usr/bin/env python3
"""
redact.py — takes passwords, keys and card numbers out of text.

`redact(text)` returns (clean text, number removed). Each find becomes
`[removed: <kind>]`, so a reader can see that something was there.

It works by pattern: known key formats, a value next to a word such as
"password" or "token", logins in a URL, card numbers that pass the Luhn check,
and long random-looking strings. When in doubt it removes. It cannot know a
secret that has no such sign (a bare "hunter2"), nor bank or health details
written as prose, so the operator still reviews what it cleaned. Stdlib only.
"""
import re

# Formats that are secrets on sight.
KNOWN = [
    # An unfinished key block (text cut short) is removed to the end.
    ("private key", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)"),
    ("key", r"\b(?:sk|rk|pk)[-_][A-Za-z0-9_-]{16,}"),
    ("key", r"\bgh[a-z]_[A-Za-z0-9]{20,}|\bgithub_pat_\w{20,}|\bglpat-[\w-]{16,}"),
    ("key", r"\bxox[a-z]-[\w-]{10,}|\bxapp-[\w-]{10,}"),
    ("key", r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bAIza[\w-]{30,}|\bya29\.[\w-]{20,}|\bGOCSPX-[\w-]{20,}|\b1//0[\w-]{20,}"),
    ("key", r"\b(?:hf|npm|ntn|secret|shp[a-z]{2}|figd|lin_api|whsec|dop_v1)_[A-Za-z0-9_-]{20,}|\bpypi-[\w-]{20,}"),
    ("key", r"\bSG\.[\w-]{16,}\.[\w-]{16,}|\bpat[A-Za-z0-9]{14}\.[a-f0-9]{32,}"),
    ("token", r"\beyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?"),
]
KNOWN = [(kind, re.compile(pattern, re.S)) for kind, pattern in KNOWN]

URL_LOGIN = re.compile(r"(\b[a-z][a-z0-9+.-]{0,20}://)[^\s/@:]*:[^\s/]+@", re.I)
AUTH = re.compile(r"\b((?:Bearer|Basic)\s+)(?!\[removed)(?=[^\s\"']*[\d=._-])[\w.+/=~-]{8,}", re.I)
PHRASE = re.compile(r"\b((?:pass[ _-]?phrase|(?:seed|recovery|backup)[ _-]?(?:phrase|codes?))\W{0,3}(?:is|are|[:=]))(?![*\s]{0,10}\[removed)([^\n]+)", re.I)

VALUE = r"(?![*\s]{0,10}\[removed)(?:\"[^\"\n]+\"|'[^'\n]+'|`[^`\n]+`|[^\s\"'`,;&<>]+)"
# A password may hold any sign, so an unquoted one runs to the next space.
PASSWORD_VALUE = r"(?![*\s]{0,10}\[removed)(?:\"[^\"\n]+\"|'[^'\n]+'|`[^`\n]+`|[^\s\"'`]\S*)"
PASSWORD_WORD = r"(?:pass(?:word|wd|code)|pwd|(?<![a-z])(?:otp|cvv)(?![a-z])|(?:upi|atm|card|login)[ _-]?pin)"
KEY_WORD = (r"(?:secret(?!ar)|token(?!s|i)|credentials?|(?:api|access|private|secret|signing|encryption|auth|service|account)"
            r"[ _-]?key)")
# Counts are capped so that a long odd text cannot make a search slow.
# The name may sit inside a longer one (OURA_ACCESS_TOKEN) and may be quoted (JSON).
PASSWORD = re.compile(rf"({PASSWORD_WORD}s?[\w-]{{0,40}}[\"'`*]{{0,6}}(?:\s{{0,10}}(?:[:=]{{1,3}}>?|\bis\b)|\s{{1,10}}(?=[\"'`]))[*\s]{{0,10}})({PASSWORD_VALUE})", re.I)
PASSWORD_FLAG = re.compile(rf"((?<!\S)--?[\w-]{{0,40}}(?:{PASSWORD_WORD}|{KEY_WORD})[\w-]{{0,40}}\s{{1,10}})(?!-)({PASSWORD_VALUE})", re.I)
ASSIGNED = re.compile(rf"({KEY_WORD}s?[\w-]{{0,40}}[\"'`*]{{0,6}}(?:\s{{0,10}}[:=]{{1,3}}>?|\s{{1,10}}is\b)[*\s]{{0,10}})({VALUE})", re.I)
# "The password is required" states a fact, not a password.
PLAIN = re.compile(r"(?:a|an|the|not|in|on|to|for|set|too|now|still|also|only|never|always|required|wrong|correct|incorrect|"
                   r"missing|expired|invalid|valid|empty|blank|stored|saved|kept|needed|optional|changed|protected|"
                   r"null|none|true|false|str|string|bool|int)[.,:;!?)]*$", re.I)

RANDOM = re.compile(r"(?<![\w/=.+-])(?=[A-Za-z+]*\d)(?=[a-z0-9+]*[A-Z])(?=[A-Z0-9+]*[a-z])[A-Za-z0-9+]{32,}={0,2}(?![\w/.-])")
CARD = re.compile(r"(?<![\w./-])\d(?:[ -]?\d){12,18}(?![\w/-])")


def _luhn(digits):
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def redact(text):
    """(text without secrets, number removed). None and '' pass through."""
    if not text:
        return text, 0
    found = 0

    def mark(kind):
        nonlocal found
        found += 1
        return f"[removed: {kind}]"

    def password(m):
        return m[0] if PLAIN.match(m[2]) else m[1] + mark("password")

    def assigned(m):
        # After "is" or ":", ordinary prose is likely; a key has a digit or is long.
        if PLAIN.match(m[2]):
            return m[0]
        value = m[2].strip("\"'`")
        if "=" in m[1] or value != m[2] or re.search(r"\d", value) or len(value) >= 16:
            return m[1] + mark("key")
        return m[0]

    def card(m):
        digits = re.sub(r"\D", "", m[0])
        return mark("card number") if _luhn(digits) and len(set(digits)) > 1 else m[0]

    for kind, pattern in KNOWN:
        text = pattern.sub(lambda _: mark(kind), text)
    text = URL_LOGIN.sub(lambda m: m[1] + mark("login") + "@", text)
    text = AUTH.sub(lambda m: m[1] + mark("token"), text)
    text = PHRASE.sub(lambda m: m[1] + " " + mark("phrase"), text)
    text = PASSWORD_FLAG.sub(password, text)
    text = PASSWORD.sub(password, text)
    text = ASSIGNED.sub(assigned, text)
    text = RANDOM.sub(lambda _: mark("key"), text)
    text = CARD.sub(card, text)
    return text, found
