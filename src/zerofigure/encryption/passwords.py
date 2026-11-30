"""Password strength estimation, password generation and secret scrubbing.

Everything here is offline and deterministic except :func:`generate_password`, which uses the
operating system CSPRNG through :mod:`secrets`.

The strength estimator is an entropy model with penalties (in the spirit of zxcvbn, but much
smaller): it starts from ``length * log2(character pool)`` and then discounts characters that
belong to well-known weak constructions - very common passwords, dictionary words (also in
"leet" spelling), keyboard/alphabet sequences, repeated characters, repeated chunks and years.
Feedback strings are generic and never quote any part of the password.
"""
from __future__ import annotations

import math
import re
import secrets
import string

__all__ = ["password_strength", "generate_password", "redact_secrets", "LABELS"]

LABELS = ("Very weak", "Weak", "Fair", "Strong", "Very strong")

_LOWER = string.ascii_lowercase
_UPPER = string.ascii_uppercase
_DIGITS = string.digits
_SYMBOLS_ALL = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~ "

# Generator alphabets: visually ambiguous characters (I l 1 O 0) and characters that are awkward
# to type or quote (space, quotes, backslash, backtick) are excluded.
_GEN_LOWER = "abcdefghijkmnopqrstuvwxyz"
_GEN_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_GEN_DIGITS = "23456789"
_GEN_SYMBOLS = "!#$%&*+-=?@^_~.:;,/()[]{}<>"

# A small built-in list of the most common passwords (lower-case). Anything that normalises to one
# of these is rated "Very weak" regardless of its length.
_COMMON_PASSWORDS = frozenset("""
123456 123456789 12345678 12345 1234567 1234567890 1234 password qwerty 111111 123123 000000
abc123 password1 1q2w3e4r 1q2w3e4r5t qwerty123 qwertyuiop 654321 666666 777777 888888 999999
121212 112233 123321 987654321 7777777 555555 123qwe 1qaz2wsx qazwsx zxcvbnm asdfghjkl asdfgh
iloveyou admin admin123 administrator welcome welcome1 letmein monkey dragon master sunshine
princess football baseball basketball soccer hockey superman batman trustno1 shadow michael
jordan jennifer hunter hunter2 freedom whatever starwars pokemon charlie donald loveme hello
hello123 login passw0rd p@ssw0rd p@ssword pa55word secret secret123 changeme default guest
root toor test test123 testing qwerty1 ashley bailey buster daniel thomas killer ninja mustang
access flower hottie lovely matrix pepper jessica cheese computer internet google samsung
apple orange banana chocolate summer winter spring autumn whatever1 qwer1234 1qazxsw2 zaq12wsx
aa123456 a123456 abcd1234 abcdef abcdefg 11111111 00000000 12341234 123654 159753 147258369
password123 password12 iloveyou1 princess1 sunshine1 football1 monkey1 dragon1 master1
letmein1 welcome123 admin1 adminadmin user user123 demo office office365 microsoft windows
""".split())

# Dictionary words commonly used as password roots (matched as substrings, >= 4 letters).
_COMMON_WORDS = tuple(sorted({
    "password", "passwort", "admin", "welcome", "letmein", "login", "dragon", "monkey", "master",
    "secret", "qwerty", "football", "baseball", "soccer", "hockey", "iloveyou", "love", "sunshine",
    "princess", "shadow", "superman", "batman", "trustno", "computer", "michael", "jordan",
    "hello", "freedom", "whatever", "starwars", "pokemon", "summer", "winter", "spring", "autumn",
    "flower", "orange", "banana", "apple", "google", "microsoft", "windows", "office", "company",
    "monday", "friday", "january", "february", "march", "april", "june", "july", "august",
    "september", "october", "november", "december", "pass", "test", "user", "guest", "root",
    "access", "master", "killer", "angel", "cookie", "cheese", "pepper", "ginger", "tiger",
    "lion", "eagle", "falcon", "chelsea", "arsenal", "liverpool", "barcelona", "madrid",
    "charlie", "daniel", "thomas", "jessica", "ashley", "jennifer", "matthew", "andrew",
    "family", "money", "happy", "lucky", "magic", "music", "house", "phone", "mobile",
    "zerofigure", "document", "private", "confidential",
}, key=lambda w: (-len(w), w)))

