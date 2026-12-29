#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""3 раунда брейншторма с LLM (DeepSeek): «как сделать выпуск интереснее и насыщеннее».

Каждый раунд — отдельный вызов DeepSeek со своей «линзой» (ролью креативного директора):
  1. structure — структура, ритм, удержание: что вырезать, как собрать главы, крючок, хронометраж.
  2. visual    — визуальный слой: b-roll-вставки, пуш-ины, карточки/титры, финальная картинка.
  3. sound     — звук и эмоция: музыка, эмбиент, сетка SFX, тишина и акценты.

Результат: `episodes/<id>/plan/brainstorm.json` (+ `brainstorm.md` для человека).
Идеи попадают в промпт шага `plan` блоком `BRAINSTORM_IDEAS` — монтажный план (DeepSeek) собирает
финальный JSON уже с их учётом (идея сама по себе таймлайн не меняет).

CLI:
  python skills/video-edit/scripts/brainstorm.py <episode> [--rounds 3] [--force]

Без DEEPSEEK_API_KEY не работает (.clinerules §0.1): пауза + ошибка пользователю.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402
import run_pipeline as RP  # noqa: E402

TAG = "[brainstorm]"

BASE_SYSTEM = """Ты — креативный директор и продюсер YouTube-влога о жизни (русский язык, 4K-исходники DJI,
финальный монтаж в DaVinci Resolve). Твоя задача — придумать КОНКРЕТНЫЕ улучшения монтажа, которые
сделают выпуск интереснее и насыщеннее для зрителя, не ломая формат спокойного лайфстайл-влога.

Тебе дают: `digest.tsv` (сжатый индекс расшифровки), `CUTTABLE` (где валидатор реально найдёт тишину),
`BROLL_CATALOG` (атмосферные отрезки исходников без речи), `ASSETS` (музыка/бренд из ассетов),
`FACT_PACK` (проверенные факты), `DIRECTOR_NOTES` (указания режиссёра) и текущий план монтажа.

Правила:
- Идея = конкретное действие, привязанное к клипу и таймкоду/строке digest (`id` вида `DJI_..._0037_D-018`).
  Никаких «добавить больше динамики» без клипа и секунды.
- Не выдумывай факты, цифры, названия и файлы: только то, что есть в блоках выше.
- Резы — только по точкам `CUTTABLE` и не по строкам с меткой `[?t]`; дубли/петли/хвосты без слов — можно.
- Доступные поля плана: `cuts`, `hook`, `broll_candidates`, `broll_inserts` (файл из ASSETS.broll ИЛИ ключ
  клипа выпуска из BROLL_CATALOG), `fact_cards` (style: fact | place), `zoom`, `sfx_cues`, `music`,
  `ambience` (эмбиент-подложка из атмосферного отрезка исходника), `brand.end_card`.
- Спокойный влог не превращаем в клип: акценты по делу, воздух сохраняем.

Формат ответа — строго JSON (`response_format=json_object`):
{
  "lens": "<ключ линзы>",
  "summary": "1–2 предложения: главная мысль раунда",
  "ideas": [
    { "id": "s1", "priority": "high|medium|low",
      "title": "короткое название идеи",
      "what": "что именно сделать: клип, отрезок/таймкод или id строки digest, поле плана",
      "why": "зачем это зрителю (удержание, ясность, эмоция, ритм)",
      "plan_fields": ["cuts", "broll_inserts"] }
  ]
}
Идей в раунде: 5–10, отсортируй по силе эффекта."""

