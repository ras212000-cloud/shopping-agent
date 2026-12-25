"""Pluggable price checkers. Each checker returns a CheckResult."""
from .base import CheckResult, BaseChecker
from .amazon import AmazonChecker
from .flipkart import FlipkartChecker
from .flipkart_minutes import FlipkartMinutesChecker
from .blinkit import BlinkitChecker
from .instamart import InstamartChecker

__all__ = [
    "CheckResult",
    "BaseChecker",
    "AmazonChecker",
    "FlipkartChecker",
    "FlipkartMinutesChecker",
    "BlinkitChecker",
    "InstamartChecker",
]