_KEYBOARD_ROWS = ("1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm", "qwertzuiop", "azertyuiop",
                  "abcdefghijklmnopqrstuvwxyz", "1qaz", "2wsx", "3edc", "4rfv", "5tgb", "6yhn",
                  "7ujm")

_LEET = str.maketrans({"@": "a", "4": "a", "3": "e", "1": "i", "!": "i", "0": "o", "$": "s",
                       "5": "s", "7": "t", "+": "t", "8": "b", "9": "g", "|": "l"})

_YEAR_RE = re.compile(r"(?:19|20)\d\d")


def _pool_size(pw: str) -> tuple[int, dict[str, bool]]:
    classes = {
        "lower": any(c in _LOWER for c in pw),
        "upper": any(c in _UPPER for c in pw),
        "digit": any(c in _DIGITS for c in pw),
        "symbol": any(c in _SYMBOLS_ALL for c in pw),
        "other": any(ord(c) > 126 or (ord(c) < 32) for c in pw),
    }
    pool = 0
    pool += 26 if classes["lower"] else 0
    pool += 26 if classes["upper"] else 0
    pool += 10 if classes["digit"] else 0
    pool += 33 if classes["symbol"] else 0
    pool += 100 if classes["other"] else 0
    return max(pool, 1), classes


def _sequence_positions(low: str) -> set[int]:
    """Indices of characters continuing an alphabetic/numeric/keyboard sequence (run >= 3)."""
    marked: set[int] = set()
    low = low[:256]  # bound the quadratic scan; longer passwords are strong anyway
    n = len(low)
    i = 0
    while i < n - 2:
        # ascending / descending code-point sequences (abc, 321, xyz)
        for step in (1, -1):
            j = i
            while j + 1 < n and ord(low[j + 1]) - ord(low[j]) == step:
                j += 1
            if j - i >= 2:
                marked.update(range(i + 1, j + 1))
        # keyboard-row sequences (qwe, asdf, 1qaz) forwards and backwards
        for row in _KEYBOARD_ROWS:
            for r in (row, row[::-1]):
                k = 3
                while i + k <= n and low[i:i + k] in r:
                    k += 1
                k -= 1
                if k >= 3:
                    marked.update(range(i + 1, i + k))
        i += 1
    return marked


