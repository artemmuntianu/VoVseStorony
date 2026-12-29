#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Оркестратор пайплайна: setup → prep → transcribe → digest → plan → teaser → validate → cards → export.

CLI:
  python skills/video-edit/scripts/run_pipeline.py <episode>
      [--steps setup,prep,transcribe,digest,plan,teaser,validate,export]
      [--force] [--no-llm] [--clip KEY ...] [--language ru] [--backend vibe]
      [--no-gpu] [--gpu-device N] [--vad-model PATH] [--import-words FILE]

Шаг plan без plan.json:
  --llm (или наличие DEEPSEEK_API_KEY) → ОДИН вызов DeepSeek (digest.tsv + промпт) → plan/plan.json
  --no-llm → пишет plan/prompt.txt и останавливается (ждём plan/plan.json от человека/агента)

Лог: episodes/<id>/run.log (дублируется в stdout).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

STEPS = ["setup", "prep", "transcribe", "digest", "brainstorm", "plan", "teaser", "validate", "cards",
         "export", "resolve"]
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".mkv", ".webm")
DIGEST_COLS = 8
PROMPT_FILE = C.ROOT / "tooling" / "prompts" / "deepseek_cut_plan.md"


def extract_system_prompt() -> str:
    text = PROMPT_FILE.read_text(encoding="utf-8")
    m = re.search(r"##\s*СИСТЕМНЫЙ ПРОМПТ\s*\n(.*?)\n---", text, re.S)
    if not m:
        raise SystemExit(f"[plan] не найден блок «## СИСТЕМНЫЙ ПРОМПТ» в {PROMPT_FILE}")
    return m.group(1).strip()


def brief_text(dirs: dict) -> str:
    p = Path(dirs["base"]) / "brief.md"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def director_notes_block(dirs: dict) -> str:
    """DIRECTOR_NOTES: редакторские указания из brief.md (must-keep / must-cut / заметки режиссёра)."""
    text = brief_text(dirs)
    keys = ("что не трогать", "must-keep", "must keep", "что резать", "must-cut", "must cut",
            "заметки режиссёра", "director")
    out: list[str] = []
    take = False
    for line in text.splitlines():
        low = line.lower()
        if line.startswith("## "):
            take = any(k in low for k in keys)
            if take:
                out.append(line.strip())
            continue
        if take:
            out.append(line.rstrip())
    body = "\n".join(out).strip()
    if not body:
        return "DIRECTOR_NOTES: (нет — работай по общим правилам)"
    return ("DIRECTOR_NOTES (указания режиссёра — выполняй в первую очередь, они важнее общих эвристик):\n"
            + body)


def target_duration_s(dirs: dict) -> float | None:
    """Целевой хронометраж из brief.md: `target_duration_min: 18` (или `target_duration_s: 1080`)."""
    for line in brief_text(dirs).splitlines():
        m = re.match(r"\s*target_duration_min\s*:\s*([0-9.]+)", line)
        if m:
            return float(m.group(1)) * 60.0
        m = re.match(r"\s*target_duration_s\s*:\s*([0-9.]+)", line)
        if m:
            return float(m.group(1))
    return None


def broll_catalog_block(dirs: dict) -> str:
    """BROLL_CATALOG: атмосферные отрезки исходников (digest kind=broll_candidate) для вставок."""
    rows: list[str] = []
    for r in digest_rows(dirs):
        if r["kind"] != "broll_candidate":
            continue
        amb = ""
        m = re.search(r"(-?\d+(?:\.\d+)?)\s*dB", r.get("text") or "")
        if m:
            amb = f", эмбиент {m.group(1)} dB"
        rows.append(f"{r['clip']} {r['in']:.2f}–{r['out']:.2f} ({r['out'] - r['in']:.1f} с{amb})")
    head = ("BROLL_CATALOG (атмосфера без речи из исходников; ставится вставкой "
            "broll_inserts{file: <ключ клипа>, in, out, after{clip,t}}):")
    return head + "\n" + ("\n".join(rows) if rows else "(нет атмосферных отрезков)")