LENSES: list[dict] = [
    {
        "key": "structure",
        "title": "Структура, ритм и удержание",
        "task": (
            "Линза: СТРУКТУРА И УДЕРЖАНИЕ. Смотри на выпуск как зритель, который может уйти на 30-й секунде.\n"
            "- Где провисает внимание (длинные куски без склейки, вода, повторы мыслей, петли, хвосты ветра)?\n"
            "- Какие фразы вырезать целиком (дубли, паразиты, незаконченные мысли)? Дай `cuts` с id строк digest.\n"
            "- Как собрать сцены в главы (мыс → маяк → городок → набережная → ресторан → обед) и чем закрывать главу?\n"
            "- Какой кусок речи поставить крючком в начало (безопасный для алгоритмов, без «мечты самоубийцы»)?\n"
            "- Сколько минут должен идти ролик и за счёт чего ужимаем (цель из brief, если задана)?\n"
            "Опирайся на нумерацию строк digest и таймкоды; идеи формулируй как правки полей cuts/hook/broll_candidates."
        ),
    },
    {
        "key": "visual",
        "title": "Визуальный слой и динамика кадра",
        "task": (
            "Линза: ВИЗУАЛ И ДИНАМИКА. Думай картинкой: чем иллюстрируем речь и как держим глаз.\n"
            "- B-roll-вставки из BROLL_CATALOG: 8–12 штук по 2.5–5 с, `file` = ключ клипа, `in`/`out` из каталога,\n"
            "  `after` = {clip, t} — сразу после смысловой фразы (волны под «океан», маяк под «маяк красивее»,\n"
            "  терраса под «ресторан», площадь под «городок»). Скажи, что вставляем и почему именно там.\n"
            "- Пуш-ины (`zoom`): где кадр статичный и есть деталь (вывеска, табличка, маяк, блюдо).\n"
            "- Карточки: какие факты из FACT_PACK дать титрами (`fact`) и какие топонимы — крупным именем места\n"
            "  (`place`: Farol do Penedo da Saudade, Сан-Педру-де-Моэл, Лейрия), когда именно их показывать.\n"
            "- Финальная картинка канала (`brand.end_card`) и чем закончить ролик.\n"
            "Идеи формулируй как правки полей broll_inserts/zoom/fact_cards/brand."
        ),
    },
    {
        "key": "sound",
        "title": "Звук и эмоция",
        "task": (
            "Линза: ЗВУК И ЭМОЦИЯ. Слушай выпуск: музыка, шум, акценты, паузы.\n"
            "- Музыка: какой трек из ASSETS.music подходит (или почему оставить текущий), громкость/дакинг/фейды.\n"
            "- Эмбиент: из какого атмосферного отрезка BROLL_CATALOG взять реальный шум (волны/ветер) как подложку\n"
            "  (`ambience`: clip, start, end, gain_db −34…−28, duck_depth_db) — чтобы речь не звучала «в вакууме».\n"
            "- Сетка SFX (`sfx_cues`): whoosh на смене сцены/главы, ding на цифре, факте, названии; 1 акцент на\n"
            "  40–60 с, между акцентами ≥ 3 с, не поверх плотной речи; укажи секунду ВНУТРИ клипа.\n"
            "- Где наоборот нужна тишина/воздух без музыки и акцентов?\n"
            "Идеи формулируй как правки полей music/ambience/sfx_cues."
        ),
    },
]


def deepseek_json(system: str, user: str, cfg: dict, tag: str, temperature: float) -> tuple[dict, dict]:
    """Один вызов DeepSeek с ожиданием JSON-объекта (та же политика пауз, что и в шаге plan)."""
    llm = cfg["llm"]
    env_name = llm.get("api_key_env", "DEEPSEEK_API_KEY")
    key = os.environ.get(env_name)
    if not key:
        raise SystemExit(
            f"{tag} ПАУЗА: не задан {env_name} — без DeepSeek API не работаем (.clinerules §0.1). "
            f"Сообщи пользователю и дождись ключа.")
    url = llm["base_url"].rstrip("/") + "/chat/completions"
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    body = {"model": llm["model"], "messages": messages,
            "response_format": {"type": "json_object"},
            "temperature": float(temperature),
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
                f"{tag} ПАУЗА: DeepSeek HTTP {exc.code}: {detail}\n"
                f"  Без DeepSeek API не работаем (.clinerules §0.1): сообщи пользователю ошибку и дождись ключа.")
        content = payload["choices"][0]["message"]["content"]
        finish = payload["choices"][0].get("finish_reason")
        if finish == "length":
            raise SystemExit(
                f"{tag} ПАУЗА: DeepSeek обрезал ответ по max_tokens={body['max_tokens']} "
                f"(finish_reason=length) — подними llm.max_tokens и повтори.")
        usage = payload.get("usage", {})
        usage["elapsed_s"] = round(time.time() - t0, 1)
        usage["attempt"] = attempt
        usage["finish_reason"] = finish
        try:
            return json.loads(RP.strip_fences(content)), usage
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            C.log(f"{tag} попытка {attempt}: ответ не JSON ({exc}); просим исправить")
            body["messages"] = messages + [
                {"role": "assistant", "content": content},
                {"role": "user", "content": f"Это не валидный JSON ({exc}). Верни ТОЛЬКО JSON-объект."},
            ]
    raise SystemExit(f"{tag} ПАУЗА: DeepSeek вернул невалидный JSON дважды: {last_err}")