def _repeat_chunk(pw: str) -> int | None:
    """If ``pw`` consists of a chunk repeated >= 2 times, return the chunk length."""
    n = len(pw)
    for size in range(1, n // 2 + 1):
        if n % size == 0 and pw[:size] * (n // size) == pw:
            return size
    return None


def password_strength(pw: str) -> dict:
    """Estimate password strength.

    Returns ``{score: 0..4, label, entropy_bits, feedback: [str]}``. ``feedback`` never contains
    any part of the password.
    """
    if not isinstance(pw, str) or pw == "":
        return {"score": 0, "label": LABELS[0], "entropy_bits": 0.0,
                "feedback": ["Enter a password."]}

    feedback: list[str] = []
    pool, classes = _pool_size(pw)
    bits_per_char = math.log2(pool)
    low = pw.lower()
    norm = low.translate(_LEET)
    n = len(pw)
    weights = [1.0] * n
    extra_bits = 0.0

    # 1) Very common passwords (also with leet substitutions and trailing digits/symbols).
    stripped = re.sub(r"[\d\W_]+$", "", norm)
    stripped_raw = re.sub(r"[\d\W_]+$", "", low)
    common = (low in _COMMON_PASSWORDS or norm in _COMMON_PASSWORDS
              or (len(stripped) >= 3 and stripped in _COMMON_PASSWORDS)
              or (len(stripped_raw) >= 3 and stripped_raw in _COMMON_PASSWORDS))

    # 2) Whole password is a repeated chunk (abcabc, 1212, aaaa).
    chunk = _repeat_chunk(pw)
    if chunk is not None:
        for i in range(chunk, n):
            weights[i] = 0.0
        extra_bits += math.log2(n // chunk + 1)
        feedback.append("Avoid repeating the same characters or groups of characters.")
    else:
        # 3) Runs of the same character.
        repeats = 0
        for i in range(1, n):
            if pw[i] == pw[i - 1]:
                weights[i] = min(weights[i], 0.15)
                repeats += 1
        if repeats >= 2:
            feedback.append("Avoid repeated characters.")

    # 4) Sequences (abc, 987, qwerty, asdf).
    seq = _sequence_positions(low)
    if seq:
        for i in seq:
            weights[i] = min(weights[i], 0.15)
        if len(seq) >= 2:
            feedback.append("Avoid sequences such as 'abc', '123' or keyboard rows.")

    # 5) Dictionary words (leet-normalised); each word counts as one ~9-bit token.
    word_hit = False
    taken = [False] * n
    for word in _COMMON_WORDS:
        if len(word) < 4:
            continue
        start = norm.find(word)
        while start != -1:
            end = start + len(word)
            if not any(taken[start:end]):
                for i in range(start, end):
                    taken[i] = True
                    weights[i] = 0.0
                extra_bits += math.log2(len(_COMMON_WORDS)) + 1.0
                word_hit = True
            start = norm.find(word, end)
    if word_hit:
        feedback.append("Avoid dictionary words and names, even with substitutions like '@' for 'a'.")

    # 6) Years (19xx/20xx) are low-entropy tokens.
    for m in _YEAR_RE.finditer(pw):
        if all(weights[i] > 0 for i in range(m.start(), m.end())):
            for i in range(m.start(), m.end()):
                weights[i] = 0.0
            extra_bits += 7.0
    effective = sum(weights)
    entropy = effective * bits_per_char + extra_bits

    if common:
        # Attackers try these first: a few thousand guesses at most.
        entropy = min(entropy, 10.0 + max(0, n - len(stripped)) * 2.0)
        feedback.insert(0, "This is one of the most commonly used passwords.")

    entropy = max(0.0, entropy)
    if entropy < 28:
        score = 0
    elif entropy < 40:
        score = 1
    elif entropy < 60:
        score = 2
    elif entropy < 80:
        score = 3
    else:
        score = 4
    if n < 8:
        score = min(score, 1)
        feedback.append("Use at least 12 characters.")
    elif n < 12:
        score = min(score, 3)
        feedback.append("Use at least 12 characters.")
    if common:
        score = 0

    missing = [label for key, label in (("lower", "lower-case letters"), ("upper", "upper-case letters"),
                                        ("digit", "digits"), ("symbol", "symbols"))
               if not classes[key]]
    if missing and score < 4:
        feedback.append("Add " + ", ".join(missing) + ".")
    if score >= 3 and not feedback:
        feedback.append("Good password." if score == 3 else "Excellent password.")
    # de-duplicate, keep order
    seen: set[str] = set()
    feedback = [f for f in feedback if not (f in seen or seen.add(f))]
    return {"score": int(score), "label": LABELS[score], "entropy_bits": round(entropy, 1),
            "feedback": feedback}


def generate_password(length: int = 20, symbols: bool = True) -> str:
    """Generate a random password with the OS CSPRNG.

    Guarantees at least one lower-case letter, one upper-case letter, one digit and (if
    ``symbols``) one symbol. Visually ambiguous characters are excluded.
    """
    try:
        length = int(length)
    except (TypeError, ValueError):
        raise ValueError("Password length must be a number.") from None
    if length < 8 or length > 256:
        raise ValueError("Password length must be between 8 and 256 characters.")
    classes = [_GEN_LOWER, _GEN_UPPER, _GEN_DIGITS]
    if symbols:
        classes.append(_GEN_SYMBOLS)
    alphabet = "".join(classes)
    rng = secrets.SystemRandom()
    while True:
        chars = [secrets.choice(c) for c in classes]
        chars += [secrets.choice(alphabet) for _ in range(length - len(chars))]
        rng.shuffle(chars)
        pw = "".join(chars)
        # Reject the (rare) outputs that contain obvious weak patterns, e.g. "aaa" or "abc".
        if not re.search(r"(.)\1\1", pw) and not _sequence_positions(pw.lower()):
            return pw


def redact_secrets(text: str, *secret_values: str | None) -> str:
    """Replace every occurrence of the given secret values in ``text`` with ``***``.

    Used to sanitise exception text from third-party libraries before it is shown or logged.
    """
    if not text:
        return text
    out = str(text)
    for s in sorted({s for s in secret_values if isinstance(s, str) and s}, key=len, reverse=True):
        out = out.replace(s, "***")
        try:
            out = out.replace(repr(s.encode("utf-8")), "***")
        except Exception:
            pass
    return out
