#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Общие утилиты пайплайна видео-монтажа «ВоВсеСтороны». Только stdlib (+numpy опционально).

Используется всеми скриптами skills/video-edit/scripts/*, чтобы пути, конфиг, ffprobe,
запись артефактов и rational-time для FCPXML были одинаковыми.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = Path(__file__).resolve().parents[3]
CONFIG_PATH = ROOT / "tooling" / "pipeline.config.json"

# Дефолты дублируют tooling/pipeline.config.json: если конфиг удалён/битый — пайплайн работает.
DEFAULTS = {
    "version": 1,
    "mode": "vlog_keep_air",
    "language": "ru",
    "modes": {
        "vlog_keep_air": {
            "min_pause_keep_s": 0.8, "buffer_ms": 300, "min_removal_s": 0.4,
            "min_keep_segment_s": 0.6, "snap_window_ms": 10, "snap_search_ms": 300,
            "snap_tolerance_ms": 45, "max_removed_ratio": 0.35, "warn_removed_ratio": 0.25,
            "max_cuts_per_min": 10, "fade_ms": 4, "lufs_target": -14.0,
        },
    },
    "prep": {
        "window_ms": 10, "sample_rate": 16000, "fill_gap_s": 0.12, "min_blip_s": 0.08,
        "min_quiet_run_s": 0.06, "keep_wav": True, "loudness": True,
    },
    "transcribe": {
        "backend": "vibe", "vibe_exe": "", "vibe_model": "", "gpu_device": 0, "threads": 0,
        "beam_size": 5, "temperature": 0.0, "prompt": "", "vad_model": "", "drop_unsupported": True,
        "support_margin_s": 0.35, "min_speech_overlap_s": 0.02, "min_speech_overlap_ratio": 0.25,
        "min_speech_s": 0.6, "max_char_rate": 25.0,
        "collapse_repeat_run": 8, "faster_whisper_model": "large-v3",
        "faster_whisper_compute_type": "int8_float16",
    },
    "digest": {
        "max_chars": 24000, "max_row_chars": 160, "phrase_gap_s": 0.35,
        "max_words_per_row": 12, "min_gap_row_s": 1.0, "broll_min_s": 1.5,
        "broll_ambient_over_room_db": 3.0, "broll_chunk_s": 20.0,
    },
    "llm": {
        "provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat",
        "max_tokens": 4096, "temperature": 0.0, "timeout_s": 240, "api_key_env": "DEEPSEEK_API_KEY",
    },
    "fcpxml": {
        "version": "1.9", "tc_format": "NDF", "audio_layout": "stereo", "audio_rate": "48k",
        "emit_srt": True, "srt_max_chars": 42, "srt_max_lines": 2, "srt_max_dur_s": 7.0,
        "srt_min_dur_s": 1.0, "srt_gap_split_s": 0.8,
    },
    # FX-слой «как в лайфстайл-влогах»: пуш-ин на b-roll + музыка с дакингом + SFX.
    "fx": {
        "enabled": True,
        "video": {
            "broll_zoom": {"enabled": True, "scale": 1.06, "min_overlap": 0.6, "min_seg_s": 1.0},
        },
        "audio": {
            "sample_rate": 48000,
            "music": {
                "enabled": True,
                "track": "media/music/carefree-sunbeams-dope-cat-main-version-46823-02-30.mp3",
                "gain_db": -18.0, "fade_in_s": 1.5, "fade_out_s": 2.5, "loop_xfade_s": 0.6,
                "duck": {"enabled": True, "depth_db": 7.0, "attack_s": 0.15, "release_s": 0.45},
            },
            "sfx": {
                "enabled": True, "whoosh_ms": 450, "pop_ms": 170, "ding_ms": 900,
                "whoosh_gain_db": -18.0, "pop_gain_db": -12.0, "ding_gain_db": -16.0,
                "whoosh_lead_s": 0.20, "min_gap_s": 1.5, "max_whooshes": 12,
                "at_start": True, "at_clip_changes": True,
            },
        },
    },
}


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | Path | None = None) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    p = Path(path) if path else CONFIG_PATH
    if p.exists():
        try:
            cfg = deep_merge(cfg, json.loads(p.read_text(encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(f"[config] не удалось прочитать {p}: {exc}")
    return cfg


def mode_params(cfg: dict, mode: str | None = None) -> dict:
    m = mode or cfg.get("mode") or "vlog_keep_air"
    params = dict(cfg["modes"].get("vlog_keep_air", {}))
    params.update(cfg["modes"].get(m, {}))
    params["mode"] = m
    return params

def setup_stdout() -> None:
    """UTF-8 в консоли Windows, чтобы русский текст не ломался."""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def log(msg: str = "", prefix: str = "") -> None:
    print(f"{prefix}{msg}", flush=True)


def rel(path: str | Path) -> str:
    p = Path(path)
    try:
        return str(p.resolve().relative_to(ROOT)).replace("\\", "/")
    except Exception:
        return str(p).replace("\\", "/")


def episode_dirs(episode: str) -> dict:
    base = ROOT / "episodes" / episode
    return {
        "base": base,
        "transcript": base / "transcript",
        "words": base / "transcript" / "words",
        "audio": base / "transcript" / "audio",
        "slices": base / "transcript" / "slices",
        "plan": base / "plan",
        "export": base / "export",
    }


def ensure_episode_dirs(episode: str) -> dict:
    d = episode_dirs(episode)
    for p in d.values():
        p.mkdir(parents=True, exist_ok=True)
    return d


def read_json(path: str | Path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_text(path: str | Path, text: str, backup: bool = True) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if backup and p.exists():
        try:
            shutil.copy2(p, p.with_suffix(p.suffix + ".bak"))
        except Exception:
            pass
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)
    return p


def write_json(path: str | Path, obj, backup: bool = True, indent: int = 1) -> Path:
    return write_text(path, json.dumps(obj, ensure_ascii=False, indent=indent) + "\n", backup=backup)


def read_gz_json(path: str | Path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    try:
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def write_gz_json(path: str | Path, obj) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as fh:
        json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, p)
    return p

def run(cmd, *, check: bool = True, timeout: float | None = None, cwd=None, env: dict | None = None):
    """Запуск внешней команды с UTF-8 и PYTHONUTF8=1."""
    e = os.environ.copy()
    e.setdefault("PYTHONUTF8", "1")
    if env:
        e.update({k: str(v) for k, v in env.items()})
    cp = subprocess.run(
        [str(c) for c in cmd],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, cwd=str(cwd) if cwd else None, env=e,
    )
    if check and cp.returncode != 0:
        tail = (cp.stderr or cp.stdout or "")[-1500:]
        raise RuntimeError(f"команда упала ({cp.returncode}): {' '.join(str(c) for c in cmd[:4])} ...\n{tail}")
    return cp


def which(name: str) -> str | None:
    return shutil.which(name)


def parse_fraction(s: str | None, default: Fraction | None = None) -> Fraction | None:
    if not s:
        return default
    try:
        if "/" in str(s):
            n, d = str(s).split("/", 1)
            d_i = int(d)
            if d_i == 0:
                return default
            return Fraction(int(n), d_i)
        return Fraction(str(s)).limit_denominator(1000000)
    except Exception:
        return default


def ffprobe(path: str | Path) -> dict:
    """Метаданные файла: длительность, fps (дробью), VFR-флаг, размеры, аудио."""
    p = Path(path)
    cp = run([
        "ffprobe", "-v", "error",
        "-show_entries",
        "format=duration,size,bit_rate:stream=index,codec_type,codec_name,width,height,"
        "r_frame_rate,avg_frame_rate,sample_rate,channels,pix_fmt",
        "-of", "json", p,
    ])
    d = json.loads(cp.stdout)
    streams = d.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fps = parse_fraction(v.get("r_frame_rate"), Fraction(30)) if v else Fraction(30)
    avg = parse_fraction(v.get("avg_frame_rate"), fps) if v else fps
    vfr = bool(v) and abs(float(fps) - float(avg)) > 0.005
    return {
        "duration": round(float(d["format"]["duration"]), 3),
        "size": int(d["format"].get("size") or p.stat().st_size),
        "bit_rate": int(d["format"].get("bit_rate") or 0),
        "has_video": v is not None,
        "has_audio": a is not None,
        "width": int(v["width"]) if v else None,
        "height": int(v["height"]) if v else None,
        "fps": fps,
        "fps_frac": f"{fps.numerator}/{fps.denominator}",
        "fps_float": round(float(fps), 3),
        "avg_fps_float": round(float(avg), 3),
        "vfr": vfr,
        "sample_rate": int(a["sample_rate"]) if a and a.get("sample_rate") else None,
        "channels": int(a["channels"]) if a and a.get("channels") else None,
        "vcodec": v.get("codec_name") if v else None,
        "acodec": a.get("codec_name") if a else None,
    }


def image_size(path: str | Path) -> tuple[int, int]:
    """Ширина/высота картинки (PNG/JPEG) через ffprobe — без duration (у PNG её нет)."""
    cp = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
              "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(path)])
    line = (cp.stdout or "").strip().splitlines()[0] if (cp.stdout or "").strip() else "1920x1080"
    w, h = (line.split("x") + ["1080"])[:2]
    return int(w), int(h)


def sha256_file(path: str | Path, chunk: int = 4 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def rational_time(frames: int, frame_dur: Fraction) -> str:
    """FCPXML-время: '1001/30000s' или '15s'."""
    v = frame_dur * int(frames)
    if v.denominator == 1:
        return f"{v.numerator}s"
    return f"{v.numerator}/{v.denominator}s"


def frame_duration_of(fps_frac: str | Fraction | float) -> Fraction:
    f = fps_frac if isinstance(fps_frac, Fraction) else parse_fraction(str(fps_frac), Fraction(30))
    return Fraction(1, 1) / f


def hms(sec: float) -> str:
    sec = max(0.0, float(sec))
    m, s = divmod(sec, 60.0)
    h, m = divmod(int(m), 60)
    if h:
        return f"{h}:{m:02d}:{s:05.2f}"
    return f"{int(m)}:{s:05.2f}"


def srt_time(sec: float) -> str:
    sec = max(0.0, float(sec))
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

def read_brief(episode: str) -> dict:
    """Читает episodes/<id>/brief.md: простой YAML-подобный front matter + тело."""
    p = ROOT / "episodes" / episode / "brief.md"
    meta: dict = {"_path": str(p), "_exists": p.exists(), "_body": ""}
    if not p.exists():
        return meta
    lines = p.read_text(encoding="utf-8").splitlines()
    if lines and lines[0].strip() == "---":
        end = -1
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                end = i
                break
        if end > 0:
            key = None
            for ln in lines[1:end]:
                if not ln.strip() or ln.lstrip().startswith("#"):
                    continue
                if ln.lstrip().startswith("- ") and key:
                    if isinstance(meta.get(key), list):
                        meta[key].append(ln.lstrip()[2:].strip().strip('"').strip("'"))
                    continue
                m = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", ln)
                if not m:
                    continue
                key, val = m.group(1), m.group(2).strip()
                if val.startswith("[") and val.endswith("]"):
                    meta[key] = [x.strip().strip('"').strip("'") for x in val[1:-1].split(",") if x.strip()]
                elif val == "" or val == "|":
                    meta[key] = []
                else:
                    meta[key] = val.strip('"').strip("'")
            meta["_body"] = "\n".join(lines[end + 1:]).strip()
            return meta
    meta["_body"] = "\n".join(lines).strip()
    return meta


def clip_key(path: str | Path, used: set | None = None) -> str:
    """Безопасный уникальный ключ клипа (используется в именах артефактов)."""
    used = used if used is not None else set()
    stem = re.sub(r"[^0-9A-Za-z_-]+", "_", Path(path).stem).strip("_") or "clip"
    key, i = stem, 2
    while key in used:
        key = f"{stem}_{i}"
        i += 1
    used.add(key)
    return key


def resolve_sources(episode: str, cfg: dict | None = None, explicit: list[str] | None = None) -> list[dict]:
    """Источники выпуска: --source > brief.md sources > episodes/<id>/sources.json.

    Возвращает список {key, name, path(Path), rel, abs}.
    Папки media/ не сканируются автоматически: только явные пути из brief.md.
    """
    raw: list[str] = []
    if explicit:
        raw = list(explicit)
    if not raw:
        brief = read_brief(episode)
        if isinstance(brief.get("sources"), list) and brief["sources"]:
            raw = list(brief["sources"])
        else:
            sj = read_json(ROOT / "episodes" / episode / "sources.json")
            if isinstance(sj, list):
                raw = [str(x) for x in sj]
            elif isinstance(sj, dict) and sj.get("sources"):
                raw = [str(x) for x in sj["sources"]]
    if not raw:
        raise SystemExit(
            f"[sources] для episodes/{episode} не заданы источники.\n"
            f"  Добавь front matter со списком sources: в episodes/{episode}/brief.md\n"
            f"  или передай --source <путь> (можно несколько раз)."
        )
    used: set = set()
    out = []
    for s in raw:
        p = Path(s)
        if not p.is_absolute():
            p = ROOT / p
        p = p.resolve()
        if not p.exists():
            raise SystemExit(f"[sources] файл не найден: {p}")
        out.append({"key": clip_key(p, used), "name": p.name, "path": p, "rel": rel(p), "abs": str(p).replace("\\", "/")})
    return out


def find_vibe(cfg: dict | None = None) -> Path | None:
    """Ищет vibe-server.exe: конфиг → PATH → %LOCALAPPDATA%\\vibe."""
    cfg = cfg or {}
    cands: list[Path] = []
    c = (cfg.get("transcribe") or {}).get("vibe_exe")
    if c:
        cands.append(Path(c))
    for name in ("vibe-server.exe", "vibe-server"):
        w = shutil.which(name)
        if w:
            cands.append(Path(w))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        cands += [Path(local) / "vibe" / "vibe-server.exe", Path(local) / "Programs" / "vibe" / "vibe-server.exe"]
    for p in cands:
        try:
            if p and p.exists():
                return p
        except OSError:
            continue
    return None


def find_vibe_model(cfg: dict | None = None) -> Path | None:
    """Ищет ggml-модель Whisper: конфиг → tooling/models → кэш Vibe (с предпочтением turbo/large-v3)."""
    cfg = cfg or {}
    t = cfg.get("transcribe") or {}
    if t.get("vibe_model"):
        p = Path(t["vibe_model"])
        if not p.is_absolute():
            p = ROOT / p
        if p.exists():
            return p
    dirs: list[Path] = [ROOT / "tooling" / "models"]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        dirs.insert(0, Path(local) / "github.com.thewh1teagle.vibe")
        dirs.append(Path(local) / "com.github.thewh1teagle.vibe")
    found: list[Path] = []
    for d in dirs:
        try:
            if not d.exists():
                continue
            for f in d.glob("ggml-*.bin"):
                if f.stat().st_size > 100 * 1024 * 1024:
                    found.append(f)
        except OSError:
            continue
    if not found:
        return None

    def score(p: Path) -> tuple:
        n = p.name.lower()
        s = 0
        if "turbo" in n:
            s += 4
        if "large-v3" in n:
            s += 2
        elif "large" in n:
            s += 1
        return (s, p.stat().st_size)

    found.sort(key=score, reverse=True)
    return found[0]


def tools_dir() -> Path:
    d = ROOT / "tooling"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_vad_model(cfg: dict | None = None) -> Path | None:
    """VAD-модель для whisper.cpp (silero ggml). Ищет конфиг → tooling/models."""
    cfg = cfg or {}
    t = cfg.get("transcribe") or {}
    cands: list[Path] = []
    if t.get("vad_model"):
        p = Path(t["vad_model"])
        cands.append(p if p.is_absolute() else ROOT / p)
    models = ROOT / "tooling" / "models"
    if models.exists():
        cands += sorted(models.glob("*vad*.bin"))
    for p in cands:
        try:
            if p.exists() and p.stat().st_size > 100_000:
                return p
        except OSError:
            continue
    return None




