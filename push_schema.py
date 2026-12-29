"""hub が受け取ったセッションと会話ログを、決まった形に整える。

送信用トークンを持つ相手でも、想定外の値(HTML を含む ID、数値でない件数など)を
保存・配信させないため、項目と型をここで決めて、それ以外は捨てる。
"""

from __future__ import annotations

import math
import re

ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")
KIND_RE = re.compile(r"[a-z_]{1,32}")
STATUSES = {"running", "waiting", "interrupted", "error", "ended", "unknown"}


def valid_id(v) -> bool:
    return isinstance(v, str) and ID_RE.fullmatch(v) is not None


def _text(v) -> str:
    return v if isinstance(v, str) else ""


def _num(v):
    """有限の数値だけを通す(NaN や無限大はブラウザが JSON として読めない)。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        return v if math.isfinite(v) else None
    except OverflowError:
        return None


def _count(v):
    return max(0, _num(v) or 0)


def _kind(v) -> str:
    return v if isinstance(v, str) and KIND_RE.fullmatch(v) else ""


def _counts(v) -> dict:
    return {k: _count(n) for k, n in v.items()} if isinstance(v, dict) else {}


def _rows(v, fields: dict) -> list:
    if not isinstance(v, list):
        return []
    return [{k: conv(row.get(k)) for k, conv in fields.items()} for row in v if isinstance(row, dict)]


def _segments(v) -> list:
    if not isinstance(v, list):
        return []
    out = []
    for seg in v:
        if isinstance(seg, list) and len(seg) == 2:
            a, b = _num(seg[0]), _num(seg[1])
            if a is not None and b is not None:
                out.append([a, b])
    return out


def _times(v) -> list:
    return [t for t in v if _num(t) is not None] if isinstance(v, list) else []


SESSION_FIELDS = {
    "title": _text, "firstPrompt": _text, "project": _text, "projectName": _text, "branch": _text,
    "version": _text, "entrypoint": _text, "start": _num, "end": _num, "activeSec": _count,
    "segments": _segments, "statusSource": _kind, "lastKind": _kind, "workType": _text,
    "models": _counts, "assistantMessages": _count, "promptCount": _count, "tools": _counts,
    "prompts": lambda v: _rows(v, {"ts": _num, "text": _text}),
    "files": lambda v: _rows(v, {"path": _text, "edits": _count, "last": _num, "times": _times}),
    "commits": lambda v: _rows(v, {"ts": _num, "hash": _text, "branch": _text, "message": _text}),
    "tasks": lambda v: _rows(v, {"id": _text, "content": _text, "status": _kind, "ts": _num}),
    "taskSource": _text,
    "issues": lambda v: _rows(v, {"ts": _num, "kind": _kind, "label": _text, "text": _text, "detail": _text}),
    "subagentRecords": _count,
}


def clean_session(s) -> dict | None:
    """整えたセッションを返す。ID が無い・形が違うものは None。"""
    if not isinstance(s, dict) or not valid_id(s.get("id")):
        return None
    status = s.get("status")
    tokens = s.get("tokens") if isinstance(s.get("tokens"), dict) else {}
    return {
        "id": s["id"],
        "status": status if isinstance(status, str) and status in STATUSES else "unknown",
        "tokens": {k: _count(tokens.get(k)) for k in ("input", "output", "cacheRead", "cacheCreate")},
        **{k: conv(s.get(k)) for k, conv in SESSION_FIELDS.items()},
    }


def clean_events(events) -> list:
    return _rows(events, {"ts": _num, "kind": _kind, "tool": _text, "text": _text, "side": bool})


def clean_logs(logs) -> dict:
    if not isinstance(logs, dict):
        return {}
    return {sid: clean_events(ev) for sid, ev in logs.items() if valid_id(sid) and isinstance(ev, list)}
