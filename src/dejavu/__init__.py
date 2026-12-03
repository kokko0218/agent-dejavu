"""Déjà vu for your coding agents."""

from .store import (
    ValidationError, add, get, history, injection_text, list_records, query, set_state,
    supersede, suspect, topk, unset_state, validate, validate_record,
)

from .semantic import index, search

__version__ = "0.2.0"

__all__ = [
    "__version__", "ValidationError", "add", "get", "history", "injection_text",
    "list_records", "query", "set_state", "supersede", "suspect", "topk", "unset_state",
    "validate", "validate_record", "index", "search",
]
