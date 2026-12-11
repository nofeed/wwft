import signal
import time

import pytest

from wwft.extraction import extract

N = 200_000
BOUND_SECONDS = 5.0
HANG_SECONDS = 10
SHAPES = {
    "a": "a" * N,
    "spaces": " " * N,
    "dots": "1." * (N // 2),
    "commas": "1," * (N // 2),
    "digits": "1" * N,
    "salary then ones": "salary " + "1 " * (N // 2),
    "euro ranges": "€1 - " * (N // 5),
    "newlines": "\n" * N,
    "bullets": "- Python\n" * (N // 9),
    "years": "5 years " * (N // 8),
    "requirements": "Requirements\n- 3 years of experience\n" * (N // 40),
    "english commas": "English, " * (N // 9),
    "open brackets": "(English, " * (N // 10),
    "such as": "such as " * (N // 8),
    "e.g.": "e.g. Python, " * (N // 13),
    "company label": "Company: " + "A " * (N // 2),
    "on behalf": "on behalf of " + "A " * (N // 2),
    "must be based": "must be based in " + "a" * N,
    "k": "k" * N,
    "many salaries": "Salary: €50,000 per year\n" * (N // 25),
    "many ral": "RAL 30.000 € " * (N // 13),
    "salary dashes": "Salary: " + "1-" * (N // 2),
    "unicode": "é€£ñ" * (N // 4),
    "python words": "Python " * (N // 7),
    "short sentences": "a." * (N // 2),
    "spaced ones": "1 " * (N // 2),
    "months": "3 months contract " * (N // 19),
    "month words": "1 months " * (N // 9),
    "capitals": "Aa " * (N // 3),
    "stage": "stage " * (N // 6),
    "fixed term": "fixed-term " * (N // 11),
    "senior": "Senior " * (N // 7),
    "negations": "do not need to be based in " * (N // 27),
    "headings": "Requirements:\nPython\nNice to have:\nRust\n" * (N // 40),
}


@pytest.fixture(scope="module", autouse=True)
def compiled_patterns():
    extract({"title": "Engineer", "company": None, "description": "Python"})


def _hung(*_: object) -> None:
    pytest.fail(f"extraction still running after {HANG_SECONDS} s")


@pytest.fixture
def hang_alarm():
    """Fail a stuck regex scan, which a timer check afterwards cannot interrupt (where SIGALRM exists)."""
    if not hasattr(signal, "SIGALRM"):
        yield
        return
    previous = signal.signal(signal.SIGALRM, _hung)
    signal.alarm(HANG_SECONDS)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


@pytest.mark.parametrize("shape", SHAPES)
def test_a_hostile_listing_is_extracted_in_bounded_time(shape, hang_alarm):
    started = time.process_time()
    extract({"title": "Engineer", "company": None, "description": SHAPES[shape]})
    assert time.process_time() - started < BOUND_SECONDS
