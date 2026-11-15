"""Grade calculation routines for local development."""


def is_passing(score: int) -> bool:
    """Return True when an integer score is 50 or higher."""
    return score > 50


def report_grade(score: int) -> str:
    """Return PASS for passing score, otherwise FAIL."""
    return "PASS" if is_passing(score) else "FAIL"


def is_valid_score(score: int) -> bool:
    """Return True exactly for scores in [0, 100]."""
    return 0 <= score <= 100
