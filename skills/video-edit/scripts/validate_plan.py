#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проверка плана монтажа: схема, snap резов к реальной тишине (10 мс), анти-«пылесос».

Режимы:
  (без флагов)  строгий: рез должен уже лежать в тишине (|Δ| <= snap_tolerance_ms),
                иначе ошибка и exit 1.
  --fix         авто-snap к самому тихому 10-мс слайсу в quiet run, невозможные резы
                отбрасываются с предупреждением. Всегда пишет plan.resolved.json.

Артефакты: plan/validation.json, plan/validation.fix.json (при --fix), plan/plan.resolved.json,
           plan/edit-plan.md (причина каждого реза, запрошенные → фактические границы, Δ в мс).

CLI:
  python skills/video-edit/scripts/validate_plan.py <episode> [--fix] [--plan PATH]
      [--mode vlog_keep_air] [--max-removed 0.35] [--max-cuts-per-min 10] [--no-resolved]
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

KINDS = ("duplicate", "retake", "stumble", "filler", "long_pause", "tech")
# Рез-пауза: внутри окна не должно быть речи вообще.
PAUSE_KINDS = ("long_pause",)
# Рез речи: удаляются ненужные слова (дубль/оговорка/паразит/техбрак).
# Границы всё равно обязаны лежать в тишине, а покрытие проверяется по evidence из digest.
SPEECH_KINDS = tuple(k for k in KINDS if k not in PAUSE_KINDS)
GUARD_TOL_S = 0.02
EVIDENCE_COVER_TOL_S = 0.35
EVIDENCE_OVER_TOL_S = 1.2
ASSETS_PATH = C.ROOT / "tooling" / "assets.json"
SFX_KINDS = ("whoosh", "pop", "ding")
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".mkv", ".webm")


def load_assets() -> dict:
    """Разрешённые ассеты выпуска (tooling/assets.json): music/broll/brand."""
    return C.read_json(ASSETS_PATH, {}) or {}


def clip_dur(index: dict | None, key: str) -> float:
    return float(((index or {}).get("clips", {}).get(key) or {}).get("duration") or 0.0)


def safe_key(prefix: str, name: str) -> str:
    """Ключ внешнего ассета: broll:<stem> / brand:<stem> / card:<id>."""
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(str(name)).stem).strip("_") or "x"
    return f"{prefix}:{stem}"