def assets_block(cfg: dict) -> str:
    """ASSETS: что можно ставить (music/broll/brand) — из tooling/assets.json + фактические файлы."""
    assets = C.read_json(C.ROOT / "tooling" / "assets.json", {}) or {}
    lines = ["ASSETS:"]
    mus_dir = C.ROOT / "media" / "music"
    lines.append("music:")
    music = assets.get("music") or []
    if music:
        for m in music:
            f = str(m.get("file") or "")
            if not f:
                continue
            p = mus_dir / f
            dur = ""
            if p.exists():
                try:
                    dur = f", {C.ffprobe(p)['duration']:.0f} с"
                except Exception:  # noqa: BLE001
                    dur = ""
            title = m.get("title") or p.stem
            who = f" / {m['artist']}" if m.get("artist") else ""
            mood = f" — {m['mood']}" if m.get("mood") else ""
            fit = f" ({m['fit']})" if m.get("fit") else ""
            lines.append(f"  - {f} — «{title}»{who}{dur}{mood}{fit}")
    else:
        lines.append("  (нет треков)")
    br_dir = C.ROOT / "media" / "broll"
    known = {str(x.get("file")): x for x in (assets.get("broll") or []) if isinstance(x, dict)}
    bfiles = sorted([f for f in br_dir.glob("*") if f.is_file() and f.suffix.lower() in VIDEO_EXT]) \
        if br_dir.exists() else []
    if bfiles:
        lines.append("broll:")
        for f in bfiles:
            extra = known.get(f.name) or {}
            try:
                dur = C.ffprobe(f)["duration"]
                dur_s = f"{dur:.1f} с"
            except Exception:  # noqa: BLE001
                dur_s = "?"
            desc = f" — {extra['desc']}" if extra.get("desc") else ""
            lines.append(f"  - {f.name} ({dur_s}){desc}")
    else:
        lines.append("broll: (пусто — вставок broll_inserts не делай)")
    lines.append("brand:")
    for b in (assets.get("brand") or []):
        if not isinstance(b, dict) or not b.get("file"):
            continue
        kind = f" [{b['kind']}]" if b.get("kind") else ""
        use = f" ({b['use']})" if b.get("use") else ""
        lines.append(f"  - {b['file']}{kind} — {b.get('desc', '')}{use}")
    return "\n".join(lines)


def fact_pack_block(dirs: dict) -> str:
    """FACT_PACK: проверенные факты выпуска (episodes/<id>/facts.md, пишет агент-директор)."""
    p = Path(dirs["base"]) / "facts.md"
    if not p.exists():
        return "FACT_PACK: (нет — карточки fact_cards не делай)"
    text = p.read_text(encoding="utf-8").strip()
    return "FACT_PACK:\n" + text if text else "FACT_PACK: (нет — карточки fact_cards не делай)"


def brainstorm_block(dirs: dict, limit: int = 30) -> str:
    """BRAINSTORM_IDEAS: идеи 3 раундов брейншторма (plan/brainstorm.json) — что реализовать в плане."""
    doc = C.read_json(dirs["plan"] / "brainstorm.json", {}) or {}
    ideas = doc.get("all_ideas") or []
    if not ideas:
        return ("BRAINSTORM_IDEAS: (нет — plan/brainstorm.json не найден; работай по общим правилам)")
    prio = {"high": 0, "medium": 1, "low": 2}
    ideas = sorted(ideas, key=lambda i: (prio.get(str(i.get("priority")), 1), str(i.get("id"))))[:limit]
    lines = ["BRAINSTORM_IDEAS (идеи креативного директора — реализуй МАКСИМУМ в плане; поле `plan_fields`",
             "подсказывает, какие поля менять; если идея противоречит CUTTABLE/лимитам — пропусти её):"]
    for i in ideas:
        fields = "/".join(i.get("plan_fields") or [])
        lines.append(f"- [{i.get('priority')}] {i.get('id')} {i.get('title')}" +
                     (f" ({fields})" if fields else ""))
        if i.get("what"):
            lines.append(f"    что: {i['what']}")
        if i.get("why"):
            lines.append(f"    зачем: {i['why']}")
    return "\n".join(lines)


