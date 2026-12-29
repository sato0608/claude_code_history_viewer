"""ローカル表示用の鍵(このパソコンの利用者本人だけが読めるファイル)を扱う。

パスワードを設定していないローカル表示では、この鍵でログインを求める。
同じパソコンの別の利用者や、悪意のあるウェブページから履歴を読まれないようにするため。
"""

from __future__ import annotations

import os
import secrets
import time
from pathlib import Path

KEY_FILE = Path.home() / ".claude-code-program" / "local_key"


def read_key(path: Path = KEY_FILE) -> str | None:
    try:
        return path.read_text(encoding="ascii").strip() or None
    except (OSError, ValueError):
        return None


def load_or_create_key(path: Path = KEY_FILE) -> str:
    """鍵を読む。無ければ作る(最初から本人だけが読める権限で作成する)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        for _ in range(20):  # 別のプロセスが作成中なら、書き終わるまで少し待つ
            key = read_key(path)
            if key:
                return key
            time.sleep(0.05)
        raise OSError(f"鍵のファイルが空か、読めません。削除してから起動し直してください: {path}")
    key = secrets.token_urlsafe(24)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(key + "\n")
    return key
