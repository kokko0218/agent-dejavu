"""Lexical ranking and recall formatting."""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ._persistence import _current_view
from ._references import suspect_records
from .config import workspace_today
from .locale import CATALOG, messages
from typing import Any


_ASCII_TOKEN_RE = re.compile(r"[a-z0-9_]+(?:[./-][a-z0-9_]+)*")


_TOKEN_PART_RE = re.compile(r"[a-z0-9]+")


_CJK_RUN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff66-\uff9f]+")


_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff66-\uff9f]")


_ENGLISH_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "in", "into", "is", "it", "of", "on", "or", "that", "the", "to",
    "with",
})

_SHORT_TECH_TOKEN_RE = re.compile(
    r"(?:[a-z][0-9]|[0-9][a-z]|cd|rm|mv|cp|ln|ls|jq|rg|fd|uv|sh|py|js|ts|rs|go|db|pi|ai|os|io|id|ip|pr|ui|ux|qa|ci|gh)"
)

_JA_STOP_BIGRAMS = frozenset({
    "です", "ます", "した", "して", "から", "まで", "では", "には",
    "とは", "にも", "への", "での", "って", "ので", "のに", "れば",
    "たら", "つつ", "また", "なお", "こと", "もの", "ため", "よう",
    "いる", "ある", "なる", "れる", "られ", "ない", "たい", "これ",
    "それ", "あれ", "この", "その", "どの", "ここ", "そこ", "でき",
    "きる", "るこ", "より",
})


DEFAULT_TOPK_MIN_SCORE = 0.8


def effective_gist(record: dict[str, Any], annotations: dict[str, str]) -> str | None:
    return record.get("gist") or annotations.get(record["id"])


def cut_at_boundary(text: str, limit: int = 140) -> str:
    """Flatten newlines and shorten at the last useful sentence boundary."""
    text = text.replace(chr(10), " ")
    if len(text) <= limit:
        return text
    prefix = text[:max(0, limit - 1)]
    cuts = []
    for boundary in ("。", " | ", "; ", "、", ", ", ". "):
        position = prefix.rfind(boundary)
        if position >= 0:
            end = position if boundary == " | " else position + len(boundary)
            if end > 40:
                cuts.append(end)
    return prefix[:max(cuts)].rstrip() + "…" if cuts else prefix + "…"


def injection_text(record: dict[str, Any], annotations: dict[str, str] | None = None,
                   limit: int = 140, *, locale: str | None = None) -> str:
    """Prefer a gist, then append applicability and freshness markers."""
    labels = messages() if locale is None else CATALOG.get(locale, CATALOG["en"])
    text = effective_gist(record, annotations or {}) or cut_at_boundary(record["statement"], limit)
    conditions = [f"{labels[field]}: {record[field]}" for field in ("applies_when", "not_when")
                  if record.get(field)]
    if conditions:
        text += " (" + labels["separator"].join(conditions) + ")"
    source_run = (record.get("source") or {}).get("run_id") or ""
    if record.get("valid_until") and source_run.startswith(("memory-dream:", "memory-learn:")):
        text += " " + labels["provisional"]
    checked = record.get("verified_at") or record.get("created_at")
    if checked and labels["stale"].strip("()") not in text:
        try:
            if date.fromisoformat(checked[:10]) < workspace_today() - timedelta(days=90):
                text += " " + labels["stale"]
        except ValueError:
            pass
    return text


def _accept_ascii_token(token: str) -> bool:
    if token in _ENGLISH_STOPWORDS:
        return False
    return len(token) >= 3 or bool(_SHORT_TECH_TOKEN_RE.fullmatch(token))


