#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FX-слой выпуска: музыкальная подложка (дакинг под речь) + SFX (whoosh/pop/ding).

Что делает (только stdlib + numpy; ffmpeg — для декодирования mp3 в PCM):
  export/sfx/whoosh.wav, pop.wav, ding.wav  — синтез «с нуля» (никаких чужих сэмплов/лицензий)
  export/<id>_music_bed.wav                 — музыка встык (loop с кроссфейдом), gain, дакинг под
                                              речь (по словам Whisper), fade in/out
  export/<id>_sfx.wav                       — дорожка SFX той же длины, что таймлайн
  export/fx.json                            — таймкоды, уровни, sha256, наблюдаемые метрики

Почему отдельными WAV, а не connected clips в FCPXML: результат детерминирован, проверяется
числами (длительность/пик/RMS/дакинг) и не зависит от того, как конкретная версия Resolve
парсит вложенные элементы. В Resolve: перетащить на A2 (музыка) и A3 (SFX).

CLI:
  python skills/video-edit/scripts/fx_audio.py <episode>
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

try:
    import numpy as np
except Exception:  # noqa: BLE001
    np = None

SR = 48000


def _db(x: float) -> float:
    return 10.0 ** (float(x) / 20.0)


def _norm(x, peak: float = 0.9):
    m = float(np.max(np.abs(x))) or 1.0
    return (x / m * peak).astype(np.float32)


def _stereo(mono, delay_s: float = 0.0, sr: int = SR):
    """Моно → стерео; правый канал чуть задержан (ширина без фазовых фокусов)."""
    n = len(mono)
    out = np.zeros((n, 2), np.float32)
    out[:, 0] = mono
    d = int(delay_s * sr)
    if d > 0:
        out[d:, 1] = mono[:n - d]
    else:
        out[:, 1] = mono
    return out


def synth_whoosh(ms: float = 450, sr: int = SR) -> "np.ndarray":
    """«Вжух» на смену блока: шум через сужающийся band-pass (500 → 2600 → 700 Гц)."""
    n = max(128, int(sr * ms / 1000.0))
    rng = np.random.default_rng(7)
    x = rng.standard_normal(n).astype(np.float32) * 0.5
    t = np.linspace(0.0, 1.0, n)
    fc = 500.0 + 2100.0 * np.exp(-((t - 0.40) ** 2) / 0.05) + 200.0 * (1.0 - t)
    low = band = 0.0
    q = 1.4
    out = np.empty(n, np.float32)
    for i in range(n):
        f = 2.0 * math.sin(math.pi * min(float(fc[i]), sr / 6.0) / sr)
        high = float(x[i]) - low - band / q
        band += f * high
        low += f * band
        out[i] = band
    env = np.sin(np.linspace(0.0, math.pi, n)) ** 1.5
    return _stereo(_norm(out * env), delay_s=0.006, sr=sr)


def synth_pop(ms: float = 170, sr: int = SR) -> "np.ndarray":
    """«Поп»/«клик» на появление акцента: синус с быстрым падением тона 1020 → 260 Гц."""
    n = max(64, int(sr * ms / 1000.0))
    t = np.arange(n, dtype=np.float32) / sr
    f = 260.0 + 760.0 * np.exp(-t / 0.028)
    ph = 2.0 * math.pi * np.cumsum(f) / sr
    env = np.exp(-t / 0.045) * np.clip(t / 0.002, 0.0, 1.0)
    return _stereo(_norm(np.sin(ph) * env))


def synth_ding(ms: float = 900, sr: int = SR) -> "np.ndarray":
    """Мягкий «динь» (E6 + октава + терция) — акцент на финал/итог."""
    n = max(128, int(sr * ms / 1000.0))
    t = np.arange(n, dtype=np.float32) / sr
    y = (1.00 * np.sin(2 * math.pi * 1318.5 * t) * np.exp(-t / 0.30)
         + 0.45 * np.sin(2 * math.pi * 2637.0 * t) * np.exp(-t / 0.16)
         + 0.20 * np.sin(2 * math.pi * 3951.0 * t) * np.exp(-t / 0.08))
    y *= np.clip(t / 0.004, 0.0, 1.0)
    return _stereo(_norm(y))


