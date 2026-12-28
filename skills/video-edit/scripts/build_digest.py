#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сжатый текстовый индекс выпуска (digest.tsv) — единственный вход для DeepSeek.

Строки: id, clip, in, out, dur, gap_after, kind, text (TSV, tab).
  kind = speech          — фраза речи (склейка слов ASR, разрез по паузе/длине/концу предложения)
         long_gap        — заметная пауза без слов
         broll_candidate — атмосферный участок без речи (эмбиент выше комнатного шума) или клип без речи

CLI:
  python skills/video-edit/scripts/build_digest.py <episode> [--max-chars N] [--max-row-chars N]
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

SENT_END = (".", "!", "?", "…", "»", "\"", ")")
SEC_PER_CHAR = 0.16  # ~6 символов/с нормальной речи


def row_is_suspicious(dur: float, text: str) -> bool:
    """Строка, у которой длина не сходится с объёмом текста (ASR растянул таймкоды)."""
    chars = len("".join(str(text).split()))
    if chars == 0:
        return False
    return dur > 2.5 * (chars * SEC_PER_CHAR) + 1.5


def build_phrases(words: list[dict], gap_s: float, max_words: int) -> list[dict]:
    phrases: list[list[dict]] = []
    cur: list[dict] = []
    for w in words:
        if cur:
            prev = cur[-1]
            if ((w["start"] - prev["end"]) > gap_s
                    or len(cur) >= max_words
                    or (prev["text"].rstrip().endswith(SENT_END) and len(cur) >= 3)):
                phrases.append(cur)
                cur = []
        cur.append(w)
    if cur:
        phrases.append(cur)
    out = []
    for p in phrases:
        out.append({
            "in": round(float(p[0]["start"]), 2),
            "out": round(float(p[-1]["end"]), 2),
            "text": " ".join(x["text"] for x in p),
            "words": len(p),
        })
    return out


def find_run(qr: list[dict], t: float) -> dict | None:
    for r in qr:
        if r["start"] - 0.06 <= t <= r["end"] + 0.06:
            return r
    return None


def run_stats_between(qr: list[dict], a: float, b: float) -> dict:
    """Статистика тишины в интервале [a,b] по quiet_run'ам (mean_db/min_db для b-roll решения)."""
    dbs, mins = [], []
    covered = 0.0
    for r in qr:
        if r["end"] <= a or r["start"] >= b:
            continue
        cov = min(b, r["end"]) - max(a, r["start"])
        if cov <= 0:
            continue
        covered += cov
        dbs.append(r["mean_db"])
        mins.append(r["min_db"])
    if not dbs:
        return {"covered_s": 0.0, "mean_db": None, "min_db": None}
    return {"covered_s": round(covered, 2), "mean_db": round(sum(dbs) / len(dbs), 1), "min_db": min(mins)}


def fmt_gap_text(gap: float, st: dict, room: float, broll: bool) -> str:
    mean = st.get("mean_db")
    tail = f", тихо {mean} dB" if mean is not None else ""
    if broll:
        return f"[[атмосфера {gap:.2f} с, эмбиент {mean} dB, без речи]]" if mean is not None else f"[[атмосфера {gap:.2f} с, без речи]]"
    return f"[[тишина {gap:.2f} с{tail}]]"


