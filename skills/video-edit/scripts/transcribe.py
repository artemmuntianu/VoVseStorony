#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Локальное распознавание речи с таймкодами слов.

Бэкенд A (по умолчанию) — Vibe CLI: `vibe-server.exe transcribe <ggml-модель> <wav> --word-timestamps`.
  stdout: `[hh:mm:ss.mmm --> hh:mm:ss.mmm] слово` (по слову на строку, whisper.cpp/Vulkan).
Бэкенд B (опционально) — faster-whisper (CTranslate2), если установлен.

Пост-фильтр (обязателен для whisper.cpp): слово выбрасывается, если почти не перекрывается
с регионами речи из audio_index.json (модель галлюцинирует в тишине: «Продолжение следует…»),
и серии из >= N одинаковых слов подряд.

CLI:
  python skills/video-edit/scripts/transcribe.py <episode>
      [--backend vibe|faster-whisper] [--clip KEY ...] [--language ru] [--force]
      [--gpu-device N] [--no-gpu] [--vad-model PATH] [--no-drop] [--import-words FILE]
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

VIBE_LINE = re.compile(
    r"^\[\s*(\d+):(\d{2}):(\d{2})[.,](\d{1,3})\s*-+>\s*(\d+):(\d{2}):(\d{2})[.,](\d{1,3})\s*\]\s*(.*)$"
)
NORM_RE = re.compile(r"[^\w\u0400-\u04FF]+", re.UNICODE)


def _ts(h: str, m: str, s: str, frac: str) -> float:
    f = int(str(frac).ljust(3, "0")[:3]) / 1000.0
    return int(h) * 3600 + int(m) * 60 + int(s) + f


def parse_vibe_stdout(text: str) -> list[dict]:
    words: list[dict] = []
    for raw in (text or "").splitlines():
        m = VIBE_LINE.match(raw.strip())
        if not m:
            continue
        st = _ts(m.group(1), m.group(2), m.group(3), m.group(4))
        en = _ts(m.group(5), m.group(6), m.group(7), m.group(8))
        w = (m.group(9) or "").strip()
        if not w:
            continue
        words.append({"text": w, "start": round(st, 3), "end": round(en, 3)})
    return words


def vibe_version(vibe: Path) -> str:
    cp = C.run([vibe, "--version"], check=False)
    txt = (cp.stdout or cp.stderr or "").strip()
    return txt.splitlines()[0] if txt else "vibe-server (версия неизвестна)"


def run_vibe(vibe: Path, model: Path, wav: Path, cfg: dict, language: str,
             gpu_device: int | None, no_gpu: bool, vad_model: str | None) -> tuple[list[dict], float]:
    t = cfg["transcribe"]
    cmd: list = [vibe, "transcribe", model, wav,
                 "--word-timestamps", "-l", language,
                 "--temperature", str(t.get("temperature", 0)),
                 "--max-segment-len", "1"]
    if int(t.get("beam_size", 0) or 0) > 0:
        cmd += ["--beam-size", str(t["beam_size"])]
    if int(t.get("threads", 0) or 0) > 0:
        cmd += ["--threads", str(t["threads"])]
    if t.get("prompt"):
        cmd += ["--prompt", str(t["prompt"])]
    if vad_model:
        cmd += ["--vad-model", str(vad_model)]
    if no_gpu:
        cmd += ["--no-gpu"]
    elif gpu_device is not None and int(gpu_device) >= 0:
        cmd += ["--gpu-device", str(int(gpu_device))]
    t0 = time.time()
    cp = C.run(cmd, check=False)
    elapsed = time.time() - t0
    if cp.returncode != 0:
        raise RuntimeError(f"vibe-server transcribe упал (код {cp.returncode}):\n{(cp.stderr or '')[-1500:]}")
    return parse_vibe_stdout(cp.stdout), elapsed

