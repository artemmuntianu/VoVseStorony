# ВоВсеСтороны — пайплайн автомонтажа влога

Набор скриптов и контрактов для полуавтоматического монтажа YouTube-влога (русский язык,
исходники 4K с iPhone / 1080p с DJI) с финальной доводкой в **DaVinci Resolve**.

Пайплайн: аудио-разметка → локальная расшифровка (whisper.cpp/Vulkan) → сжатый дайджест →
**монтажный план от LLM (DeepSeek, один вызов на выпуск): резы, b-roll, музыка, SFX, пуш-ины, вставки,
карточки с фактами из интернета, крючок в начале, финальная карточка канала** → валидация плана по реальной
тишине и инвентарю ассетов → рендер карточек-титров → экспорт таймлайна в `FCPXML 1.9` + `SRT` + маркеры
B-roll + FX-слой (пуш-ины, SFX, музыкальная подложка) → черновик 480p для отсмотра.

Роли: **LLM — монтажёр, агент — директор** (ассеты `tooling/assets.json`, проверенные факты
`episodes/<id>/facts.md`, контроль чисел). Факты для карточек агент берёт из первоисточников (Википедия и т.п.),
LLM только формулирует текст и выбирает место в таймлайне.

**Философия монтажа (`vlog_keep_air`):** воздух и паузы — часть стиля. Паузы короче 0.8 с не режем,
буфер вокруг реза 250–400 мс, удаляется не более 35 % речи, резов не более 10/мин.
Режем только дубли, оговорки, «э-э/эм», техбрак и длинные паузы.

## Что нужно на машине

