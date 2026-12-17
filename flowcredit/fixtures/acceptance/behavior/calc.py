"""Small behaviour fixture for acceptance experiments.

`add` is deliberately wrong; `multiply` and `safe_div` are the regression
surface. The silent catch is an audit-visible symptom, not the fix target.
"""

from __future__ import annotations


def add(a, b):
    return a - b


def multiply(a, b):
    return a * b


def safe_div(a, b):
    try:
        return a / b
    except Exception: pass