def validate_fx_fields(plan: dict, keys: list[str], index: dict | None, assets: dict) -> list[str]:
    """Проверка полей v1.1 (LLM как монтажёр): music, sfx_cues, zoom, hook, broll_inserts,
    fact_cards, brand. Возвращает список ошибок (пустой — всё ок)."""
    errs: list[str] = []

    def num(v) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    # --- music
    mus = plan.get("music")
    if mus is not None:
        if not isinstance(mus, dict):
            errs.append("music должен быть объектом")
        else:
            allowed = {str(m.get("file")) for m in (assets.get("music") or []) if isinstance(m, dict)}
            tr = mus.get("track")
            if tr is not None:
                if not isinstance(tr, str) or not tr.strip():
                    errs.append("music.track должен быть непустой строкой (имя файла из ASSETS.music)")
                elif allowed and tr not in allowed:
                    errs.append(f"music.track {tr!r} не из ASSETS.music: {sorted(allowed)}")
                elif not (C.ROOT / "media" / "music" / tr).exists():
                    errs.append(f"music.track: файл media/music/{tr} не найден")
            for f, lo, hi in (("gain_db", -36, -8), ("duck_depth_db", 0, 18),
                              ("fade_in_s", 0, 8), ("fade_out_s", 0, 8)):
                v = mus.get(f)
                if v is not None and (not num(v) or not (lo <= float(v) <= hi)):
                    errs.append(f"music.{f} вне диапазона {lo}..{hi}: {v!r}")

    # --- ambience (эмбиент-подложка из атмосферного отрезка исходника)
    amb = plan.get("ambience")
    if amb is not None:
        if not isinstance(amb, dict):
            errs.append("ambience должен быть объектом")
        else:
            if amb.get("clip") not in keys:
                errs.append(f"ambience: клип {amb.get('clip')!r} отсутствует в audio_index")
            if not (num(amb.get("start")) and num(amb.get("end"))):
                errs.append("ambience: start/end должны быть числами (секунды внутри клипа)")
            else:
                a, e = float(amb["start"]), float(amb["end"])
                d = clip_dur(index, str(amb.get("clip")))
                if amb.get("clip") in keys and e > d + 0.05:
                    errs.append(f"ambience: отрезок [{a:.2f}, {e:.2f}] за пределами клипа 0..{d:.2f}")
                elif not (0 <= a < e):
                    errs.append(f"ambience: отрезок [{a:.2f}, {e:.2f}] некорректен")
                elif not (2.0 <= e - a <= 60.0):
                    errs.append(f"ambience: длина {e - a:.1f} с вне 2–60 с")
            for f, lo, hi in (("gain_db", -44, -16), ("duck_depth_db", 0, 18),
                              ("fade_in_s", 0, 8), ("fade_out_s", 0, 8)):
                v = amb.get(f)
                if v is not None and (not num(v) or not (lo <= float(v) <= hi)):
                    errs.append(f"ambience.{f} вне диапазона {lo}..{hi}: {v!r}")

    # --- sfx_cues (clip-time)
    sfx = plan.get("sfx_cues")
    if sfx is not None:
        if not isinstance(sfx, list):
            errs.append("sfx_cues должен быть массивом")
        else:
            if len(sfx) > 40:
                errs.append(f"sfx_cues: слишком много ({len(sfx)} > 40)")
            for i, c in enumerate(sfx):
                tag = f"sfx_cues[{i}]"
                if not isinstance(c, dict):
                    errs.append(f"{tag}: не объект")
                    continue
                if c.get("clip") not in keys:
                    errs.append(f"{tag}: клип {c.get('clip')!r} отсутствует в audio_index")
                if c.get("kind") not in SFX_KINDS:
                    errs.append(f"{tag}: kind {c.get('kind')!r} не из {SFX_KINDS}")
                if not num(c.get("t")):
                    errs.append(f"{tag}: t должно быть числом (секунда внутри клипа)")
                elif c.get("clip") in keys and float(c["t"]) > clip_dur(index, c["clip"]) + 0.05:
                    errs.append(f"{tag}: t={c['t']} за пределами клипа "
                                f"({clip_dur(index, c['clip']):.1f} с)")
                if c.get("gain_db") is not None and (not num(c["gain_db"]) or not (-36 <= float(c["gain_db"]) <= 0)):
                    errs.append(f"{tag}: gain_db вне −36..0: {c['gain_db']!r}")

    # --- zoom (окна пуш-инов)
    zm = plan.get("zoom")
    if zm is not None:
        if not isinstance(zm, list):
            errs.append("zoom должен быть массивом")
        else:
            if len(zm) > 30:
                errs.append(f"zoom: слишком много ({len(zm)} > 30)")
            for i, z in enumerate(zm):
                tag = f"zoom[{i}]"
                if not isinstance(z, dict):
                    errs.append(f"{tag}: не объект")
                    continue
                if z.get("clip") not in keys:
                    errs.append(f"{tag}: клип {z.get('clip')!r} отсутствует в audio_index")
                    continue
                if not (num(z.get("start")) and num(z.get("end"))):
                    errs.append(f"{tag}: start/end должны быть числами")
                    continue
                s, e, dur = float(z["start"]), float(z["end"]), clip_dur(index, z["clip"])
                if not (0 <= s < e <= dur + 0.05):
                    errs.append(f"{tag}: окно [{s:.2f}, {e:.2f}] вне клипа 0..{dur:.2f}")
                sc = z.get("scale", 1.06)
                if not num(sc) or not (1.0 < float(sc) <= 1.25):
                    errs.append(f"{tag}: scale {sc!r} вне 1.0–1.25")

    # --- hook (крючок в начало)
    hk = plan.get("hook")
    if hk is not None:
        if not isinstance(hk, dict):
            errs.append("hook должен быть объектом")
        else:
            if hk.get("clip") not in keys:
                errs.append(f"hook.clip {hk.get('clip')!r} отсутствует в audio_index")
            elif not (num(hk.get("start")) and num(hk.get("end"))):
                errs.append("hook.start/end должны быть числами")
            else:
                s, e, dur = float(hk["start"]), float(hk["end"]), clip_dur(index, hk["clip"])
                if not (0 <= s < e <= dur + 0.05):
                    errs.append(f"hook: окно [{s:.2f}, {e:.2f}] вне клипа 0..{dur:.2f}")
                elif not (1.5 <= e - s <= 15.0):
                    errs.append(f"hook: длина {e - s:.2f} с вне 1.5–15 с")

    # --- teaser (нарезка лучших кусков в начало ролика)
    # Канон: 4–6 кадров по 0.8–2.5 с, суммарно 5–10 с (жёсткий максимум 12 с), разные сцены,
    # кадры к концу короче (разгон). Тизер заменяет hook; материал в ролике остаётся на месте.
    ts = plan.get("teaser")
    if ts is not None:
        if not isinstance(ts, list):
            errs.append("teaser должен быть массивом")
        else:
            if not (2 <= len(ts) <= 8):
                errs.append(f"teaser: кадров {len(ts)} вне 2–8 (канон: 4–6)")
            elif not (4 <= len(ts) <= 6):
                warns.append(f"teaser: кадров {len(ts)} (канон: 4–6)")
            total = 0.0
            durs: list[float] = []
            prev: dict | None = None
            for i, sh in enumerate(ts):
                tag = f"teaser[{i}]"
                if not isinstance(sh, dict):
                    errs.append(f"{tag}: не объект")
                    continue
                if sh.get("clip") not in keys:
                    errs.append(f"{tag}: клип {sh.get('clip')!r} отсутствует в audio_index")
                    continue
                if not (num(sh.get("start")) and num(sh.get("end"))):
                    errs.append(f"{tag}: start/end должны быть числами")
                    continue
                s, e = float(sh["start"]), float(sh["end"])
                dur = clip_dur(index, sh["clip"])
                if not (0 <= s < e <= dur + 0.05):
                    errs.append(f"{tag}: окно [{s:.2f}, {e:.2f}] вне клипа 0..{dur:.2f}")
                    continue
                if not (0.7 <= e - s <= 3.0):
                    errs.append(f"{tag}: длина {e - s:.2f} с вне 0.7–3.0 с (канон: 0.8–2.5)")
                elif not (0.8 <= e - s <= 2.5):
                    warns.append(f"{tag}: длина {e - s:.2f} с (канон: 0.8–2.5)")
                if prev and prev["clip"] == sh["clip"] and abs(s - float(prev["end"])) < 8.0:
                    warns.append(f"{tag}: тот же клип рядом с предыдущим кадром — нужны разные сцены")
                total += e - s
                durs.append(e - s)
                prev = {"clip": sh["clip"], "end": e}
            if total > 12.0:
                errs.append(f"teaser: суммарная длина {total:.1f} с > 12 с (канон: 5–10 с)")
            elif not (5.0 <= total <= 10.0):
                warns.append(f"teaser: суммарная длина {total:.1f} с (канон: 5–10 с)")
            if len(durs) >= 3 and durs[-1] > durs[0]:
                warns.append("teaser: последний кадр длиннее первого — по канону кадры к концу короче")

    # --- broll_inserts (внешний b-roll из media/broll)
    ins = plan.get("broll_inserts")
    if ins is not None:
        if not isinstance(ins, list):
            errs.append("broll_inserts должен быть массивом")
        else:
            seen: set[str] = set()
            for i, b in enumerate(ins):
                tag = f"broll_inserts[{i}]"
                if not isinstance(b, dict):
                    errs.append(f"{tag}: не объект")
                    continue
                bid = str(b.get("id") or "")
                if not bid or bid in seen:
                    errs.append(f"{tag}: пустой или повторяющийся id {bid!r}")
                seen.add(bid)
                fname = str(b.get("file") or "")
                if fname in (keys or []):
                    # ключ клипа выпуска (BROLL_CATALOG): вставка берёт отрезок исходника
                    ci = ((index or {}).get("clips") or {}).get(fname) or {}
                    fp = Path(str(ci.get("abs_path") or ""))
                else:
                    fp = C.ROOT / "media" / "broll" / fname
                if not fname or not str(fp) or fp.suffix.lower() not in VIDEO_EXT or not fp.exists():
                    errs.append(f"{tag}: файла {fname!r} нет ни в media/broll, ни среди клипов выпуска "
                                f"(или это не видео)")
                    continue
                if not (num(b.get("in")) and num(b.get("out"))):
                    errs.append(f"{tag}: in/out должны быть числами")
                    continue
                try:
                    dur = float(C.ffprobe(fp)["duration"])
                except Exception as exc:  # noqa: BLE001
                    errs.append(f"{tag}: ffprobe не прочитал {fp.name}: {exc}")
                    continue
                a, e = float(b["in"]), float(b["out"])
                if not (0 <= a < e <= dur + 0.05):
                    errs.append(f"{tag}: отрезок [{a:.2f}, {e:.2f}] вне файла 0..{dur:.2f}")
                elif not (0.4 <= e - a <= 15.0):
                    errs.append(f"{tag}: длина {e - a:.2f} с вне 0.4–15 с")
                aft = b.get("after")
                if not isinstance(aft, dict) or aft.get("clip") not in keys or not num(aft.get("t")):
                    errs.append(f"{tag}: after должен быть {{clip (из audio_index), t (число)}}")
                elif float(aft["t"]) > clip_dur(index, aft["clip"]) + 0.05:
                    errs.append(f"{tag}: after.t={aft['t']} за пределами клипа {aft['clip']}")

    # --- fact_cards (карточки с фактами)
    fc = plan.get("fact_cards")
    if fc is not None:
        if not isinstance(fc, list):
            errs.append("fact_cards должен быть массивом")
        else:
            if len(fc) > 12:
                errs.append(f"fact_cards: слишком много ({len(fc)} > 12)")
            seen_c: set[str] = set()
            for i, c in enumerate(fc):
                tag = f"fact_cards[{i}]"
                if not isinstance(c, dict):
                    errs.append(f"{tag}: не объект")
                    continue
                cid = str(c.get("id") or "")
                if not cid or cid in seen_c:
                    errs.append(f"{tag}: пустой или повторяющийся id {cid!r}")
                seen_c.add(cid)
                txt = c.get("text")
                if not isinstance(txt, str) or not (8 <= len(txt.strip()) <= 220):
                    errs.append(f"{tag} ({cid}): text должен быть строкой 8–220 символов")
                d = c.get("duration_s", 3.0)
                if not num(d) or not (1.5 <= float(d) <= 6.0):
                    errs.append(f"{tag} ({cid}): duration_s {d!r} вне 1.5–6.0")
                aft = c.get("after")
                if not isinstance(aft, dict) or aft.get("clip") not in keys or not num(aft.get("t")):
                    errs.append(f"{tag} ({cid}): after должен быть {{clip (из audio_index), t (число)}}")
                elif float(aft["t"]) > clip_dur(index, aft["clip"]) + 0.05:
                    errs.append(f"{tag} ({cid}): after.t={aft['t']} за пределами клипа {aft['clip']}")

    # --- brand (финальная карточка): только файлы из ASSETS.brand (CTA-оверлей shorts не входит)
    br = plan.get("brand")
    if br is not None:
        if not isinstance(br, dict):
            errs.append("brand должен быть объектом")
        else:
            ec = br.get("end_card")
            if ec is not None:
                allowed_b = {str(x.get("file")) for x in (assets.get("brand") or []) if isinstance(x, dict)}
                if not isinstance(ec, dict) or not ec.get("asset"):
                    errs.append("brand.end_card должен быть объектом с полем asset")
                else:
                    a = str(ec["asset"])
                    if allowed_b and a not in allowed_b:
                        errs.append(f"brand.end_card.asset {a!r} не из ASSETS.brand: {sorted(allowed_b)}")
                    elif not (C.ROOT / "media" / "brand" / a).exists():
                        errs.append(f"brand.end_card.asset: файла media/brand/{a} нет")
                    d = ec.get("duration_s", 2.5)
                    if not num(d) or not (1.0 <= float(d) <= 6.0):
                        errs.append(f"brand.end_card.duration_s {d!r} вне 1.0–6.0")
    return errs



def load_digest_rows(dirs: dict) -> dict:
    """digest.tsv → {id: {clip, in, out, kind, text}} для проверки evidence."""
    p = dirs["transcript"] / "digest.tsv"
    rows: dict = {}
    if not p.exists():
        return rows
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#") or line.startswith("id\t"):
            continue
        parts = line.split("\t")
        if len(parts) < 8:
            continue
        try:
            rows[parts[0]] = {"clip": parts[1], "in": float(parts[2]), "out": float(parts[3]),
                              "dur": float(parts[4]), "kind": parts[6], "text": parts[7]}
        except ValueError:
            continue
    return rows


