#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""480p-прокси выпуска для отсмотра + контактные листы 3×3.

Зачем: визуальный разбор исходников (4K/1080p, десятки ГБ) дорог и для глаз, и для контекста агента.
Прокси маленькие (по умолчанию 854×480), их быстро листать. В экспорт и таймлайн идут ТОЛЬКО исходники
из `media/raw/**` — прокси в FCPXML не подставляются.

Что делает:
  episodes/<id>/proxy/<key>_480p.mp4     — scale=-2:480, H.264 CRF 26 veryfast, AAC 128k, +faststart
  episodes/<id>/proxy/sheets/<key>.jpg   — контактный лист 3×3 (9 равномерных кадров), флаг --sheets
  episodes/<id>/proxy/_make_proxies.log  — журнал
Идемпотентно: готовые прокси (> 100 КБ) пропускаются, для них только сверяется длительность.

CLI:
  python skills/video-edit/scripts/make_proxies.py <episode> [--sheets] [--force]
      [--source-dir DIR] [--height 480] [--crf 26] [--jobs 4] [--clip KEY ...]
      [--hwdec cuda|d3d11va|none] [--tmp-dir DIR]

Скорость: `--hwdec cuda` (NVDEC) на 4K HEVC 10-bit даёт ~6x против CPU-декода
(замер: 3.32x realtime против 0.55x). При сбое hwdec — автоматический ретрай на CPU.
`--tmp-dir` — кодировать на SSD (например `C:/Temp/vovs_proxy`), потом переносить
в `episodes/<id>/proxy/`: иначе запись конкурирует с чтением исходников на том же HDD.
`--jobs 4` имеет смысл только с hwdec: CPU-декод упирается в ядра (один поток ~3.6 ядра).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi"}
SHORT_RE = re.compile(r"^([A-Za-z]+)_\d{14}_")
TILE_W, TILE_H, COLS, ROWS = 426, 240, 3, 3
MIN_PROXY_BYTES = 100 * 1024


def proxy_key(name: str) -> str:
    """Имя прокси: DJI_20261226111639_0038_D.MP4 → DJI_0038_D (убираем дату, чтобы было коротко)."""
    stem = Path(name).stem
    stem = SHORT_RE.sub(r"\1_", stem)
    return re.sub(r"[^0-9A-Za-z_-]+", "_", stem).strip("_") or "clip"


def probe_duration(path: str | Path) -> float:
    try:
        return float(C.ffprobe(path).get("duration") or 0.0)
    except Exception:  # noqa: BLE001
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        ).stdout
        try:
            return float(json.loads(out)["format"]["duration"])
        except Exception:  # noqa: BLE001
            return 0.0


def collect_sources(episode: str, source_dir: str | None) -> list[dict]:
    """Источники: из brief.md (resolve_sources) либо все видео из --source-dir."""
    if source_dir:
        d = Path(source_dir)
        if not d.is_dir():
            raise SystemExit(f"[proxies] нет папки: {d}")
        files = sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT)
        return [{"key": proxy_key(p.name), "name": p.name, "path": p} for p in files]
    srcs = C.resolve_sources(episode)
    return [{"key": proxy_key(s["name"]), "name": s["name"], "path": Path(s.get("path") or s.get("abs"))}
            for s in srcs]


def encode_one(src: Path, out: Path, height: int, crf: int,
               hwdec: str = "none", tmp_dir: Path | None = None) -> tuple[bool, str]:
    """Один прокси. hwdec: none|cuda|d3d11va (NVDEC даёт ~6x на 4K HEVC 10-bit).

    tmp_dir: писать результат на SSD (C:), потом переносить в proxy/ — иначе запись
    конкурирует с чтением исходников на том же HDD. При ошибке hwdec — ретрай на CPU.
    """
    target = (tmp_dir / out.name) if tmp_dir else out
    if tmp_dir:
        tmp_dir.mkdir(parents=True, exist_ok=True)

    def run_cmd(dec: str):
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
        if dec and dec != "none":
            cmd += ["-hwaccel", dec]
        cmd += ["-i", str(src), "-vf", f"scale=-2:{height}", "-c:v", "libx264",
                "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(target)]
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")

    cp = run_cmd(hwdec)
    ok = cp.returncode == 0 and target.exists() and target.stat().st_size > MIN_PROXY_BYTES
    if (not ok) and hwdec not in ("none", ""):
        cp = run_cmd("none")  # фолбэк на CPU-декод
        ok = cp.returncode == 0 and target.exists() and target.stat().st_size > MIN_PROXY_BYTES
    if ok and tmp_dir:
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(target), str(out))
        except Exception as e:  # noqa: BLE001
            return False, f"не удалось перенести {target} → {out}: {e}"
    return ok, (cp.stderr or "").strip()[-300:]