def digest_rows(dirs: dict) -> list[dict]:
    """Строки digest.tsv (id, clip, in, out, kind, text) — для карты резабельных границ."""
    p = dirs["transcript"] / "digest.tsv"
    rows: list[dict] = []
    if not p.exists():
        return rows
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#") or line.startswith("id\t"):
            continue
        parts = line.split("\t")
        if len(parts) < DIGEST_COLS:
            continue
        try:
            rows.append({"id": parts[0], "clip": parts[1], "in": float(parts[2]), "out": float(parts[3]),
                         "kind": parts[6], "text": parts[7]})
        except ValueError:
            continue
    return rows


def cuttable_map(dirs: dict, cfg: dict) -> dict:
    """id строки digest → (можно ли начать рез перед строкой, можно ли закончить после).

    Считается по `quiet_runs` из audio_index.json в окне ±snap_search_ms — ровно так же, как
    ищет тишину validate_plan.snap_boundary. Строки с [?t] — без границ (по ним не режем).
    """
    index = C.read_json(dirs["transcript"] / "audio_index.json", {}) or {}
    clips = index.get("clips") or {}
    params = C.mode_params(cfg, cfg.get("mode"))
    search = float(params.get("snap_search_ms", 300)) / 1000.0
    runs_cache: dict = {}

    def can(clip: str, t: float) -> bool:
        if clip not in runs_cache:
            runs_cache[clip] = (clips.get(clip) or {}).get("quiet_runs") or []
        return any(float(r["end"]) >= t - search and float(r["start"]) <= t + search
                   for r in runs_cache[clip])

    flags: dict = {}
    for r in digest_rows(dirs):
        if r["clip"] not in clips or r["kind"] not in ("speech", "long_gap"):
            continue
        if "[?t]" in (r.get("text") or ""):
            flags[r["id"]] = (False, False)
            continue
        flags[r["id"]] = (can(r["clip"], r["in"]), can(r["clip"], r["out"]))
    return flags


def cuttable_block(dirs: dict, cfg: dict, flags: dict | None = None) -> str:
    """CUTTABLE: где валидатор найдёт тишину (±snap_search_ms)."""
    flags = cuttable_map(dirs, cfg) if flags is None else flags
    params = C.mode_params(cfg, cfg.get("mode"))
    search = int(float(params.get("snap_search_ms", 300)))
    out = [f"{rid} {'B' if b else '-'} {'A' if a else '-'}"
           for rid, (b, a) in flags.items() if b or a]
    head = (f"CUTTABLE (B = можно начать рез перед строкой, A = можно закончить после; "
            f"границы резов ставь только на эти точки, валидатор ищет тишину ±{search} мс):")
    return head + "\n" + ("\n".join(out) if out else "(нет пригодных границ — резы не предлагай)")


def digest_block(dirs: dict, flags: dict) -> str:
    """digest.tsv для LLM + 9-й столбец `cut` (BA / B- / -A / --) — видно построчно, где можно резать."""
    raw = (dirs["transcript"] / "digest.tsv").read_text(encoding="utf-8")
    out = ["id\tclip\tin\tout\tdur\tgap\tkind\tcut\ttext"]
    for line in raw.splitlines():
        if not line.strip() or line.startswith("#") or line.startswith("id\t"):
            continue
        parts = line.split("\t")
        if len(parts) < DIGEST_COLS:
            continue
        b, a = flags.get(parts[0], (False, False))
        mark = ("B" if b else "-") + ("A" if a else "-")
        out.append("\t".join(parts[:7] + [mark] + parts[7:]))
    return "\n".join(out)


