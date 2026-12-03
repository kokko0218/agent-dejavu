"""Message catalog for recall formatting and the command-line interface."""

from .config import load_config

CATALOG = {
    "en": {
        "applies_when": "Works when",
        "not_when": "Doesn't work when",
        "separator": " / ",
        "provisional": "(provisional)",
        "stale": "(needs verification)",
        "description": "Recall lessons from previous coding sessions.",
        "not_found": "Record not found: {key}",
        "reason": "reason must not be empty",
        "truncated": "truncated: showing {limit} of {total} records; use --all for all results",
    },
    "ja": {
        "applies_when": "効く",
        "not_when": "効かない",
        "separator": "／",
        "provisional": "(仮)",
        "stale": "(要確認)",
        "description": "コーディングセッションの教訓を記録・検索します。",
        "not_found": "レコードが見つかりません: {key}",
        "reason": "理由は空にできません",
        "truncated": "{total}件中{limit}件を表示しています。全件表示には --all を使用してください",
    },
}


def messages():
    return CATALOG.get(load_config().locale, CATALOG["en"])