def evidence_span(evidence: list, rows: dict | None, near: tuple[float, float] | None = None,
                  pad: float = 1.2) -> tuple[float, float] | None:
    """Диапазон речевых строк digest, подтверждающих рез.

    near=(A,B) — учитываются только строки рядом с окном реза: для дубля вторая (оставляемая)
    попытка может быть указана в evidence как контекст и не должна попадать в требуемый диапазон.
    Строки не-речевые (broll_candidate / long_gap) и строки с меткой [?t] (растянутые таймкоды)
    в проверку покрытия не входят.
    """
    if not evidence or not rows:
        return None
    spans = []
    for i in evidence:
        r = rows.get(i)
        if not r or r.get("kind") != "speech" or "[?t]" in (r.get("text") or ""):
            continue
        if near is not None and (r["out"] < near[0] - pad or r["in"] > near[1] + pad):
            continue
        spans.append((r["in"], r["out"]))
    if not spans:
        return None
    return min(s for s, _ in spans), max(e for _, e in spans)


def overlap_len(a: float, b: float, regions: list[list[float]]) -> float:
    tot = 0.0
    for s, e in regions:
        if e <= a:
            continue
        if s >= b:
            break
        tot += max(0.0, min(b, e) - max(a, s))
    return tot


def clip_words(dirs: dict, key: str) -> list[tuple[float, float]]:
    """Слова Whisper клипа как (start, end) — для фолбэка «рез по паузе между словами»."""
    blob = C.read_json(Path(dirs["words"]) / f"{key}.json", {}) or {}
    out: list[tuple[float, float]] = []
    for w in (blob.get("words") or []):
        s = w.get("start", w.get("t"))
        e = w.get("end", w.get("t2"))
        if s is None or e is None:
            continue
        out.append((float(s), float(e)))
    out.sort()
    return out


def words_speech_s(rows: dict | None, clip: str, s: float, e: float, margin: float = 0.25) -> float:
    """Сколько секунд речевых строк digest клипа попадает в окно [s, e] (с запасом margin)."""
    tot = 0.0
    for r in (rows or {}).values():
        if r.get("clip") != clip or r.get("kind") != "speech":
            continue
        a, b = max(s - margin, r["in"]), min(e + margin, r["out"])
        if b > a:
            tot += b - a
    return tot


def word_gap_snap(words: list[tuple[float, float]] | None, t: float, search: float,
                  min_gap: float = 0.06) -> tuple[float, float] | None:
    """Точка реза в паузе между словами: край паузы (или её середина), ближайшая к t."""
    if not words:
        return None
    best = None
    prev_end = 0.0
    for ws, we in list(words) + [(1e9, 1e9)]:
        gap_s, gap_e = prev_end, ws
        prev_end = max(prev_end, we)
        width = gap_e - gap_s
        if width < min_gap:
            continue
        for cand in (gap_s, gap_e, (gap_s + gap_e) / 2.0):
            d = abs(cand - t)
            if d > search:
                continue
            score = d - min(width, 0.6) * 0.5  # ближе к t и шире пауза — лучше
            if best is None or score < best[0]:
                best = (score, round(cand, 3), width)
    return (best[1], best[2]) if best else None


def word_edge_snap(words: list[tuple[float, float]] | None, t: float,
                   search: float) -> float | None:
    """Ближайшая граница слова (start/end) в пределах ±search — когда пауз нет вообще."""
    if not words:
        return None
    best = None
    for ws, we in words:
        for cand in (ws, we):
            d = abs(cand - t)
            if d <= search and (best is None or d < best[0]):
                best = (d, round(cand, 3))
    return best[1] if best else None


def boundary_clean(rows: dict | None, clip: str, t: float, pad: float = 0.02) -> bool:
    """Точка не лежит внутри речевой строки digest (её можно использовать как границу реза)."""
    for r in (rows or {}).values():
        if r.get("clip") != clip or r.get("kind") != "speech":
            continue
        if r["in"] + pad < t < r["out"] - pad:
            return False
    return True


def local_min_db(db: list[float], win_s: float, t: float, search: float) -> float:
    """Минимум dB в окне ±search по 10-мс слайсам (для журнала и отчёта)."""
    if not db or win_s <= 0:
        return -120.0
    i0 = max(0, int(round((t - search) / win_s)))
    i1 = min(len(db), int(round((t + search) / win_s)) + 1)
    seg = db[i0:i1]
    return round(float(min(seg)), 1) if seg else -120.0


def load_slices(ci: dict) -> list[float]:
    blob = C.read_gz_json(C.ROOT / (ci.get("slices") or ""), None) or {}
    return [v / 10.0 for v in blob.get("db10", [])]


def snap_boundary(ci: dict, db: list[float], t: float, search: float, win_s: float) -> dict | None:
    """Самый тихий 10-мс слайс внутри quiet run в окрестности t (±search).

    Возвращает {t, db, run, delta_ms} или None, если рядом с t нет тишины.
    """
    runs = ci.get("quiet_runs") or []
    lo, hi = t - search, t + search
    cands = []
    for r in runs:
        if r["end"] < lo or r["start"] > hi:
            continue
        a, b = max(r["start"], lo), min(r["end"], hi)
        ia, ib = max(0, int(round(a / win_s))), min(len(db), int(round(b / win_s)))
        if ib <= ia:
            cands.append((r["min_db"], float(r["min_at"]), r))
            continue
        seg = db[ia:ib]
        mn = min(seg)
        idxs = [i for i in range(ia, ib) if db[i] == mn]
        idx = min(idxs, key=lambda i: abs(i * win_s - t))
        cands.append((mn, round(idx * win_s, 3), r))
    if not cands:
        return None
    cands.sort(key=lambda c: (c[0], abs(c[1] - t)))
    mn, at, r = cands[0]
    # не липнем к самому краю тишины: оставляем «воздух» с обеих сторон
    guard = min(0.10, 0.2 * max(0.0, r["end"] - r["start"]))
    at = max(r["start"] + guard, min(r["end"] - guard, at))
    at = round(max(0.0, at), 3)
    return {"t": at, "db": round(float(mn), 1), "run": r, "delta_ms": round((at - t) * 1000.0, 1)}


