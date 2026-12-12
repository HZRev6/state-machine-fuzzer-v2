"""Entry point: ``uvicorn main:app --reload``."""

from fuzzer.api import app

__all__ = ["app"]
