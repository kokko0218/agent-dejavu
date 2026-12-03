"""Session delivery state and expiration under a shared file lock."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import tempfile
import time

from .._persistence import record_hash

_TTL = 7 * 86400


@contextmanager
def _lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".lock").open("a") as stream:
        deadline = time.monotonic() + 0.25
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Hook session state is busy") from None
                time.sleep(0.01)
        yield


def _prune(directory):
    now = time.time()
    marker = directory / ".pruned"
    if marker.exists() and now - marker.stat().st_mtime < 3600:
        return
    for path in directory.glob("*.json"):
        if now - path.stat().st_mtime >= _TTL:
            path.unlink()
    marker.touch()


def _load(path):
    try:
        if time.time() - path.stat().st_mtime >= _TTL:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def deliver(runtime_dir, provider, session_id, records, pack, emit):
    """Emit unseen versions, then remember exactly what was delivered."""
    if not session_id:
        context, _ = pack(records)
        if context:
            emit(context)
        return
    directory = runtime_dir / "sessions"
    key = hashlib.sha256(f"{provider}:{session_id}".encode("utf-8")).hexdigest()
    path = directory / (key + ".json")
    with _lock(directory):
        _prune(directory)
        seen = _load(path)
        versions = {record["id"]: record_hash(record) for record in records}
        context, selected = pack(record for record in records
                                 if versions[record["id"]] != seen.get(record["id"]))
        if not context:
            if seen:
                path.touch()
            return
        seen.update((record["id"], versions[record["id"]]) for record in selected)
        fd, temp = tempfile.mkstemp(dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(seen, stream)
            emit(context)
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