def run_faster_whisper(wav: Path, cfg: dict, language: str, device: str = "cpu") -> tuple[list[dict], float]:
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(
            "[transcribe] бэкенд faster-whisper не установлен.\n"
            "  python -m venv tooling/.venv && tooling/.venv/Scripts/python -m pip install -r tooling/requirements.txt\n"
            f"  ({exc})"
        )
    t = cfg["transcribe"]
    model_name = t.get("faster_whisper_model", "large-v3")
    ctype = t.get("faster_whisper_compute_type", "int8_float16") if device == "cuda" else "int8"
    t0 = time.time()
    model = WhisperModel(model_name, device=device, compute_type=ctype,
                         download_root=str(C.ROOT / "tooling" / "models"))
    segments, _info = model.transcribe(
        str(wav), language=language, word_timestamps=True, vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=300),
        temperature=float(t.get("temperature", 0.0)),
        beam_size=int(t.get("beam_size", 5) or 5),
        initial_prompt=(t.get("prompt") or None),
        condition_on_previous_text=False,
    )
    words: list[dict] = []
    for seg in segments:
        for w in (getattr(seg, "words", None) or []):
            txt = (w.word or "").strip()
            if txt:
                words.append({"text": txt, "start": round(float(w.start), 3), "end": round(float(w.end), 3)})
    return words, time.time() - t0


def expand_regions(regions: list[list[float]], margin: float, duration: float) -> list[list[float]]:
    """Расширяет регионы речи на margin с каждой стороны (whisper.cpp «дышит» на ±0.3 с)."""
    out: list[list[float]] = []
    for a, b in regions:
        a2, b2 = max(0.0, float(a) - margin), min(float(duration), float(b) + margin)
        if out and a2 <= out[-1][1] + 1e-6:
            out[-1][1] = max(out[-1][1], b2)
        else:
            out.append([a2, b2])
    return out


def drop_unsupported(words: list[dict], speech: list[list[float]], min_abs: float, min_ratio: float) -> tuple[list[dict], list[dict]]:
    """Выбрасывает слова, не подкреплённые реальной речью (защита от галлюцинаций в тишине)."""
    kept: list[dict] = []
    dropped: list[dict] = []
    if not speech:
        for w in words:
            d = dict(w)
            d["reason"] = "no-speech-regions"
            d["speech_overlap_s"] = 0.0
            dropped.append(d)
        return kept, dropped
    for w in words:
        a, b = float(w["start"]), float(w["end"])
        span = max(1e-3, b - a)
        # whisper.cpp любит отдавать слова нулевой длины (start==end) на границе фразы:
        # проверяем поддержку по окну ±0.15 с вокруг такой точки
        a_chk, b_chk = (a - 0.15, b + 0.15) if (b - a) < 0.06 else (a, b)
        ov = 0.0
        for s, e in speech:
            if e <= a_chk:
                continue
            if s >= b_chk:
                break
            ov += max(0.0, min(b_chk, e) - max(a_chk, s))
        need = max(min_abs, min_ratio * span)
        if ov >= need:
            kept.append(w)
        else:
            d = dict(w)
            d["reason"] = "no-speech-support"
            d["speech_overlap_s"] = round(ov, 3)
            dropped.append(d)
    return kept, dropped


def speech_plausibility(words: list[dict], speech: list[list[float]],
                        min_speech_s: float = 0.6, max_char_rate: float = 25.0) -> tuple[bool, str, dict]:
    """Правдоподобно ли столько текста на столько реальной речи?

    Ловит случай, когда VAD/ASR «услышали» слова в щелчках и шуме: 20 символов на 0.5 с «речи» = 40 симв/с.
    Нормальная русская речь — 8–16 симв/с.
    """
    s_total = round(sum(float(b) - float(a) for a, b in speech), 3)
    chars = sum(len(re.sub(r"\s+", "", str(w["text"]))) for w in words)
    stats = {"speech_s": s_total, "chars": chars,
             "chars_per_s": round(chars / max(s_total, 1e-3), 1) if chars else 0.0}
    if not words:
        return True, "", stats
    if s_total < min_speech_s:
        return False, f"речи в клипе мало ({s_total:.2f} с < {min_speech_s} с) — слова считаем галлюцинацией", stats
    if stats["chars_per_s"] > max_char_rate:
        return False, (f"неправдоподобная плотность речи: {chars} симв. на {s_total:.2f} с "
                       f"= {stats['chars_per_s']} симв/с > {max_char_rate} — галлюцинация"), stats
    return True, "", stats


def collapse_repeats(words: list[dict], run_len: int) -> tuple[list[dict], list[dict]]:
    """Схлопывает серии из >= run_len одинаковых слов подряд (зацикливание whisper.cpp)."""
    if run_len <= 1:
        return words, []
    kept: list[dict] = []
    dropped: list[dict] = []
    i = 0
    while i < len(words):
        j = i + 1
        norm = NORM_RE.sub("", words[i]["text"].lower())
        while j < len(words) and NORM_RE.sub("", words[j]["text"].lower()) == norm:
            j += 1
        if norm and (j - i) >= run_len:
            for w in words[i:j]:
                d = dict(w)
                d["reason"] = f"repeat-run>={run_len}"
                dropped.append(d)
            i = j
            continue
        kept.append(words[i])
        i += 1
    return kept, dropped