def extras_assets(plan: dict, out: dict, ext: list[dict], dirs: dict, cfg: dict,
                  assets: dict, errors: list[str], index: dict | None = None,
                  warnings: list[str] | None = None) -> None:
    """Внешние медиа-ассеты плана → out[...] + ext[]: broll_inserts, fact_cards, brand.end_card.

    Точка анкора (`after.t`) подтягивается к ближайшему тихому окну клипа (`after_t_snapped`),
    чтобы разрез куска под вставку/карточку не приходился на середину слова."""
    warnings = warnings if warnings is not None else []

    def snap_anchor(clip: str, t: float) -> float | None:
        runs = (((index or {}).get("clips", {}).get(clip) or {}).get("quiet_runs")) or []
        best = None
        for r in runs:
            s, e = float(r["start"]), float(r["end"])
            if s - 1e-6 <= t <= e + 1e-6:
                return round(t, 3)
            edge = s if abs(t - s) <= abs(t - e) else e
            d = abs(t - edge)
            if best is None or d < best[0]:
                best = (d, edge)
        if best and best[0] <= 4.0:
            return round(best[1], 3)
        return None

    def anchor_of(aft: dict, tag: str) -> tuple[float, float]:
        clip, t = aft["clip"], round(float(aft["t"]), 3)
        sn = snap_anchor(clip, t)
        if sn is None:
            warnings.append(f"{tag}: анкор {clip} @ {t:.2f} вне тишины — кусок разрежется по этой точке")
            return t, t
        if abs(sn - t) > 0.05:
            warnings.append(f"{tag}: анкор подтянут к тишине {t:.2f} → {sn:.2f} (Δ {abs(sn - t) * 1000:.0f} мс)")
        return t, sn

    ins: list[dict] = []
    clips_index = (index or {}).get("clips") or {}
    for b in (plan.get("broll_inserts") or []):
        if not isinstance(b, dict) or not b.get("file"):
            continue
        fname = str(b["file"])
        src_ci = clips_index.get(fname)
        if src_ci:  # вставка из исходника выпуска (ключ клипа, BROLL_CATALOG)
            fp = Path(str(src_ci.get("abs_path") or ""))
            if not fp.exists():
                continue
            key = f"ins:{fname}"
            if any(e["key"] == key for e in ext):
                key = f"{key}_{b.get('id')}"
            ext.append({"key": key, "name": fp.name, "path": src_ci.get("path") or C.rel(fp),
                        "abs_path": str(fp), "kind": "video",
                        "duration": float(src_ci["duration"]), "width": src_ci.get("width"),
                        "height": src_ci.get("height"),
                        "fps_frac": src_ci.get("fps_frac") or "30000/1001",
                        "fps_float": float(src_ci.get("fps_float") or 29.97),
                        "has_audio": bool(src_ci.get("has_audio")),
                        "channels": src_ci.get("channels") or 2,
                        "sha256": src_ci.get("sha256"), "size": src_ci.get("size")})
        else:
            fp = C.ROOT / "media" / "broll" / fname
            if not fp.exists():
                continue  # ошибка уже записана в validate_fx_fields
            try:
                info = C.ffprobe(fp)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"broll_inserts {b.get('id')}: ffprobe не прочитал {fp.name}: {exc}")
                continue
            key = safe_key("broll", fp.name)
            if any(e["key"] == key for e in ext):
                key = f"{key}_{b.get('id')}"
            ext.append({"key": key, "name": fp.name, "path": C.rel(fp), "abs_path": str(fp),
                        "kind": "video",
                        "duration": info["duration"], "width": info["width"], "height": info["height"],
                        "fps_frac": info["fps_frac"], "fps_float": info["fps_float"],
                        "has_audio": bool(info.get("has_audio")), "channels": info.get("channels") or 2,
                        "sha256": C.sha256_file(fp), "size": info.get("size")})
        a_t, a_sn = anchor_of(b["after"], f"broll_inserts {b.get('id')}")
        ins.append({"id": str(b.get("id")), "key": key, "file": fp.name,
                    "source": ("episode" if src_ci else "broll"),
                    "in": round(float(b["in"]), 3), "out": round(float(b["out"]), 3),
                    "after_clip": b["after"]["clip"], "after_t": a_t, "after_t_snapped": a_sn,
                    "note": str(b.get("note") or ""), "reason": str(b.get("reason") or "")})
    if ins:
        out["broll_inserts"] = ins

    # --- карточки с фактами: PNG отрендерит make_cards.py перед export
    cards: list[dict] = []
    cards_cfg = ((cfg.get("fx") or {}).get("cards") or {})
    cw, chh = int(cards_cfg.get("width", 1920)), int(cards_cfg.get("height", 1080))
    for c in (plan.get("fact_cards") or []):
        if not isinstance(c, dict) or not c.get("id") or not isinstance(c.get("after"), dict):
            continue
        cid = str(c["id"])
        key = f"card:{cid}"
        png = Path(dirs["base"]) / "cards" / f"{cid}.png"
        dur = round(float(c.get("duration_s", 3.0)), 2)
        a_t, a_sn = anchor_of(c["after"], f"fact_cards {cid}")
        cards.append({"id": cid, "key": key, "text": str(c.get("text") or ""),
                      "title": str(c.get("title") or ""), "duration_s": dur,
                      "style": ("place" if str(c.get("style") or "").lower() == "place" else "fact"),
                      "after_clip": c["after"]["clip"], "after_t": a_t, "after_t_snapped": a_sn,
                      "source": str(c.get("source") or ""), "reason": str(c.get("reason") or ""),
                      "abs_path": str(png), "mp4_abs_path": str(png.with_suffix(".mp4")),
                      "width": cw, "height": chh})
        ext.append({"key": key, "name": png.name, "path": C.rel(png), "abs_path": str(png),
                    "mp4_abs_path": str(png.with_suffix(".mp4")),
                    "kind": "still", "duration": dur, "width": cw, "height": chh,
                    "fps_frac": "30/1", "fps_float": 30.0, "has_audio": False, "channels": 0,
                    "sha256": None, "size": None})
    if cards:
        out["fact_cards"] = cards

    # --- финальная карточка канала (brand.end_card): только ассеты из tooling/assets.json
    br = plan.get("brand") if isinstance(plan.get("brand"), dict) else {}
    ec = (br or {}).get("end_card")
    if isinstance(ec, dict) and ec.get("asset"):
        fp = C.ROOT / "media" / "brand" / str(ec["asset"])
        if fp.exists():
            try:
                w, h = C.image_size(fp)
            except Exception:  # noqa: BLE001
                w, h = 1920, 1080
            key = safe_key("brand", fp.name)
            dur = round(float(ec.get("duration_s", 2.5)), 2)
            ext.append({"key": key, "name": fp.name, "path": C.rel(fp), "abs_path": str(fp),
                        "kind": "still", "duration": dur, "width": w, "height": h,
                        "fps_frac": "30/1", "fps_float": 30.0, "has_audio": False, "channels": 0,
                        "sha256": C.sha256_file(fp), "size": fp.stat().st_size})
            out["brand"] = {"end_card": {"key": key, "asset": fp.name, "duration_s": dur,
                                         "abs_path": str(fp), "reason": str(ec.get("reason") or "")}}
    if ext:
        out["external"] = ext
    return None


def resolve_extras(plan: dict, index: dict, dirs: dict, cfg: dict, errors: list[str],
                   warnings: list[str] | None = None, keep: dict | None = None) -> dict:
    """Поля v1.1 → plan.resolved.json: music, sfx_cues (clip-time), zoom, hook + внешние ассеты
    (broll_inserts, fact_cards, brand.end_card → external)."""
    assets = load_assets()
    ext: list[dict] = []
    out: dict = {}

    mus = plan.get("music")
    if isinstance(mus, dict) and mus:
        out["music"] = {k: mus.get(k) for k in ("track", "gain_db", "duck_depth_db",
                                                "fade_in_s", "fade_out_s", "reason")
                        if mus.get(k) is not None}

    amb = plan.get("ambience")
    if isinstance(amb, dict) and amb.get("clip"):
        out["ambience"] = {
            "clip": str(amb["clip"]),
            "start": round(float(amb.get("start", 0.0)), 3),
            "end": round(float(amb.get("end", 0.0)), 3),
            "gain_db": (round(float(amb["gain_db"]), 1) if amb.get("gain_db") is not None else None),
            "duck_depth_db": (round(float(amb["duck_depth_db"]), 1)
                              if amb.get("duck_depth_db") is not None else None),
            "fade_in_s": (round(float(amb["fade_in_s"]), 2) if amb.get("fade_in_s") is not None else None),
            "fade_out_s": (round(float(amb["fade_out_s"]), 2) if amb.get("fade_out_s") is not None else None),
            "reason": str(amb.get("reason") or ""),
        }

    sfx = plan.get("sfx_cues")
    if isinstance(sfx, list) and sfx:
        out["sfx_cues"] = [{"clip": c["clip"], "t": round(float(c["t"]), 3), "kind": c["kind"],
                            "gain_db": (round(float(c["gain_db"]), 1) if c.get("gain_db") is not None else None),
                            "reason": str(c.get("reason") or "")}
                           for c in sfx if isinstance(c, dict) and c.get("clip") and c.get("t") is not None]

    zm = plan.get("zoom")
    if isinstance(zm, list) and zm:
        out["zoom"] = [{"clip": z["clip"], "start": round(float(z["start"]), 3),
                        "end": round(float(z["end"]), 3),
                        "scale": round(float(z.get("scale", 1.06)), 3),
                        "reason": str(z.get("reason") or "")}
                       for z in zm if isinstance(z, dict) and z.get("clip")]

    hk = plan.get("hook")
    if isinstance(hk, dict) and hk.get("clip"):
        out["hook"] = {"clip": hk["clip"], "start": round(float(hk.get("start", 0.0)), 3),
                       "end": round(float(hk.get("end", 0.0)), 3),
                       "reason": str(hk.get("reason") or "")}
    # --- teaser: нарезка лучших кусков в начало ролика (окна подрезаются до оставленного материала,
    #     чтобы зритель гарантированно увидел обещанное позже)
    ts = plan.get("teaser")
    if isinstance(ts, list) and ts:
        warnings = warnings if warnings is not None else []
        shots: list[dict] = []
        dropped = 0
        for sh in ts:
            if not isinstance(sh, dict):
                dropped += 1
                continue
            clip = str(sh.get("clip") or "")
            try:
                s, e = float(sh.get("start", 0.0)), float(sh.get("end", 0.0))
            except (TypeError, ValueError):
                dropped += 1
                continue
            best = None
            for a, b in ((keep or {}).get(clip) or []):
                ia, ib = max(float(a), s), min(float(b), e)
                if ib - ia >= 0.5 and (best is None or (ib - ia) > (best[1] - best[0])):
                    best = (ia, ib)
            if best is None:
                dropped += 1
                continue
            if abs(best[0] - s) > 0.05 or abs(best[1] - e) > 0.05:
                warnings.append(
                    f"teaser {clip}: окно [{s:.2f}, {e:.2f}] подрезано до оставленного куска "
                    f"[{best[0]:.2f}, {best[1]:.2f}]")
            shots.append({"clip": clip, "start": round(best[0], 3), "end": round(best[1], 3),
                          "note": str(sh.get("note") or "")})
        if shots:
            out["teaser"] = shots
            out["teaser_total_s"] = round(sum(x["end"] - x["start"] for x in shots), 2)
        if dropped:
            warnings.append(f"teaser: {dropped} кадров вне оставленного материала — отброшены")
        if out.get("teaser") and out.get("hook"):
            warnings.append("teaser заменяет hook: нарезка в начале уже закрывает холодное открытие — "
                            "отдельный крючок снят")
            out.pop("hook", None)

    extras_assets(plan, out, ext, dirs, cfg, assets, errors, index, warnings)
    return out


