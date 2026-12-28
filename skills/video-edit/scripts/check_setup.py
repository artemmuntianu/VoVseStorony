#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проверка окружения пайплайна: python, ffmpeg, Vibe CLI + модель Whisper, GPU, диск.

    python skills/video-edit/scripts/check_setup.py [--json]

Строки формата [ok]/[missing]/[warn]/[choose] <компонент>: <детали>.
Код возврата 0 — всё обязательное на месте, 1 — чего-то не хватает.
"""
from __future__ import annotations

import json
import platform
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

REQUIRED_OK = True


def line(status: str, name: str, detail: str, rows: list, quiet: bool = False) -> None:
    rows.append({"status": status, "name": name, "detail": detail})
    if not quiet:
        C.log(f"[{status}] {name}: {detail}")


def main() -> int:
    C.setup_stdout()
    quiet = "--json" in sys.argv
    rows: list = []
    cfg = C.load_config()
    ok_all = True

    # --- Python ---
    pyv = platform.python_version()
    if sys.version_info < (3, 10):
        ok_all = False
        line("missing", "Python", f"{pyv}; нужен 3.10+", rows, quiet)
    else:
        line("ok", "Python", f"{pyv} ({sys.executable})", rows, quiet)

    # --- ffmpeg / ffprobe ---
    ff = shutil.which("ffmpeg")
    fp = shutil.which("ffprobe")
    if not ff or not fp:
        ok_all = False
        line("missing", "ffmpeg", "winget install ffmpeg (нужны ffmpeg и ffprobe в PATH)", rows, quiet)
    else:
        cp = C.run(["ffmpeg", "-hide_banner", "-version"], check=False)
        ver = (cp.stdout or "").splitlines()[0].replace("ffmpeg version ", "").strip() if cp.stdout else "?"
        caps = []
        enc = C.run(["ffmpeg", "-hide_banner", "-encoders"], check=False).stdout or ""
        flt = C.run(["ffmpeg", "-hide_banner", "-filters"], check=False).stdout or ""
        for name, hay in (("libx264", enc), ("aac", enc)):
            if name in hay:
                caps.append(name)
        if "aevalsrc" in flt or "sine" in flt:
            caps.append("lavfi")
        if "ebur128" in flt:
            caps.append("ebur128")
        line("ok", "ffmpeg", f"{ver[:50]} [{', '.join(caps) or 'без проверенных возможностей'}]", rows, quiet)

    # --- Vibe CLI (ASR) ---
    vibe = C.find_vibe(cfg)
    vibe_version = None
    if not vibe:
        ok_all = False
        line("missing", "Vibe CLI", "не найден vibe-server.exe (ожидается %LOCALAPPDATA%\\vibe\\vibe-server.exe); установить Vibe 3.x", rows, quiet)
    else:
        cp = C.run([vibe, "--version"], check=False)
        vibe_version = (cp.stdout or cp.stderr or "").strip().splitlines()[0] if cp.stdout or cp.stderr else "?"
        gpu = ""
        dv = C.run([vibe, "devices"], check=False)
        try:
            devs = json.loads(dv.stdout or "[]")
            gpus = [d for d in devs if d.get("type") == "gpu"]
            if gpus:
                gpu = f", GPU {gpus[0].get('name')} ({gpus[0].get('description')})"
            elif devs:
                gpu = f", GPU нет (только {devs[0].get('description')})"
        except Exception:
            pass
        line("ok", "Vibe CLI", f"{vibe_version} ({vibe}){gpu}", rows, quiet)

    # --- ggml-модель Whisper ---
    model = C.find_vibe_model(cfg)
    if not model:
        ok_all = False
        line("missing", "ASR модель", "нужен ggml-*.bin (например ggml-large-v3-turbo.bin) в кэше Vibe или tooling/models/", rows, quiet)
    else:
        gb = model.stat().st_size / (1024 ** 3)
        line("ok", "ASR модель", f"{model.name} ({gb:.2f} GB, {model.parent})", rows, quiet)

    # --- опциональное ---
    try:
        import numpy  # noqa: F401
        line("ok", "numpy", "ускорение RMS-слайсов", rows, quiet)
    except Exception:
        line("warn", "numpy", "нет — prep_audio будет медленнее (чистый Python)", rows, quiet)

    try:
        import PIL  # noqa: F401
        line("ok", "Pillow", "опционально (превью/контактки)", rows, quiet)
    except Exception:
        line("warn", "Pillow", "нет — не критично", rows, quiet)

    try:
        import faster_whisper  # noqa: F401
        line("ok", "faster-whisper", "бэкенд B доступен", rows, quiet)
    except Exception:
        line("choose", "faster-whisper", "не установлен (бэкенд B, опционально; основной бэкенд — Vibe)", rows, quiet)

    # --- диск и ключи ---
    try:
        du = shutil.disk_usage(C.ROOT)
        free_gb = du.free / (1024 ** 3)
        line("ok" if free_gb > 5 else "warn", "Диск", f"{C.ROOT.drive or C.ROOT} свободно {free_gb:.1f} GB", rows, quiet)
    except Exception as exc:  # noqa: BLE001
        line("warn", "Диск", f"не удалось проверить: {exc}", rows, quiet)

    key_env = (cfg.get("llm") or {}).get("api_key_env", "DEEPSEEK_API_KEY")
    if C.os.environ.get(key_env):
        line("ok", "DeepSeek API", f"{key_env} задан (шаг plan доступен)", rows, quiet)
    else:
        line("choose", "DeepSeek API", f"{key_env} не задан — шаг plan будет писать prompt.txt для ручного запуска", rows, quiet)

    if quiet:
        C.log(json.dumps({"ok": ok_all, "rows": rows, "vibe": str(vibe) if vibe else None,
                          "model": str(model) if model else None}, ensure_ascii=False, indent=1))
    else:
        C.log("")
        C.log("Готово. Запуск выпуска: python skills/video-edit/scripts/run_pipeline.py <episode_id>" if ok_all
              else "Не хватает обязательного — установи/поправь и запусти ещё раз.")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