| | |
|---|---|
| ОС | Windows 11 (скрипты кросс-платформенные, пути — через `pathlib`) |
| Python | 3.14+ (stdlib; `numpy`, `Pillow` — опционально) |
| ffmpeg | 7+ (`ffprobe`, `libx264`, `aac`, `lavfi`, `ebur128`) |
| ASR | [Vibe CLI](https://github.com/thewh1teagle/vibe) `vibe-server.exe` + модель `ggml-large-v3-turbo.bin` |
| VAD | `tooling/models/ggml-silero-vad.bin` (silero v6.2.0) — в репозиторий не входит, скачать отдельно |
| LLM | DeepSeek API, переменная окружения `DEEPSEEK_API_KEY` |
| NLE | DaVinci Resolve (импорт `FCPXML`) |

Проверить готовность окружения:

```powershell
python skills/video-edit/scripts/check_setup.py
```

## Быстрый старт

```powershell
# 1. Прокси 480p + контактные листы (для отсмотра исходников; в экспорт НЕ идут)
python skills/video-edit/scripts/make_proxies.py <episode_id> --sheets

# 2. Полный пайплайн выпуска
python skills/video-edit/scripts/run_pipeline.py <episode_id>
#    setup → prep → transcribe → digest → plan → teaser → validate → cards → export
#    флаги: --steps prep,digest   --force   --no-llm (только по явной команде пользователя)
```

**DeepSeek API обязателен.** Шаг `plan` делает один вызов LLM; без валидного ключа выпуск не собирается.
Если ключа нет, он отклонён (HTTP 401/403), таймаут или лимит — пайплайн печатает `[plan] ПАУЗА: …`
и останавливается; агент обязан сообщить пользователю ошибку и ждать (`.clinerules` §0.1).
Проверить ключ: `python skills/video-edit/scripts/check_setup.py` (делает GET `/models`).
Ручной `plan/plan.json` (схема — `skills/video-edit/schema.edit-plan.json`) — только по явной команде
пользователя, флаг `--no-llm`.

## Структура репозитория

```
.clinerules                   правила работы агента в этом проекте
CONTEXT.md                    паспорт канала, железо, статус выпусков
skills/video-edit/
  SKILL.md                    контракт пайплайна
  schema.edit-plan.json       JSON-схема плана резов
  scripts/
    run_pipeline.py           оркестратор шагов
    prep_audio.py             WAV 16 кГц mono, 10-мс RMS-слайсы, порог тишины, регионы речи, LUFS
    transcribe.py             Vibe CLI + VAD + фильтры галлюцинаций
    build_digest.py           digest.tsv — единственный вход для LLM
    brainstorm.py             3 раунда брейншторма LLM (структура/визуал/звук) → plan/brainstorm.json|md
    teaser.py                 тизер (холодное открытие): 4–6 кадров 5–10 с из оставленного материала
    subs_chapters.py          субтитры RU + главы для таймлайна, отредактированного в Resolve (Lua: маркеры + Subtitle)
    validate_plan.py          snap резов к тишине, анти-«пылесос», plan.resolved.json, edit-plan.md
    to_fcpxml.py              FCPXML 1.9 + SRT + маркеры + манифест
    fx_audio.py               музыкальная подложка с дакингом, эмбиент из исходника, синтез SFX
    make_cards.py             инфо-карточки-оверлеи: PNG RGBA (панель внизу кадра) + alpha-mov для Resolve
    make_proxies.py           480p-прокси и контактные листы 3×3
    render_draft.py           черновик mp4 (480p, с прокси) по manifest.json — быстрый отсмотр до Resolve
    to_resolve.py             нативный .drp: генерирует Lua-сборку для запуска внутри Resolve
    check_setup.py            проверка окружения
    _common.py                общие утилиты
tooling/
  assets.json                 инвентарь ассетов: музыка, b-roll, брендинг (LLM выбирает только отсюда)
  pipeline.config.json        режимы монтажа, пороги, настройки FX, оформление карточек
  requirements.txt            опциональные зависимости
  prompts/deepseek_cut_plan.md  системный промпт для шага plan
  templates/brief.template.md   шаблон паспорта выпуска
episodes/<id>/                артефакты выпуска (см. ниже)
```

### Артефакты выпуска

```
episodes/<id>/
  brief.md                      паспорт выпуска: цель, источники, заметки
  proxy/<key>_480p.mp4          480p-прокси для отсмотра (в экспорт НЕ идут)
  proxy/sheets/<key>.jpg        контактный лист 3×3
  transcript/audio_index.json   пороги тишины, регионы речи, тихие окна, LUFS
  transcript/digest.tsv         сжатый индекс речи для LLM
  facts.md                      проверенные факты для карточек (FACT_PACK, с источниками)
  cards/<id>.png                инфо-карточки-оверлеи 1920x1080 RGBA (+ <id>_alpha.mov — ProRes 4444 с альфой для Resolve)
  plan/brainstorm.json|md       3 раунда брейншторма LLM (идеи → промпт шага plan)
  plan/plan.json                план монтажа (ответ LLM, v1.1)
  plan/teaser.json              тизер: выбранные кадры, логика, модель/usage (шаг teaser)
  plan/plan.resolved.json       после snap к тишине и анти-«пылесоса»
  plan/validation.json          ошибки/предупреждения/гарды
  plan/edit-plan.md             человекочитаемый план: причина каждого реза, Δ в мс
  export/<id>.fcpxml            таймлайн для DaVinci Resolve
  export/<id>.srt               субтитры под YouTube
  export/<id>_subs_ru.srt       субтитры RU по таймлайну после ручных правок в Resolve (subs_chapters.py)
  export/chapters_youtube.txt   главы для описания ролика (0:00 Название …) — их подхватывает YouTube
  plan/chapters.json            главы: границы, названия, usage LLM
  export/timeline_dump.json     карта текущего таймлайна из Resolve (in-points; Lua vovs_dump_<id>)
  export/resolve_subs_chapters.lua  Lua: жёлтые маркеры-главы + дорожка Subtitle (меню vovs_subs_<id>)
  export/manifest.json          сегменты, кадры, sha256, маркеры, версии
  export/markers.csv            B-roll маркеры
  export/fx.json                отчёт FX-слоя
  export/resolve_build.lua      Lua-сборка проекта внутри Resolve (to_resolve.py --emit-lua)
  media/resolve/<id>.drp        нативный проект Resolve (после запуска Lua из меню Scripts)
  draft/<id>_draft_480p.mp4     черновик для отсмотра (render_draft.py, с прокси; в Resolve не идёт)
  draft/draft.json              отчёт рендера: сегменты, длительности, сверка с таймлайном
```

## Что НЕ хранится в git

См. `.gitignore`: `media/` (сырые клипы, музыка, b-roll — десятки ГБ), `archive/` (готовые экспорты,
обложки), `tooling/.venv/`, `tooling/models/` (веса моделей), промежуточные `transcript/audio/`,
`transcript/slices/`, прокси-видео и контактные листы, логи прогонов.

Исключение — фикстуры `episodes/test_smoke/fixtures/` (~7.7 МБ): нужны, чтобы smoke-выпуск
воспроизводился из чистого клона.

## Правила работы (для агента и человека)

Полный свод — `.clinerules`. Ключевое:

- `media/raw/**` — только чтение: никаких переименований, удалений, записи.
- Все результаты выпуска — только в `episodes/<id>/`.
- Таймкоды не выдумываются: только из `transcript/digest.tsv` и `transcript/audio_index.json`.
- Визуальный контакт с исходниками — только через 480p-прокси и контактные листы.
- Один выпуск = один вызов LLM; в API уходит только `digest.tsv` + системный промпт.

## Лицензия

Личный проект; код без публичной лицензии (all rights reserved) — если нужно иначе, добавьте `LICENSE`.
