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


def validate_schema(plan: dict, episode: str, keys: list[str], digest_ids: set[str] | None) -> list[str]:
    errs: list[str] = []
    if not isinstance(plan, dict):
        return ["план не является JSON-объектом"]
    for k in ("version", "episode", "mode", "cuts"):
        if k not in plan:
            errs.append(f"нет обязательного поля '{k}'")
    if plan.get("version") not in ("1.0", None):
        errs.append(f"version должна быть '1.0', а не {plan.get('version')!r}")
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
    return errs

def resolve_cut(cut: dict, ci: dict, db: list[float], params: dict, win_s: float,
                key: str, fix_mode: bool, rows: dict | None = None) -> dict:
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
        if ov <= GUARD_TOL_S:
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
        if spans_near:
            s0, e0 = min(s for s, _ in spans_near), max(e for _, e in spans_near)
            rec["evidence_span"] = [round(s0, 2), round(e0, 2)]
            if A > s0 + EVIDENCE_COVER_TOL_S or B < e0 - EVIDENCE_COVER_TOL_S:
                return fail(f"рез [{A:.2f}, {B:.2f}] не покрывает evidence [{s0:.2f}, {e0:.2f}]")
            if A < s0 - EVIDENCE_OVER_TOL_S or B > e0 + EVIDENCE_OVER_TOL_S:
                return fail(f"рез [{A:.2f}, {B:.2f}] выходит за evidence [{s0:.2f}, {e0:.2f}] "
                            f"больше чем на {EVIDENCE_OVER_TOL_S} с")
        elif far_rows:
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
    errors += validate_schema(plan, episode, keys, set(meta.get("ids") or []) or None)

    mode = mode_arg or plan.get("mode") or cfg.get("mode")
    params = C.mode_params(cfg, mode)
    if max_removed is not None:
        params["max_removed_ratio"] = max_removed
    if max_cuts is not None:
        params["max_cuts_per_min"] = max_cuts

    slice_cache: dict[str, list[float]] = {}
    all_recs: dict[str, list[dict]] = {}
    for cut in (plan.get("cuts") or []):
        if not isinstance(cut, dict):
            continue
        key = cut.get("clip")
        if key not in index["clips"]:
            continue
        if key not in slice_cache:
            slice_cache[key] = load_slices(index["clips"][key])
        rec = resolve_cut(cut, index["clips"][key], slice_cache[key], params, win_s, key, fix, digest_rows)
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
        C.write_json(dirs["plan"] / "plan.resolved.json", {
            "version": "1.0", "episode": episode, "mode": params["mode"],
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
        })

    C.write_text(dirs["plan"] / "edit-plan.md",
                 render_edit_plan(episode, params, plan, index, keys, all_recs, resolved, keep,
                                  guards, errors, warnings, ok, fix))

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




