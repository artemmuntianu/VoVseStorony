#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Экспорт плана в FCPXML 1.9 для DaVinci Resolve (+ SRT, manifest, маркеры B-roll).

- Таймлайн: каждый оставленный кусок = <asset-clip> со ссылкой на ЦЕЛЫЙ исходник (handles сохраняются).
- Время — рациональные строки («1001/30000s»), всё считается в кадрах основной частоты.
- Пути — абсолютные file:/// URI через Path.as_uri() (кириллица → UTF-8 percent-encoding).
- B-roll — <marker> внутри asset-clip + дубль в export/markers.csv.

CLI:
  python skills/video-edit/scripts/to_fcpxml.py <episode> [--resolved PATH] [--out PATH]
"""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

try:  # FX-слой (звук): синтез SFX + музыкальная подложка. Может отсутствовать (нет numpy).
    import fx_audio  # noqa: E402
except Exception:  # noqa: BLE001
    fx_audio = None


def rat(sec: float) -> str:
    """Секунды → рациональная FCPXML-строка (точность 1 мс)."""
    f = Fraction(round(float(sec) * 1000), 1000)
    return f"{f.numerator}s" if f.denominator == 1 else f"{f.numerator}/{f.denominator}s"


def frame_dur_str(fps: Fraction) -> str:
    fd = Fraction(1, 1) / fps
    return f"{fd.numerator}/{fd.denominator}s"


def build_timeline(res: dict) -> dict:
    """Раскладывает keep-сегменты по таймлайну в кадрах основной частоты.

    Плюс монтажные элементы LLM (v1.1): `hook` (крючок в начало), `broll_inserts` (внешний b-roll),
    `fact_cards` (PNG-карточки) — ПОСЛЕ куска-анкора; `brand.end_card` — в конец.
    Каждый сегмент получает `kind`: src | insert | still.
    """
    sources = res.get("sources") or []
    keep = res.get("keep") or {}
    external = {e.get("key"): e for e in (res.get("external") or []) if e.get("key")}
    main_fps = C.parse_fraction(sources[0]["fps_frac"], Fraction(30)) if sources else Fraction(int(res.get("fps", 30)))
    main_fps_f = float(main_fps)
    names = {s["key"]: s["name"] for s in sources}
    totals = {s["key"]: float(s["duration"]) for s in sources}

    items: list[dict] = []
    for src in sources:
        key = src["key"]
        for seg in (keep.get(key) or []):
            items.append({"kind": "src", "key": key, "name": src["name"],
                          "a": float(seg[0]), "b": float(seg[1]), "src_total": float(src["duration"])})

    # Начало ролика: тизер (нарезка лучших кусков) ИЛИ одиночный крючок-hook.
    # Тизер сильнее (закрывает холодное открытие сам) — если он есть, hook не ставим.
    head: list[dict] = []
    for n, sh in enumerate(res.get("teaser") or [], start=1):
        k = sh.get("clip")
        if k not in names:
            continue
        a, b = float(sh.get("start", 0.0)), float(sh.get("end", 0.0))
        if b - a < 0.4:
            continue
        head.append({"kind": "src", "key": k, "name": names[k], "a": a, "b": b,
                     "src_total": totals.get(k, 0.0), "teaser": True, "teaser_index": n})
    hook = res.get("hook") or {}
    hk = hook.get("clip")
    if (not head and hk in names
            and float(hook.get("end", 0.0)) > float(hook.get("start", 0.0)) + 0.4):
        head.append({"kind": "src", "key": hk, "name": names[hk], "a": float(hook["start"]),
                     "b": float(hook["end"]), "src_total": totals.get(hk, 0.0), "hook": True})
    if head:
        items = head + items

    extras: list[tuple] = []
    for bi in (res.get("broll_inserts") or []):
        e = external.get(bi.get("key") or "")
        if not e or not Path(str(e.get("abs_path") or "")).exists():
            continue
        at_b = bi.get("after_t_snapped")
        at_b = float(bi.get("after_t", 0.0)) if at_b is None else float(at_b)
        extras.append((bi.get("after_clip"), at_b,
                       {"kind": "insert", "key": e["key"], "name": e["name"],
                        "a": float(bi.get("in", 0.0)), "b": float(bi.get("out", 0.0)),
                        "src_total": float(e.get("duration") or 0.0)}))
    ec = ((res.get("brand") or {}).get("end_card") or {})
    end_item = None
    if ec.get("abs_path") and Path(str(ec["abs_path"])).exists():
        dur = float(ec.get("duration_s", 2.5))
        end_item = {"kind": "still", "key": ec.get("key") or f"brand:{ec.get('asset')}",
                    "name": Path(str(ec["abs_path"])).name, "a": 0.0, "b": dur, "src_total": dur}

    # вставки группируем по анкору (clip, t) в порядке плана
    by_anchor: dict[tuple, list[dict]] = {}
    anchor_order: list[tuple] = []
    for aclip, at, item in extras:
        k = (aclip, at)
        if k not in by_anchor:
            by_anchor[k] = []
            anchor_order.append(k)
        by_anchor[k].append(item)

    for aclip, at in anchor_order:
        group = by_anchor[(aclip, at)]
        idx, best = None, None
        for i, it in enumerate(items):
            if (it["kind"] != "src" or it.get("hook") or it.get("teaser")
                    or it["key"] != aclip):
                continue
            if it["a"] - 1e-6 <= at <= it["b"] + 1e-6:
                idx = i
                break
            dist = min(abs(at - it["a"]), abs(at - it["b"]))
            if best is None or dist < best[0]:
                best = (dist, i)
        if idx is None:
            idx = best[1] if best else None
        if idx is None:
            C.log(f"[export] ⚠️ анкор {aclip} @ {at:.2f} не найден в таймлайне — вставка пропущена")
            continue
        seg = items[idx]
        tsplit = min(max(at, seg["a"]), seg["b"])
        # анкор внутри куска → делим кусок по этой точке, вставка встаёт РОВНО после фразы-анкора
        if (tsplit - seg["a"]) >= 0.3 and (seg["b"] - tsplit) >= 0.3:
            right = dict(seg)
            right["a"] = round(tsplit, 3)
            seg["b"] = round(tsplit, 3)
            items.insert(idx + 1, right)
        for n, item in enumerate(group):
            items.insert(idx + 1 + n, item)
    if end_item is not None:
        items.append(end_item)

    tl: list[dict] = []
    cursor = 0
    for it in items:
        a, b = it["a"], it["b"]
        if it["kind"] == "still":
            f_in, f_out = 0, max(1, int(round((b - a) * main_fps_f)))
        else:
            f_in = int(round(a * main_fps_f))
            f_out = int(round(b * main_fps_f))
            src_total_f = int(round(float(it["src_total"]) * main_fps_f))
            if src_total_f > 0:
                f_in = max(0, min(f_in, max(0, src_total_f - 1)))
                f_out = max(f_in + 1, min(f_out, src_total_f))
            else:
                f_out = max(f_in + 1, f_out)
        frames = max(1, f_out - f_in)
        seg = {"key": it["key"], "name": it["name"], "a": round(a, 3), "b": round(b, 3),
               "kind": it["kind"], "src_in_frames": f_in, "frames": frames,
               "tl_start_frames": cursor, "tl_start_s": round(cursor / main_fps_f, 3),
               "dur_s": round(frames / main_fps_f, 3)}
        if it.get("hook"):
            seg["hook"] = True
        if it.get("teaser"):
            seg["teaser"] = True
            seg["teaser_index"] = it.get("teaser_index")
        tl.append(seg)
        cursor += frames

    # Карточки-факты — ОВЕРЛЕИ поверх идущего кадра (не стоп-кадры на весь экран):
    # идут на второй видеослой в точке анкора, длительность таймлайна не меняют.
    def tl_pos(clip: str, t: float) -> int | None:
        best = None
        for seg in tl:
            if (seg["key"] != clip or seg["kind"] not in ("src", "insert")
                    or seg.get("teaser") or seg.get("hook")):
                continue
            if seg["a"] - 1e-6 <= t <= seg["b"] + 1e-6:
                return seg["tl_start_frames"] + int(round((t - seg["a"]) * main_fps_f))
            da, db = abs(t - seg["a"]), abs(t - seg["b"])
            d = min(da, db)
            pos = seg["tl_start_frames"] if da <= db else seg["tl_start_frames"] + seg["frames"]
            if best is None or d < best[0]:
                best = (d, pos)
        return best[1] if best and best[0] <= 3.0 else None

    overlays: list[dict] = []
    for fc in (res.get("fact_cards") or []):
        ap = Path(str(fc.get("abs_path") or ""))
        if not ap.exists():
            C.log(f"[export] ⚠️ карточка {fc.get('id')} не отрендерена ({ap.name}) — пропуск "
                  f"(запусти make_cards.py)")
            continue
        at_c = fc.get("after_t_snapped")
        at_c = float(fc.get("after_t", 0.0)) if at_c is None else float(at_c)
        pos = tl_pos(str(fc.get("after_clip") or ""), at_c)
        if pos is None:
            C.log(f"[export] ⚠️ карточка {fc.get('id')}: анкор {fc.get('after_clip')} @ {at_c:.2f} "
                  f"не найден в таймлайне — оверлей пропущен")
            continue
        dur = float(fc.get("duration_s", 3.0))
        overlays.append({"id": fc.get("id"), "key": fc.get("key") or f"card:{fc.get('id')}",
                         "name": ap.name, "style": fc.get("style") or "fact",
                         "start_frames": pos, "frames": max(1, int(round(dur * main_fps_f))),
                         "start_s": round(pos / main_fps_f, 3), "dur_s": round(dur, 3),
                         "after_clip": fc.get("after_clip"), "after_t": round(at_c, 3)})
    return {"segments": tl, "total_frames": cursor, "fps": main_fps, "fps_float": main_fps_f,
            "duration_s": round(cursor / main_fps_f, 3), "overlays": overlays}


def collect_markers(res: dict, timeline: dict) -> list[dict]:
    """B-roll из плана → позиции на таймлайне (и локально внутри asset-clip)."""
    fps_f = timeline["fps_float"]
    segs = timeline["segments"]
    out: list[dict] = []
    for i, b in enumerate(res.get("broll") or [], start=1):
        key = b.get("clip")
        bs, be = float(b.get("start", 0)), float(b.get("end", 0))
        note = str(b.get("note", "")).strip() or "B-roll"
        for seg in segs:
            if seg["key"] != key or seg.get("teaser") or seg.get("hook"):
                continue
            ia, ib = max(bs, seg["a"]), min(be, seg["b"])
            if ib - ia < 0.05:
                continue
            tl_f = seg["tl_start_frames"] + int(round((ia - seg["a"]) * fps_f))
            dur_f = max(1, int(round((ib - ia) * fps_f)))
            out.append({
                "broll_id": b.get("id") or f"b{i:02d}", "clip": key, "name": seg["name"],
                "source_in_s": round(ia, 3), "source_out_s": round(ib, 3),
                "timeline_frames": tl_f, "timeline_s": round(tl_f / fps_f, 3),
                "local_frames": tl_f - seg["tl_start_frames"], "duration_frames": dur_f,
                "duration_s": round(dur_f / fps_f, 3), "value": note,
            })
            break
    out.sort(key=lambda m: m["timeline_frames"])
    return out

def wrap_lines(text: str, max_chars: int, max_lines: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if len(cand) <= max_chars or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        head = lines[: max_lines - 1]
        head.append(" ".join(lines[max_lines - 1:]))
        lines = head
    return lines


def build_srt(timeline: dict, transcript: dict, cfg: dict) -> list[dict]:
    """Субтитры по оставшейся речи: слова → cues (<= 2 строки по 42 символа, <= 7 с)."""
    d = cfg["fcpxml"]
    max_chars = int(d.get("srt_max_chars", 42))
    max_lines = int(d.get("srt_max_lines", 2))
    max_dur = float(d.get("srt_max_dur_s", 7.0))
    min_dur = float(d.get("srt_min_dur_s", 1.0))
    gap_split = float(d.get("srt_gap_split_s", 0.8))
    clips = (transcript or {}).get("clips") or {}
    cues: list[list] = []
    for seg in timeline["segments"]:
        if seg.get("kind", "src") != "src":
            continue  # карточки/вставки/финальная картинка — не субтитры
        if seg.get("teaser"):
            continue  # тизер — без субтитров (дубли реплик в начале не нужны)
        words = [w for w in ((clips.get(seg["key"]) or {}).get("words") or [])
                 if float(w["end"]) > seg["a"] + 0.02 and float(w["start"]) < seg["b"] - 0.02]
        cur: list[dict] = []

        def flush() -> None:
            nonlocal cur
            if not cur:
                return
            st = cur[0]["t"]
            en = cur[-1]["t2"] + 0.15
            if en - st < min_dur:
                en = st + min_dur
            lines = wrap_lines(" ".join(w["text"] for w in cur), max_chars, max_lines)
            cues.append([round(st, 3), round(en, 3), "\n".join(lines)])
            cur = []

        for w in words:
            t0 = seg["tl_start_s"] + max(0.0, float(w["start"]) - seg["a"])
            t1 = seg["tl_start_s"] + min(seg["dur_s"], float(w["end"]) - seg["a"])
            item = {"text": w["text"], "t": t0, "t2": max(t0 + 0.05, t1)}
            if cur:
                cand_text = " ".join(x["text"] for x in cur + [item])
                if (item["t"] - cur[-1]["t2"] > gap_split
                        or (item["t2"] - cur[0]["t"]) > max_dur
                        or len(cand_text) > max_chars * max_lines):
                    flush()
            cur.append(item)
        flush()
    cues.sort(key=lambda c: c[0])
    out: list[dict] = []
    for st, en, txt in cues:
        if out and st < out[-1]["end"] + 0.02:
            st = round(out[-1]["end"] + 0.02, 3)
        if en <= st:
            en = round(st + min_dur, 3)
        out.append({"start": st, "end": en, "text": txt})
    return out


def srt_text(cues: list[dict]) -> str:
    parts = []
    for i, c in enumerate(cues, start=1):
        parts.append(f"{i}\n{C.srt_time(c['start'])} --> {C.srt_time(c['end'])}\n{c['text']}\n")
    return "\n".join(parts)

def zoom_map(res: dict, timeline: dict, cfg: dict) -> dict:
    """Пуш-ин (adjust-transform): окна из плана LLM (`zoom`) + авто на b-roll.

    Ключ — (key, a, b) сегмента; значение — scale. Пусто, если FX выключены.
    Авто-правило: сегмент-исходник, ≥60 % которого попало в b-roll, получает scale из конфига.
    Правило LLM: окно [start,end] внутри клипа → масштаб сегменту, перекрытому ≥60 % окна.
    """
    fx = cfg.get("fx") or {}
    if not fx.get("enabled", True):
        return {}
    vz = ((fx.get("video") or {}).get("broll_zoom") or {})
    auto_on = bool(vz.get("enabled", True))
    scale = round(float(vz.get("scale", 1.06)), 4)
    min_ov = float(vz.get("min_overlap", 0.6))
    min_seg = float(vz.get("min_seg_s", 1.0))
    out: dict = {}

    def bump(seg: dict, sc: float) -> None:
        k = (seg["key"], seg["a"], seg["b"])
        out[k] = max(sc, out.get(k, 1.0))

    segs = [s for s in timeline["segments"] if s.get("kind", "src") == "src"]

    # 1) пуш-ины из плана (LLM)
    for z in (res.get("zoom") or []):
        try:
            zk, zs, ze = z.get("clip"), float(z.get("start", 0.0)), float(z.get("end", 0.0))
            sc = round(max(1.01, min(1.25, float(z.get("scale", scale or 1.06)))), 4)
        except Exception:  # noqa: BLE001
            continue
        if ze - zs < 0.3 or sc <= 1.0:
            continue
        for seg in segs:
            if seg["key"] != zk:
                continue
            ov = max(0.0, min(ze, float(seg["b"])) - max(zs, float(seg["a"])))
            if ov >= min_ov * min(ze - zs, float(seg["b"]) - float(seg["a"])):
                bump(seg, sc)

    # 2) авто-пуш-ин на b-roll (как в v1.0)
    if auto_on and scale > 1.0:
        ranges: dict = {}
        for b in (res.get("broll") or []):
            try:
                ranges.setdefault(b.get("clip"), []).append((float(b.get("start", 0)), float(b.get("end", 0))))
            except Exception:  # noqa: BLE001
                continue
        for seg in segs:
            dur = float(seg["b"]) - float(seg["a"])
            if dur < min_seg:
                continue
            ov = 0.0
            for bs, be in ranges.get(seg["key"], []):
                ia, ib = max(bs, float(seg["a"])), min(be, float(seg["b"]))
                if ib > ia:
                    ov += ib - ia
            if ov / max(1e-6, dur) >= min_ov:
                bump(seg, scale)
    return out


def build_fcpxml(res: dict, timeline: dict, markers: list[dict], cfg: dict,
                 zooms: dict | None = None) -> str:
    fc = cfg["fcpxml"]
    fps: Fraction = timeline["fps"]
    fd = Fraction(1, 1) / fps
    fdur_str = frame_dur_str(fps)
    total = timeline["total_frames"]
    tc = str(fc.get("tc_format", "NDF"))

    root = ET.Element("fcpxml", {"version": str(fc.get("version", "1.9"))})
    resources = ET.SubElement(root, "resources")

    fmt_ids: dict = {}

    def fmt_for(w, h) -> str:
        key = (fdur_str, int(w), int(h))
        if key not in fmt_ids:
            fid = f"r{len(fmt_ids) + 1}"
            ET.SubElement(resources, "format", {"id": fid, "frameDuration": fdur_str,
                                                "width": str(int(w)), "height": str(int(h))})
            fmt_ids[key] = fid
        return fmt_ids[key]

    sources = res.get("sources") or []
    first = sources[0] if sources else {"width": 1920, "height": 1080}
    seq_fmt = fmt_for(first.get("width") or 1920, first.get("height") or 1080)

    asset_ids: dict = {}
    used_keys: list[str] = []
    for seg in timeline["segments"]:
        if seg["key"] not in used_keys:
            used_keys.append(seg["key"])
    for ov in (timeline.get("overlays") or []):
        if ov["key"] not in used_keys:
            used_keys.append(ov["key"])
    all_assets = list(sources) + [e for e in (res.get("external") or []) if e.get("key")]
    for src in all_assets:
        if src["key"] not in used_keys or src["key"] in asset_ids:
            continue
        w = int(src.get("width") or 1920)
        h = int(src.get("height") or 1080)
        fmt_for(w, h)
        aid = f"a{len(asset_ids) + 1}"
        is_still = src.get("kind") == "still"
        has_audio = bool(src.get("has_audio", True)) and not is_still
        dur = float(src.get("duration") or 1.0)
        attrs = {"id": aid, "name": Path(src["name"]).stem, "start": "0s",
                 "duration": rat(max(1.0, dur) if is_still else dur), "hasVideo": "1",
                 "hasAudio": "1" if has_audio else "0",
                 "format": fmt_ids[(fdur_str, w, h)]}
        if has_audio:
            attrs["audioSources"] = "1"
            attrs["audioChannels"] = str(src.get("channels") or 2)
        asset = ET.SubElement(resources, "asset", attrs)
        ET.SubElement(asset, "media-rep", {"kind": "original-media", "src": Path(src["abs_path"]).as_uri()})
        asset_ids[src["key"]] = aid

    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", {"name": res["episode"]})
    project = ET.SubElement(event, "project", {"name": f"{res['episode']} — rough cut"})
    seq = ET.SubElement(project, "sequence", {
        "format": seq_fmt, "duration": C.rational_time(total, fd), "tcStart": "0s", "tcFormat": tc,
        "audioLayout": str(fc.get("audio_layout", "stereo")), "audioRate": str(fc.get("audio_rate", "48k")),
    })
    spine = ET.SubElement(seq, "spine")
    for seg in timeline["segments"]:
        clip = ET.SubElement(spine, "asset-clip", {
            "ref": asset_ids[seg["key"]], "name": Path(seg["name"]).stem,
            "offset": C.rational_time(seg["tl_start_frames"], fd),
            "start": C.rational_time(seg["src_in_frames"], fd),
            "duration": C.rational_time(seg["frames"], fd),
            "format": seq_fmt, "tcFormat": tc, "audioRole": "dialogue",
        })
        for m in markers:
            if seg["tl_start_frames"] <= m["timeline_frames"] < seg["tl_start_frames"] + seg["frames"]:
                ET.SubElement(clip, "marker", {
                    "start": C.rational_time(m["local_frames"], fd),
                    "duration": C.rational_time(m["duration_frames"], fd),
                    "value": f"B-roll: {m['value']}"[:120],
                })
        z = (zooms or {}).get((seg["key"], seg["a"], seg["b"]))
        if z:
            # пуш-ин: статичный scale (без keyframes — надёжно импортируется в Resolve)
            ET.SubElement(clip, "adjust-transform", {"scale": f"{float(z):.4f}".rstrip("0").rstrip(".")})
    # оверлеи карточек-фактов: connected clips на lane=1 (поверх идущего видео)
    for ov in (timeline.get("overlays") or []):
        ET.SubElement(spine, "asset-clip", {
            "ref": asset_ids[ov["key"]], "name": Path(ov["name"]).stem, "lane": "1",
            "offset": C.rational_time(ov["start_frames"], fd),
            "start": "0s", "duration": C.rational_time(ov["frames"], fd),
            "format": seq_fmt, "tcFormat": tc,
        })
    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode", short_empty_elements=True)
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + body + "\n"

def uri_to_path(uri: str) -> Path:
    from urllib.parse import unquote, urlparse
    p = unquote(urlparse(uri).path)
    if len(p) > 2 and p[0] == "/" and p[2] == ":":
        p = p[1:]
    return Path(p)


def verify_fcpxml(text: str, timeline: dict, expect_zoom: int | None = None) -> list[str]:
    """Самопроверка: XML валиден, клипов столько же, длительность сходится, URI ведут на файлы."""
    problems: list[str] = []
    try:
        root = ET.fromstring(text)
    except Exception as exc:  # noqa: BLE001
        return [f"XML не парсится: {exc}"]
    clips = [c for c in root.findall("./library/event/project/sequence/spine/asset-clip")
             if (c.get("lane") in (None, "0"))]
    if len(clips) != len(timeline["segments"]):
        problems.append(f"asset-clip {len(clips)} != сегментов {len(timeline['segments'])}")
    ovs = [c for c in root.findall("./library/event/project/sequence/spine/asset-clip")
           if c.get("lane") not in (None, "0")]
    if len(ovs) != len(timeline.get("overlays") or []):
        problems.append(f"оверлеев {len(ovs)} != карточек {len(timeline.get('overlays') or [])}")
    n_zoom = len(root.findall(".//adjust-transform"))
    if expect_zoom is not None and n_zoom != expect_zoom:
        problems.append(f"adjust-transform {n_zoom} != ожидаемых (пуш-ин) {expect_zoom}")
    for el in root.findall(".//adjust-transform"):
        try:
            sc = float(el.get("scale") or 1.0)
        except ValueError:
            problems.append(f"adjust-transform scale не число: {el.get('scale')}")
            continue
        if not (1.0 <= sc <= 1.5):
            problems.append(f"adjust-transform scale вне диапазона 1.0–1.5: {sc}")
    seq = root.find("./library/event/project/sequence")
    dur_attr = seq.get("duration") if seq is not None else None
    fd = Fraction(1, 1) / timeline["fps"]
    expect = C.rational_time(timeline["total_frames"], fd)
    if dur_attr != expect:
        problems.append(f"duration секвенции {dur_attr} != ожидаемой {expect}")
    for rep in root.findall("./resources/asset/media-rep"):
        src = rep.get("src") or ""
        if not src.startswith("file:///"):
            problems.append(f"URI не абсолютный file:///: {src[:60]}")
            continue
        p = uri_to_path(src)
        if not p.exists():
            problems.append(f"файл по URI не найден: {p}")
    return problems


def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    resolved_arg = out_arg = None
    i = 1
    while i < len(args):
        if args[i] == "--resolved" and i + 1 < len(args):
            resolved_arg = args[i + 1]; i += 2; continue
        if args[i] == "--out" and i + 1 < len(args):
            out_arg = args[i + 1]; i += 2; continue
        i += 1

    cfg = C.load_config()
    dirs = C.ensure_episode_dirs(episode)
    res_path = Path(resolved_arg) if resolved_arg else dirs["plan"] / "plan.resolved.json"
    if not res_path.is_absolute():
        res_path = C.ROOT / res_path
    res = C.read_json(res_path, None)
    if not res:
        raise SystemExit(f"[export] нет {res_path} — сначала validate_plan.py (при ошибках — с --fix)")
    transcript = C.read_json(dirs["transcript"] / "transcript.json", {}) or {}

    timeline = build_timeline(res)
    if not timeline["segments"]:
        raise SystemExit("[export] в плане нет ни одного оставленного куска")
    markers = collect_markers(res, timeline)
    zooms = zoom_map(res, timeline, cfg)
    xml = build_fcpxml(res, timeline, markers, cfg, zooms)

    out_path = Path(out_arg) if out_arg else dirs["export"] / f"{episode}.fcpxml"
    if not out_path.is_absolute():
        out_path = C.ROOT / out_path
    C.write_text(out_path, xml)

    problems = verify_fcpxml(xml, timeline, expect_zoom=len(zooms))
    srt_rel = None
    cues: list[dict] = []
    if cfg["fcpxml"].get("emit_srt", True) and transcript:
        cues = build_srt(timeline, transcript, cfg)
        srt_path = dirs["export"] / f"{episode}.srt"
        C.write_text(srt_path, srt_text(cues))
        srt_rel = C.rel(srt_path)

    mcsv = ["timeline_s,clip,source_in_s,duration_s,value"]
    for m in markers:
        val = str(m["value"]).replace('"', "'")
        mcsv.append(f'{m["timeline_s"]:.3f},{m["name"]},{m["source_in_s"]:.3f},{m["duration_s"]:.3f},"{val}"')
    C.write_text(dirs["export"] / "markers.csv", "\n".join(mcsv) + "\n")

    tcsv = ["offset_s,duration_s,clip,source_in_s,source_out_s,sha256"]
    for s in timeline["segments"]:
        sha = next((x.get("sha256") for x in res["sources"] if x["key"] == s["key"]), "") or ""
        tcsv.append(f'{s["tl_start_s"]:.3f},{s["dur_s"]:.3f},{s["name"]},{s["a"]:.3f},{s["b"]:.3f},{sha[:12]}')
    C.write_text(dirs["export"] / "timeline.csv", "\n".join(tcsv) + "\n")

    mode = res.get("mode") or "vlog_keep_air"
    mparams = cfg["modes"].get(mode) or cfg["modes"]["vlog_keep_air"]

    # --- FX-слой: видео (пуш-ин уже в XML) + звук (подложка/SFX отдельными WAV) ---
    fx_info: dict = {}
    if fx_audio is not None:
        try:
            fx_info = fx_audio.build(episode, res, timeline, dirs, cfg)
        except Exception as exc:  # noqa: BLE001
            fx_info = {"enabled": True, "error": f"{type(exc).__name__}: {exc}"}
            C.log(f"[fx] ⚠️ ошибка FX-слоя: {fx_info['error']}")
    else:
        C.log("[fx] ⚠️ fx_audio недоступен (нет numpy?) — FX-слой пропущен")
    fx_video = {"broll_zoom": {"count": len(zooms),
                               "source": "plan+auto",
                               "scale": next(iter(zooms.values()), None),
                               "segments": [{"clip": k[0], "a": k[1], "b": k[2], "scale": v}
                                            for k, v in zooms.items()]}}
    plan_extras = {k: res.get(k) for k in ("teaser", "teaser_total_s", "hook", "music", "ambience",
                                           "sfx_cues", "zoom", "broll_inserts", "fact_cards",
                                           "brand") if res.get(k)}

    C.write_json(dirs["export"] / "manifest.json", {
        "version": 1, "episode": episode, "mode": mode, "generated_at": C.now_iso(),
        "fcpxml": {"file": C.rel(out_path), "version": cfg["fcpxml"].get("version"),
                   "tc_format": cfg["fcpxml"].get("tc_format"), "fps": timeline["fps_float"],
                   "fps_frac": f"{timeline['fps'].numerator}/{timeline['fps'].denominator}",
                   "duration_s": timeline["duration_s"], "duration_frames": timeline["total_frames"]},
        "source_duration_s": res["guards"]["total_duration_s"],
        "removed_s": res["guards"]["removed_s"], "removed_ratio": res["guards"]["removed_ratio"],
        "cuts": res["guards"]["cuts"], "cuts_per_min": res["guards"]["cuts_per_min"],
        "segments": [{k: s.get(k) for k in ("key", "name", "a", "b", "kind", "src_in_frames", "frames",
                                            "tl_start_frames", "tl_start_s", "dur_s",
                                            "teaser", "teaser_index", "hook")} for s in timeline["segments"]],
        "assets": [{"key": s["key"], "name": s["name"], "path": s["path"], "abs_path": s["abs_path"],
                    "kind": s.get("kind") or "source",
                    "mp4_abs_path": s.get("mp4_abs_path"),
                    "duration": s.get("duration"),
                    "uri": Path(s["abs_path"]).as_uri(), "sha256": s.get("sha256"), "size": s.get("size")}
                   for s in (list(res["sources"]) + [e for e in (res.get("external") or []) if e.get("key")])],
        "markers": markers, "srt": srt_rel, "srt_cues": len(cues),
        "overlays": timeline.get("overlays") or [],
        "fx": {"video": fx_video, "audio": fx_info},
        "broll": res.get("broll") or [],
        "cuts_detail": res.get("cuts"),
        "plan_extras": plan_extras,
        "audio": {s["key"]: s.get("loudness") for s in res["sources"]},
        "lufs_target": mparams.get("lufs_target"), "fade_ms": mparams.get("fade_ms"),
        "verify": {"problems": problems, "ok": not problems},
        "tools": {"python": sys.version.split()[0], "exporter": "to_fcpxml.py"},
    })

    lufs = abs(float(mparams.get("lufs_target", -14)))
    srt_name = Path(srt_rel).name if srt_rel else "—"
    fx_lines: list[str] = []
    bz = (fx_info.get("sfx") or {})
    mz = (fx_info.get("music") or {})
    if fx_video["broll_zoom"]["count"]:
        fx_lines.append(
            f"8. **Пуш-ин на b-roll**: {fx_video['broll_zoom']['count']} сегмент(ов) с "
            f"`adjust-transform scale=\"{fx_video['broll_zoom']['scale']}\"` — уже внутри FCPXML "
            f"(если Resolve не понял — FX → Transform вручную или `fx.video.broll_zoom.enabled=false`).")
    if mz.get("file"):
        fx_lines.append(
            f"9. **Музыкальная подложка** (трек `{Path(str(mz.get('track'))).name}`, gain {mz.get('gain_db')} дБ, "
            f"дакинг под речь −{mz.get('duck', {}).get('depth_db')} дБ, петля ×{mz.get('loops')}): "
            f"`{Path(str(mz['file'])).name}` → на аудиодорожку **A2**, с 0:00 таймлайна.")
    if bz.get("file"):
        fx_lines.append(
            f"10. **SFX-дорожка** ({bz.get('count')} шт.: whoosh на смене сцены, pop на старте, "
            f"ручные акценты из `fx.json`): `{Path(str(bz['file'])).name}` → на **A3**, с 0:00. "
            f"Таймкоды — `export/fx.json`.")
    hk = res.get("hook") or {}
    if hk:
        fx_lines.append(
            f"11. **Крючок (cold open)**: ролик начинается с `{hk['clip']}` {hk['start']:.2f}–{hk['end']:.2f} с — "
            f"{hk.get('reason', '')} (тот же материал остаётся и на своём месте).")
    cards_ = res.get("fact_cards") or []
    if cards_:
        fx_lines.append(
            f"12. **Карточки с фактами**: {len(cards_)} шт. ("
            + ", ".join(f"`cards/{c['id']}.png`" for c in cards_)
            + ") — уже стоят в таймлайне стоп-кадрами. Если Resolve не слинковал PNG — "
              "пересобери `make_cards.py` и подставь путь вручную.")
    ins_ = res.get("broll_inserts") or []
    if ins_:
        fx_lines.append(
            f"13. **Вставки внешнего b-roll**: {len(ins_)} шт. — "
            + ", ".join(f"`{b['file']}` ({b['in']:.1f}–{b['out']:.1f} с)" for b in ins_) + ".")
    ec_ = ((res.get("brand") or {}).get("end_card") or {})
    if ec_:
        fx_lines.append(
            f"14. **Финальная карточка**: `{ec_.get('asset')}` {ec_.get('duration_s')} с — последний клип таймлайна.")
    fx_block = ("\n" + "\n".join(fx_lines) + "\n") if fx_lines else ""
    readme = f"""# Импорт в DaVinci Resolve — {episode}