HALLUCINATION_PATTERNS = [
    r"продолжение\s+следует", r"продолжение\s+в\s+следующей\s+серии",
    r"субтитры\s+(сделал|создавал|подготовил|редактировал|делал)", r"добавил\s+субтитры",
    r"редактор\s+субтитров", r"корректор\s+субтитров", r"dimatorzok", r"спасибо\s+за\s+просмотр",
    r"подписывайтесь\s+на\s+канал", r"ставьте\s+лайки", r"технические\s+субтитры",
]
HALLUCINATION_SINGLE = {"продолжение", "следует", "субтитры", "dimatorzok", "просмотр"}


def _norm_token(s: str) -> str:
    return re.sub(r"[^\w\u0400-\u04FF]+", "", str(s).lower())


def drop_hallucinations(words: list[dict]) -> tuple[list[dict], list[dict]]:
    """Режет типовые галлюцинации whisper на тишине («Продолжение следует…», «Субтитры сделал …»).

    Сопоставление по точным спанам токенов: помечаются только слова, реально входящие в шаблон.
    """
    toks = [_norm_token(w["text"]) for w in words]
    # карта: символьные смещения в склеенном тексте → индексы токенов
    text_parts, spans = [], []
    pos = 0
    for i, t in enumerate(toks):
        start = pos
        text_parts.append(t)
        pos += len(t)
        spans.append((start, pos, i))
        text_parts.append(" ")
        pos += 1
    joined = "".join(text_parts)
    bad: set[int] = set()
    for pat in HALLUCINATION_PATTERNS:
        for m in re.finditer(pat, joined):
            if m.end() <= m.start():
                continue
            for (s0, s1, idx) in spans:
                if s1 > m.start() and s0 < m.end():
                    bad.add(idx)
    rest = [j for j in range(len(words)) if j not in bad]
    if len(rest) <= 6:
        for j in rest:
            if toks[j] in HALLUCINATION_SINGLE:
                bad.add(j)
    kept, dropped = [], []
    for idx, w in enumerate(words):
        if idx in bad:
            d = dict(w)
            d["reason"] = "hallucination"
            dropped.append(d)
        else:
            kept.append(w)
    return kept, dropped


def need_retime(words: list[dict], max_sec_per_char: float = 0.5, min_word_s: float = 0.25) -> bool:
    """Есть ли слова, растянутые whisper.cpp на десятки секунд (признак плохих таймкодов)."""
    for w in words:
        chars = max(1, len(_norm_token(w["text"])))
        dur = float(w["end"]) - float(w["start"])
        if dur > min_word_s and dur / chars > max_sec_per_char:
            return True
    return False


def retime_to_speech(words: list[dict], speech: list[list[float]], db: list[float] | None,
                     win_s: float, min_rate: float = 4.5, target_rate: float = 9.0,
                     min_region: float = 0.08) -> tuple[list[dict], dict]:
    """Раскладывает слова по реальной речи пропорционально числу символов.

    Вход — порядок слов от ASR (он надёжен) и регионы речи из prep_audio (они измерены по аудио).
    Если регионов «слишком много» для такого объёма текста (шум принят за речь), оставляем
    только самые громкие регионы, пока плотность речи не станет правдоподобной.
    """
    regs = [[float(a), float(b)] for a, b in speech if (float(b) - float(a)) >= min_region]
    if not regs or not words:
        return words, {"retimed": False}
    weights = [max(1, len(_norm_token(w["text"]))) for w in words]
    total_chars = sum(weights)
    total_s = sum(b - a for a, b in regs)
    rate = total_chars / max(total_s, 1e-3)
    selected = regs
    if rate < min_rate and db:
        need_s = max(1.0, total_chars / max(target_rate, 1.0))
        scored = []
        for a, b in regs:
            ia, ib = max(0, int(a / win_s)), min(len(db), max(1, int(b / win_s)))
            seg = db[ia:ib] or [-120.0]
            scored.append((sum(seg) / len(seg), a, b))
        scored.sort(key=lambda t: t[0], reverse=True)
        chosen, acc = [], 0.0
        for _, a, b in scored:
            chosen.append([a, b])
            acc += b - a
            if acc >= need_s:
                break
        selected = sorted(chosen)
    sel_s = sum(b - a for a, b in selected)
    if sel_s <= 0:
        return words, {"retimed": False}
    W = float(total_chars)

    def map_x(x: float) -> float:
        u = (x / W) * sel_s
        acc = 0.0
        for a, b in selected:
            d = b - a
            if u <= acc + d + 1e-9:
                return a + max(0.0, min(d, u - acc))
            acc += d
        return selected[-1][1]

    out, cum = [], 0.0
    for w, wt in zip(words, weights):
        t0, t1 = map_x(cum), map_x(cum + wt)
        cum += wt
        reg = next(((a, b) for a, b in selected if a - 1e-6 <= t0 <= b + 1e-6), selected[-1])
        if t1 > reg[1]:
            t1 = reg[1]
        if t1 - t0 < 0.06:
            t1 = min(reg[1], t0 + 0.06)
        out.append({"text": w["text"], "start": round(t0, 3), "end": round(t1, 3)})
    prev = -1.0
    for w in out:
        if w["start"] < prev:
            w["start"] = prev
        if w["end"] <= w["start"]:
            w["end"] = round(w["start"] + 0.06, 3)
        prev = w["start"]
    return out, {"retimed": True, "regions": len(regs), "regions_used": len(selected),
                 "speech_s_before": round(total_s, 2), "speech_s_used": round(sel_s, 2),
                 "chars_per_s_before": round(rate, 1),
                 "chars_per_s_after": round(total_chars / max(sel_s, 1e-3), 1)}