def rows_for_clip(key: str, ci: dict, words: list[dict], cfg: dict) -> list[dict]:
    d = cfg["digest"]
    gap_row_min = float(d["min_gap_row_s"])
    broll_min = float(d["broll_min_s"])
    amb_over = float(d["broll_ambient_over_room_db"])
    chunk_s = float(d["broll_chunk_s"])
    room = float(ci.get("room_db") or -60.0)
    qr = ci.get("quiet_runs") or []
    dur = float(ci["duration"])
    rows: list[dict] = []
    seq = 0

    def add(kind: str, a: float, b: float, gap_after: float, text: str) -> None:
        nonlocal seq
        seq += 1
        dur = round(max(0.0, b - a), 2)
        suspicious = kind == "speech" and row_is_suspicious(dur, text)
        rows.append({
            "id": f"{key}-{seq:03d}", "clip": key, "in": round(a, 2), "out": round(b, 2),
            "dur": dur, "gap_after": round(max(0.0, gap_after), 2),
            "kind": kind, "text": text + (" [?t]" if suspicious else ""),
            "suspicious": suspicious,
        })

    phrases = build_phrases(words, float(d["phrase_gap_s"]), int(d["max_words_per_row"]))

    if not phrases:
        # клип без речи = картинка для перебивки (b-roll); режем на куски по chunk_s (не короче 1 с)
        bounds: list[list[float]] = []
        t = 0.0
        while t < dur - 0.05:
            b = min(dur, t + chunk_s)
            if dur - b < 1.0:
                b = dur
            bounds.append([t, b])
            t = b
        for a, b in bounds:
            st = run_stats_between(qr, a, b)
            mean = st.get("mean_db")
            txt = (f"[[без речи {b - a:.2f} с, эмбиент {mean} dB]]" if mean is not None
                   else f"[[без речи {b - a:.2f} с]]")
            add("broll_candidate", a, b, 0.0, txt)
        return rows

    # пауза до первой фразы
    first_in = phrases[0]["in"]
    if first_in >= gap_row_min:
        st = run_stats_between(qr, 0.0, first_in)
        amb = st.get("mean_db") is not None and st["mean_db"] >= room + amb_over and first_in >= broll_min
        add("broll_candidate" if amb else "long_gap", 0.0, first_in, first_in, fmt_gap_text(first_in, st, room, amb))

    for idx, ph in enumerate(phrases):
        nxt = phrases[idx + 1]["in"] if idx + 1 < len(phrases) else dur
        run = find_run(qr, ph["out"])
        gap = max(0.0, min(nxt, run["end"] if run else nxt) - ph["out"])
        add("speech", ph["in"], ph["out"], gap, ph["text"])
        if idx + 1 < len(phrases):
            g = phrases[idx + 1]["in"] - ph["out"]
            if g >= gap_row_min:
                a, b = ph["out"], phrases[idx + 1]["in"]
                st = run_stats_between(qr, a, b)
                amb = g >= broll_min and st.get("mean_db") is not None and st["mean_db"] >= room + amb_over
                add("broll_candidate" if amb else "long_gap", a, b, g, fmt_gap_text(g, st, room, amb))
        else:
            g = dur - ph["out"]
            if g >= gap_row_min:
                a, b = ph["out"], dur
                st = run_stats_between(qr, a, b)
                amb = g >= broll_min and st.get("mean_db") is not None and st["mean_db"] >= room + amb_over
                add("broll_candidate" if amb else "long_gap", a, b, g, fmt_gap_text(g, st, room, amb))
    return rows

def sanitize(text: str, max_chars: int) -> str:
    t = " ".join(str(text).replace("\t", " ").split())
    if max_chars and len(t) > max_chars:
        t = t[: max_chars - 1].rstrip() + "…"
    return t


def row_line(r: dict, lim: int) -> str:
    return "\t".join([r["id"], r["clip"], f"{r['in']:.2f}", f"{r['out']:.2f}", f"{r['dur']:.2f}",
                      f"{r['gap_after']:.2f}", r["kind"], sanitize(r["text"], lim)])


def fit_budget(rows: list[dict], max_chars: int, max_row_chars: int) -> tuple[list[dict], int, bool]:
    """Ужимает digest в бюджет символов: тексты → выброс long_gap → ещё тексты → хвост."""

    def total(rs: list[dict], lim: int) -> int:
        return sum(len(row_line(r, lim)) + 1 for r in rs)

    lim = max_row_chars
    if total(rows, lim) <= max_chars:
        return rows, lim, False
    lim = min(lim, 100)
    if total(rows, lim) <= max_chars:
        return rows, lim, True
    rows = [r for r in rows if r["kind"] != "long_gap"]
    if total(rows, lim) <= max_chars:
        return rows, lim, True
    lim = min(lim, 60)
    if total(rows, lim) <= max_chars:
        return rows, lim, True
    while rows and total(rows, lim) > max_chars:
        rows = rows[:-1]
    return rows, lim, True


