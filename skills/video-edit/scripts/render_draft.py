#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Черновик выпуска в низком качестве (mp4) — быстрый отсмотр до DaVinci Resolve.

Берёт ГОТОВЫЙ таймлайн из `export/manifest.json` (те же сегменты, что ушли в FCPXML),
режет **480p-прокси** (`episodes/<id>/proxy/<key>_480p.mp4`) и кодирует черновик H.264.

Почему прокси: черновик нужен только для отсмотра (решение пользователя 2026-12-28) — декод 4K HEVC
в 4–6 раз медленнее, а разницы для «посмотреть глазами» нет. В FCPXML/Resolve по-прежнему идут ТОЛЬКО
исходники (`media/raw/**`); прокси в таймлайн не подставляются никогда.
Нужны исходники (например, для технической сверки картинки) — флаг `--from-source`.

Что делает:
  episodes/<id>/draft/<id>_draft_<H>p.mp4  — H.264 CRF 30 veryfast + AAC 160k, +faststart
  episodes/<id>/draft/draft.json           — отчёт: сегменты, длительности, сверка с таймлайном

Звук: речь из сегментов + (если есть) `export/<id>_music_bed.wav` и `export/<id>_sfx.wav`
(микс без нормализации, затем loudnorm одним проходом до `lufs_target` из конфига, TP −1.5 dBTP).
Видео-FX: пуш-ин на сегментах из `manifest.fx.video.broll_zoom.segments` (crop+scale, без keyframes).

CLI:
  python skills/video-edit/scripts/render_draft.py <episode> [--height 480] [--crf 30]
      [--preset veryfast] [--out PATH] [--from-source] [--no-audio-fx] [--no-zoom] [--dry-run]

Прокси нет → сначала `make_proxies.py <episode> --sheets` (см. .clinerules §0.7).