def write_wav(path: str | Path, x, sr: int = SR) -> Path:
    """Стерео float[-1..1] → 16-bit PCM WAV (stdlib wave)."""
    pcm = np.clip(x, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype("<i2")
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(p), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(pcm.tobytes())
    return p


def wav_duration(path: str | Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def decode_audio_segment(path: str | Path, start: float, end: float, sr: int = SR):
    """Кусок аудио из файла (секунды) → стерео float32 через ffmpeg (без декода всего файла)."""
    dur = max(0.1, float(end) - float(start))
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{max(0.0, float(start)):.3f}", "-t", f"{dur:.3f}",
           "-i", str(path), "-vn", "-f", "s16le", "-ac", "2", "-ar", str(sr), "-"]
    cp = subprocess.run(cmd, capture_output=True)
    if cp.returncode != 0:
        raise RuntimeError((cp.stderr or b"")[-400:].decode("utf-8", "replace"))
    pcm = np.frombuffer(cp.stdout, dtype="<i2")
    if pcm.size < 16:
        raise RuntimeError(f"ffmpeg вернул пустой PCM для {path} [{start:.2f}–{end:.2f}]")
    pcm = pcm[: (pcm.size // 2) * 2].reshape(-1, 2).astype(np.float32) / 32768.0
    return pcm


def decode_audio(path: str | Path, sr: int = SR):
    """Любой аудиофайл (mp3/m4a/…) → стерео float32 через ffmpeg (без внешних зависимостей)."""
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-f", "s16le",
           "-ac", "2", "-ar", str(sr), "-"]
    cp = subprocess.run(cmd, capture_output=True)
    if cp.returncode != 0:
        raise RuntimeError((cp.stderr or b"")[-400:].decode("utf-8", "replace"))
    pcm = np.frombuffer(cp.stdout, dtype="<i2")
    if pcm.size < 16:
        raise RuntimeError(f"ffmpeg вернул пустой PCM для {path}")
    pcm = pcm[: (pcm.size // 2) * 2].reshape(-1, 2).astype(np.float32) / 32768.0
    return pcm

def tile_with_crossfade(x, n: int, sr: int = SR, xfade_s: float = 0.6):
    """Повторяет трек до n сэмплов с кроссфейдом на стыках (без «клика» на петле)."""
    xf = max(1, int(xfade_s * sr))
    out = np.zeros((n, 2), np.float32)
    if len(x) == 0:
        return out
    if len(x) <= xf * 2:
        reps = int(math.ceil(n / max(1, len(x))))
        x = np.concatenate([x] * reps, axis=0)
    pos = 0
    while pos < n:
        piece = x.copy()
        if pos > 0:
            piece[:xf] *= np.linspace(0.0, 1.0, xf, dtype=np.float32)[:, None]
        if pos + len(piece) < n:
            piece[-xf:] *= np.linspace(1.0, 0.0, xf, dtype=np.float32)[:, None]
        take = min(len(piece), n - pos)
        out[pos:pos + take] += piece[:take]
        pos += len(piece) - xf
    return out


def speech_spans(timeline: dict, words_dir: str | Path) -> list[tuple[float, float]]:
    """Регионы речи НА ТАЙМЛАЙНЕ (сек) по словам Whisper, разложенным по keep-сегментам."""
    cache: dict = {}
    spans: list[list[float]] = []
    for seg in timeline["segments"]:
        if seg.get("kind", "src") != "src":
            continue  # вставки/карточки/финальная картинка — не речь
        key = seg["key"]
        if key not in cache:
            cache[key] = C.read_json(Path(words_dir) / f"{key}.json", {}) or {}
        a, b, t0 = float(seg["a"]), float(seg["b"]), float(seg["tl_start_s"])
        for w in (cache[key].get("words") or []):
            wt = w.get("start", w.get("t"))
            wt2 = w.get("end", w.get("t2"))
            if wt is None or wt2 is None:
                continue
            wt, wt2 = float(wt), float(wt2)
            if wt2 <= a or wt >= b:
                continue
            s = t0 + max(0.0, wt - a)
            e = t0 + min(b, wt2) - a
            if e - s >= 0.05:
                spans.append([s, e])
    spans.sort()
    merged: list[list[float]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1] + 0.05:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def _box_causal(m, k: int):
    """Скользящее среднее «назад» за k сэмплов, O(n) через cumsum (атака/релиз дакинга)."""
    if k <= 1:
        return m.astype(np.float32)
    cs = np.concatenate(([0.0], np.cumsum(m, dtype=np.float64)))
    idx = np.arange(len(m))
    lo = np.clip(idx - k + 1, 0, len(m))
    return ((cs[idx + 1] - cs[lo]) / k).astype(np.float32)


def duck_envelope(n: int, sr: int, spans, depth_db: float,
                  attack_s: float, release_s: float):
    """Кривая громкости музыки: 1.0 вне речи → 10^(-depth/20) в речи (с плавными краями)."""
    m = np.zeros(n, np.float32)
    for s, e in spans:
        i0, i1 = max(0, int(s * sr)), min(n, int(e * sr))
        if i1 > i0:
            m[i0:i1] = 1.0
    if not m.any():
        return np.ones(n, np.float32)
    att = _box_causal(m, max(1, int(attack_s * sr)))
    rel = _box_causal(m, max(1, int(release_s * sr)))
    smooth = np.maximum(att, rel)
    return (1.0 - (1.0 - _db(-abs(float(depth_db)))) * smooth).astype(np.float32)


def map_clip_cues(timeline: dict, cues) -> tuple[list[dict], int]:
    """SFX-акценты плана (clip-time) → время таймлайна по keep-сегментам.

    Точка, попавшая в вырезанный кусок (или в чужой клип), отбрасывается: (найденные, отброшено).
    """
    out: list[dict] = []
    dropped = 0
    for c in (cues or []):
        if not isinstance(c, dict):
            dropped += 1
            continue
        clip, kind = c.get("clip"), c.get("kind")
        try:
            t = float(c.get("t"))
        except (TypeError, ValueError):
            dropped += 1
            continue
        if kind not in ("whoosh", "pop", "ding"):
            dropped += 1
            continue
        hit = None
        for seg in timeline["segments"]:
            if seg.get("kind", "src") != "src" or seg["key"] != clip or seg.get("teaser"):
                continue
            if float(seg["a"]) - 1e-6 <= t <= float(seg["b"]) + 1e-6:
                hit = seg
                break
        if hit is None:
            dropped += 1
            continue
        out.append({"t": round(float(hit["tl_start_s"]) + (t - float(hit["a"])), 3),
                    "kind": kind, "gain_db": c.get("gain_db"),
                    "why": ("plan: " + str(c.get("reason") or ""))[:80]})
    return out, dropped


def plan_cues(timeline: dict, cfg: dict, manual_cues=None, plan_cues=None) -> list[dict]:
    """Таймкоды SFX: акценты LLM-монтажёра (plan_cues) + ручные из fx.json.

    Если plan_cues не пуст — авто-правила (pop на старте, whoosh на смене клипа) ОТКЛЮЧАЮТСЯ:
    за динамику отвечает LLM. Пусто — поведение как в v1.0 (авто + ручные).
    """
    sfx = (((cfg.get("fx") or {}).get("audio") or {}).get("sfx") or {})
    if not sfx.get("enabled", True):
        return []
    gains = {"whoosh": float(sfx.get("whoosh_gain_db", -18.0)),
             "pop": float(sfx.get("pop_gain_db", -12.0)),
             "ding": float(sfx.get("ding_gain_db", -16.0))}
    cues: list[dict] = []
    llm_cues = [c for c in (plan_cues or []) if isinstance(c, dict)]
    auto = not llm_cues
    if auto and sfx.get("at_start", True):
        cues.append({"t": 0.05, "kind": "pop", "gain_db": gains["pop"], "why": "start"})
    if auto and sfx.get("at_clip_changes", True):
        lead = float(sfx.get("whoosh_lead_s", 0.20))
        min_gap = float(sfx.get("min_gap_s", 1.5))
        max_n = int(sfx.get("max_whooshes", 12))
        last_key, last_t, made = None, -1e9, 0
        for seg in timeline["segments"]:
            k = seg["key"]
            if last_key is not None and k != last_key and made < max_n:
                t = max(0.0, float(seg["tl_start_s"]) - lead)
                if t - last_t >= min_gap:
                    cues.append({"t": round(t, 3), "kind": "whoosh", "gain_db": gains["whoosh"],
                                 "why": f"clip change → {seg['name']}"})
                    last_t, made = t, made + 1
            last_key = k
    for mc in (manual_cues or []):
        if not isinstance(mc, dict):
            continue
        kind = str(mc.get("kind") or "pop")
        if kind not in gains:
            continue
        try:
            t = float(mc.get("t"))
        except Exception:  # noqa: BLE001
            continue
        cues.append({"t": round(max(0.0, t), 3), "kind": kind,
                     "gain_db": float(mc.get("gain_db", gains[kind])), "why": "manual"})
    for c in llm_cues:
        kind = c["kind"]
        cues.append({"t": round(max(0.0, float(c["t"])), 3), "kind": kind,
                     "gain_db": float(c.get("gain_db") or gains[kind]), "why": c.get("why", "plan")})
    cues.sort(key=lambda c: c["t"])
    out: list[dict] = []
    for c in cues:
        if out and abs(c["t"] - out[-1]["t"]) < 0.25:
            continue
        out.append(c)
    return out


def _stats(x) -> tuple[float, float]:
    if x.size == 0:
        return -120.0, -120.0
    peak = float(np.max(np.abs(x)))
    rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float32))))
    return (round(20.0 * math.log10(peak), 1) if peak > 0 else -120.0,
            round(20.0 * math.log10(rms), 1) if rms > 0 else -120.0)


