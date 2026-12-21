# ============================================================
# Name-on-resume check
# File: models/name_match.py
#
# Every student (individual or college) must register with their real name,
# and that name must appear on the resume (or biodata) they use for an
# interview. This is the single server-side rule; js/interview/media.js
# has a line-for-line copy so the student gets an instant message, but
# the server is the one that actually blocks the interview.
#
# Rules (kept deliberately forgiving about format, strict about people):
#   - Case, accents and punctuation are ignored ("AARAV  SHARMA", "Aarav S.").
#   - Word order does not matter ("Sharma Aarav" = "Aarav Sharma").
#   - EVERY word of the account name must be found in the top of the
#     resume (the first HEAD_CHARS characters, where the name lives).
#     The resume may have extra words (a middle name) the account lacks.
#   - A one-letter word in the account name ("Aarav K Sharma") matches
#     any resume word that starts with that letter.
#   - One typo is tolerated in words of 5+ letters (PDF text extraction
#     sometimes drops or swaps a character).
#   - Spacing is ignored: stylish resumes print the name letter-spaced
#     ("A N M O L  PA N D E Y"), which PDF extraction returns as separate
#     letters. A second pass squashes the text (removes all spaces and
#     punctuation) and looks for the name words in order, close together.
# ============================================================
import re
import unicodedata

HEAD_CHARS = 1000


def _words(s: str):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.findall(r"[a-z0-9\u0900-\u097f]+", s)


def _one_edit_apart(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


def _squashed_match(wanted, text: str, head_chars: int) -> bool:
    """Name words (2+ letters) found in order, within 20 characters of each
    other, in the text with all spaces/punctuation removed. Tried in the given
    order and reversed ("Pandey Anmol")."""
    words = [w for w in wanted if len(w) >= 2]
    if not words:
        return False
    sq = "".join(_words((text or "")[:head_chars]))

    def chain(ws):
        start = sq.find(ws[0])
        while start != -1:
            pos, ok = start + len(ws[0]), True
            for w in ws[1:]:
                i = sq.find(w, pos)
                if i == -1 or i - pos > 20:
                    ok = False
                    break
                pos = i + len(w)
            if ok:
                return True
            start = sq.find(ws[0], start + 1)
        return False

    return chain(words) or chain(words[::-1])


def name_matches(account_name: str, text: str, head_chars: int = HEAD_CHARS) -> bool:
    wanted = _words(account_name)
    if not wanted:
        return False
    if _token_match(wanted, text, head_chars):
        return True
    return _squashed_match(wanted, text, head_chars)


def _token_match(wanted, text: str, head_chars: int) -> bool:
    head = _words((text or "")[:head_chars])
    head_set = set(head)
    for w in wanted:
        if len(w) == 1:
            if not any(h.startswith(w) for h in head):
                return False
        elif w in head_set:
            continue
        elif len(w) >= 5 and any(len(h) >= 4 and _one_edit_apart(w, h) for h in head):
            continue
        else:
            return False
    return True


NAME_MISMATCH_MESSAGE = (
    "The name on your account ({name}) does not match the name on your resume. "
    "Please use your real name, exactly as on your resume, and upload your own resume. "
    "If your account name is wrong, ask your college or contact Intervyx support to correct it."
)