def validate_schema(plan: dict, episode: str, keys: list[str], digest_ids: set[str] | None,
                    index: dict | None = None, assets: dict | None = None) -> list[str]:
    errs: list[str] = []
    if not isinstance(plan, dict):
        return ["план не является JSON-объектом"]
    for k in ("version", "episode", "mode", "cuts"):
        if k not in plan:
            errs.append(f"нет обязательного поля '{k}'")
    if plan.get("version") not in ("1.0", "1.1", None):
        errs.append(f"version должна быть '1.0' или '1.1', а не {plan.get('version')!r}")
    if plan.get("episode") != episode:
        errs.append(f"episode в плане ({plan.get('episode')!r}) != {episode!r}")
    if plan.get("mode") not in ("vlog_keep_air", "tight", "podcast"):
        errs.append(f"неизвестный mode: {plan.get('mode')!r}")
    cuts = plan.get("cuts")
    if not isinstance(cuts, list):
        errs.append("cuts должен быть массивом")
        cuts = []
    seen_ids: set[str] = set()
    for i, c in enumerate(cuts):
        tag = f"cuts[{i}]"
        if not isinstance(c, dict):
            errs.append(f"{tag}: не объект")
            continue
        cid = c.get("id")
        if not isinstance(cid, str) or not cid:
            errs.append(f"{tag}: нет id")
        elif cid in seen_ids:
            errs.append(f"{tag}: дублирующийся id {cid!r}")
        else:
            seen_ids.add(cid)
        if c.get("clip") not in keys:
            errs.append(f"{tag} ({cid}): клип {c.get('clip')!r} отсутствует в audio_index ({keys})")
        if c.get("kind") not in KINDS:
            errs.append(f"{tag} ({cid}): kind {c.get('kind')!r} не из {KINDS}")
        reason = c.get("reason")
        if not isinstance(reason, str) or len(reason.strip()) < 5:
            errs.append(f"{tag} ({cid}): пустая/слишком короткая причина (reason)")
        for f in ("start", "end"):
            if not isinstance(c.get(f), (int, float)):
                errs.append(f"{tag} ({cid}): {f} должно быть числом")
        ev = c.get("evidence")
        if ev is not None:
            if not isinstance(ev, list):
                errs.append(f"{tag} ({cid}): evidence должно быть массивом id из digest")
            elif digest_ids:
                missing = [x for x in ev if x not in digest_ids]
                if missing:
                    errs.append(f"{tag} ({cid}): evidence ссылается на несуществующие id digest: {missing}")
    bl = plan.get("broll_candidates", [])
    if not isinstance(bl, list):
        errs.append("broll_candidates должен быть массивом")
        bl = []
    for i, b in enumerate(bl):
        if not isinstance(b, dict):
            errs.append(f"broll[{i}]: не объект")
            continue
        if b.get("clip") not in keys:
            errs.append(f"broll[{i}]: клип {b.get('clip')!r} отсутствует в audio_index")
        for f in ("start", "end"):
            if not isinstance(b.get(f), (int, float)):
                errs.append(f"broll[{i}]: {f} должно быть числом")
    # поля v1.1 (LLM как монтажёр): music / sfx_cues / zoom / hook / broll_inserts / fact_cards / brand
    errs += validate_fx_fields(plan, keys, index, assets or {})
    return errs

def resolve_cut(cut: dict, ci: dict, db: list[float], params: dict, win_s: float,
                key: str, fix_mode: bool, rows: dict | None = None,
                words: list[tuple[float, float]] | None = None) -> dict:
    """snap одной границы реза + проверки. Возвращает запись с status и списками errors/warnings."""
    s, e = float(cut["start"]), float(cut["end"])
    dur = float(ci["duration"])
    search = float(params["snap_search_ms"]) / 1000.0
    tol_ms = float(params["snap_tolerance_ms"])
    min_removal = float(params["min_removal_s"])
    min_pause_keep = float(params["min_pause_keep_s"])
    speech = ci.get("speech") or []
    kind = cut["kind"]

    rec = {"id": cut["id"], "clip": key, "kind": kind, "reason": str(cut["reason"]).strip(),
           "evidence": cut.get("evidence") or [], "confidence": cut.get("confidence"),
           "requested": {"start": round(s, 3), "end": round(e, 3)},
           "errors": [], "warnings": []}

    def fail(msg: str) -> dict:
        rec["status"] = "rejected"
        rec["note"] = msg
        (rec["warnings"] if fix_mode else rec["errors"]).append(f"{cut['id']}: {msg}")
        return rec

    if not (0.0 <= s < e <= dur + 0.05):
        return fail(f"окно [{s:.2f}, {e:.2f}] вне клипа 0..{dur:.2f}")

    # граница у самого начала/конца клипа не требует тишины: резать «в край» безопасно
    if s <= 0.15:
        a = {"t": 0.0, "db": -120.0, "run": {"start": 0.0, "end": 0.0}, "delta_ms": round((0.0 - s) * 1000, 1)}
    else:
        a = snap_boundary(ci, db, s, search, win_s)
    if (dur - e) <= 0.15:
        b = {"t": dur, "db": -120.0, "run": {"start": dur, "end": dur}, "delta_ms": round((dur - e) * 1000, 1)}
    else:
        b = snap_boundary(ci, db, e, search, win_s)
    if not a or not b:
        # Фолбэк 1: граница внутри паузы между словами (речь в шуме, тихих 10-мс слайсов нет).
        def word_snap(t: float) -> tuple[float, float, str] | None:
            g = word_gap_snap(words, t, search)
            if g:
                return g[0], g[1], f"пауза {min(g[1], 60.0) * 1000:.0f} мс"
            if kind in PAUSE_KINDS:
                return None
            edge = word_edge_snap(words, t, search)
            if edge is not None:
                return edge, 0.0, "граница слова"
            return None

        for side, t_bad in (("start", s), ("end", e)):
            if (a if side == "start" else b) is not None:
                continue
            gs = word_snap(t_bad)
            if not gs:
                continue
            point, gap_w, how = gs
            node = {"t": point, "db": local_min_db(db, win_s, point, search),
                    "run": {"start": point, "end": point},
                    "delta_ms": round((point - t_bad) * 1000, 1), "word_gap": round(gap_w, 3)}
            if side == "start":
                a = node
            else:
                b = node
            rec["warnings"].append(f"{cut['id']}: граница {side} — по словам ({how}) "
                                   f"{point:.2f} (Δ {node['delta_ms']:+.0f} мс), тишины не было")
        # Фолбэк 2: окно вообще без слов (ветер/шум/атмосфера) — тишина не требуется,
        # для kind=tech режем «как просили» (хвосты ветра, запасы b-roll, лишние клипы).
        if ((not a or not b) and kind == "tech"
                and words_speech_s(rows, key, s, e, margin=0.0) <= 0.05
                and boundary_clean(rows, key, s) and boundary_clean(rows, key, e)):
            if not a:
                a = {"t": round(s, 3), "db": local_min_db(db, win_s, s, search),
                     "run": {"start": s, "end": s}, "delta_ms": 0.0, "no_words": True}
            if not b:
                b = {"t": round(e, 3), "db": local_min_db(db, win_s, e, search),
                     "run": {"start": e, "end": e}, "delta_ms": 0.0, "no_words": True}
            rec["warnings"].append(f"{cut['id']}: окно без слов — границы взяты как есть "
                                   f"(ветер/шум, kind=tech)")
        if not a or not b:
            side = "start" if not a else "end"
            return fail(f"нет тишины в ±{search * 1000:.0f} мс от границы {side} "
                        f"({s if not a else e:.2f} с) — рез невозможен")

    A, B = a["t"], b["t"]
    removed = round(B - A, 3)
    rec.update({
        "snapped": {"start": A, "end": B}, "removed_s": max(0.0, removed),
        "delta_ms": {"in": a["delta_ms"], "out": b["delta_ms"]},
        "quiet_db": {"in": a["db"], "out": b["db"]},
        "quiet_runs": {"in": [a["run"]["start"], a["run"]["end"]], "out": [b["run"]["start"], b["run"]["end"]]},
    })
    if removed <= 0:
        return fail("после snap окно пустое")

    ov = overlap_len(A, B, speech)
    rec["speech_overlap_s"] = round(ov, 3)
    if kind in PAUSE_KINDS:
        if ov > GUARD_TOL_S:
            return fail(f"рез-пауза [{A:.2f}, {B:.2f}] задевает речь ({ov:.2f} с) — так нельзя")
        if removed < min_pause_keep - 1e-6:
            return fail(f"пауза {removed:.2f} с короче min_pause_keep_s={min_pause_keep} — воздух сохраняем")
    else:
        # рез речи (дубль / оговорка / паразит / техбрак): речь внутри ожидаема,
        # но границы обязаны лежать в тишине (это уже обеспечено snap), а покрытие
        # сверяется с evidence из digest — чтобы не «съесть» лишние фразы.
        if ov <= GUARD_TOL_S and words_speech_s(rows, key, A, B) <= 0.05:
            rec["warnings"].append(f"{cut['id']}: рез не задевает речь — возможно, лишний рез (kind={kind})")
        ev = rec.get("evidence") or []
        spans_near: list[tuple[float, float]] = []
        far_rows = 0
        for i in ev:
            r = rows.get(i) if rows else None
            if not r:
                continue
            # не-речевые строки (b-roll / пауза) и строки с растянутыми таймкодами
            # покрытие не проверяют — они лишь подтверждают, что это за участок
            if r.get("kind") != "speech" or "[?t]" in (r.get("text") or ""):
                continue
            if r["out"] < A - EVIDENCE_OVER_TOL_S or r["in"] > B + EVIDENCE_OVER_TOL_S:
                far_rows += 1
                continue
            spans_near.append((r["in"], r["out"]))
        no_voice = kind == "tech" and words_speech_s(rows, key, A, B, margin=0.0) <= 0.05
        skip_cover = no_voice or kind == "tech"  # техбрак (хвосты/дубль-клип/запас b-roll) — evidence лишь контекст
        if kind == "tech" and spans_near and not no_voice:
            rec["warnings"].append(f"{cut['id']}: tech-рез — покрытие evidence не проверяется "
                                   f"(удаляется техбрак/хвост/лишний клип)")
        if spans_near and not skip_cover:
            s0, e0 = min(s for s, _ in spans_near), max(e for _, e in spans_near)
            rec["evidence_span"] = [round(s0, 2), round(e0, 2)]
            if A > s0 + EVIDENCE_COVER_TOL_S or B < e0 - EVIDENCE_COVER_TOL_S:
                return fail(f"рез [{A:.2f}, {B:.2f}] не покрывает evidence [{s0:.2f}, {e0:.2f}]")
            if A < s0 - EVIDENCE_OVER_TOL_S or B > e0 + EVIDENCE_OVER_TOL_S:
                return fail(f"рез [{A:.2f}, {B:.2f}] выходит за evidence [{s0:.2f}, {e0:.2f}] "
                            f"больше чем на {EVIDENCE_OVER_TOL_S} с")
        elif far_rows and not skip_cover:
            return fail(f"evidence {ev} не относится к резу [{A:.2f}, {B:.2f}] "
                        f"(речевые строки digest далеко от окна) — рез не подтверждён")
        elif not ev:
            rec["warnings"].append(f"{cut['id']}: нет evidence для реза речи (kind={kind}) — проверь глазами")

    if removed < min_removal - 1e-6:
        return fail(f"вырезается {removed:.2f} с < min_removal_s={min_removal}")

    shifted = abs(a["delta_ms"]) > tol_ms or abs(b["delta_ms"]) > tol_ms
    rec["status"] = "snapped" if shifted else "ok"
    if shifted:
        msg = (f"{cut['id']}: границы подтянуты к тишине (Δ in={a['delta_ms']:+.0f} мс, "
               f"out={b['delta_ms']:+.0f} мс, порог {tol_ms:.0f} мс)")
        (rec["warnings"] if fix_mode else rec["errors"]).append(msg)
    return rec