def _tokenize(text: str) -> list[str]:
    """Tokenize identifiers and CJK/kana runs for lightweight recall."""
    tokens: list[str] = []
    for match in re.finditer(
        rf"(?P<ascii>{_ASCII_TOKEN_RE.pattern})|(?P<cjk>{_CJK_RUN_RE.pattern})",
        text.lower(),
    ):
        ascii_token = match.group("ascii")
        if ascii_token is not None:
            if _accept_ascii_token(ascii_token):
                tokens.append(ascii_token)
            for part in _TOKEN_PART_RE.findall(ascii_token):
                if part != ascii_token and _accept_ascii_token(part):
                    tokens.append(part)
            continue

        run = match.group("cjk")
        chars = _CJK_CHAR_RE.findall(run)
        if len(chars) == 1:
            tokens.append(chars[0])
        else:
            for index in range(len(chars) - 1):
                bigram = chars[index] + chars[index + 1]
                if bigram not in _JA_STOP_BIGRAMS:
                    tokens.append(bigram)
    return tokens


def _record_corpus_text(record: dict[str, Any]) -> str:
    applies_to = record.get("applies_to") or {}
    fields = [record.get("key") or "", record.get("statement") or "", record.get("rationale") or ""]
    fields.extend(applies_to.get("paths") or [])
    fields.extend(applies_to.get("commands") or [])
    return " ".join(fields)


def format_record_full(record: dict[str, Any]) -> str:
    """Return a record statement with its rationale, without truncation."""
    statement = record["statement"]
    if record.get("rationale"):
        statement += " | rationale: " + record["rationale"]
    return statement


def _created_at_sort_key(record: dict[str, Any]) -> datetime:
    created_at = datetime.fromisoformat(record["created_at"].replace("Z", "+00:00"))
    return created_at.replace(tzinfo=timezone.utc) if created_at.tzinfo is None else created_at


def topk(# noqa: PLR0913 - preserve the public topk API
    store_dir: Path,
    text: str,
    k: int = 3,
    min_score: float = DEFAULT_TOPK_MIN_SCORE,
    exclude_kinds: tuple[str, ...] = (),
) -> list[tuple[float, dict[str, Any]]]:
    """Return the highest-scoring active memory records for free-text recall."""
    if k <= 0:
        return []
    query_terms = sorted(set(_tokenize(text)))
    if not query_terms:
        return []

    return _jsonl_topk(store_dir, query_terms, min_score, exclude_kinds)[:k]


def _jsonl_topk(store_dir, query_terms, min_score, exclude_kinds):
    active = [
        record for record in _current_view(store_dir).values()
        if currently_valid(record)
    ]
    if exclude_kinds:
        active = [r for r in active if r["kind"] not in exclude_kinds]
    if not active:
        return []

    suspects = {item["id"] for item in suspect_records(store_dir, records=active)}
    scores = _bm25([_record_corpus_text(record) for record in active], query_terms)
    scored = []
    for score, record in zip(scores, active):
        if score < min_score:
            continue
        if record["id"] in suspects:
            score *= 0.6
        scored.append((score, record))
    scored.sort(key=lambda item: (item[0], _created_at_sort_key(item[1])), reverse=True)
    return scored


def _bm25(texts, query_terms):
    documents = [Counter(_tokenize(text)) for text in texts]
    average_length = sum(sum(doc.values()) for doc in documents) / len(documents)
    if average_length == 0:
        return []
    document_frequency = Counter(term for doc in documents for term in doc)
    scores = []
    k1, b = 1.2, 0.75
    for frequencies in documents:
        document_length = sum(frequencies.values())
        score = 0.0
        for term in query_terms:
            frequency = frequencies.get(term, 0)
            if not frequency:
                continue
            df = document_frequency[term]
            idf = math.log(1 + (len(documents) - df + 0.5) / (df + 0.5))
            denominator = frequency + k1 * (1 - b + b * document_length / average_length)
            score += idf * frequency * (k1 + 1) / denominator
        scores.append(score)
    return scores


def currently_valid(record: dict[str, Any]) -> bool:
    """Return whether a record is eligible for automatic delivery."""
    valid_until = record.get("valid_until")
    return (
        record.get("status") == "active"
        and not record.get("superseded_by")
        and (not valid_until or valid_until >= workspace_today().isoformat())
    )