Долгий шаг (декод 4K): в интерактиве запускать в фоне и опрашивать лог (см. .clinerules §4.1).
"""
from __future__ import annotations

import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402
from make_proxies import proxy_key  # noqa: E402  (единый ключ прокси: DJI_20261228121339_0034_D → DJI_0034_D)


def audio_ok_map(dirs: dict) -> dict:
    """key → есть ли звук у ассета (исходники + внешние вставки из plan.resolved.json)."""
    resolved = C.read_json(dirs["plan"] / "plan.resolved.json", {}) or {}
    out = {s["key"]: bool(s.get("has_audio", True)) for s in (resolved.get("sources") or [])}
    for e in (resolved.get("external") or []):
        out[e.get("key")] = bool(e.get("has_audio", False)) and e.get("kind") != "still"
    return out


def build_filter(manifest: dict, idx: dict, audio_ok: dict, height: int, fps_frac: str,
                 zoom_win: list, fx_idx: list, lufs_target: float,
                 kinds: dict | None = None, aspect: float = 16 / 9,
                 overlays: list | None = None) -> tuple[list, int, str]:
    """filter_complex: трим сегментов → concat (видео+речь) → микс с FX → loudnorm.

    kinds: key → source | video | still. Для `still` (карточки с фактами, финальная картинка)
    вход — PNG с `-loop 1`, масштаб с паддингом; звука нет (тишина).
    """
    kinds = kinds or {}
    out_w = max(2, int(round(height * aspect / 2)) * 2)
    parts: list[str] = []
    vlabels, alabels = [], []
    zoom_used = 0
    for i, s in enumerate(manifest.get("segments") or []):
        a, b, k = float(s["a"]), float(s["b"]), s["key"]
        if b - a < 0.05:
            continue
        vi = idx[k]
        if kinds.get(k) == "still":
            v = (f"[{vi}:v]scale={out_w}:{height}:force_original_aspect_ratio=decrease,"
                 f"pad={out_w}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps={fps_frac}")
            parts.append(v + ",format=yuv420p" + f"[v{i}]")
            parts.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={b - a:.3f},"
                         f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]")
            vlabels.append(f"[v{i}]")
            alabels.append(f"[a{i}]")
            continue
        v = (f"[{vi}:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS,"
             f"scale=-2:{height}:flags=bicubic,setsar=1,fps={fps_frac}")
        sc = 1.0
        for zk, za, zb, zs in zoom_win:
            if zk == k and abs(za - a) < 0.05 and abs(zb - b) < 0.05:
                sc = max(sc, zs)
        if sc > 1.0001:
            v += (f",crop=trunc(iw/{sc:.3f}/2)*2:trunc(ih/{sc:.3f}/2)*2,"
                  f"scale=-2:{height}:flags=bicubic")
            zoom_used += 1
        # setsar=1 обязателен: после crop+scale ширина округляется (-2), ffmpeg ставит кривой SAR
        # (вида 17100:17069), и concat падает с «parameters do not match». format — общий pix_fmt.
        parts.append(v + f",setsar=1,format=yuv420p[v{i}]")
        if audio_ok.get(k, True):
            parts.append(f"[{vi}:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,"
                         f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]")
        else:
            parts.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={b - a:.3f},"
                         f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]")
        vlabels.append(f"[v{i}]")
        alabels.append(f"[a{i}]")

    # ВАЖНО: concat с v=1:a=1 ждёт пары подряд — [v0][a0][v1][a1]… (не все видео, потом всё аудио)
    pairs = "".join(f"{v}{a}" for v, a in zip(vlabels, alabels))
    parts.append(f"{pairs}concat=n={len(vlabels)}:v=1:a=1[vcat][acat]")
    # оверлеи карточек-фактов: PNG с альфой поверх идущего кадра (видео не прерывается)
    vlabel = "vcat"
    for n, ov in enumerate(overlays or []):
        parts.append(f"[{ov['idx']}:v]scale={out_w}:{height}:flags=bicubic,format=rgba[ovs{n}]")
        parts.append(f"[{vlabel}][ovs{n}]overlay=0:0:enable='between(t,{ov['start_s']:.3f},"
                     f"{ov['end_s']:.3f})':format=auto[ovv{n}]")
        vlabel = f"ovv{n}"
    if fx_idx:
        fx_labels = []
        for j, n_in in enumerate(fx_idx):
            parts.append(f"[{n_in}:a]aresample=48000,"
                         f"aformat=sample_fmts=fltp:channel_layouts=stereo[fx{j}]")
            fx_labels.append(f"[fx{j}]")
        parts.append(f"[acat]{''.join(fx_labels)}amix=inputs={len(fx_labels) + 1}"
                     f":normalize=0:duration=first[amixed]")
        pre = "[amixed]"
    else:
        pre = "[acat]"
    parts.append(f"{pre}loudnorm=I={lufs_target}:TP=-1.5:LRA=11[aout]")
    return parts, zoom_used, vlabel


def run(episode: str, height: int | None, crf: int, preset: str, out_arg: str | None,
        use_audio_fx: bool, use_zoom: bool, dry: bool, from_source: bool = False) -> int:
    cfg = C.load_config()
    dirs = C.episode_dirs(episode)
    man_path = dirs["export"] / "manifest.json"
    if not man_path.exists():
        raise SystemExit(f"[draft] нет {C.rel(man_path)} — сначала шаг export (to_fcpxml.py)")
    manifest = C.read_json(man_path, {}) or {}
    segs = manifest.get("segments") or []
    if not segs:
        raise SystemExit("[draft] в manifest.json нет segments")
    assets = {x["key"]: x for x in (manifest.get("assets") or [])}
    keys: list[str] = []
    for s in segs:
        if s["key"] not in keys:
            keys.append(s["key"])
    idx = {k: n for n, k in enumerate(keys)}

    # Входы: исходники → 480p-прокси (по умолчанию) или 4K (--from-source);
    # внешние ассеты плана: broll-вставки (video) → свой файл, карточки/брендинг (still) → PNG с -loop 1.
    proxy_dir = dirs["base"] / "proxy"
    src_kind = "source" if from_source else "proxy"
    kinds: dict[str, str] = {}
    paths: dict[str, Path] = {}
    for k in keys:
        a = assets.get(k) or {}
        kind = a.get("kind") or "source"
        kinds[k] = kind
        proxy_p = proxy_dir / f"{proxy_key(a.get('name') or k)}_480p.mp4"
        if kind == "source" and not from_source:
            paths[k] = proxy_p
        elif kind == "video" and not from_source and proxy_p.exists():
            # вставки b-roll из исходников выпуска тоже берём с прокси: 4K HEVC декодируется
            # с начала файла (trim в фильтре), на черновик это часы (§0.7 — всё на прокси)
            paths[k] = proxy_p
        else:
            paths[k] = Path(a.get("abs_path") or "")
    missing = [k for k, p in paths.items() if not p or not p.exists()]
    if missing:
        hint = "" if from_source else " — сначала make_proxies.py <episode> --sheets (или --from-source)"
        raise SystemExit(f"[draft] нет входов ({src_kind}): {missing}{hint}")
    if height is None:
        height = 480 if src_kind == "proxy" else 720
    still_dur: dict[str, float] = {}
    for s in segs:
        k = s["key"]
        if kinds.get(k) == "still":
            still_dur[k] = max(still_dur.get(k, 0.0), float(s.get("dur_s") or 0.0) + 0.3)
    first_src = next((assets[k] for k in keys if kinds.get(k) == "source"), None)
    aspect = 16 / 9
    try:
        if first_src and first_src.get("width") and first_src.get("height"):
            aspect = float(first_src["width"]) / float(first_src["height"])
        elif first_src:
            w, h2 = C.image_size(Path(first_src["abs_path"]))
            aspect = float(w) / float(h2)
    except Exception:  # noqa: BLE001
        aspect = 16 / 9

    fps_frac = str((manifest.get("fcpxml") or {}).get("fps_frac") or "30/1")
    timeline_s = float((manifest.get("fcpxml") or {}).get("duration_s") or 0.0)
    lufs_target = float((C.mode_params(cfg, manifest.get("mode") or cfg.get("mode")) or {})
                        .get("lufs_target", -14.0))

    zoom_win = []
    if use_zoom:
        z = ((manifest.get("fx") or {}).get("video") or {}).get("broll_zoom") or {}
        zoom_win = [(q["clip"], float(q["a"]), float(q["b"]), float(q.get("scale", 1.06)))
                    for q in (z.get("segments") or [])]

    draft_dir = dirs["base"] / "draft"
    draft_dir.mkdir(parents=True, exist_ok=True)
    out_path = Path(out_arg) if out_arg else (draft_dir / f"{episode}_draft_{height}p.mp4")

    inputs: list[str] = []
    for k in keys:
        if kinds.get(k) == "still":
            inputs += ["-loop", "1", "-t", f"{still_dur.get(k, 3.5):.2f}", "-i", paths[k].as_posix()]
        else:
            inputs += ["-i", paths[k].as_posix()]
    fx_idx: list[int] = []
    fx_files: dict = {}
    if use_audio_fx:
        for name in (f"{episode}_music_bed.wav", f"{episode}_ambience.wav", f"{episode}_sfx.wav"):
            p = dirs["export"] / name
            if p.exists():
                inputs += ["-i", p.as_posix()]
                fx_idx.append(len(keys) + len(fx_idx))
                fx_files[name] = C.rel(p)

    # оверлеи (карточки-факты поверх кадра): входы — PNG с альфой, `-loop 1` на длительность
    ov_list: list[dict] = []
    for ov in (manifest.get("overlays") or []):
        a = assets.get(ov.get("key") or "") or {}
        p = Path(str(a.get("abs_path") or ""))
        if not p.exists():
            C.log(f"[draft] ⚠️ оверлей {ov.get('id')}: нет файла {p}")
            continue
        start_s = float(ov.get("start_s") or 0.0)
        dur_s = float(ov.get("dur_s") or 0.0)
        inputs += ["-loop", "1", "-framerate", fps_frac, "-t", f"{dur_s + 0.3:.2f}", "-i", p.as_posix()]
        ov_list.append({"idx": len(keys) + len(fx_idx) + len(ov_list),
                        "start_s": start_s, "end_s": start_s + dur_s})
    parts, zoom_used, vlabel = build_filter(manifest, idx, audio_ok_map(dirs), height, fps_frac,
                                            zoom_win, fx_idx, lufs_target, kinds, aspect, ov_list)
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "warning",
           "-stats", "-stats_period", "10", *inputs, "-filter_complex", ";".join(parts),
           "-map", f"[{vlabel}]", "-map", "[aout]",
           "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
           "-r", fps_frac, "-fps_mode", "cfr",
           "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
           "-movflags", "+faststart"]
    if timeline_s:
        # страховка от дрейфа: округление кадров по сегментам даёт до ~1 с на длинном таймлайне
        cmd += ["-t", f"{timeline_s:.3f}"]
    cmd.append(str(out_path))

    n_still = sum(1 for k in keys if kinds.get(k) == "still")
    n_insert = sum(1 for k in keys if kinds.get(k) == "video")
    C.log(f"[draft] {episode}: сегментов {len(segs)}, клипов {len(keys)} "
          f"(вставок {n_insert}, стоп-кадров {n_still}, оверлеев {len(ov_list)}), пуш-инов {zoom_used}, "
          f"{height}p crf {crf} {preset}, вход={src_kind}, таймлайн {timeline_s:.1f} с")
    C.log(f"[draft] звук: речь + {', '.join(fx_files) if fx_files else '—'} "
          f"(loudnorm I={lufs_target}, TP -1.5)")
    C.log(f"[draft] → {C.rel(out_path)}")
    if dry:
        C.log("[draft] --dry-run, ffmpeg:\n" + " ".join(shlex.quote(x) for x in cmd))
        return 0

    t0 = time.time()
    cp = subprocess.run(cmd)
    if cp.returncode != 0 or not out_path.exists():
        C.log(f"[draft] ffmpeg упал (код {cp.returncode})")
        return 1

    info = C.ffprobe(out_path)
    problems = []
    if timeline_s and abs(info["duration"] - timeline_s) > 0.5:
        problems.append(f"длительность {info['duration']:.2f} с != таймлайн {timeline_s:.2f} с")
    if info["height"] != height:
        problems.append(f"высота {info['height']} != {height}")
    if not info["has_audio"]:
        problems.append("нет аудиодорожки")
    report = {
        "episode": episode, "generated_at": C.now_iso(), "file": C.rel(out_path),
        "renderer": "render_draft.py", "input": src_kind, "height": height, "crf": crf, "preset": preset,
        "fps_frac": fps_frac, "timeline_s": timeline_s, "duration_s": info["duration"],
        "size_bytes": info["size"], "segments": len(segs), "clips": keys,
        "zoom_segments": zoom_used, "audio_fx": fx_files, "loudnorm_i": lufs_target,
        "elapsed_s": round(time.time() - t0, 1),
        "verify": {"problems": problems, "ok": not problems},
    }
    C.write_json(draft_dir / "draft.json", report)
    for p in problems:
        C.log(f"[draft] ⚠️ {p}")
    C.log(f"[draft] готово: {C.rel(out_path)} ({info['duration']:.1f} с, "
          f"{info['size'] / (1024 * 1024):.1f} МБ, {report['elapsed_s']} с рендера) — "
          f"{'OK' if not problems else 'с замечаниями'}")
    return 0


def main() -> int:
    C.setup_stdout()
    argv = sys.argv[1:]
    if not argv:
        raise SystemExit(__doc__)
    episode = None
    height, crf, preset, out_arg = None, 30, "veryfast", None
    use_audio_fx, use_zoom, dry, from_source = True, True, False, False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--height":
            height = int(argv[i + 1]); i += 2; continue
        if a == "--crf":
            crf = int(argv[i + 1]); i += 2; continue
        if a == "--preset":
            preset = argv[i + 1]; i += 2; continue
        if a == "--out":
            out_arg = argv[i + 1]; i += 2; continue
        if a == "--no-audio-fx":
            use_audio_fx = False; i += 1; continue
        if a == "--no-zoom":
            use_zoom = False; i += 1; continue
        if a == "--dry-run":
            dry = True; i += 1; continue
        if a == "--from-source":
            from_source = True; i += 1; continue
        if episode is None and not a.startswith("--"):
            episode = a; i += 1; continue
        raise SystemExit(f"[draft] неизвестный аргумент: {a}")
    if not episode:
        raise SystemExit("[draft] не указан <episode>")
    return run(episode, height, crf, preset, out_arg, use_audio_fx, use_zoom, dry, from_source)


if __name__ == "__main__":
    raise SystemExit(main())
