"""Production runs Python 3.11. Python 3.12 accepts more inside an f-string
(the same quotes again, a backslash, a comment): such a file passes every test on
a newer Python, then its cog does not load in production."""

import io
import subprocess
import sys
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def newer_fstrings(source: str) -> list:
    """Lines whose f-string only Python 3.12+ can read. Needs 3.12+ to run."""
    found, stack = [], []       # stack: the quotes of the f-strings we are inside
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.FSTRING_START:
            quote = token.string.lstrip("rRfFbBuU")
            if stack and quote[0] in {q[0] for q in stack if len(q) == 1 or q == quote}:
                found.append(token.start[0])
            stack.append(quote)
        elif token.type == tokenize.FSTRING_END:
            stack.pop()
        elif stack and token.type == tokenize.COMMENT:
            found.append(token.start[0])
        elif stack and token.type == tokenize.STRING:
            quote = token.string.lstrip("rRfFbBuU")[0]
            if "\\" in token.string or quote in {q for q in stack if len(q) == 1}:
                found.append(token.start[0])
    return found


def _files() -> list:
    names = subprocess.run(["git", "ls-files", "-z", "*.py"], cwd=ROOT, capture_output=True,
                           text=True, check=True).stdout.split("\0")
    return [ROOT / name for name in names if name and (ROOT / name).is_file()]


@pytest.mark.skipif(sys.version_info < (3, 12), reason="the interpreter checks it by itself")
def test_no_fstring_needs_a_newer_python():
    bad = {str(path.relative_to(ROOT)): lines for path in _files()
           if (lines := newer_fstrings(path.read_text(encoding="utf-8")))}
    assert not bad, f"unreadable by Python 3.11: {bad}"


@pytest.mark.skipif(sys.version_info < (3, 12), reason="cannot even be tokenized before 3.12")
def test_the_check_sees_what_broke_the_mass_actions():
    assert newer_fstrings("""x = f" {f' {t("more")}' if a else ''}"\n""") == [1]
    assert newer_fstrings("""x = f"{d['a']} {f'{b}'}"\ny = f'''{d["a"]} {d['b']}'''\n""") == []


@pytest.mark.skipif(sys.version_info >= (3, 12), reason="covered by the f-string check")
def test_every_file_compiles():
    for path in _files():
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