def normalize_words(words: list[dict], duration: float, min_dur: float = 0.06) -> list[dict]:
    """Клампит к длительности клипа и даёт каждому слову минимальную длительность."""
    out: list[dict] = []
    for w in words:
        a = max(0.0, float(w["start"]))
        b = min(float(duration), float(w["end"]))
        if a >= duration:
            continue
        if b - a < min_dur:
            b = min(duration, a + min_dur)
        txt = " ".join(str(w["text"]).split())
        if not txt:
            continue
        out.append({"text": txt, "start": round(a, 3), "end": round(b, 3)})
    out.sort(key=lambda x: (x["start"], x["end"]))
    prev_start = -1.0
    for w in out:
        if w["start"] < prev_start:
            w["start"] = prev_start
        if w["end"] <= w["start"]:
            w["end"] = round(min(duration, w["start"] + min_dur), 3)
        prev_start = w["start"]
    return [{"i": n, **w} for n, w in enumerate(out) if w["end"] > w["start"]]

def load_import_words(path: Path, key: str | None = None) -> list[dict]:
    """Импорт готовых слов (фикстура для smoke-теста или внешний ASR)."""
    blob = C.read_json(path, None)
    words = None
    if isinstance(blob, dict):
        if "words" in blob and isinstance(blob["words"], list):
            words = blob["words"]
        elif isinstance(blob.get("clips"), dict) and key and key in blob["clips"]:
            words = (blob["clips"][key] or {}).get("words")
    elif isinstance(blob, list):
        words = blob
    if not words:
        raise SystemExit(f"[transcribe] в {path} не найдено слов (ожидается {{'words': [...]}})")
    out: list[dict] = []
    for w in words:
        if not isinstance(w, dict):
            continue
        txt = w.get("text") or w.get("word") or w.get("w") or ""
        s = w.get("start", w.get("s", 0.0))
        e = w.get("end", w.get("e", s))
        out.append({"text": str(txt), "start": float(s), "end": float(e)})
    return out


