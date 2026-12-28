#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ранжирует результаты yt-dlp-поиска по просмотрам (для отбора референсов).

Вход: refs/raw_results.tsv (query \t views \t duration_s \t channel \t title \t id).
Выход: refs/ranked.tsv + топ в stdout.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "raw_results.tsv"
OUT = HERE / "ranked.tsv"


def main() -> int:
    rows, seen = [], {}
    lines_in: list[str] = []
    for src in sorted(HERE.glob("raw_results*.tsv")):
        lines_in += src.read_text(encoding="utf-8").splitlines()
    for line in lines_in:
        parts = line.split("\t", 1)
        if len(parts) < 2:
            continue
        q = parts[0].lstrip("\ufeff").strip()
        sub = parts[1].rstrip("\r\n").split("|")
        if len(sub) < 5:
            continue
        views, dur, ch, vid = sub[0], sub[1], sub[2], sub[-1]
        title = "|".join(sub[3:-1]).strip()
        try:
            v = int(views or 0)
        except ValueError:
            v = 0
        try:
            d = int(dur or 0)
        except ValueError:
            d = 0
        if vid in seen:
            seen[vid]["queries"].add(q)
            continue
        seen[vid] = {"views": v, "dur": d, "ch": ch, "title": title, "id": vid, "queries": {q}}
        rows.append(seen[vid])

    rows.sort(key=lambda r: r["views"], reverse=True)
    lines = ["views\tdur_s\tchannel\ttitle\tid\tqueries"]
    for r in rows:
        lines.append(f"{r['views']}\t{r['dur']}\t{r['ch']}\t{r['title']}\t{r['id']}\t{' | '.join(sorted(r['queries']))}")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")

    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    for r in rows[:limit]:
        print(f"{r['views']:>10}  {r['dur']:>5}s  {r['id']}  {r['ch'][:28]:<28}  {r['title'][:95]}")
    print(f"\nвсего уникальных видео: {len(rows)}; полный список -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
