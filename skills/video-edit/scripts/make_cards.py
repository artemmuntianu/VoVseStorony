#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Карточки с фактами (титры на весь кадр) → PNG 1920x1080 для таймлайна.

Берёт `fact_cards` из `plan/plan.resolved.json` (их пишет LLM-монтажёр по `episodes/<id>/facts.md`),
рисует каждую карточку ffmpeg/drawtext (шрифты Segoe UI, кириллица) и кладёт в
`episodes/<id>/cards/<id>.png`. Дальше `to_fcpxml.py` ставит их в таймлайн как стоп-кадры
(`kind: still`), а `render_draft.py` рендерит их в черновик.

Почему PNG, а не <title> в FCPXML: картинка одинаково работает и в Resolve, и в черновике
и не зависит от того, как Resolve разбирает генераторы/титры.

CLI:
  python skills/video-edit/scripts/make_cards.py <episode> [--force]

Артефакт: episodes/<id>/cards/<id>.png + cards/cards.json (отчёт).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

DEFAULTS = {
    "width": 1920, "height": 1080,
    "bg": "0x1b1714", "accent": "0xc98a5a", "title_color": "0xf5efe6",
    "body_color": "0xe8dccb", "muted": "0x9d8c79",
    "font_bold": "C:/Windows/Fonts/segoeuib.ttf", "font": "C:/Windows/Fonts/segoeui.ttf",
    "footer": "Во Все Стороны",
}
FALLBACK_FONTS_BOLD = ("C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/segoeuib.ttf")
FALLBACK_FONTS_REG = ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/segoeui.ttf")


def _font(primary: str, fallbacks: tuple) -> str:
    if primary and Path(primary).exists():
        return primary
    for f in fallbacks:
        if Path(f).exists():
            return f
    return primary


def _fg(path: str) -> str:
    """Путь для filtergraph (drawtext): прямые слэши + экранирование двоеточия диска."""
    return path.replace("\\", "/").replace(":", r"\:")


def wrap_text(text: str, width: int = 42) -> list[str]:
    """Переносы по словам с сохранением явных переводов строк из плана."""
    out: list[str] = []
    for raw in str(text or "").splitlines():
        words = raw.split()
        cur = ""
        for w in words:
            cand = f"{cur} {w}".strip()
            if len(cand) <= width or not cur:
                cur = cand
            else:
                out.append(cur)
                cur = w
        if cur:
            out.append(cur)
    return out or [""]


def _write_text(p: Path, text: str) -> None:
    """Пишем строго LF: при CRLF drawtext считает \\r\\n за два переноса (двойной интервал)."""
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def bg_frame(card: dict, cards_dir: Path, ccfg: dict, proxies: dict | None,
             log=None) -> Path | None:
    """Размытый кадр-фон для карточки: кадр из 480p-прокси клипа-анкора.

    Правило §0.7: картинку берём только с прокси (не с 4K-исходника). Нет прокси —
    возвращаем None, карточка рисуется на однотонном фоне (как раньше).
    `proxies` — {ключ клипа: путь к <key>_480p.mp4} (имя прокси — по proxy_key).
    """
    log = log or C.log
    if not proxies:
        return None
    clip = str(card.get("after_clip") or "")
    proxy = Path(proxies.get(clip) or "")
    if not clip or not str(proxy) or not proxy.exists():
        return None
    cid = str(card.get("id") or "card")
    W, H = int(ccfg["width"]), int(ccfg["height"])
    t = float(card.get("after_t_snapped") if card.get("after_t_snapped") is not None
              else card.get("after_t") or 0.0)
    out = cards_dir / "_text" / f"{cid}_bg.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    blur = int(ccfg.get("bg_blur", 18))
    bright = float(ccfg.get("bg_brightness", -0.22))
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
          f"boxblur={blur}:2,eq=brightness={bright}:saturation=0.85")
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-ss", f"{max(0.0, t):.3f}", "-i", str(proxy), "-frames:v", "1", "-update", "1",
           "-vf", vf, str(out)]
    cp = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if cp.returncode != 0 or not out.exists():
        log(f"[cards] ⚠️ {cid}: фон-кадр не сделан ({(cp.stderr or '').strip()[:160]})")
        return None
    return out