def build_user_prompt(episode: str, dirs: dict, cfg: dict) -> str:
    params = C.mode_params(cfg, cfg.get("mode"))
    flags = cuttable_map(dirs, cfg)
    digest = digest_block(dirs, flags)
    meta = C.read_json(dirs["transcript"] / "digest.meta.json", {}) or {}
    target = target_duration_s(dirs)
    return (
        f"episode: {episode}\n"
        f"mode: {params['mode']}\n"
        f"min_pause_keep_s: {params['min_pause_keep_s']}\n"
        f"buffer_ms: {params['buffer_ms']}\n"
        f"min_removal_s: {params['min_removal_s']}\n"
        f"max_removed_ratio: {params['max_removed_ratio']}\n"
        f"max_cuts_per_min: {params['max_cuts_per_min']}\n"
        f"broll_min_s: {cfg['digest']['broll_min_s']}\n"
        f"fps: {cfg.get('episode_defaults', {}).get('fps', 30)}\n"
        f"clips: {len(meta.get('clips') or [])}, total_speech_s: {meta.get('speech_s')}, "
        f"total_duration_s: {meta.get('total_duration_s')}\n"
        f"target_duration_s: {f'{target:.0f}' if target else '— (не задан)'}\n"
        f"plan_version: 1.1\n\n"
        f"{director_notes_block(dirs)}\n\n"
        f"{brainstorm_block(dirs)}\n\n"
        f"{assets_block(cfg)}\n\n"
        f"{fact_pack_block(dirs)}\n\n"
        f"{broll_catalog_block(dirs)}\n\n"
        f"{cuttable_block(dirs, cfg, flags)}\n\n"
        f"digest.tsv (столбец cut = где можно резать: BA / B- / -A / --):\n{digest}\n"
        f"Верни только JSON-объект плана версии 1.1."
    )


def strip_fences(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        t = t[i:j + 1]
    return t


def call_deepseek(system: str, user: str, cfg: dict) -> tuple[dict, dict]:
    llm = cfg["llm"]
    env_name = llm.get("api_key_env", "DEEPSEEK_API_KEY")
    key = os.environ.get(env_name)
    if not key:
        raise SystemExit(
            f"[plan] ПАУЗА: не задан {env_name} — без DeepSeek API не работаем (.clinerules §0.1). "
            f"Сообщи пользователю и дождись ключа; ручной план — только по его явной команде.")
    url = llm["base_url"].rstrip("/") + "/chat/completions"
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    body = {"model": llm["model"], "messages": messages,
            "response_format": {"type": "json_object"},
            "temperature": float(llm.get("temperature", 0.0)),
            "max_tokens": int(llm.get("max_tokens", 4096)), "stream": False}
    last_err = None
    for attempt in (1, 2):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST", headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=float(llm.get("timeout_s", 240))) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise SystemExit(
                f"[plan] ПАУЗА: DeepSeek HTTP {exc.code}: {detail}\n"
                f"  Без DeepSeek API не работаем (.clinerules §0.1): сообщи пользователю ошибку и дождись "
                f"валидного ключа. План руками не пишем, validate/export не запускаем.")
        content = payload["choices"][0]["message"]["content"]
        finish = payload["choices"][0].get("finish_reason")
        if finish == "length":
            raise SystemExit(
                f"[plan] ПАУЗА: DeepSeek обрезал ответ по max_tokens={body['max_tokens']} "
                f"(finish_reason=length, {len(content)} символов) — JSON не сходится.\n"
                f"  Подними llm.max_tokens в tooling/pipeline.config.json (deepseek-chat: до 8192) "
                f"и повтори шаг plan. План руками не пишем (.clinerules §0.1).")
        usage = payload.get("usage", {})
        usage["elapsed_s"] = round(time.time() - t0, 1)
        usage["attempt"] = attempt
        usage["finish_reason"] = finish
        try:
            return json.loads(strip_fences(content)), usage
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            C.log(f"[plan] попытка {attempt}: ответ не JSON ({exc}); просим исправить")
            body["messages"] = messages + [
                {"role": "assistant", "content": content},
                {"role": "user", "content": f"Это не валидный JSON ({exc}). Верни ТОЛЬКО JSON-объект плана без пояснений."},
            ]
    raise SystemExit(
        f"[plan] ПАУЗА: DeepSeek вернул невалидный JSON дважды: {last_err}\n"
        f"  Сообщи пользователю и дождись решения (.clinerules §0.1).")