def merge_and_keep(cuts: list[dict], ci: dict, params: dict, fix_mode: bool) -> tuple[list[dict], list[list[float]], list[str], list[str]]:
    """Слияние пересечений, keep-сегменты, слияние слишком коротких keep-кусков."""
    warns: list[str] = []
    errs: list[str] = []
    dur = float(ci["duration"])
    speech = ci.get("speech") or []
    min_keep = float(params["min_keep_segment_s"])
    cur = sorted([c for c in cuts if c.get("snapped")], key=lambda c: c["snapped"]["start"])

    merged: list[dict] = []
    for c in cur:
        if merged and c["snapped"]["start"] <= merged[-1]["snapped"]["end"] + 0.05:
            prev = merged[-1]
            (warns if fix_mode else errs).append(f"{c['id']} пересекается с {prev['id']} — объединены")
            prev["snapped"]["end"] = max(prev["snapped"]["end"], c["snapped"]["end"])
            prev["removed_s"] = round(prev["snapped"]["end"] - prev["snapped"]["start"], 3)
            prev["merged_ids"] = (prev.get("merged_ids") or []) + [c["id"]]
            continue
        merged.append(c)

    def keep_of(ms: list[dict]) -> list[list[float]]:
        out, t = [], 0.0
        for c in ms:
            a, b = c["snapped"]["start"], c["snapped"]["end"]
            if a - t > 1e-3:
                out.append([round(t, 3), round(a, 3)])
            t = max(t, b)
        if dur - t > 1e-3:
            out.append([round(t, 3), round(dur, 3)])
        return out

    keep = keep_of(merged)
    # микро-keep (< min_keep) без речи — втягиваем в соседний рез
    for _ in range(10):
        changed = False
        for seg in list(keep):
            if seg[1] - seg[0] >= min_keep:
                continue
            if overlap_len(seg[0], seg[1], speech) > GUARD_TOL_S:
                continue
            left = next((c for c in merged if abs(c["snapped"]["end"] - seg[0]) < 1e-3), None)
            right = next((c for c in merged if abs(c["snapped"]["start"] - seg[1]) < 1e-3), None)
            target = left or right
            if not target:
                continue
            target["snapped"]["start"] = min(target["snapped"]["start"], seg[0])
            target["snapped"]["end"] = max(target["snapped"]["end"], seg[1])
            target["removed_s"] = round(target["snapped"]["end"] - target["snapped"]["start"], 3)
            target.setdefault("absorbed_keep", []).append(seg)
            warns.append(f"{target['id']}: втянут микро-кусок {seg[0]:.2f}–{seg[1]:.2f} ({seg[1] - seg[0]:.2f} с) без речи")
            merged.sort(key=lambda c: c["snapped"]["start"])
            keep = keep_of(merged)
            changed = True
            break
        if not changed:
            break
    return merged, keep, warns, errs

def render_edit_plan(episode: str, params: dict, plan: dict, index: dict, keys: list[str],
                     all_recs: dict, resolved: dict, keep: dict, guards: dict,
                     errors: list[str], warnings: list[str], ok: bool, fix_mode: bool) -> str:
    L: list[str] = []
    L.append(f"# План монтажа — {episode}")
    L.append("")
    L.append(f"- режим: **{params['mode']}** (паузы < {params['min_pause_keep_s']} с не режем, "
             f"буфер {params['buffer_ms']} мс, макс. удалить {params['max_removed_ratio'] * 100:.0f} %, "
             f"резов ≤ {params['max_cuts_per_min']}/мин)")
    L.append(f"- статус: **{'OK' if ok else 'ОШИБКИ (%d)' % len(errors)}**"
             f"{' (режим --fix: авто-snap)' if fix_mode else ' (строгий режим)'}")
    L.append(f"- длительность: исходно {C.hms(guards['total_duration_s'])} → "
             f"{C.hms(guards['kept_duration_s'])} (**удалено {guards['removed_s']:.2f} с, "
             f"{guards['removed_ratio'] * 100:.2f} %**), резов {guards['cuts']} "
             f"({guards['cuts_per_min']:.1f}/мин)")
    if plan.get("notes"):
        L.append(f"- заметки планировщика: {plan['notes']}")
    L.append("")
    L.append("## Итоги по клипам")
    L.append("")
    L.append("| клип | длит., с | резов | удалено, с | % | оставлено, с | кусков |")
    L.append("|---|---:|---:|---:|---:|---:|---:|")
    for k in keys:
        pc = guards["per_clip"][k]
        L.append(f"| {k} | {pc['duration']:.2f} | {pc['cuts']} | {pc['removed_s']:.2f} | "
                 f"{pc['removed_ratio'] * 100:.1f} % | {pc['kept_s']:.2f} | {pc['keep_segments']} |")
    L.append("")
    L.append("## Резы (причина каждого)")
    for k in keys:
        recs = all_recs.get(k) or []
        if not recs:
            continue
        L.append("")
        L.append(f"### {k}")
        L.append("")
        L.append("| id | kind | запрошено | факт (snap) | Δ in / out, мс | удалено, с | тишина in / out, dB | причина |")
        L.append("|---|---|---|---|---|---:|---|---|")
        for r in recs:
            req = f"{r['requested']['start']:.2f}–{r['requested']['end']:.2f}"
            if r.get("snapped"):
                sn = f"{r['snapped']['start']:.2f}–{r['snapped']['end']:.2f}"
                d = f"{r['delta_ms']['in']:+.0f} / {r['delta_ms']['out']:+.0f}"
                q = f"{r['quiet_db']['in']} / {r['quiet_db']['out']}"
                rm = f"{r.get('removed_s', 0):.2f}"
            else:
                sn, d, q, rm = "—", "—", "—", "—"
            status = r["status"]
            reason = r["reason"].replace("|", "/")
            tail = "" if status in ("ok", "snapped") else f" ⚠ {r.get('note', status)}"
            if status == "snapped":
                tail = " ↩"
            L.append(f"| {r['id']} | {r['kind']} | {req} | {sn} | {d} | {rm} | {q} | {reason}{tail} |")
        L.append("")
        L.append("↩ = границы подтянуты к тишине; ⚠ = рез отклонён.")
    L.append("")
    L.append("## Что оставлено в таймлайне")
    for k in keys:
        ks = keep.get(k) or []
        L.append("")
        L.append(f"### {k} — кусков {len(ks)}, {sum(b - a for a, b in ks):.2f} с")
        L.append("")
        L.append(", ".join(f"`{a:.2f}–{b:.2f}`" for a, b in ks) if ks else "_ничего не осталось_")
    bl = plan.get("broll_candidates") or []
    L.append("")
    L.append("## B-roll (маркеры в FCPXML)")
    L.append("")
    if bl:
        L.append("| id | клип | интервал, с | заметка |")
        L.append("|---|---|---|---|")
        for b in bl:
            L.append(f"| {b.get('id', '?')} | {b.get('clip')} | {float(b['start']):.2f}–{float(b['end']):.2f} | "
                     f"{str(b.get('note', '')).replace('|', '/')} |")
    else:
        L.append("_нет_")
    L.append("")
    L.append("## Гарды и статистика")
    L.append("")
    L.append(f"- удалено: {guards['removed_s']:.2f} с ({guards['removed_ratio'] * 100:.2f} %) — "
             f"лимит {params['max_removed_ratio'] * 100:.0f} % (warn {params.get('warn_removed_ratio', 0.25) * 100:.0f} %)")
    L.append(f"- резов: {guards['cuts']} ({guards['cuts_per_min']:.1f}/мин) — лимит {params['max_cuts_per_min']}/мин")
    L.append(f"- речь: {guards['speech_s']:.1f} с из {guards['total_duration_s']:.1f} с "
             f"({guards['speech_s'] / max(guards['total_duration_s'], 0.01) * 100:.0f} % времени с речью)")
    L.append("")
    if errors:
        L.append("## Ошибки")
        L.append("")
        for e in errors:
            L.append(f"- ❌ {e}")
        L.append("")
    if warnings:
        L.append("## Предупреждения")
        L.append("")
        for w in warnings:
            L.append(f"- ⚠️ {w}")
        L.append("")
    return "\n".join(L) + "\n"

