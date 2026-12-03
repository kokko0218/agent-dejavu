"""Isolated semantic lookup so hook callers can enforce a deadline."""

import json
import sys

from ..semantic import search


def main():
    query, limit, directory = json.load(sys.stdin)
    result = search(query, k=limit, store_dir=directory)
    print(json.dumps([
        hit["record"] for hit in result["records"]
        if not result.get("warning") and hit["score"] >= 0.25
        and hit["record"]["kind"] not in {"event", "state"}
    ]))


if __name__ == "__main__":
    main()