def render_card(card: dict, cards_dir: Path, ccfg: dict, log=None,
                proxies: dict | None = None) -> Path:
    log = log or C.log
    W, H = int(ccfg["width"]), int(ccfg["height"])
    cid = str(card.get("id") or "card")
    style = str(card.get("style") or "fact").lower()
    title = str(card.get("title") or "").strip()
    wrap_w = 30 if style == "place" else 46
    lines = wrap_text(card.get("text") or "", wrap_w)
    source = str(card.get("source") or "").strip()
    footer = str(ccfg.get("footer") or "").strip()
    bg_img = bg_frame(card, cards_dir, ccfg, proxies, log) if ccfg.get("bg_from_frame", True) else None

    # кегль подбираем так, чтобы блок текста влез над футером
    title_fs = 112 if style == "place" else 86
    title_h = int(title_fs * 1.45) if title else 0
    body_fs, line_h = (46, 64) if style == "place" else (60, 80)
    for fs in ((46, 42, 38) if style == "place" else (60, 54, 48, 42)):
        body_fs = fs
        line_h = int(body_fs * 1.34)
        if title_h + line_h * len(lines) <= H - 330:
            break
    block_h = title_h + line_h * len(lines)
    y0 = max(150, (H - block_h) // 2 - 20)

    tmp = cards_dir / "_text"
    tmp.mkdir(parents=True, exist_ok=True)
    _write_text(tmp / f"{cid}_body.txt", "\n".join(lines))
    if bg_img is not None:
        # фон-кадр уже затемнён и размыт — кладём полупрозрачную шторку под текст
        parts = [
            f"drawbox=x=0:y=0:w={W}:h={H}:color=black@{float(ccfg.get('scrim', 0.30)):.2f}:t=fill",
            f"drawbox=x=0:y=0:w=16:h={H}:color={ccfg['accent']}:t=fill",
            f"drawbox=x=140:y={y0 + block_h + 60}:w=160:h=6:color={ccfg['accent']}:t=fill",
        ]
    else:
        parts = [
            f"drawbox=x=0:y=0:w={W}:h={H}:color={ccfg['bg']}:t=fill",
            f"drawbox=x=0:y=0:w=16:h={H}:color={ccfg['accent']}:t=fill",
            f"drawbox=x=140:y={y0 + block_h + 60}:w=160:h=6:color={ccfg['accent']}:t=fill",
        ]
    fb = _fg(_font(str(ccfg.get("font_bold")), FALLBACK_FONTS_BOLD))
    fr = _fg(_font(str(ccfg.get("font")), FALLBACK_FONTS_REG))
    if title:
        _write_text(tmp / f"{cid}_title.txt", title)
        parts.append(
            f"drawtext=fontfile='{fb}':textfile=_text/{cid}_title.txt:fontsize={title_fs}:"
            f"fontcolor={ccfg['title_color']}:x=140:y={y0}")
    parts.append(
        f"drawtext=fontfile='{fr}':textfile=_text/{cid}_body.txt:fontsize={body_fs}:"
        f"fontcolor={ccfg['body_color']}:x=140:y={y0 + title_h}:line_spacing=10")
    if footer:
        _write_text(tmp / f"{cid}_footer.txt", footer)
        parts.append(
            f"drawtext=fontfile='{fb}':textfile=_text/{cid}_footer.txt:fontsize=30:"
            f"fontcolor={ccfg['muted']}:x=140:y={H - 96}")
    if source:
        _write_text(tmp / f"{cid}_src.txt", f"источник: {source}")
        parts.append(
            f"drawtext=fontfile='{fr}':textfile=_text/{cid}_src.txt:fontsize=26:"
            f"fontcolor={ccfg['muted']}:x=w-tw-140:y={H - 92}")

    out = cards_dir / f"{cid}.png"
    src_in = (["-i", f"_text/{bg_img.name}"] if bg_img is not None
              else ["-f", "lavfi", "-i", f"color=c={ccfg['bg']}:s={W}x{H}"])
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           *src_in, "-vf", ",".join(parts), "-frames:v", "1", "-update", "1", out.name]
    t0 = time.time()
    cp = subprocess.run(cmd, cwd=str(cards_dir), capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    if cp.returncode != 0 or not out.exists():
        log(f"[cards] ⚠️ {cid}: ffmpeg упал ({cp.returncode}): {(cp.stderr or '').strip()[:300]}")
    else:
        log(f"[cards] {cid}: {out.name} ({out.stat().st_size // 1024} КБ, "
            f"{time.time() - t0:.1f} с, строк {len(lines)})")
    # mp4-дубль: DaVinci Resolve не импортирует PNG скриптовым ImportMedia, а видео берёт
    # (тот же кадр, длительность = duration_s + запас)
    if out.exists():
        dur = float(card.get("duration_s") or 3.0)
        mp4 = cards_dir / f"{cid}.mp4"
        cmd2 = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                "-loop", "1", "-t", f"{dur + 0.2:.3f}", "-i", out.name,
                "-r", "30000/1001", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-pix_fmt", "yuv420p", "-an", mp4.name]
        cp2 = subprocess.run(cmd2, cwd=str(cards_dir), capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
        if cp2.returncode != 0 or not mp4.exists():
            log(f"[cards] ⚠️ {cid}: mp4 не собран ({cp2.returncode}): {(cp2.stderr or '').strip()[:200]}")
        else:
            log(f"[cards] {cid}: {mp4.name} ({mp4.stat().st_size // 1024} КБ, {dur:.1f} с)")
    return out


def main() -> int:
    C.setup_stdout()
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = argv[0]
    force = "--force" in argv
    cfg = C.load_config()
    dirs = C.episode_dirs(episode)
    res = C.read_json(dirs["plan"] / "plan.resolved.json", {}) or {}
    cards = res.get("fact_cards") or []
    cards_dir = Path(dirs["base"]) / "cards"
    if not cards:
        C.log("[cards] в плане нет fact_cards — пропуск")
        return 0
    cards_dir.mkdir(parents=True, exist_ok=True)
    ccfg = dict(DEFAULTS)
    ccfg.update(((cfg.get("fx") or {}).get("cards") or {}))
    proxy_dir = Path(dirs["base"]) / "proxy"
    proxies: dict[str, Path] = {}
    try:
        from make_proxies import proxy_key  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        proxy_key = None  # type: ignore[assignment]
    if proxy_key is not None:
        for s in (res.get("sources") or []):
            p = proxy_dir / f"{proxy_key(str(s.get('name') or ''))}_480p.mp4"
            if p.exists():
                proxies[str(s.get("key"))] = p
    t0 = time.time()
    done, missing = [], []
    for card in cards:
        cid = str(card.get("id"))
        out = cards_dir / f"{cid}.png"
        mp4 = cards_dir / f"{cid}.mp4"
        if out.exists() and mp4.exists() and not force and out.stat().st_size > 5000:
            done.append(cid)
            continue
        render_card(card, cards_dir, ccfg, proxies=proxies)
        if out.exists():
            done.append(cid)
        else:
            missing.append(cid)
    shutil.rmtree(cards_dir / "_text", ignore_errors=True)
    C.write_json(cards_dir / "cards.json", {
        "episode": episode, "generated_at": C.now_iso(), "count": len(cards),
        "rendered": done, "failed": missing,
        "size": [int(ccfg["width"]), int(ccfg["height"])],
        "elapsed_s": round(time.time() - t0, 1),
    })
    C.log(f"[cards] {len(done)}/{len(cards)} карточек → {C.rel(cards_dir)}"
          + (f" | ⚠️ не отрендерены: {missing}" if missing else ""))
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
