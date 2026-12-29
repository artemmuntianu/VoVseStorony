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


def render_card(card: dict, cards_dir: Path, ccfg: dict, log=None) -> Path:
    """Карточка-оверлей: PNG RGBA (фон прозрачный) с полупрозрачной панелью внизу кадра.

    Раньше карточка была полноэкранным стоп-кадром (закрывала видео на 2.5–3.5 с). Теперь это
    плашка ПОВЕРХ идущего кадра: видео не прерывается, панель тёмная (alpha 0.8), текст читается
    на любом фоне. Плюс `<id>_alpha.mov` (ProRes 4444 с альфой) — для Resolve (PNG он не берёт).
    """
    log = log or C.log
    W, H = int(ccfg["width"]), int(ccfg["height"])
    cid = str(card.get("id") or "card")
    style = str(card.get("style") or "fact").lower()
    title = str(card.get("title") or "").strip()
    source = str(card.get("source") or "").strip()
    footer = str(ccfg.get("footer") or "").strip()

    pan = dict(ccfg.get("panel") or {})
    mx, my = int(pan.get("margin_x", 96)), int(pan.get("margin_y", 96))
    pad_x, pad_top, pad_bot = (int(pan.get("pad_x", 56)), int(pan.get("pad_top", 40)),
                               int(pan.get("pad_bottom", 34)))
    pw = int(pan.get("width", 1180))
    alpha = float(pan.get("alpha", 0.80))
    bar = int(pan.get("accent_w", 10))
    title_fs = int(pan.get("title_fs_place", 76) if style == "place" else pan.get("title_fs", 58))
    media_fs = int(pan.get("source_fs", 22))
    text_w = pw - pad_x * 2 - bar

    # кегль текста и переносы: блок не больше 4 строк и влезает по ширине панели
    body_fs, lines = 38, [""]
    for fs in ((36, 34, 32, 28) if style == "place" else (38, 36, 34, 30, 26)):
        cand = wrap_text(card.get("text") or "", max(12, int(text_w / (fs * 0.54))))
        body_fs, lines = fs, cand
        if len(cand) <= 4 and max((len(x) for x in cand), default=0) * fs * 0.54 <= text_w:
            break
    line_h = int(body_fs * 1.36)
    title_h = int(title_fs * 1.30) if title else 0
    media_h = int(media_fs * 1.9) if (source or footer) else 0
    ph = (pad_top + title_h + (12 if title else 0) + line_h * len(lines)
          + (16 if media_h else 0) + media_h + pad_bot)
    px, py = mx, max(0, H - my - ph)
    tx = px + bar + pad_x

    tmp = cards_dir / "_text"
    tmp.mkdir(parents=True, exist_ok=True)
    _write_text(tmp / f"{cid}_body.txt", "\n".join(lines))
    # панель — отдельный НЕПРОЗРАЧНЫЙ слой (bg + акцентная полоса), альфа задаётся
    # colorchannelmixer: drawbox альфа-канал не пишет (проверено: rgba-пиксель → a=0)
    pan_chain = (f"[1:v]drawbox=x=0:y=0:w={bar}:h={ph}:color={ccfg['accent']}:t=fill,"
                 f"format=rgba,colorchannelmixer=aa={alpha:.2f}[pan]")
    parts: list[str] = []
    fb = _fg(_font(str(ccfg.get("font_bold")), FALLBACK_FONTS_BOLD))
    fr = _fg(_font(str(ccfg.get("font")), FALLBACK_FONTS_REG))
    y = py + pad_top
    if title:
        _write_text(tmp / f"{cid}_title.txt", title)
        parts.append(
            f"drawtext=fontfile='{fb}':textfile=_text/{cid}_title.txt:fontsize={title_fs}:"
            f"fontcolor={ccfg['title_color']}:x={tx}:y={y}")
        y += title_h
        parts.append(f"drawbox=x={tx}:y={y - 4}:w={min(132, text_w)}:h=4:"
                     f"color={ccfg['accent']}:t=fill")
        y += 12
    parts.append(
        f"drawtext=fontfile='{fr}':textfile=_text/{cid}_body.txt:fontsize={body_fs}:"
        f"fontcolor={ccfg['body_color']}:x={tx}:y={y}:line_spacing={int(body_fs * 0.30)}")
    y_media = py + ph - pad_bot - media_fs
    if source:
        _write_text(tmp / f"{cid}_src.txt", f"источник: {source}")
        parts.append(
            f"drawtext=fontfile='{fr}':textfile=_text/{cid}_src.txt:fontsize={media_fs}:"
            f"fontcolor={ccfg['muted']}:x={tx}:y={y_media}")
    if footer:
        _write_text(tmp / f"{cid}_footer.txt", footer)
        parts.append(
            f"drawtext=fontfile='{fb}':textfile=_text/{cid}_footer.txt:fontsize={media_fs}:"
            f"fontcolor={ccfg['muted']}:x={px + pw - pad_x}-tw:y={y_media}")

    out = cards_dir / f"{cid}.png"
    graph = ";".join([
        pan_chain,
        f"[0:v][pan]overlay=x={px}:y={py}[base]",
        "[base]" + ",".join(parts) + "[out]",
    ])
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-f", "lavfi", "-i", f"color=c=black@0.0:s={W}x{H},format=rgba",
           "-f", "lavfi", "-i", f"color=c={ccfg['bg']}:s={pw}x{ph}",
           "-filter_complex", graph, "-map", "[out]",
           "-frames:v", "1", "-update", "1", "-pix_fmt", "rgba", out.name]
    t0 = time.time()
    cp = subprocess.run(cmd, cwd=str(cards_dir), capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    if cp.returncode != 0 or not out.exists():
        log(f"[cards] ⚠️ {cid}: ffmpeg упал ({cp.returncode}): {(cp.stderr or '').strip()[:300]}")
    else:
        log(f"[cards] {cid}: {out.name} ({out.stat().st_size // 1024} КБ, "
            f"{time.time() - t0:.1f} с, строк {len(lines)}, панель {pw}x{ph})")
    # alpha-видео для Resolve: PNG скриптовый ImportMedia не берёт, а оверлей на V2 должен
    # иметь альфу → ProRes 4444 с альфой (длительность = duration_s + запас)
    if out.exists():
        dur = float(card.get("duration_s") or 3.0)
        mov = cards_dir / f"{cid}_alpha.mov"
        cmd2 = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                "-loop", "1", "-t", f"{dur + 0.2:.3f}", "-i", out.name,
                "-r", "30000/1001", "-c:v", "prores_ks", "-profile:v", "4444",
                "-pix_fmt", "yuva444p10le", "-vendor", "apl0", "-an", mov.name]
        cp2 = subprocess.run(cmd2, cwd=str(cards_dir), capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
        if cp2.returncode != 0 or not mov.exists():
            log(f"[cards] ⚠️ {cid}: alpha-mov не собран ({cp2.returncode}): "
                f"{(cp2.stderr or '').strip()[:200]}")
        else:
            log(f"[cards] {cid}: {mov.name} ({mov.stat().st_size // 1024} КБ, {dur:.1f} с, с альфой)")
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
    t0 = time.time()
    done, missing = [], []
    for card in cards:
        cid = str(card.get("id"))
        out = cards_dir / f"{cid}.png"
        mov = cards_dir / f"{cid}_alpha.mov"
        if out.exists() and mov.exists() and not force and out.stat().st_size > 5000:
            done.append(cid)
            continue
        render_card(card, cards_dir, ccfg)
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