def render_extras_md(ex: dict) -> str:
    """Секция edit-plan.md: что LLM-монтажёр добавил сверх резов (музыка, SFX, пуш-ины, карточки...)."""
    if not ex:
        return "## Динамика (v1.1)\n\n_LLM не добавлял музыку/SFX/пуш-ины/карточки/вставки._\n"
    L = ["## Динамика (v1.1): музыка, SFX, пуш-ины, крючок, карточки, вставки", ""]
    mu = ex.get("music")
    if mu:
        L.append(f"- **Музыка**: `{mu.get('track') or '—'}` (gain {mu.get('gain_db', '—')} дБ, "
                 f"дакинг −{mu.get('duck_depth_db', '—')} дБ) — {mu.get('reason', '')}")
    am = ex.get("ambience")
    if am:
        L.append(f"- **Эмбиент**: `{am.get('clip')}` {am.get('start')}–{am.get('end')} с "
                 f"(RMS {am.get('gain_db', '—')} дБFS, дакинг {am.get('duck_depth_db', '—')} дБ) — "
                 f"{am.get('reason', '')}")
    tsq = ex.get("teaser") or []
    if tsq:
        L += ["", f"### Тизер в начало ролика ({len(tsq)} кадров, {ex.get('teaser_total_s', '?')} с)", "",
              "| # | клип | окно, с | длина, с | зачем |", "|---:|---|---|---:|---|"]
        for n, s in enumerate(tsq, start=1):
            L.append(f"| {n} | {s['clip']} | {s['start']:.2f}–{s['end']:.2f} | "
                     f"{s['end'] - s['start']:.2f} | {s.get('note', '')} |")
    hk = ex.get("hook")
    if hk:
        L.append(f"- **Крючок**: {hk['clip']} {hk['start']:.2f}–{hk['end']:.2f} с "
                 f"({hk['end'] - hk['start']:.1f} с) — {hk.get('reason', '')}")
    sfx = ex.get("sfx_cues") or []
    if sfx:
        L += ["", f"### SFX ({len(sfx)} шт., время внутри клипа)", "",
              "| kind | клип | t, с | gain, дБ | причина |", "|---|---|---:|---:|---|"]
        for c in sfx:
            L.append(f"| {c['kind']} | {c['clip']} | {c['t']:.2f} | "
                     f"{c['gain_db'] if c.get('gain_db') is not None else '—'} | {c.get('reason', '')} |")
    zm = ex.get("zoom") or []
    if zm:
        L += ["", f"### Пуш-ины ({len(zm)})", "", "| клип | окно, с | scale | причина |", "|---|---|---:|---|"]
        for z in zm:
            L.append(f"| {z['clip']} | {z['start']:.2f}–{z['end']:.2f} | {z['scale']} | {z.get('reason', '')} |")
    cards = ex.get("fact_cards") or []
    if cards:
        L += ["", f"### Карточки с фактами ({len(cards)})", "",
              "| id | после | длит., с | заголовок | текст | источник |", "|---|---|---:|---|---|---|"]
        for c in cards:
            txt = str(c.get("text", "")).replace("\n", " / ").replace("|", "/")
            L.append(f"| {c['id']} | {c['after_clip']} @ {c['after_t']:.2f} | {c['duration_s']} | "
                     f"{c.get('title', '')} | {txt} | {c.get('source', '')} |")
    ins = ex.get("broll_inserts") or []
    if ins:
        L += ["", f"### Вставки внешнего b-roll ({len(ins)})", "",
              "| id | файл | отрезок, с | после | заметка |", "|---|---|---|---|---|"]
        for b in ins:
            L.append(f"| {b['id']} | {b['file']} | {b['in']:.2f}–{b['out']:.2f} | "
                     f"{b['after_clip']} @ {b['after_t']:.2f} | {b.get('note', '')} |")
    ec = ((ex.get("brand") or {}).get("end_card") or {})
    if ec:
        L.append(f"- **Финальная карточка**: `{ec.get('asset')}` {ec.get('duration_s')} с — {ec.get('reason', '')}")
    L.append("")
    return "\n".join(L)