def transcribe_clip(key: str, ci: dict, cfg: dict, dirs: dict, episode: str, backend: str,
                    language: str, gpu_device: int, opts: dict, ctx: dict) -> dict:
    """Распознаёт один клип и возвращает payload для transcript/words/<key>.json."""
    tcfg = cfg["transcribe"]
    duration = float(ci["duration"])
    wav = C.ROOT / (ci.get("wav") or f"episodes/{episode}/transcript/audio/{key}.16k.wav")
    if opts["import_words"]:
        raw_words = load_import_words(Path(opts["import_words"]), key)
        elapsed = 0.0
        version = "import:" + Path(opts["import_words"]).name
    elif backend == "vibe":
        if not wav.exists():
            raise SystemExit(f"[transcribe] нет WAV {C.rel(wav)} — запусти prep_audio.py")
        raw_words, elapsed = run_vibe(ctx["vibe"], ctx["model"], wav, cfg, language,
                                      gpu_device, opts["no_gpu"], ctx.get("vad"))
        version = ctx["version"]
    else:
        raw_words, elapsed = run_faster_whisper(wav, cfg, language, "cpu")
        version = "faster-whisper"

    raw_n = len(raw_words)
    dropped: list[dict] = []
    notes: list[str] = []
    words = raw_words
    plaus = {"speech_s": None, "chars": None, "chars_per_s": None}
    if not opts["no_drop"] and tcfg.get("drop_unsupported", True):
        margin = float(tcfg.get("support_margin_s", 0.35))
        speech = ci.get("speech") or []
        expanded = expand_regions(speech, margin, duration)
        words, d1 = drop_unsupported(words, expanded,
                                     float(tcfg.get("min_speech_overlap_s", 0.02)),
                                     float(tcfg.get("min_speech_overlap_ratio", 0.25)))
        dropped += d1
        plausible, why, plaus = speech_plausibility(
            words, speech,
            float(tcfg.get("min_speech_s", 0.6)), float(tcfg.get("max_char_rate", 25.0)))
        if not plausible:
            notes.append(why)
            for w in words:
                dropped.append({**w, "reason": "implausible-speech"})
            words = []
    words, d2 = collapse_repeats(words, int(tcfg.get("collapse_repeat_run", 8) or 0))
    dropped += d2
    words, d3 = drop_hallucinations(words)
    dropped += d3
    # whisper.cpp на шумных клипах растягивает слова на десятки секунд —
    # тогда раскладываем слова по реальной речи (пропорционально символам)
    retime_stats: dict = {"retimed": False}
    if words and tcfg.get("retime", False) and not opts.get("no_retime") and \
            need_retime(words, float(tcfg.get("retime_max_sec_per_char", 0.5))):
        blob = C.read_gz_json(C.ROOT / (ci.get("slices") or ""), {}) or {}
        db = [v / 10.0 for v in blob.get("db10", [])] or None
        words, retime_stats = retime_to_speech(
            words, ci.get("speech") or [], db, float(ci.get("window_ms", 10)) / 1000.0,
            float(tcfg.get("retime_min_rate", 4.5)), float(tcfg.get("retime_target_rate", 9.0)))
    words = normalize_words(words, duration)

    def _count(prefix: str) -> int:
        return sum(1 for d in dropped if str(d.get("reason", "")).startswith(prefix))

    return {
        "clip": key, "name": ci["name"], "source_sha256": ci.get("sha256"),
        "backend": backend, "engine": "whisper.cpp" if backend == "vibe" else "ctranslate2",
        "version": version, "model": ctx["model_tag"], "language": language,
        "vad": str(ctx.get("vad")) if ctx.get("vad") else None,
        "duration": duration,
        "params": {k: tcfg.get(k) for k in ("temperature", "beam_size", "prompt", "gpu_device", "threads")},
        "elapsed_s": round(elapsed, 1),
        "stats": {"raw": raw_n, "kept": len(words),
                  "dropped_unsupported": _count("no-speech"),
                  "dropped_implausible": _count("implausible"),
                  "dropped_repeat": _count("repeat-run"),
                  "dropped_hallucination": _count("hallucination"),
                  "chars_per_s": plaus.get("chars_per_s")},
        "retime": retime_stats,
        "notes": notes,
        "words": words, "dropped": dropped,
        "generated_at": C.now_iso(),
    }

