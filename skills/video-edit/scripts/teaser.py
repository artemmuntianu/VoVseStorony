#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Тизер в начало ролика: нарезка лучших кусков («то, что зритель увидит дальше»).

Один вызов DeepSeek: получает KEPT_MATERIAL (оставленный монтаж: отрезки и реплики в порядке
таймлайна) и возвращает `teaser` — 4–6 коротких кадров (0.8–2.5 с, к концу короче), разных сцен,
без спойлеров, каждый — из материала, который реально остался в ролике.

Канон тизера (зашит в системный промпт и проверяется локально):
  1) длина тизера 5–10 с (максимум 12), 4–6 кадров;
  2) первый кадр — самый сильный визуально/эмоционально, дальше — разные сцены (не хронология),
     последний — «открытая петля»;
  3) кадры к концу укорачиваются (разгон), последний 0.8–1.3 с;
  4) каждый кадр понятен без контекста, без «привет всем, сегодня мы…»;
  5) без спойлеров: финал/кульминация/финальная фраза в тизер не попадают;
  6) окна — внутри оставленного материала (обещание тизера зритель увидит в ролике);
  7) звук: живой звук кусков + музыка с 0 с; на выходе из тизера — акцент (whoosh пишется
     в episodes/<id>/fx.json как ручной cue на таймлайн-время).

Результат: `plan/plan.json` получает `teaser` (и лишается `hook` — тизер его заменяет),
`plan/teaser.json` — модель/usage/что выбрано.

CLI: python skills/video-edit/scripts/teaser.py <episode> [--force]
Без DEEPSEEK_API_KEY не работает (.clinerules §0.1): пауза + ошибка пользователю.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402
import run_pipeline as RP  # noqa: E402
from brainstorm import deepseek_json  # noqa: E402

TAG = "[teaser]"

SYSTEM = """Ты — режиссёр короткого тизера (холодного открытия) для YouTube-влога о жизни.
Ты получаешь `KEPT_MATERIAL` — то, что реально осталось в ролике (отрезки клипов и реплики в порядке
таймлайна), `BROLL_CATALOG` (атмосфера без речи) и указания режиссёра. Нужно выбрать 4–6 коротких
кадров-затравок, которые ставятся В САМОЕ НАЧАЛО ролика: зритель за 5–10 секунд должен захотеть
досмотреть — и позже увидеть эти куски в контексте.

КАНОН ТИЗЕРА (соблюдай все пункты):
1. Длина: 5–10 с суммарно (абсолютный максимум 12 с). Кадров 4–6.
2. Длительности: 0.8–2.5 с на кадр, к концу кадры короче (разгон): например 2.4 → 2.0 → 1.6 → 1.2 → 1.0.
3. Порядок: первый кадр — самый сильный визуально/эмоционально (лицо, эмоция, «вау»-план, яркая фраза).
   Дальше — РАЗНЫЕ сцены (не хронология, не два кадра подряд из одного места).
   Последний кадр — «открытая петля»: недосказанность/вопрос, ответ на который будет в ролике.
4. Самодостаточность: каждый кадр понятен без пояснений. Никаких «привет, сегодня мы…», вступлений
   и объяснений — только суть/эмоция/движение.
5. Без спойлеров: НЕ брать финал, кульминацию, финальную фразу и самый яркий момент целиком —
   только «затравку», обрезанную на пике.
6. Материал: окна строго внутри KEPT_MATERIAL (оставленные отрезки). Ставить окна удобно по границам
   реплик (начало/конец строки), допускается сдвиг ±0.2 с, если так кадр чище.
7. Звук: у кадров остаётся их живой звук (речь/атмосфера), поэтому выбирай куски с интонацией,
   смехом, яркой фразой или чистым звуком (волны, ветер). Музыка начинает играть с 0 с.

Верни JSON:
{
  "summary": "одна фраза: логика тизера",
  "teaser": [
    { "clip": "<ключ клипа>", "start": 12.30, "end": 14.60, "note": "что в кадре и зачем он здесь" }
  ]
}
Только JSON-объект, без пояснений."""


def kept_material_block(dirs: dict, res: dict) -> str:
    """KEPT_MATERIAL: оставленные отрезки и реплики в порядке таймлайна."""
    keep = res.get("keep") or {}
    rows = RP.digest_rows(dirs)
    by_clip: dict[str, list[dict]] = {}
    for r in rows:
        by_clip.setdefault(r["clip"], []).append(r)
    out = ["KEPT_MATERIAL (порядок = порядок таймлайна; окна тизера — внутри этих отрезков):"]
    for src in (res.get("sources") or []):
        key = src["key"]
        ranges = keep.get(key) or []
        if not ranges:
            continue
        out.append(f"## {key} ({src['name']}, {float(src['duration']):.1f} с)")
        for a, b in ranges:
            out.append(f"  отрезок {a:.2f}–{b:.2f} ({b - a:.1f} с)")
            for r in by_clip.get(key, []):
                if r["out"] < float(a) - 0.05 or r["in"] > float(b) + 0.05:
                    continue
                if r["kind"] not in ("speech", "broll_candidate"):
                    continue
                tag = "" if r["kind"] == "speech" else "  [без речи]"
                out.append(f"    {r['in']:.2f}–{r['out']:.2f}  {r['text']}{tag}")
    return "\n".join(out)


