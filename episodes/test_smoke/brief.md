---
episode: test_smoke
title: "SMOKE-ТЕСТ пайплайна (синтетика, не для публикации)"
language: ru
mode: vlog_keep_air
fps: 30
date: 2026-12-26
sources:
  - episodes/test_smoke/fixtures/smoke_01.mp4
  - episodes/test_smoke/fixtures/smoke_02.mp4
---

# Brief — test_smoke

**Синтетический фикстур для проверки пайплайна.** Реальные 4K-исходники не используются.

## Что внутри
- `fixtures/smoke_01.mp4` (1280x720, 30 fps, ~27 с): русская речь (TTS Microsoft Irina) из 6 фраз с паузами
  0.45 / 0.6 / **1.4** / 0.45 / 0.5 с. Специально заложены дефекты:
  - фраза 4 повторяет фразу 2 (дубль → `duplicate`);
  - фраза 3 начинается со слов-паразитов «Ну, э-э, короче» (→ `filler`);
  - пауза 1.4 с между фразой 3 и 4 (→ `long_pause`, но в `vlog_keep_air` её режем максимум на 1.0 с).
- `fixtures/smoke_02.mp4` (6 с): картинка SMPTE-бары + тихий шум и два «железных» щелчка без речи
  (→ `broll_candidate`).

## Ожидаемый результат smoke-теста
1. `check_setup.py` — всё `[ok]`.
2. `prep_audio.py` — 2 клипа, у `smoke_02` речь = щелчки, тихие окна вокруг них.
3. `transcribe.py` (Vibe) — слова по `smoke_01`, галлюцинации на `smoke_02` отфильтрованы.
4. `build_digest.py` — `digest.tsv` с `speech` / `long_gap` / `broll_candidate`.
5. `validate_plan.py` (строго) — план с заведомо плохим резом **отклоняется** (exit 1).
6. `validate_plan.py --fix` — авто-snap, плохой рез отброшен, `plan.resolved.json` создан (exit 0).
7. `to_fcpxml.py` — FCPXML 1.9, самопроверка (XML, длительность, URI) OK.

## Что не трогать
- Всё, что в `episodes/test_smoke/fixtures/` — фикстура, руками не править.