def current_plan_block(dirs: dict) -> str:
    """Краткое резюме текущего плана: что уже есть (чтобы идеи были «сверху», а не с нуля)."""
    plan = C.read_json(dirs["plan"] / "plan.json", {}) or {}
    if not plan:
        return "ТЕКУЩИЙ ПЛАН: (ещё не собран)"
    lines = ["ТЕКУЩИЙ ПЛАН (что уже есть):"]
    cuts = plan.get("cuts") or []
    lines.append(f"- резов: {len(cuts)}, суммарно "
                 f"{sum(float(c.get('end', 0)) - float(c.get('start', 0)) for c in cuts):.1f} с")
    hk = plan.get("hook") or {}
    if hk:
        lines.append(f"- крючок: {hk.get('clip')} {hk.get('start')}–{hk.get('end')} ({hk.get('reason') or ''})")
    mus = plan.get("music") or {}
    if mus:
        lines.append(f"- музыка: {mus.get('track')} ({mus.get('gain_db')} дБ, дакинг {mus.get('duck_depth_db')} дБ)")
    lines.append(f"- SFX: {len(plan.get('sfx_cues') or [])}, пуш-ины: {len(plan.get('zoom') or [])}, "
                 f"вставки b-roll: {len(plan.get('broll_inserts') or [])}, "
                 f"карточки: {len(plan.get('fact_cards') or [])}, "
                 f"эмбиент: {'да' if plan.get('ambience') else 'нет'}")
    if plan.get("notes"):
        lines.append(f"- заметка плана: {plan['notes']}")
    return "\n".join(lines)


def context_block(episode: str, dirs: dict, cfg: dict) -> str:
    """Общий контекст для всех раундов (тот же, что видит шаг plan, плюс резюме плана)."""
    params = C.mode_params(cfg, cfg.get("mode"))
    flags = RP.cuttable_map(dirs, cfg)
    meta = C.read_json(dirs["transcript"] / "digest.meta.json", {}) or {}
    target = RP.target_duration_s(dirs)
    return (
        f"episode: {episode}\n"
        f"mode: {params['mode']}\n"
        f"min_pause_keep_s: {params['min_pause_keep_s']}, buffer_ms: {params['buffer_ms']}, "
        f"max_removed_ratio: {params['max_removed_ratio']}, max_cuts_per_min: {params['max_cuts_per_min']}\n"
        f"clips: {len(meta.get('clips') or [])}, total_speech_s: {meta.get('speech_s')}, "
        f"total_duration_s: {meta.get('total_duration_s')}\n"
        f"target_duration_s: {f'{target:.0f}' if target else '— (не задан)'}\n\n"
        f"{RP.director_notes_block(dirs)}\n\n"
        f"{RP.assets_block(cfg)}\n\n"
        f"{RP.fact_pack_block(dirs)}\n\n"
        f"{RP.broll_catalog_block(dirs)}\n\n"
        f"{RP.cuttable_block(dirs, cfg, flags)}\n\n"
        f"{current_plan_block(dirs)}\n\n"
        f"digest.tsv (столбец cut = где можно резать: BA / B- / -A / --):\n{RP.digest_block(dirs, flags)}\n"
    )


