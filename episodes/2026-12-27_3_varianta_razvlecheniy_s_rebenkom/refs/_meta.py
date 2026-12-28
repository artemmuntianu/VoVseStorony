#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Точные метаданные шортлиста YouTube-референсов через yt-dlp.

Вход: refs/_shortlist.txt (по одному watch-URL в строке).
Выход: refs/meta.tsv (views, likes, comments, duration, upload_date, channel, title, id).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
URLS = HERE / "_shortlist.txt"
OUT = HERE / "meta.tsv"
FMT = "%(view_count)s|%(like_count)s|%(comment_count)s|%(duration)s|%(upload_date)s|%(channel)s|%(title)s|%(id)s"


def main() -> int:
    urls = [u.strip() for u in URLS.read_text(encoding="utf-8").splitlines() if u.strip()]
    lines = ["views\tlikes\tcomments\tdur_s\tupload\tchannel\ttitle\tid"]
    for u in urls:
        proc = subprocess.run(
            [sys.executable, "-m", "yt_dlp", "--skip-download", "--no-warnings", "--print", FMT, u],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        out = (proc.stdout or "").strip().splitlines()
        if proc.returncode != 0 or not out:
            lines.append(f"ERROR\t\t\t\t\t\t{(proc.stderr or '').strip().splitlines()[-1] if proc.stderr else ''}\t{u}")
            print(f"[fail] {u}: {(proc.stderr or '').strip()[:200]}")
            continue
        lines.append(out[-1].replace("|", "\t"))
        print(f"[ok] {out[-1][:120]}")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("->", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
