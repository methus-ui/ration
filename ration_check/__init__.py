"""Ration Card Biometric Cross-Check for J&K ePOS (SRC_Trans_Int)."""

from .logic import evaluate, expected_commodities
from .parser import parse_result_html

__all__ = ["evaluate", "expected_commodities", "parse_result_html"]
__version__ = "1.0.0"