def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    max_chars = None
    max_row_chars = None
    i = 1
    while i < len(args):
        if args[i] == "--max-chars" and i + 1 < len(args):
            max_chars = int(args[i + 1]); i += 2; continue
        if args[i] == "--max-row-chars" and i + 1 < len(args):
            max_row_chars = int(args[i + 1]); i += 2; continue
        i += 1

    cfg = C.load_config()
    d = cfg["digest"]
    max_chars = int(max_chars or d["max_chars"])
    max_row_chars = int(max_row_chars or d["max_row_chars"])
    dirs = C.episode_dirs(episode)
    index = C.read_json(dirs["transcript"] / "audio_index.json", None)
    tr = C.read_json(dirs["transcript"] / "transcript.json", None)
    if not index:
        raise SystemExit("[digest] нет transcript/audio_index.json — запусти prep_audio.py")
    if not tr:
        raise SystemExit("[digest] нет transcript/transcript.json — запусти transcribe.py")

    order = [k for k in tr.get("order", index.get("order", [])) if k in index["clips"]]
    rows: list[dict] = []
    for key in order:
        ci = index["clips"][key]
        words = ((tr.get("clips") or {}).get(key) or {}).get("words") or []
        rows += rows_for_clip(key, ci, words, cfg)

    rows, lim, trimmed = fit_budget(rows, max_chars, max_row_chars)
    total_dur = sum(float(index["clips"][k]["duration"]) for k in order)
    speech_s = round(sum(r["dur"] for r in rows if r["kind"] == "speech"), 2)
    kinds = {k: sum(1 for r in rows if r["kind"] == k) for k in ("speech", "long_gap", "broll_candidate")}
    shortest = min((r["dur"] for r in rows if r["kind"] == "speech"), default=0.0)

    header = [
        f"episode={episode} mode={cfg['mode']} lang={cfg.get('language')} window_ms={cfg['prep']['window_ms']}",
        f"clips={len(order)} total_s={total_dur:.2f} speech_s={speech_s:.2f} rows={len(rows)} "
        f"(speech={kinds['speech']} long_gap={kinds['long_gap']} broll={kinds['broll_candidate']})",
        "cols: id clip in out dur gap_after kind text   (in/out/dur/gap_after — секунды внутри клипа)",
        "kinds: speech=фраза речи | long_gap=пауза без слов | broll_candidate=атмосфера без речи",
        "правило: резать только то, что в строках speech; broll_candidate не резать",
        "метка [?t] = таймкоды строки растянуты ASR (длина не сходится с текстом) — не режь по ней без уверенности",
    ]
    col_head = "\t".join(["id", "clip", "in", "out", "dur", "gap_after", "kind", "text"])
    body = [row_line(r, lim) for r in rows]
    text = "\n".join([f"# {h}" for h in header] + [col_head] + body) + "\n"
    chars = len(text)
    tokens_est = int(chars / 3)

    out_path = dirs["transcript"] / "digest.tsv"
    C.write_text(out_path, text)
    C.write_json(dirs["transcript"] / "digest.meta.json", {
        "version": 1, "episode": episode, "generated_at": C.now_iso(),
        "mode": cfg["mode"], "clips": order, "rows": len(rows), "kinds": kinds,
        "chars": chars, "tokens_est": tokens_est, "total_duration_s": round(total_dur, 2),
        "speech_s": speech_s, "shortest_speech_row_s": round(shortest, 2),
        "suspicious_rows": sum(1 for r in rows if r.get("suspicious")),
        "columns": ["id", "clip", "in", "out", "dur", "gap_after", "kind", "text"],
        "ids": [r["id"] for r in rows],
        "budget": {"max_chars": max_chars, "text_limit": lim, "trimmed": trimmed},
        "backend": tr.get("backend"), "model": tr.get("model"),
    })
    C.log(f"[digest] {len(rows)} строк (speech {kinds['speech']}, long_gap {kinds['long_gap']}, "
          f"broll {kinds['broll_candidate']}), {chars} символов ≈ {tokens_est} токенов"
          f"{' (ужато под бюджет)' if trimmed else ''} → {C.rel(out_path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