def build_user(episode: str, dirs: dict, res: dict, cfg: dict) -> str:
    kept_s = float(((res.get("guards") or {}).get("kept_s")) or 0.0)
    return (
        f"episode: {episode}\n"
        f"длина ролика после монтажа: {kept_s:.0f} с\n"
        f"(тизер ставится в самое начало, до первой секунды основной части; материал НЕ изымается)\n\n"
        f"{RP.director_notes_block(dirs)}\n\n"
        f"{RP.fact_pack_block(dirs)}\n\n"
        f"{RP.broll_catalog_block(dirs)}\n\n"
        f"{kept_material_block(dirs, res)}\n\n"
        f"Выбери тизер по канону: 4–6 кадров, 5–10 с, разные сцены, без спойлеров, кадры к концу короче. "
        f"Верни только JSON-объект."
    )


def clip_to_kept(res: dict, shots: list[dict]) -> list[dict]:
    """Окна тизера → внутри оставленных отрезков; слишком короткие/чужие — отбрасываются."""
    keep = res.get("keep") or {}
    out: list[dict] = []
    for i, sh in enumerate(shots, start=1):
        if not isinstance(sh, dict):
            continue
        clip = str(sh.get("clip") or "")
        try:
            s, e = float(sh.get("start")), float(sh.get("end"))
        except (TypeError, ValueError):
            continue
        best = None
        for a, b in (keep.get(clip) or []):
            ia, ib = max(float(a), s), min(float(b), e)
            if ib - ia >= 0.6 and (best is None or (ib - ia) > (best[1] - best[0])):
                best = (ia, ib)
        if best is None:
            C.log(f"{TAG} кадр {i} ({clip} {s:.2f}–{e:.2f}) вне оставленного материала — отброшен")
            continue
        if abs(best[0] - s) > 0.05 or abs(best[1] - e) > 0.05:
            C.log(f"{TAG} кадр {i}: окно [{s:.2f}, {e:.2f}] подрезано до [{best[0]:.2f}, {best[1]:.2f}]")
        if best[1] - best[0] > 4.0:
            C.log(f"{TAG} кадр {i}: длину {best[1] - best[0]:.1f} с обрезал до 4.0 с")
            best = (best[0], best[0] + 4.0)
        out.append({"clip": clip, "start": round(best[0], 3), "end": round(best[1], 3),
                    "note": str(sh.get("note") or "")})
    return out


def write_exit_cue(dirs: dict, teaser_total_s: float) -> None:
    """Whoosh на выходе из тизера (переход в основную часть) — ручной cue в fx.json (таймлайн-время)."""
    fxp = dirs["base"] / "fx.json"
    doc = C.read_json(fxp, {}) or {}
    cues = [c for c in (doc.get("sfx_cues") or [])
            if isinstance(c, dict) and str(c.get("note") or "") != "teaser→main"]
    t = max(0.0, round(teaser_total_s - 0.12, 3))
    cues.append({"t": t, "kind": "whoosh", "gain_db": -14.0, "note": "teaser→main"})
    doc["sfx_cues"] = cues
    C.write_json(fxp, doc)
    C.log(f"{TAG} whoosh на выходе из тизера: t={t:.2f} с → fx.json")


def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    force = "--force" in args
    cfg = C.load_config()
    dirs = C.episode_dirs(episode)
    plan_path = dirs["plan"] / "plan.json"
    plan = C.read_json(plan_path, {}) or {}
    if not plan:
        C.log(f"{TAG} нет plan/plan.json — сначала шаг plan")
        return 1
    if plan.get("teaser") and not force:
        C.log(f"{TAG} teaser уже есть в plan.json — используем как есть (--force чтобы переделать)")
        return 0
    res = C.read_json(dirs["plan"] / "plan.resolved.json", {}) or {}
    if not res.get("keep"):
        C.log(f"{TAG} нет plan/plan.resolved.json (keep) — сначала validate")
        return 1
    user = build_user(episode, dirs, res, cfg)
    C.log(f"{TAG} промпт {len(SYSTEM) + len(user)} символов, модель {cfg['llm']['model']}")
    temp = min(1.0, float(cfg["llm"].get("temperature", 0.0)) + 0.4)
    data, usage = deepseek_json(SYSTEM, user, cfg, TAG, temp)
    shots = clip_to_kept(res, data.get("teaser") or [])
    if len(shots) < 2:
        C.log(f"{TAG} ПАУЗА: пригодных кадров тизера {len(shots)} — нужен ещё заход или правка руками")
        return 1
    total = round(sum(s["end"] - s["start"] for s in shots), 2)
    plan["teaser"] = shots
    plan.pop("hook", None)
    C.write_json(plan_path, plan)
    C.write_json(dirs["plan"] / "teaser.json", {
        "episode": episode, "generated_at": C.now_iso(), "model": cfg["llm"]["model"],
        "summary": str(data.get("summary") or ""), "shots": shots, "total_s": total,
        "usage": usage, "raw": data,
    })
    write_exit_cue(dirs, total)
    C.log(f"{TAG} тизер: {len(shots)} кадров, {total:.2f} с → " +
          ", ".join(f"{s['clip']} {s['start']:.2f}–{s['end']:.2f} ({s['end'] - s['start']:.1f} с)"
                    for s in shots))
    C.log(f"{TAG} логика: {data.get('summary') or '—'}")
    C.log(f"{TAG} готово: plan/plan.json (teaser, hook снят), plan/teaser.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