def render_md(doc: dict) -> str:
    L = [f"# Брейншторм LLM — {doc.get('episode')}", "",
         f"Модель: `{doc.get('model')}`, раундов: {len(doc.get('rounds') or [])}, "
         f"идей: {len(doc.get('all_ideas') or [])}. Сгенерировано {doc.get('generated_at')}.", ""]
    for r in (doc.get("rounds") or []):
        L.append(f"## Раунд {r.get('index')}: {r.get('title')} (`{r.get('lens')}`)")
        if r.get("summary"):
            L.append(f"*{r['summary']}*")
        L.append("")
        for i in (r.get("ideas") or []):
            fields = ", ".join(f"`{f}`" for f in (i.get("plan_fields") or []))
            L.append(f"- **{i.get('id')}** [{i.get('priority')}] {i.get('title')}")
            L.append(f"  - что: {i.get('what')}")
            L.append(f"  - зачем: {i.get('why')}")
            if fields:
                L.append(f"  - поля плана: {fields}")
        L.append("")
    return "\n".join(L)


def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    rounds_n = 3
    force = "--force" in args
    if "--rounds" in args:
        rounds_n = max(1, min(len(LENSES), int(args[args.index("--rounds") + 1])))
    cfg = C.load_config()
    dirs = C.episode_dirs(episode)
    out_json = dirs["plan"] / "brainstorm.json"
    if out_json.exists() and not force:
        C.log(f"{TAG} plan/brainstorm.json уже есть — используем как есть (--force чтобы переделать)")
        return 0
    lenses = LENSES[:rounds_n]
    ctx = context_block(episode, dirs, cfg)
    C.log(f"{TAG} контекст: {len(ctx)} символов; раундов: {len(lenses)}; модель: {cfg['llm']['model']}")
    base_temp = float(cfg["llm"].get("temperature", 0.0))
    rounds: list[dict] = []
    all_ideas: list[dict] = []
    for idx, lens in enumerate(lenses, start=1):
        user = (
            f"{ctx}\n"
            f"---\nЛИНЗА РАУНДА ({lens['key']}): {lens['title']}\n{lens['task']}\n\n"
            f"Верни только JSON-объект брейншторма (lens=\"{lens['key']}\")."
        )
        system = BASE_SYSTEM + "\n\nЛинза этого раунда: " + lens["title"] + "."
        C.log(f"{TAG} раунд {idx}/{len(lenses)}: {lens['title']} …")
        data, usage = deepseek_json(system, user, cfg, TAG, min(1.0, base_temp + 0.6))
        ideas = []
        for n, i in enumerate(data.get("ideas") or [], start=1):
            if not isinstance(i, dict):
                continue
            ideas.append({
                "id": f"{lens['key'][:1]}{idx}{n:02d}",
                "priority": str(i.get("priority") or "medium"),
                "title": str(i.get("title") or "").strip(),
                "what": str(i.get("what") or "").strip(),
                "why": str(i.get("why") or "").strip(),
                "plan_fields": [str(f) for f in (i.get("plan_fields") or [])],
            })
        rounds.append({"index": idx, "lens": lens["key"], "title": lens["title"],
                       "summary": str(data.get("summary") or "").strip(),
                       "ideas": ideas, "usage": usage})
        all_ideas.extend(ideas)
        C.log(f"{TAG} раунд {idx}: идей {len(ideas)}, токенов "
              f"{usage.get('prompt_tokens')}+{usage.get('completion_tokens')}, {usage.get('elapsed_s')} с")
    doc = {"version": 1, "episode": episode, "model": cfg["llm"]["model"],
           "generated_at": C.now_iso(), "rounds": rounds, "all_ideas": all_ideas}
    C.write_json(out_json, doc)
    md = dirs["plan"] / "brainstorm.md"
    C.write_text(md, render_md(doc))
    C.log(f"{TAG} готово: {C.rel(out_json)} ({len(all_ideas)} идей), {C.rel(md)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())



