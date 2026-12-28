#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Анализ звука исходников: WAV 16 кГц mono + 10-мс RMS-слайсы + порог тишины + тихие окна.

Принцип (vargHQ analyze_take.py): НЕ доверять таймкодам Whisper, а измерять тишину по самому аудио.
10 мс — сетка, к которой потом снaпятся резы (validate_plan.py).

Артефакты episodes/<id>/transcript/:
  audio/<key>.16k.wav        — 16 кГц mono s16
  slices/<key>.db.json.gz    — dB каждого 10-мс окна (целые, dB*10)
  audio_index.json           — пороги, регионы речи, тихие окна, LUFS/true peak, sha256

CLI:
  python skills/video-edit/scripts/prep_audio.py <episode> [--clip KEY ...] [--recompute] [--no-wav]
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

# Минимальный разброс «комната→голос», ниже которого считаем, что речи в клипе нет (b-roll/эмбиент)
MIN_SPEECH_RANGE_DB = 12.0
# Версия алгоритма анализа: при изменении логики старые кэши пересчитываются
ALGO_VERSION = 2


# ----------------------------------------------------------------------------- аудио-анализ

def rms_db_slices(raw: bytes, sr: int, window_ms: int) -> list[float]:
    """RMS каждого окна window_ms в dBFS (моно s16le). numpy — быстро, иначе чистый Python."""
    n = int(sr * window_ms / 1000)
    if n <= 0:
        raise ValueError("window_ms слишком мало")
    try:
        import numpy as np
        x = np.frombuffer(raw, dtype="<i2")
        m = (len(x) // n) * n
        if m == 0:
            return []
        x = x[:m].astype("float32").reshape(-1, n)
        rms = np.sqrt((x * x).mean(axis=1)) / 32768.0
        db = 20.0 * np.log10(np.maximum(rms, 1e-12))
        db = np.maximum(db, -120.0)
        return [round(float(v), 1) for v in db]
    except ImportError:
        import array
        import math
        pcm = array.array("h")
        pcm.frombytes(raw[: len(raw) - len(raw) % 2])
        if sys.byteorder == "big":
            pcm.byteswap()
        out: list[float] = []
        for i in range(0, len(pcm) - n + 1, n):
            seg = pcm[i:i + n]
            r = math.sqrt(sum(s * s for s in seg) / n) / 32768.0
            out.append(round(20 * math.log10(r), 1) if r > 0 else -120.0)
        return out


def percentile(vals: list[float], p: float) -> float:
    if not vals:
        return -120.0
    s = sorted(vals)
    idx = min(len(s) - 1, int(len(s) * p))
    return s[idx]


def compute_threshold(db: list[float]) -> tuple[float, float, float]:
    """Порог тишины измеряется на этом же файле: между комнатой (p10) и голосом (p90).

    th = max(floor + 0.4*(voice-floor), voice-30) — как в vargHQ analyze_take.py.
    Если динамический диапазон меньше MIN_SPEECH_RANGE_DB, речи в клипе нет вообще
    (ровный шум/эмбиент — это b-roll): порог ставится выше всего сигнала, регионов речи не будет.
    """
    live = [d for d in db if d > -80.0]
    if not live:
        return -60.0, -90.0, -30.0
    floor = percentile(live, 0.10)
    voice = percentile(live, 0.90)
    if (voice - floor) < MIN_SPEECH_RANGE_DB:
        return round(min(voice + 6.0, 0.0), 2), round(floor, 2), round(voice, 2)
    th = max(floor + 0.4 * (voice - floor), voice - 30.0)
    return round(th, 2), round(floor, 2), round(voice, 2)


def speech_regions(db: list[float], th: float, win_s: float, fill_s: float = 0.12, blip_s: float = 0.08) -> list[list[float]]:
    """Окна >= th; склейка пауз < fill_s; выброс «блипов» < blip_s."""
    regs: list[list[float]] = []
    start = None
    for i, d in enumerate(db + [-120.0]):
        if d >= th and start is None:
            start = i
        elif d < th and start is not None:
            regs.append([start * win_s, i * win_s])
            start = None
    merged: list[list[float]] = []
    for r in regs:
        if merged and r[0] - merged[-1][1] < fill_s:
            merged[-1][1] = r[1]
        else:
            merged.append(r)
    return [[round(a, 3), round(b, 3)] for a, b in merged if (b - a) >= blip_s]


def quiet_runs(db: list[float], speech: list[list[float]], total: float, win_s: float, min_len: float = 0.06) -> list[dict]:
    """Дополнение к речи: тихие окна с min_db / mean_db / min_at (самый тихий 10-мс слайс)."""
    edges: list[float] = [0.0]
    for s, e in speech:
        edges += [float(s), float(e)]
    edges.append(float(total))
    runs: list[dict] = []
    for i in range(0, len(edges) - 1, 2):
        a, b = edges[i], edges[i + 1]
        if b - a < min_len:
            continue
        ia = max(0, int(round(a / win_s)))
        ib = min(len(db), int(round(b / win_s)))
        seg = db[ia:ib]
        if not seg:
            runs.append({"start": round(a, 3), "end": round(b, 3), "dur": round(b - a, 3),
                         "min_db": -120.0, "mean_db": -120.0, "min_at": round(a, 3)})
            continue
        mn = min(seg)
        mi = seg.index(mn)
        runs.append({
            "start": round(a, 3), "end": round(b, 3), "dur": round(b - a, 3),
            "min_db": round(float(mn), 1), "mean_db": round(sum(seg) / len(seg), 1),
            "min_at": round(a + mi * win_s, 3),
        })
    return runs


def measure_loudness(wav: Path) -> dict:
    """Интегральная громкость и true peak (ebur128) — для отчёта и будущего рендера -14 LUFS."""
    cp = C.run(["ffmpeg", "-hide_banner", "-nostats", "-i", wav,
                "-filter_complex", "ebur128=peak=true", "-f", "null", "-"], check=False)
    txt = cp.stderr or ""
    out = {"lufs_integrated": None, "true_peak_db": None, "lra": None}
    m = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", txt)
    if m:
        out["lufs_integrated"] = float(m[-1])
    m = re.findall(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", txt)
    if m:
        out["true_peak_db"] = float(m[-1])
    m = re.findall(r"LRA:\s*(-?\d+(?:\.\d+)?)\s*LU", txt)
    if m:
        out["lra"] = float(m[-1])
    return out

# ----------------------------------------------------------------------------- обработка клипа

def process_clip(src: dict, dirs: dict, cfg: dict, recompute: bool = False, keep_wav: bool = True) -> dict:
    import wave

    prep = cfg["prep"]
    win_ms = int(prep["window_ms"])
    win_s = win_ms / 1000.0
    sr = int(prep["sample_rate"])
    key = src["key"]

    wav = dirs["audio"] / f"{key}.16k.wav"
    slices_path = dirs["slices"] / f"{key}.db.json.gz"

    info = C.ffprobe(src["path"])
    duration = float(info["duration"])
    entry: dict = {
        "key": key, "name": src["name"], "path": src["rel"], "abs_path": src["abs"],
        "size": info["size"], "mtime": int(src["path"].stat().st_mtime),
        "duration": duration, "fps_frac": info["fps_frac"], "fps_float": info["fps_float"],
        "avg_fps_float": info["avg_fps_float"], "vfr": info["vfr"],
        "width": info["width"], "height": info["height"],
        "vcodec": info["vcodec"], "acodec": info["acodec"],
        "sample_rate": info["sample_rate"], "channels": info["channels"],
        "has_audio": bool(info["has_audio"]),
        "window_ms": win_ms, "analysis_sr": sr,
        "wav": C.rel(wav) if keep_wav else None,
        "slices": C.rel(slices_path),
        "analysed_at": C.now_iso(),
    }
    entry["sha256"] = C.sha256_file(src["path"])

    if not info["has_audio"]:
        entry.update({"threshold_db": -60.0, "room_db": -90.0, "voice_db": -30.0,
                      "speech": [], "quiet_runs": [{"start": 0.0, "end": round(duration, 3),
                                                    "dur": round(duration, 3), "min_db": -120.0,
                                                    "mean_db": -120.0, "min_at": 0.0}],
                      "loudness": {"lufs_integrated": None, "true_peak_db": None, "lra": None},
                      "note": "нет аудиодорожки"})
        C.write_gz_json(slices_path, {"window_ms": win_ms, "sr": sr, "db10": []})
        return entry

    # 1) WAV 16 кГц mono (в episodes/, исходник только читается)
    if recompute or not wav.exists() or wav.stat().st_size < 1024:
        C.run(["ffmpeg", "-v", "error", "-y", "-i", src["path"], "-vn",
               "-ac", "1", "-ar", str(sr), "-c:a", "pcm_s16le", wav])
    # 2) 10-мс RMS-слайсы
    blob = {} if (recompute or not slices_path.exists()) else (C.read_gz_json(slices_path, {}) or {})
    db = [v / 10.0 for v in blob.get("db10", [])]
    if not db:
        with wave.open(str(wav), "rb") as w:
            raw = w.readframes(w.getnframes())
        db = rms_db_slices(raw, sr, win_ms)
        C.write_gz_json(slices_path, {"window_ms": win_ms, "sr": sr,
                                      "db10": [int(round(v * 10)) for v in db]})

    # 3) порог, речь, тихие окна
    th, floor, voice = compute_threshold(db)
    speech = speech_regions(db, th, win_s, float(prep["fill_gap_s"]), float(prep["min_blip_s"]))
    qr = quiet_runs(db, speech, duration, win_s, float(prep["min_quiet_run_s"]))
    speech_total = round(sum(b - a for a, b in speech), 3)

    loud = {"lufs_integrated": None, "true_peak_db": None, "lra": None}
    if prep.get("loudness", True):
        try:
            loud = measure_loudness(wav)
        except Exception as exc:  # noqa: BLE001
            loud["error"] = str(exc)

    if not keep_wav:
        try:
            wav.unlink()
            entry["wav"] = None
        except OSError:
            pass

    entry.update({
        "algo": ALGO_VERSION,
        "speech_capable": (voice - floor) >= MIN_SPEECH_RANGE_DB,
        "threshold_db": th, "room_db": floor, "voice_db": voice,
        "speech": speech, "speech_total_s": speech_total,
        "quiet_runs": qr, "quiet_total_s": round(sum(r["dur"] for r in qr), 3),
        "loudness": loud, "slices_count": len(db),
    })
    return entry

def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    recompute = "--recompute" in args
    keep_wav = "--no-wav" not in args
    clips_filter: list[str] = []
    sources_arg: list[str] = []
    i = 1
    while i < len(args):
        if args[i] == "--clip" and i + 1 < len(args):
            clips_filter.append(args[i + 1]); i += 2; continue
        if args[i] == "--source" and i + 1 < len(args):
            sources_arg.append(args[i + 1]); i += 2; continue
        i += 1

    cfg = C.load_config()
    dirs = C.ensure_episode_dirs(episode)
    sources = C.resolve_sources(episode, cfg, explicit=sources_arg or None)
    index_path = dirs["transcript"] / "audio_index.json"
    index = C.read_json(index_path, {}) or {}
    clips: dict = index.get("clips", {})

    t0 = time.time()
    done = 0
    for src in sources:
        key = src["key"]
        if clips_filter and key not in clips_filter:
            continue
        old = clips.get(key)
        cached = False
        if old and not recompute:
            try:
                slices_ok = (C.ROOT / (old.get("slices") or "x")).exists()
                wav_ok = (not keep_wav) or (not old.get("wav")) or (C.ROOT / (old.get("wav") or "x")).exists()
                cached = (old.get("size") == src["path"].stat().st_size
                          and old.get("mtime") == int(src["path"].stat().st_mtime)
                          and old.get("algo") == ALGO_VERSION
                          and slices_ok and wav_ok)
            except OSError:
                cached = False
        if cached:
            C.log(f"  [cached] {key}: {old['duration']:.1f}s, th={old['threshold_db']} dB, "
                  f"речь {old.get('speech_total_s', 0):.1f}s, тихих окон {len(old.get('quiet_runs', []))}")
            done += 1
            continue
        t1 = time.time()
        entry = process_clip(src, dirs, cfg, recompute=recompute, keep_wav=keep_wav)
        clips[key] = entry
        C.log(f"  [ok] {key}: {entry['duration']:.1f}s {entry['width']}x{entry['height']} {entry['fps_frac']}fps | "
              f"room={entry['room_db']} voice={entry['voice_db']} th={entry['threshold_db']} dB | "
              f"речь {entry.get('speech_total_s', 0):.1f}s, тихих окон {len(entry['quiet_runs'])} | "
              f"LUFS={entry['loudness'].get('lufs_integrated')} TP={entry['loudness'].get('true_peak_db')} | "
              f"{time.time() - t1:.1f}s")
        done += 1

    order = [s["key"] for s in sources if s["key"] in clips]
    out = {
        "version": 1,
        "episode": episode,
        "generated_at": C.now_iso(),
        "window_ms": int(cfg["prep"]["window_ms"]),
        "sample_rate": int(cfg["prep"]["sample_rate"]),
        "order": order,
        "clips": clips,
    }
    C.write_json(index_path, out)
    total = sum(clips[k]["duration"] for k in order)
    C.log(f"[prep_audio] готово: {done} клип(ов), суммарно {total:.1f}s ({C.hms(total)}), "
          f"{time.time() - t0:.1f}s → {C.rel(index_path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


