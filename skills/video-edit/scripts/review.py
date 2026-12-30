#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""«Глаза» агента: рендер кадров ролика в контактные листы, чтобы СМОТРЕТЬ монтаж.

Проблема, которую решает: план и правки делались по тексту digest, а не по картинке.
Этот скрипт режет кадры (по умолчанию — из черновика 480p, прокси по правилу §0.7),
подписывает их таймкодами и собирает в листы tile×tile. Агент читает листы и говорит,
что видно: провисания, пустые/тёмные кадры, один и тот же план, обрезки не на жесте.

CLI:
    python skills/video-edit/scripts/review.py <episode> [опции]
      --src draft|proxy|PATH   что резать (по умолчанию draft_480p.mp4, иначе прокси)
      --step 20                интервал между кадрами, с
      --range 0-180            только отрезок ролика (секунды)
      --tile 4                 сетка листа (tile×tile кадров)
      --width 480              ширина кадра в пикселях
      --times 12.5,40,80.2     явный список моментов (перебивает --step)
      --out DIR                куда писать (по умолчанию episodes/<id>/review)

Результат: review/sheet_XX.jpg (подписи — таймкод) + review/index.md (карта листов).
Пишет только в episodes/<id>/review/ (в медиа и в таймлайн не лезет).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

TAG = "[review]"


def mmss(t: float) -> str:
    t = max(0.0, float(t))
    return f"{int(t) // 60}:{int(t) % 60:02d}"


def pick_source(episode: str, dirs: dict, src: str | None) -> Path:
    if src and src not in ("draft", "proxy"):
        p = Path(src)
        return p if p.is_absolute() else C.ROOT / p
    if src in (None, "draft"):
        d = dirs["draft"] if "draft" in dirs else dirs["base"] / "draft"
        cand = sorted(Path(d).glob("*_draft_480p.mp4"))
        if cand:
            return cand[0]
    prox = sorted((dirs["base"] / "proxy").glob("*_480p.mp4"))
    if prox:
        return prox[0]
    raise SystemExit(f"{TAG} не нашёл ни черновика, ни прокси — сделай прокси (make_proxies.py)")


def extract(src: Path, out_dir: Path, times: list[float], width: int) -> list[tuple[float, Path]]:
    """Кадры по списку времён → jpg (по одному быстрому seek на кадр)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    got: list[tuple[float, Path]] = []
    for i, t in enumerate(times, start=1):
        dst = out_dir / f"f_{i:04d}.jpg"
        cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(src),
               "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", str(dst)]
        subprocess.run(cmd, capture_output=True)
        if dst.exists():
            got.append((t, dst))
        else:
            C.log(f"{TAG} ⚠️ кадр на {mmss(t)} не извлёкся")
    return got


def make_sheets(got: list[tuple[float, Path]], out_dir: Path, tile: int, width: int) -> list[Path]:
    from PIL import Image, ImageDraw, ImageFont
    font_path = "C:/Windows/Fonts/arialbd.ttf"
    try:
        font = ImageFont.truetype(font_path, max(14, width // 22))
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    per = tile * tile
    sheets: list[Path] = []
    for si in range(0, len(got), per):
        chunk = got[si:si + per]
        thumbs = []
        for t, p in chunk:
            im = Image.open(p).convert("RGB")
            if im.width != width:
                h = int(im.height * width / im.width)
                im = im.resize((width, h), Image.LANCZOS)
            thumbs.append((t, im))
        cell_w = width
        cell_h = max(im.height for _, im in thumbs) + 28
        cols = min(tile, len(thumbs))
        rows = (len(thumbs) + tile - 1) // tile
        sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (16, 16, 16))
        dr = ImageDraw.Draw(sheet)
        for k, (t, im) in enumerate(thumbs):
            r, c = divmod(k, tile)
            x, y = c * cell_w, r * cell_h
            sheet.paste(im, (x, y))
            dr.rectangle([x, y + im.height, x + cell_w, y + cell_h], fill=(16, 16, 16))
            dr.text((x + 6, y + im.height + 4), f"{mmss(t)}  ({t:.1f}s)", font=font, fill=(255, 220, 60))
        path = out_dir / f"sheet_{si // per + 1:02d}.jpg"
        sheet.save(path, quality=86)
        sheets.append(path)
    return sheets


def parse_times(spec: str) -> list[float]:
    out: list[float] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        out.append(float(part))
    return out


def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    src_arg = None
    step = 20.0
    rng: tuple[float, float] | None = None
    tile = 4
    width = 480
    times_arg = None
    out_arg = None
    i = 1
    while i < len(args):
        a = args[i]
        if a in ("--src", "--step", "--range", "--tile", "--width", "--times", "--out") and i + 1 < len(args):
            v = args[i + 1]
            if a == "--src":
                src_arg = v
            elif a == "--step":
                step = float(v)
            elif a == "--range":
                lo, hi = v.split("-", 1)
                rng = (float(lo), float(hi))
            elif a == "--tile":
                tile = int(v)
            elif a == "--width":
                width = int(v)
            elif a == "--times":
                times_arg = v
            elif a == "--out":
                out_arg = v
            i += 2
            continue
        i += 1
    cfg = C.load_config()          # noqa: F841  (конфиг читаем, чтобы падать одинаково с остальными шагами)
    dirs = C.episode_dirs(episode)
    src = pick_source(episode, dirs, src_arg)
    meta = C.ffprobe(src)
    dur = float(meta.get("duration") or 0.0)
    out_dir = Path(out_arg) if out_arg else dirs["base"] / "review"
    if out_arg and not out_dir.is_absolute():
        out_dir = C.ROOT / out_dir
    if times_arg:
        times = parse_times(times_arg)
    else:
        lo, hi = rng if rng else (0.0, max(0.0, dur - 1.0))
        times = []
        t = lo
        while t <= hi + 1e-6:
            times.append(round(t, 2))
            t += step
    C.log(f"{TAG} источник: {C.rel(src)} ({dur:.1f} с), кадров {len(times)}, шаг {step:g} с, "
          f"сетка {tile}×{tile}, ширина {width}px")
    got = extract(src, out_dir / "frames", times, width)
    sheets = make_sheets(got, out_dir, tile, width)
    C.log(f"{TAG} листов: {len(sheets)} → {C.rel(out_dir)}")
    per = tile * tile
    lines = [f"# review — {episode}", "",
             f"источник: `{C.rel(src)}` ({dur:.1f} с), шаг {step:g} с, сетка {tile}×{tile}", ""]
    for si, sh in enumerate(sheets):
        chunk = got[si * per:(si + 1) * per]
        ts = ", ".join(f"{mmss(t)}" for t, _ in chunk)
        lines.append(f"- `{sh.name}` — {ts}")
        C.log(f"{TAG} {sh.name}: {ts}")
    (out_dir / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