def run_step(script: str, args: list, log_fh) -> int:
    cmd = [sys.executable, str(C.SCRIPTS_DIR / script)] + [str(a) for a in args]
    header = f"\n=== [{script}] {' '.join(str(a) for a in args)}"
    C.log(header)
    log_fh.write(header + "\n"); log_fh.flush()
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    t0 = time.time()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", bufsize=1, env=env)
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip("\r\n")
        C.log(line)
        log_fh.write(line + "\n")
        log_fh.flush()
    code = proc.wait()
    tail = f"=== [{script}] exit={code} за {time.time() - t0:.1f}s"
    C.log(tail)
    log_fh.write(tail + "\n"); log_fh.flush()
    return code


def step_plan(episode: str, dirs: dict, cfg: dict, force: bool, no_llm: bool, log_fh) -> int:
    plan_path = dirs["plan"] / "plan.json"
    if plan_path.exists() and not force:
        C.log("[plan] plan/plan.json уже есть — используем как есть (--force чтобы перегенерировать)")
        return 0
    system = extract_system_prompt()
    user = build_user_prompt(episode, dirs, cfg)
    C.write_text(dirs["plan"] / "prompt.txt", system + "\n\n---\n\n" + user, backup=False)
    C.log(f"[plan] промпт: {C.rel(dirs['plan'] / 'prompt.txt')} ({len(system) + len(user)} символов)")
    if no_llm:
        msg = (f"[plan] ПАУЗА: --no-llm — план пишется руками в episodes/{episode}/plan/plan.json, затем "
               f"run_pipeline.py {episode} --steps validate,export (допустимо только по явной команде "
               f"пользователя, .clinerules §0.1)")
        C.log(msg)
        log_fh.write(msg + "\n")
        return 3
    plan, usage = call_deepseek(system, user, cfg)
    C.write_json(dirs["plan"] / "plan.json", plan)
    C.write_json(dirs["plan"] / "llm_usage.json", usage)
    msg = (f"[plan] DeepSeek {cfg['llm']['model']}: prompt={usage.get('prompt_tokens')} "
           f"completion={usage.get('completion_tokens')} токенов, {usage.get('elapsed_s')}s → plan/plan.json "
           f"(резов {len(plan.get('cuts') or [])}, b-roll {len(plan.get('broll_candidates') or [])}, "
           f"sfx {len(plan.get('sfx_cues') or [])}, zoom {len(plan.get('zoom') or [])}, "
           f"карточек {len(plan.get('fact_cards') or [])}, "
           f"музыка {(plan.get('music') or {}).get('track') or '—'}, "
           f"teaser {len(plan.get('teaser') or []) or '—'}, "
           f"hook {'да' if plan.get('hook') else 'нет'})")
    C.log(msg)
    log_fh.write(msg + "\n")
    return 0