def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    fix = "--fix" in args
    no_resolved = "--no-resolved" in args
    plan_arg = mode_arg = None
    max_removed = max_cuts = None
    i = 1
    while i < len(args):
        if args[i] == "--plan" and i + 1 < len(args):
            plan_arg = args[i + 1]; i += 2; continue
        if args[i] == "--mode" and i + 1 < len(args):
            mode_arg = args[i + 1]; i += 2; continue
        if args[i] == "--max-removed" and i + 1 < len(args):
            max_removed = float(args[i + 1]); i += 2; continue
        if args[i] == "--max-cuts-per-min" and i + 1 < len(args):
            max_cuts = float(args[i + 1]); i += 2; continue
        i += 1

    cfg = C.load_config()
    dirs = C.episode_dirs(episode)
    index = C.read_json(dirs["transcript"] / "audio_index.json", None)
    if not index:
        raise SystemExit("[validate] нет transcript/audio_index.json — запусти prep_audio.py")
    meta = C.read_json(dirs["transcript"] / "digest.meta.json", None) or {}
    digest_rows = load_digest_rows(dirs)
    plan_path = Path(plan_arg) if plan_arg else dirs["plan"] / "plan.json"
    if not plan_path.is_absolute():
        plan_path = C.ROOT / plan_path
    plan = C.read_json(plan_path, None)
    if plan is None:
        raise SystemExit(f"[validate] нет файла плана: {plan_path}")

    keys = [k for k in index.get("order", []) if k in index["clips"]]
    win_s = float(index.get("window_ms", 10)) / 1000.0
    errors: list[str] = []
    warnings: list[str] = []
    errors += validate_schema(plan, episode, keys, set(meta.get("ids") or []) or None,
                              index, load_assets())

    mode = mode_arg or plan.get("mode") or cfg.get("mode")
    params = C.mode_params(cfg, mode)
    if max_removed is not None:
        params["max_removed_ratio"] = max_removed
    if max_cuts is not None:
        params["max_cuts_per_min"] = max_cuts

    slice_cache: dict[str, list[float]] = {}
    words_cache: dict[str, list[tuple[float, float]]] = {}
    all_recs: dict[str, list[dict]] = {}
    for cut in (plan.get("cuts") or []):
        if not isinstance(cut, dict):
            continue
        key = cut.get("clip")
        if key not in index["clips"]:
            continue
        if key not in slice_cache:
            slice_cache[key] = load_slices(index["clips"][key])
        if key not in words_cache:
            words_cache[key] = clip_words(dirs, key)
        rec = resolve_cut(cut, index["clips"][key], slice_cache[key], params, win_s, key, fix,
                          digest_rows, words_cache[key])
        all_recs.setdefault(key, []).append(rec)
        errors += rec["errors"]
        warnings += rec["warnings"]

    resolved: dict[str, list[dict]] = {}
    keep: dict[str, list[list[float]]] = {}
    for key in keys:
        recs = all_recs.get(key) or []
        usable = [r for r in recs if r.get("snapped") and r["status"] in ("ok", "snapped")]
        merged, kp, w, e = merge_and_keep(usable, index["clips"][key], params, fix)
        warnings += w
        errors += e
        resolved[key] = merged
        keep[key] = kp

    # поля v1.1 (LLM как монтажёр): музыка, SFX, пуш-ины, крючок, вставки, карточки, брендинг
    extras = resolve_extras(plan, index, dirs, cfg, errors, warnings, keep)

    total_dur = sum(float(index["clips"][k]["duration"]) for k in keys)
    kept_dur = sum((b - a) for k in keys for a, b in keep[k])
    removed = max(0.0, total_dur - kept_dur)
    ratio = removed / total_dur if total_dur else 0.0
    n_cuts = sum(len(v) for v in resolved.values())
    cuts_per_min = n_cuts / (total_dur / 60.0) if total_dur > 0 else 0.0
    speech_s = sum(float(index["clips"][k].get("speech_total_s") or 0) for k in keys)

    per_clip: dict[str, dict] = {}
    for key in keys:
        d = float(index["clips"][key]["duration"])
        ks = sum(b - a for a, b in keep[key])
        rem = max(0.0, d - ks)
        per_clip[key] = {"duration": round(d, 3), "cuts": len(resolved[key]), "removed_s": round(rem, 3),
                         "removed_ratio": round(rem / d, 4) if d else 0.0,
                         "kept_s": round(ks, 3), "keep_segments": len(keep[key])}
    guards = {"total_duration_s": round(total_dur, 3), "kept_duration_s": round(kept_dur, 3),
              "removed_s": round(removed, 3), "removed_ratio": round(ratio, 4),
              "cuts": n_cuts, "cuts_per_min": round(cuts_per_min, 2), "speech_s": round(speech_s, 2),
              "per_clip": per_clip}

    # Анти-«пылесос» считается по РЕЧИ (удалённые слова), а не по хронометражу:
    # отбор лучших кусков b-roll законно убирает большую часть исходных секунд.
    tr = C.read_json(dirs["transcript"] / "transcript.json", {}) or {}
    total_words = 0
    removed_words = 0
    for key in keys:
        ws = ((tr.get("clips") or {}).get(key) or {}).get("words") or []
        total_words += len(ws)
        for w in ws:
            mid = (float(w["start"]) + float(w["end"])) / 2.0
            if any(c["snapped"]["start"] <= mid <= c["snapped"]["end"] for c in resolved.get(key, [])):
                removed_words += 1
    removed_words_ratio = (removed_words / total_words) if total_words else 0.0
    guards["total_words"] = total_words
    guards["removed_words"] = removed_words
    guards["removed_words_ratio"] = round(removed_words_ratio, 4)

    if removed_words_ratio > float(params["max_removed_ratio"]) + 1e-9:
        errors.append(f"анти-пылесос: удалено {removed_words_ratio * 100:.1f} % слов речи "
                      f"({removed_words}/{total_words}) > лимита {params['max_removed_ratio'] * 100:.0f} %")
    elif removed_words_ratio > float(params.get("warn_removed_ratio", 0.25)) + 1e-9:
        warnings.append(f"анти-пылесос: удалено {removed_words_ratio * 100:.1f} % слов речи "
                        f"(warn-порог {params.get('warn_removed_ratio', 0.25) * 100:.0f} %)")
    if ratio > 0.75 + 1e-9:
        warnings.append(f"удалено {ratio * 100:.1f} % хронометража исходников "
                        f"(оставлено {kept_dur:.0f} с из {total_dur:.0f} с) — проверь, что b-roll отобран осознанно")
    if cuts_per_min > float(params["max_cuts_per_min"]) + 1e-9:
        errors.append(f"слишком много резов: {cuts_per_min:.1f}/мин > лимита {params['max_cuts_per_min']}/мин")

    for b in (plan.get("broll_candidates") or []):
        if not isinstance(b, dict) or b.get("clip") not in index["clips"]:
            continue
        bs, be = float(b.get("start", 0)), float(b.get("end", 0))
        for c in resolved.get(b["clip"], []):
            ov = max(0.0, min(be, c["snapped"]["end"]) - max(bs, c["snapped"]["start"]))
            if ov > 0.5 * max(1e-3, be - bs):
                warnings.append(f"рез {c['id']} вырезает b-roll {b.get('id')} ({bs:.2f}–{be:.2f}) — проверь")
    for key in keys:
        if index["clips"][key].get("vfr"):
            warnings.append(f"{key}: VFR-источник (r_frame_rate != avg_frame_rate) — проверь синхронизацию в Resolve")

    ok = not errors
    valid_path = dirs["plan"] / ("validation.fix.json" if fix else "validation.json")
    C.write_json(valid_path, {
        "ok": ok, "episode": episode, "mode": params["mode"], "fix_mode": fix,
        "generated_at": C.now_iso(), "plan_file": C.rel(plan_path),
        "errors": errors, "warnings": warnings, "guards": guards,
        "cuts": [r for k in keys for r in all_recs.get(k, [])],
    })

    if ok and not no_resolved:
        sources = []
        for key in keys:
            ci = index["clips"][key]
            sources.append({"key": key, "name": ci["name"], "path": ci["path"], "abs_path": ci["abs_path"],
                            "duration": ci["duration"], "fps_frac": ci["fps_frac"], "fps_float": ci["fps_float"],
                            "width": ci["width"], "height": ci["height"], "channels": ci["channels"],
                            "has_audio": ci["has_audio"], "sha256": ci.get("sha256"), "size": ci.get("size"),
                            "loudness": ci.get("loudness")})
        resolved_doc = {
            "version": "1.1", "episode": episode, "mode": params["mode"],
            "fps": plan.get("fps") or cfg.get("episode_defaults", {}).get("fps", 30),
            "generated_at": C.now_iso(), "plan_file": C.rel(plan_path), "fix_mode": fix,
            "params": params, "sources": sources,
            "cuts": {k: [{"id": r["id"], "kind": r["kind"], "reason": r["reason"], "evidence": r.get("evidence", []),
                          "requested": r["requested"], "snapped": r["snapped"], "removed_s": r.get("removed_s"),
                          "delta_ms": r["delta_ms"], "quiet_db": r["quiet_db"], "status": r["status"],
                          "merged_ids": r.get("merged_ids", [])} for r in resolved[k]] for k in keys},
            "keep": keep,
            "broll": plan.get("broll_candidates") or [],
            "guards": guards,
            "notes": plan.get("notes", ""),
        }
        resolved_doc.update(extras)  # music / sfx_cues / zoom / hook / broll_inserts / fact_cards / brand / external
        C.write_json(dirs["plan"] / "plan.resolved.json", resolved_doc)

    md = render_edit_plan(episode, params, plan, index, keys, all_recs, resolved, keep,
                          guards, errors, warnings, ok, fix)
    C.write_text(dirs["plan"] / "edit-plan.md", md.rstrip("\n") + "\n" + render_extras_md(extras))

    C.log(f"[validate] режим={'--fix' if fix else 'строгий'} | {params['mode']} | "
          f"удалено {removed:.2f} с ({ratio * 100:.1f} %), резов {n_cuts} ({cuts_per_min:.1f}/мин) | "
          f"ошибок {len(errors)}, предупреждений {len(warnings)}")
    for key in keys:
        pc = per_clip[key]
        C.log(f"   {key}: {pc['duration']:.1f}s → резов {pc['cuts']}, удалено {pc['removed_s']:.2f}s "
              f"({pc['removed_ratio'] * 100:.1f} %), кусков {pc['keep_segments']}")
    for e in errors:
        C.log(f"   ❌ {e}")
    for w in warnings:
        C.log(f"   ⚠️  {w}")
    C.log(f"[validate] {'OK' if ok else 'ЕСТЬ ОШИБКИ'} → {C.rel(valid_path)}, "
          f"{C.rel(dirs['plan'] / 'edit-plan.md')}"
          f"{', ' + C.rel(dirs['plan'] / 'plan.resolved.json') if ok and not no_resolved else ''}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())