def _resolve_track(mcfg: dict) -> Path | None:
    t = (mcfg.get("track") or "").strip()
    p = Path(t) if t else None
    if p is not None and not p.is_absolute():
        p = C.ROOT / p
    if p is not None and p.exists():
        return p
    cands = sorted((C.ROOT / "media" / "music").glob("*.mp3")) if (C.ROOT / "media" / "music").exists() else []
    return cands[0] if cands else None


def build(episode: str, res: dict, timeline: dict, dirs: dict, cfg: dict, log=None) -> dict:
    """Собирает FX-звук выпуска. Возвращает info для manifest.json (и пишет export/fx.json)."""
    log = log or C.log
    fx = cfg.get("fx") or {}
    info: dict = {"enabled": bool(fx.get("enabled", True)), "generated_at": C.now_iso()}
    if not info["enabled"]:
        return info
    if np is None:
        info["error"] = "numpy не установлен — FX-звук пропущен (pip install numpy)"
        log(f"[fx] ⚠️ {info['error']}")
        return info
    acfg = fx.get("audio") or {}
    sr = int(acfg.get("sample_rate", SR))
    total_s = float(timeline["duration_s"])
    n = int(round(total_s * sr))
    out_dir = Path(dirs["export"])
    out_dir.mkdir(parents=True, exist_ok=True)
    sfx_dir = out_dir / "sfx"
    sfx_dir.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []

    # --- 1. SFX-сэмплы (синтез) ---
    sfx_cfg = acfg.get("sfx") or {}
    samples, sfx_files = {}, {}
    for kind, ms, fn in (("whoosh", sfx_cfg.get("whoosh_ms", 450), synth_whoosh),
                         ("pop", sfx_cfg.get("pop_ms", 170), synth_pop),
                         ("ding", sfx_cfg.get("ding_ms", 900), synth_ding)):
        s = fn(float(ms), sr)
        p = write_wav(sfx_dir / f"{kind}.wav", s, sr)
        samples[kind] = s
        sfx_files[kind] = {"file": C.rel(p), "ms": int(ms), "sha256": C.sha256_file(p)[:12]}
    info["sfx_samples"] = sfx_files

    # --- 2. Речь на таймлайне (для дакинга) ---
    spans = speech_spans(timeline, dirs["words"])
    info["speech_spans"] = len(spans)
    info["speech_s_on_timeline"] = round(sum(e - s for s, e in spans), 1)

    # --- 3. Дорожка SFX (акценты LLM-монтажёра из плана + ручные из fx.json) ---
    manual = (C.read_json(Path(dirs["base"]) / "fx.json", {}) or {}).get("sfx_cues") or []
    plan_sfx, sfx_drop = map_clip_cues(timeline, res.get("sfx_cues"))
    cues = plan_cues(timeline, cfg, manual, plan_sfx)
    sfx_track = np.zeros((n, 2), np.float32)
    for c in cues:
        smp = samples.get(c["kind"])
        if smp is None:
            continue
        i0 = int(round(c["t"] * sr))
        take = min(len(smp), n - i0)
        if take > 0:
            sfx_track[i0:i0 + take] += smp[:take] * _db(c["gain_db"])
    info["sfx"] = {"enabled": bool(sfx_cfg.get("enabled", True)), "cues": cues, "count": len(cues),
                   "plan_cues": len(plan_sfx), "plan_dropped": sfx_drop,
                   "mode": ("plan" if plan_sfx else "auto")}
    if cues and sfx_cfg.get("enabled", True):
        p = write_wav(out_dir / f"{episode}_sfx.wav", sfx_track, sr)
        peak, rms = _stats(sfx_track)
        dur = wav_duration(p)
        info["sfx"].update({"file": C.rel(p), "duration_s": round(dur, 3),
                            "peak_db": peak, "rms_db": rms, "sha256": C.sha256_file(p)[:12]})
        if abs(dur - total_s) > 0.05:
            problems.append(f"sfx: длительность {dur:.2f} с != таймлайн {total_s:.2f} с")

    # --- 4. Музыкальная подложка (выбор трека/гейна/дакинга — за LLM-монтажёром, если задал) ---
    mcfg = dict(acfg.get("music") or {})
    pm = res.get("music") or {}
    if pm:
        if pm.get("track"):
            mcfg["track"] = f"media/music/{pm['track']}"
        if pm.get("gain_db") is not None:
            mcfg["gain_db"] = float(pm["gain_db"])
        if pm.get("fade_in_s") is not None:
            mcfg["fade_in_s"] = float(pm["fade_in_s"])
        if pm.get("fade_out_s") is not None:
            mcfg["fade_out_s"] = float(pm["fade_out_s"])
        if pm.get("duck_depth_db") is not None:
            duck_cfg = dict(mcfg.get("duck") or {})
            duck_cfg["depth_db"] = float(pm["duck_depth_db"])
            mcfg["duck"] = duck_cfg
    minfo: dict = {"enabled": bool(mcfg.get("enabled", True)),
                   "source": ("plan" if pm else "config"),
                   "reason": (pm or {}).get("reason", "")}
    if minfo["enabled"]:
        track = _resolve_track(mcfg)
        if track is None:
            minfo["error"] = "не найден трек (media/music/*.mp3)"
            problems.append("music: не найден трек")
        else:
            try:
                raw = decode_audio(track, sr)
                tiled = tile_with_crossfade(raw, n, sr, float(mcfg.get("loop_xfade_s", 0.6)))
                duck = mcfg.get("duck") or {}
                env = (duck_envelope(n, sr, spans, float(duck.get("depth_db", 7.0)),
                                     float(duck.get("attack_s", 0.15)), float(duck.get("release_s", 0.45)))
                       if duck.get("enabled", True) else np.ones(n, np.float32))
                bed = tiled * env[:, None] * _db(float(mcfg.get("gain_db", -24.0)))
                fi = int(float(mcfg.get("fade_in_s", 1.5)) * sr)
                if res.get("teaser"):
                    # тизер: музыка входит «хитом» с 0 с, а не выплывает 2 секунды
                    fi = min(fi, int(0.5 * sr))
                fo = int(float(mcfg.get("fade_out_s", 2.5)) * sr)
                if 0 < fi <= n:
                    bed[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)[:, None]
                if 0 < fo <= n:
                    bed[n - fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)[:, None]
                p = write_wav(out_dir / f"{episode}_music_bed.wav", bed, sr)
                peak, rms = _stats(bed)
                dur = wav_duration(p)
                mask = env < 0.98
                duck_obs = None
                if mask.any() and (~mask).any():
                    r_in = float(np.sqrt(np.mean(np.square(bed[mask], dtype=np.float32))))
                    r_out = float(np.sqrt(np.mean(np.square(bed[~mask], dtype=np.float32))))
                    if r_in > 0 and r_out > 0:
                        duck_obs = round(20.0 * math.log10(r_in / r_out), 1)
                minfo.update({
                    "file": C.rel(p), "track": C.rel(track), "track_s": round(len(raw) / sr, 2),
                    "loops": int(math.ceil(total_s / max(1e-6, len(raw) / sr))),
                    "gain_db": float(mcfg.get("gain_db", -24.0)),
                    "duck": {"enabled": bool(duck.get("enabled", True)),
                             "depth_db": float(duck.get("depth_db", 7.0)),
                             "attack_s": float(duck.get("attack_s", 0.15)),
                             "release_s": float(duck.get("release_s", 0.45)),
                             "observed_db": duck_obs},
                    "fade_in_s": round(fi / sr, 3),
                    "fade_out_s": float(mcfg.get("fade_out_s", 2.5)),
                    "duration_s": round(dur, 3), "peak_db": peak, "rms_db": rms,
                    "sha256": C.sha256_file(p)[:12],
                })
                if abs(dur - total_s) > 0.05:
                    problems.append(f"music: длительность {dur:.2f} с != таймлайн {total_s:.2f} с")
                log(f"[fx] музыка: {C.rel(p)} — {dur:.1f} с, {minfo['loops']} петл(и), "
                    f"peak {peak} dBFS, rms {rms} dBFS, дакинг {duck_obs} dB")
            except Exception as exc:  # noqa: BLE001
                minfo["error"] = f"{type(exc).__name__}: {exc}"
                problems.append(f"music: {minfo['error']}")
    info["music"] = minfo

    # --- 4b. Эмбиент-подложка: реальный шум (волны/ветер) из атмосферного отрезка исходника ---
    amb = res.get("ambience") or {}
    ainfo: dict = {"enabled": bool(amb), "source": ("plan" if amb else "none")}
    if amb:
        srcs = {s["key"]: s for s in (res.get("sources") or [])}
        ci = srcs.get(str(amb.get("clip") or "")) or {}
        spath = Path(str(ci.get("abs_path") or ""))
        ainfo.update({"clip": amb.get("clip"), "start": amb.get("start"), "end": amb.get("end"),
                      "reason": amb.get("reason") or ""})
        if not spath.exists():
            ainfo["error"] = f"нет файла клипа {amb.get('clip')}"
            problems.append(f"ambience: {ainfo['error']}")
        else:
            try:
                raw = decode_audio_segment(spath, float(amb.get("start", 0.0)),
                                           float(amb.get("end", 0.0)), sr)
                # gain_db у эмбиента трактуем как ЦЕЛЕВОЙ RMS подложки (дБFS): иначе «−32 дБ»
                # от пика даёт неслышимые −53 dBFS rms. Нормируем отрезок по RMS и дакингуем.
                gain = float(amb.get("gain_db") if amb.get("gain_db") is not None else -30.0)
                raw_rms = float(np.sqrt(np.mean(np.square(raw, dtype=np.float32)))) or 1e-9
                raw = raw * (_db(gain) / raw_rms)
                tiled = tile_with_crossfade(raw, n, sr, float(acfg.get("ambience_xfade_s", 1.2)))
                depth = float(amb.get("duck_depth_db") if amb.get("duck_depth_db") is not None else 6.0)
                env = (duck_envelope(n, sr, spans, depth, 0.25, 0.6)
                       if depth > 0 else np.ones(n, np.float32))
                bed = tiled * env[:, None]
                fi = int(float(amb.get("fade_in_s") if amb.get("fade_in_s") is not None else 1.5) * sr)
                fo = int(float(amb.get("fade_out_s") if amb.get("fade_out_s") is not None else 2.5) * sr)
                if 0 < fi <= n:
                    bed[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)[:, None]
                if 0 < fo <= n:
                    bed[n - fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)[:, None]
                p = write_wav(out_dir / f"{episode}_ambience.wav", bed, sr)
                peak, rms = _stats(bed)
                dur = wav_duration(p)
                ainfo.update({"file": C.rel(p), "gain_db": gain, "gain_semantics": "target_rms_dbfs",
                              "duck_depth_db": depth,
                              "segment_s": round(len(raw) / sr, 2),
                              "loops": int(math.ceil(total_s / max(1e-6, len(raw) / sr))),
                              "duration_s": round(dur, 3), "peak_db": peak, "rms_db": rms,
                              "sha256": C.sha256_file(p)[:12]})
                if abs(dur - total_s) > 0.05:
                    problems.append(f"ambience: длительность {dur:.2f} с != таймлайн {total_s:.2f} с")
                log(f"[fx] эмбиент: {C.rel(p)} — {dur:.1f} с, отрезок {amb.get('clip')} "
                    f"{amb.get('start')}–{amb.get('end')} с, {ainfo['loops']} петл(и), "
                    f"peak {peak} dBFS, rms {rms} dBFS, дакинг {depth} дБ")
            except Exception as exc:  # noqa: BLE001
                ainfo["error"] = f"{type(exc).__name__}: {exc}"
                problems.append(f"ambience: {ainfo['error']}")
    info["ambience"] = ainfo

    info["audio"] = {"sample_rate": sr, "timeline_s": round(total_s, 3)}
    info["problems"] = problems
    for p_ in problems:
        log(f"[fx] ⚠️ {p_}")
    C.write_json(out_dir / "fx.json", info)
    return info


def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    cfg = C.load_config()
    dirs = C.ensure_episode_dirs(episode)
    res = C.read_json(dirs["plan"] / "plan.resolved.json", None)
    if not res:
        raise SystemExit("[fx] нет plan/plan.resolved.json — сначала validate_plan.py")
    import to_fcpxml  # локальный импорт: to_fcpxml сам импортирует fx_audio
    timeline = to_fcpxml.build_timeline(res)
    info = build(episode, res, timeline, dirs, cfg)
    if info.get("error"):
        C.log(f"[fx] {info['error']}")
        return 1
    C.log(f"[fx] готово: sfx {info.get('sfx', {}).get('count', 0)} шт., "
          f"музыка {'да' if (info.get('music') or {}).get('file') else 'нет'} → "
          f"{C.rel(dirs['export'] / 'fx.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