def make_sheet(proxy: Path, out: Path) -> tuple[bool, str]:
    dur = probe_duration(proxy)
    n = COLS * ROWS
    step = max(0.05, dur / n)
    vf = (f"select='isnan(prev_selected_t)+gte(t-prev_selected_t\\,{step:.3f})',"
          f"scale={TILE_W}:{TILE_H},tile={COLS}x{ROWS}")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(proxy),
           "-vf", vf, "-frames:v", "1", "-q:v", "4", str(out)]
    cp = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return cp.returncode == 0 and out.exists(), (cp.stderr or "").strip()[-300:]

def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    sheets = force = False
    source_dir = None
    height, crf, jobs = 480, 26, 4
    hwdec = "cuda"          # NVDEC: ~6x быстрее CPU-декода 4K HEVC 10-bit; при сбое — фолбэк на CPU
    tmp_dir: Path | None = None
    clips_filter: list[str] = []
    i = 1
    while i < len(args):
        a = args[i]
        if a == "--sheets":
            sheets = True; i += 1; continue
        if a == "--force":
            force = True; i += 1; continue
        if a in ("--source-dir", "--height", "--crf", "--jobs", "--clip", "--hwdec", "--tmp-dir") \
                and i + 1 < len(args):
            val = args[i + 1]
            if a == "--source-dir":
                source_dir = val
            elif a == "--height":
                height = int(val)
            elif a == "--crf":
                crf = int(val)
            elif a == "--jobs":
                jobs = max(1, int(val))
            elif a == "--hwdec":
                hwdec = val
            elif a == "--tmp-dir":
                tmp_dir = Path(val)
            else:
                clips_filter.append(proxy_key(val))
            i += 2; continue
        i += 1

    dirs = C.episode_dirs(episode) if not source_dir else None
    base = (dirs["base"] if dirs else Path(source_dir))
    proxy_dir = base / "proxy"
    proxy_dir.mkdir(parents=True, exist_ok=True)
    sheets_dir = proxy_dir / "sheets"
    log_path = proxy_dir / "_make_proxies.log"

    sources = collect_sources(episode, source_dir)
    if clips_filter:
        sources = [s for s in sources if s["key"] in clips_filter]
    if not sources:
        C.log("[proxies] нет источников (проверь brief.md sources: или --source-dir)")
        return 1

    def log(msg: str) -> None:
        C.log(msg)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"[{C.now_iso()}] {msg}\n")

    log(f"episode={episode} sources={len(sources)} height={height} crf={crf} sheets={sheets} "
        f"force={force} hwdec={hwdec} tmp={C.rel(tmp_dir) if tmp_dir else '-'}")

    tasks, cached = [], []
    for s in sources:
        out = proxy_dir / f"{s['key']}_{height}p.mp4"
        if (not force) and out.exists() and out.stat().st_size > MIN_PROXY_BYTES:
            cached.append((s, out))
        else:
            tasks.append((s, out))

    t0 = time.time()

    def work(pair):
        s, out = pair
        ok, err = encode_one(s["path"], out, height, crf, hwdec, tmp_dir)
        return s["key"], ok, err

    if tasks:
        with ThreadPoolExecutor(max_workers=jobs) as ex:
            for key, ok, err in ex.map(work, tasks):
                log(f"  [{'ok' if ok else 'FAIL'}] {key}_{height}p.mp4" + ("" if ok else f" — {err}"))

    # --- проверка числами: длительности прокси == исходник (±0.5 с) ---
    rows, bad = [], 0
    for s, out in tasks + cached:
        d_src = probe_duration(s["path"])
        d_prx = probe_duration(out) if out.exists() else 0.0
        diff = abs(d_prx - d_src)
        state = "ok" if out.exists() and diff <= 0.5 else ("MISSING" if not out.exists() else f"DIFF {diff:.1f}s")
        if state != "ok":
            bad += 1
        rows.append((s["key"], d_src, d_prx, out.stat().st_size / (1024 * 1024) if out.exists() else 0.0, state))

    for key, d_src, d_prx, mb, state in rows:
        C.log(f"  {key:<28} src {d_src:7.1f}s  proxy {d_prx:7.1f}s  {mb:6.1f} MB  {state}")

    total_src = sum(r[1] for r in rows)
    total_prx = sum(r[2] for r in rows)
    total_mb = sum(r[3] for r in rows)
    log(f"done: {len(tasks)} encoded, {len(cached)} cached, {len(rows) - bad}/{len(rows)} ok, "
        f"src {total_src:.1f}s → proxy {total_prx:.1f}s ({total_mb:.0f} MB), {time.time() - t0:.1f}s")

    # --- контактные листы ---
    if sheets:
        sheets_dir.mkdir(parents=True, exist_ok=True)
        made = 0
        for s, out in tasks + cached:
            if not out.exists():
                continue
            jpg = sheets_dir / f"{s['key']}.jpg"
            if jpg.exists() and not force:
                continue
            ok, err = make_sheet(out, jpg)
            if ok:
                made += 1
            else:
                log(f"  [sheet FAIL] {s['key']}: {err}")
        log(f"sheets: +{made} → {C.rel(sheets_dir)}")
    return 0 if bad == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())