1. Resolve → **File → Import → Timeline…** (или перетащи `{out_path.name}` в Media Pool).
   Если Resolve спросит версию FCPXML — выбирай **1.9**.
2. Появится проект **{episode} — rough cut**: таймлайн {timeline['fps_float']:.3f} fps,
   {len(timeline['segments'])} клип(ов), длительность **{C.hms(timeline['duration_s'])}**
   (исходно {C.hms(res['guards']['total_duration_s'])}, удалено {res['guards']['removed_s']:.2f} с /
   {res['guards']['removed_ratio'] * 100:.1f} %).
3. Исходники линкуются по абсолютным путям `media/raw/...` (URI percent-encoded, кириллица поддержана).
   Если Resolve переспросит путь — укажи корень `{C.ROOT}`.
4. **B-roll маркеры**: {len(markers)} шт. внутри клипов (дубль — `markers.csv`).
   Полный список сцен и причин резов — `../plan/edit-plan.md`.
5. **Звук**: цель −{lufs:.0f} LUFS, true peak ≤ −1.5 dBTP; на склейках Resolve сам ставит
   1-кадровый аудиокроссфейд (в плане заложены микрофейды {mparams.get('fade_ms', 4)} мс).
6. **Субтитры**: `{srt_name}` ({len(cues)} реплик) — загрузить в YouTube Studio.
7. Проверка после импорта: длительность таймлайна должна быть **{C.hms(timeline['duration_s'])}**;
   если отличается — смотри `manifest.json → verify.problems`.
{fx_block}"""
    loud_rows = []
    for s in res["sources"]:
        l = s.get("loudness") or {}
        li, tp = l.get("lufs_integrated"), l.get("true_peak_db")
        loud_rows.append(f"| {s['name']} | {'—' if li is None else f'{li:.1f}'} | "
                         f"{'—' if tp is None else f'{tp:.1f}'} |")
    if loud_rows:
        lufs_vals = [float((s.get("loudness") or {}).get("lufs_integrated")) for s in res["sources"]
                     if (s.get("loudness") or {}).get("lufs_integrated") is not None]
        spread = (max(lufs_vals) - min(lufs_vals)) if len(lufs_vals) > 1 else 0.0
        readme += ("\n## Громкость исходников (для сведения в Resolve)\n\n"
                   "| клип | LUFS (I) | true peak, dBFS |\n|---|---:|---:|\n"
                   + "\n".join(loud_rows) + "\n\n"
                   f"Разброс между клипами: **{spread:.1f} dB** (в FCPXML громкость не задаётся). "
                   f"Цель микса: −{lufs:.0f} LUFS, true peak ≤ −1.5 dBTP — выровняйте гейном клипов в Resolve "
                   "до общего уровня, иначе b-roll будет звучать заметно тише/громче речи.\n")
    C.write_text(dirs["export"] / "IMPORT_TO_RESOLVE.md", readme)

    C.log(f"[export] {len(timeline['segments'])} клип(ов), {timeline['total_frames']} кадров, "
          f"{C.hms(timeline['duration_s'])} @ {timeline['fps_float']} fps, маркеров {len(markers)}, "
          f"SRT {len(cues)} → {C.rel(out_path)}")
    if problems:
        for p in problems:
            C.log(f"   ❌ {p}")
        C.log("[export] САМОПРОВЕРКА НЕ ПРОЙДЕНА")
        return 1
    C.log("[export] самопроверка OK: XML валиден, длительность сходится, все URI ведут на существующие файлы")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())