def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    opts = {"backend": None, "language": None, "gpu_device": None, "no_gpu": False,
            "vad_model": None, "import_words": None, "force": False, "no_drop": False,
            "no_vad": False, "no_retime": False}
    clips_filter: list[str] = []
    i = 1
    while i < len(args):
        a = args[i]
        if a == "--force":
            opts["force"] = True; i += 1; continue
        if a == "--no-gpu":
            opts["no_gpu"] = True; i += 1; continue
        if a == "--no-drop":
            opts["no_drop"] = True; i += 1; continue
        if a == "--no-vad":
            opts["no_vad"] = True; i += 1; continue
        if a == "--no-retime":
            opts["no_retime"] = True; i += 1; continue
        if a in ("--backend", "--language", "--gpu-device", "--vad-model", "--import-words", "--clip") and i + 1 < len(args):
            val = args[i + 1]
            if a == "--clip":
                clips_filter.append(val)
            else:
                opts[a[2:].replace("-", "_")] = val
            i += 2; continue
        i += 1

    cfg = C.load_config()
    dirs = C.ensure_episode_dirs(episode)
    index = C.read_json(dirs["transcript"] / "audio_index.json", None)
    if not index:
        raise SystemExit(f"[transcribe] нет {C.rel(dirs['transcript'] / 'audio_index.json')} — сначала запусти prep_audio.py")
    tcfg = cfg["transcribe"]
    backend = (opts["backend"] or tcfg.get("backend") or "vibe").strip()
    language = opts["language"] or cfg.get("language") or "ru"
    gpu_device = int(opts["gpu_device"]) if opts["gpu_device"] is not None else int(tcfg.get("gpu_device", 0))

    ctx: dict = {"vibe": None, "model": None, "version": "faster-whisper", "model_tag": "faster-whisper"}
    if backend == "vibe":
        vibe = C.find_vibe(cfg)
        model = C.find_vibe_model(cfg)
        if not vibe:
            raise SystemExit("[transcribe] не найден vibe-server.exe (см. check_setup.py)")
        if not model:
            raise SystemExit("[transcribe] не найдена ggml-модель Whisper (см. check_setup.py)")
        ctx.update({"vibe": vibe, "model": model, "model_tag": model.name,
                    "version": f"{vibe_version(vibe)} / {model.name}"})
        vad_path = None
        if not opts["no_vad"]:
            vad_path = Path(opts["vad_model"]) if opts["vad_model"] else C.find_vad_model(cfg)
        ctx["vad"] = str(vad_path) if vad_path else None
        C.log(f"[transcribe] backend=vibe, модель={model.name}, "
              f"VAD={vad_path.name if vad_path else 'выключен (--no-vad / нет файла)'}, "
              f"gpu={'off' if opts['no_gpu'] else gpu_device}")
    else:
        ctx["model_tag"] = f"faster-whisper:{tcfg.get('faster_whisper_model')}"

    order = [k for k in index.get("order", []) if k in index["clips"]]
    if clips_filter:
        order = [k for k in order if k in clips_filter]
    if not order:
        raise SystemExit("[transcribe] нет клипов для распознавания")

    merged: dict = {}
    t_all = time.time()
    for key in order:
        ci = index["clips"][key]
        out_path = dirs["words"] / f"{key}.json"
        old = C.read_json(out_path, None)
        if old and not opts["force"] and old.get("backend") == backend \
                and old.get("model") == ctx["model_tag"] and old.get("source_sha256") == ci.get("sha256") \
                and old.get("words") is not None:
            C.log(f"  [cached] {key}: слов={len(old['words'])}, backend={backend}")
            merged[key] = {"name": ci["name"], "duration": float(ci["duration"]),
                           "stats": old.get("stats", {}), "words": old["words"]}
            continue
        payload = transcribe_clip(key, ci, cfg, dirs, episode, backend, language, gpu_device, opts, ctx)
        C.write_json(out_path, payload)
        merged[key] = {"name": ci["name"], "duration": float(ci["duration"]),
                       "stats": payload["stats"], "words": payload["words"]}
        st = payload["stats"]
        C.log(f"  [ok] {key}: слов {st['raw']}→{st['kept']} (выкинуто: вне речи {st['dropped_unsupported']}, "
              f"галлюцинации {st.get('dropped_hallucination', 0)}, повторы {st['dropped_repeat']}, "
              f"неправдоподобно {st.get('dropped_implausible', 0)}) | {payload['elapsed_s']:.1f}s")
        for d in payload["dropped"][:3]:
            C.log(f"       отброшено: «{d['text']}» @{d['start']:.2f} ({d.get('reason')})")

    C.write_json(dirs["transcript"] / "transcript.json", {
        "version": 1, "episode": episode, "generated_at": C.now_iso(),
        "backend": backend, "model": ctx["model_tag"], "language": language,
        "order": order, "clips": merged,
    })
    lines = [f"# Транскрипт выпуска {episode} (backend={backend}, model={ctx['model_tag']})"]
    for key in order:
        c = merged[key]
        lines.append("")
        lines.append(f"## {c['name']} ({key}) — {c['duration']:.1f}s, слов {len(c['words'])}")
        lines.append(" ".join(w["text"] for w in c["words"]))
    C.write_text(dirs["transcript"] / "transcript.txt", "\n".join(lines) + "\n")
    total_words = sum(len(merged[k]["words"]) for k in order)
    C.log(f"[transcribe] готово: {len(order)} клип(ов), слов {total_words}, {time.time() - t_all:.1f}s "
          f"→ {C.rel(dirs['transcript'] / 'transcript.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())