def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    steps_arg = language = backend = gpu_device = vad_model = import_words = None
    force = no_llm = no_gpu = False
    clips: list[str] = []
    i = 1
    while i < len(args):
        a = args[i]
        if a == "--force":
            force = True; i += 1; continue
        if a == "--no-llm":
            no_llm = True; i += 1; continue
        if a == "--llm":
            no_llm = False; i += 1; continue
        if a == "--no-gpu":
            no_gpu = True; i += 1; continue
        if a in ("--steps", "--clip", "--language", "--backend", "--gpu-device", "--vad-model",
                 "--import-words") and i + 1 < len(args):
            val = args[i + 1]
            if a == "--steps":
                steps_arg = val
            elif a == "--clip":
                clips.append(val)
            elif a == "--language":
                language = val
            elif a == "--backend":
                backend = val
            elif a == "--gpu-device":
                gpu_device = val
            elif a == "--vad-model":
                vad_model = val
            elif a == "--import-words":
                import_words = val
            i += 2; continue
        i += 1

    steps = [s.strip() for s in (steps_arg or ",".join(STEPS)).split(",") if s.strip()]
    bad = [s for s in steps if s not in STEPS]
    if bad:
        raise SystemExit(f"неизвестные шаги: {bad}; доступны: {STEPS}")

    cfg = C.load_config()
    dirs = C.ensure_episode_dirs(episode)
    log_path = dirs["base"] / "run.log"
    overall = 0
    with open(log_path, "a", encoding="utf-8") as log_fh:
        log_fh.write(f"\n\n########## run_pipeline {episode} @ {C.now_iso()} "
                     f"steps={','.join(steps)} ##########\n")
        t_all = time.time()
        for step in steps:
            if step == "setup":
                code = run_step("check_setup.py", [], log_fh)
            elif step == "prep":
                a = [episode] + (["--recompute"] if force else [])
                for c in clips:
                    a += ["--clip", c]
                code = run_step("prep_audio.py", a, log_fh)
            elif step == "transcribe":
                a = [episode]
                if force:
                    a.append("--force")
                if language:
                    a += ["--language", language]
                if backend:
                    a += ["--backend", backend]
                if gpu_device is not None:
                    a += ["--gpu-device", gpu_device]
                if no_gpu:
                    a.append("--no-gpu")
                if vad_model:
                    a += ["--vad-model", vad_model]
                if import_words:
                    a += ["--import-words", import_words]
                for c in clips:
                    a += ["--clip", c]
                code = run_step("transcribe.py", a, log_fh)
            elif step == "digest":
                code = run_step("build_digest.py", [episode], log_fh)
            elif step == "brainstorm":
                code = run_step("brainstorm.py", [episode] + (["--force"] if force else []), log_fh)
            elif step == "plan":
                code = step_plan(episode, dirs, cfg, force, no_llm, log_fh)
            elif step == "teaser":
                # тизеру нужен keep из plan.resolved.json → если его ещё нет, сначала validate
                code = 0
                if not (dirs["plan"] / "plan.resolved.json").exists():
                    code = run_step("validate_plan.py", [episode], log_fh)
                    if code != 0:
                        code = run_step("validate_plan.py", [episode, "--fix"], log_fh)
                if code == 0:
                    code = run_step("teaser.py", [episode] + (["--force"] if force else []), log_fh)
            elif step == "validate":
                code = run_step("validate_plan.py", [episode], log_fh)
                if code != 0:
                    warn = "[validate] строгий режим не прошёл → авто-snap (--fix)"
                    C.log(warn)
                    log_fh.write(warn + "\n")
                    code = run_step("validate_plan.py", [episode, "--fix"], log_fh)
            elif step == "cards":
                code = run_step("make_cards.py", [episode], log_fh)
            elif step == "export":
                code = run_step("to_fcpxml.py", [episode], log_fh)
            elif step == "resolve":
                code = run_step("to_resolve.py", [episode], log_fh)
            if code != 0:
                if code == 3:
                    C.log("[pipeline] ПАУЗА: шаг plan ждёт DeepSeek (без API не работаем, §0.1) — "
                          "сообщи пользователю, дальше не идём")
                    break
                overall = code
                msg = f"[pipeline] шаг {step} вернул {code} — останов"
                C.log(msg)
                log_fh.write(msg + "\n")
                break
        tail = (f"[pipeline] {episode}: {'OK' if overall == 0 else 'ОШИБКА ' + str(overall)} "
                f"за {time.time() - t_all:.1f}s (лог: {C.rel(log_path)})")
        C.log(tail)
        log_fh.write(tail + "\n")
    return overall


if __name__ == "__main__":
    raise SystemExit(main())


