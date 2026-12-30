---
name: video-edit
description: >-
  Локальный детерминированный пайплайн чернового монтажа (rough cut) для YouTube-влога о жизни:
  русский язык, 4K-исходники iPhone (.MOV), финальный монтаж в DaVinci Resolve.
  Речь распознаётся локально (Vibe CLI → whisper.cpp/Vulkan), план резов делает DeepSeek API
  по сжатому digest.tsv (один вызов), резы снaпятся к реальной тишине (10 мс), экспорт — FCPXML 1.9
  с абсолютными путями и маркерами B-roll. Заменяет чтение тяжёлых медиа в контексте.
license: MIT (internal)
compatibility: >-
  Python 3.10+ (stdlib, numpy опционально), ffmpeg/ffprobe 6+, Vibe 3.x (vibe-server.exe) с
  ggml-моделью Whisper, DeepSeek API (только шаг plan).
allowed-tools: Bash(python:*) Bash(ffmpeg:*) Bash(ffprobe:*) Read Write Edit
---

# video-edit — контракт пайплайна

## Что это
Один выпуск = папка `episodes/<id>/`. Пайплайн превращает сырые 4K-клипы в **таймлайн для Resolve**:

```
prep → transcribe → digest → brainstorm(3×LLM, опц.) → plan(LLM) → teaser(LLM, опц.) → validate(snap)
     → cards(PNG-титры) → export(FCPXML + SRT + manifest + FX-звук) → resolve(Lua-сборка .drp в Resolve)
```

**Роли (с v1.1):** DeepSeek — монтажёр (резы, b-roll, музыка, SFX, пуш-ины, вставки, карточки с фактами,
крючок, финальная карточка), агент — директор (ассеты `tooling/assets.json`, факты `episodes/<id>/facts.md`,
проверка чисел). Раньше (v1.0) LLM решал только резы и b-roll, а музыку/SFX/пуш-ины задавал конфиг.

Запуск: `python skills/video-edit/scripts/run_pipeline.py <id> [--steps ...] [--force] [--no-llm]`.
Без DeepSeek API пайплайн останавливается на шаге `plan` (см. правило 12 ниже).

## Правила, которые не обсуждаются
1. **Исходники не меняем.** `media/raw/**` — read-only. Все артефакты — в `episodes/<id>/`.
2. **Режем только в тишине.** Точка реза — самый тихий 10-мс слайс внутри «тихого окна» (quiet run),
   найденного по RMS-слайсам самого аудио. Таймкоды слов Whisper — не место реза, а «какие слова».
3. **Нет плана — нет реза.** Сначала `plan/plan.json` (LLM), потом `validate_plan.py`, потом экспорт.
4. **Таймкоды не выдумываются.** LLM видит только `digest.tsv` и ссылается на его `id`.
5. **Один вызов DeepSeek на выпуск.** Вход — `digest.tsv` + системный промпт; выход — JSON по
   `schema.edit-plan.json` (`response_format=json_object`, `temperature=0`).
6. **Никаких кадров (vision) в LLM по умолчанию.**
7. **Воздух сохраняем** (`vlog_keep_air`): паузы < 0.8 с не режем, буфер 250–400 мс, дубли/оговорки — режем.
8. **Анти-«пылесос».** Удалено ≤ 35 % (warn 25 %), резов ≤ 10/мин, оставляемый кусок ≥ 0.6 с — иначе exit 1.
9. **FCPXML — только с абсолютными `file:///` URI** (UTF-8 percent-encoding; в пути кириллица).
10. **Проверять результат числами**: длительности, кадры, пересечения с речью, маркеры — до человека.
11. **Визуальный отсмотр — только по прокси** (`episodes/<id>/proxy/*_480p.mp4` + `proxy/sheets/*.jpg`).
    Прокси нет — сначала `make_proxies.py <episode> --sheets`, потом смотреть. Исходники в `media/raw/**`
    для просмотра не открывать; в план/экспорт идут только они (никогда не прокси).
12. **Без DeepSeek API не работаем.** План резов делает только LLM (шаг `plan`). Нет ключа / HTTP 401 /
    таймаут / лимит / дважды невалидный JSON → **пауза**: сообщить пользователю ошибку и ждать;
    не писать `plan.json` руками, не запускать `validate`/`export`/черновик, не использовать `--no-llm`.
    Ручной план — только по явной команде пользователя. Проверка ключа: `check_setup.py` (GET /models).

## Артефакты выпуска
| Файл | Что |
|---|---|
| `brief.md` | паспорт выпуска (front matter: `language`, `mode`, `fps`, `sources:`) |
| `facts.md` | **FACT_PACK**: проверенные факты для карточек с источниками (пишет агент-директор) |
| `cards/<id>.png` | инфо-карточка-оверлей 1920x1080 RGBA (`make_cards.py`; + `cards/<id>_alpha.mov` для Resolve) |
| `proxy/<key>_480p.mp4` | 480p-прокси для отсмотра (`make_proxies.py`; **в экспорт не идут**) |
| `proxy/sheets/<key>.jpg` | контактный лист 3×3 по прокси |
| `transcript/audio_index.json` | пороги тишины, регионы речи, тихие окна, LUFS, sha256, fps |
| `transcript/audio/<key>.16k.wav` | 16 кГц mono (для ASR; в `.clineignore`) |
| `transcript/slices/<key>.db.json.gz` | dB каждого 10-мс окна |
| `transcript/words/<key>.json` | слова с таймкодами + статистика фильтрации |
| `transcript/transcript.json/.txt` | склейка по всем клипам |
| `transcript/digest.tsv` | **вход для LLM** (TSV: id, clip, in, out, dur, gap_after, kind, text) |
| `plan/plan.json` | ответ LLM (схема) |
| `plan/plan.resolved.json` | после snap + гардов |
| `plan/validation.json` | ошибки/предупреждения/статистика |
| `plan/edit-plan.md` | человекочитаемый план (причина каждого реза, Δ в мс) |
| `export/<id>.fcpxml` | таймлайн для DaVinci Resolve (FCPXML 1.9) |
| `export/<id>.srt` | субтитры под YouTube (по оставшейся речи) |
| `export/<id>_subs_ru.srt` | субтитры по **фактическому** таймлайну Resolve (после ручных правок; `subs_chapters.py`) |
| `export/chapters_youtube.txt` | главы для описания ролика (`0:00 Название`), YouTube-совместимый блок |
| `plan/chapters.json` | главы: границы (кадры/секунды), названия, заметки, usage LLM |
| `export/timeline_dump.json` | карта текущего таймлайна из Resolve (in-points есть только у Resolve) |
| `export/resolve_dump_timeline.lua` | Lua-дамп таймлайна → меню `vovs_dump_<id>` (только читает) |
| `export/resolve_subs_chapters.lua` | Lua: жёлтые маркеры-главы + дорожка Subtitle с импортом SRT → меню `vovs_subs_<id>` |
| `export/<id>_music_bed.wav` | FX: музыкальная подложка (loop, gain, дакинг под речь, fade in/out) → A2 |
| `export/<id>_sfx.wav` | FX: дорожка SFX по таймкодам (whoosh/pop/ding) → A3 |
| `export/sfx/*.wav` | FX: синтезированные сэмплы (whoosh / pop / ding) |
| `export/fx.json` | FX: что и где стоит (таймкоды, уровни, sha256, дакинг) |
| `export/manifest.json`, `markers.csv`, `timeline.csv`, `IMPORT_TO_RESOLVE.md` | манифест и памятка |

## Скрипты
| Скрипт | Назначение | Ключевые флаги |
|---|---|---|
| `check_setup.py` | проверка окружения (python, ffmpeg, Vibe, модель, GPU, диск) | `--json` |
| `make_proxies.py` | 480p-прокси выпуска для отсмотра + контактные листы 3×3 (идемпотентно, сверяет длительности) | `--sheets`, `--force`, `--source-dir`, `--height`, `--crf`, `--clip`, `--jobs` |
| `prep_audio.py` | WAV 16 кГц, 10-мс RMS, порог p10/p90, речь, тихие окна, LUFS | `--clip`, `--recompute`, `--no-wav` |
| `transcribe.py` | локальный ASR (Vibe CLI / faster-whisper), фильтр галлюцинаций | `--backend`, `--clip`, `--gpu-device`, `--no-gpu`, `--vad-model`, `--import-words`, `--no-drop` |
| `build_digest.py` | сжатый TSV-индекс для LLM | `--max-chars` |
| `brainstorm.py` | **3 раунда брейншторма LLM** (структура / визуал / звук) → `plan/brainstorm.json|md`; идеи уходят в промпт `plan` блоком `BRAINSTORM_IDEAS` | `--rounds N`, `--force` |
| `teaser.py` | **тизер (холодное открытие)**: 1 вызов DeepSeek по `KEPT_MATERIAL` → `plan/plan.json.teaser` (4–6 кадров, 5–10 с, разные сцены, без спойлеров; `hook` снимается) + `plan/teaser.json` + whoosh на выходе в `fx.json` | `--force` |
| `validate_plan.py` | схема + snap к тишине + анти-«пылесос» | `--fix`, `--mode`, `--plan` |
| `drp_edit.py` | **прямая правка таймлайна в `.drp`** (без FCPXML и без Resolve-скриптов): `list`, `cut --from --to` (ripple-рез: обрезка/удаление/разрез куска клоном с новым DbId+GUID, снятие переходов, сдвиг), `selftest` (round-trip XML канонически совпадает). `<In>N\\|HEX</In>` = целая часть кадра + дробная (double LE) — in-point куска |
| `review.py` | **«глаза»**: кадры ролика/прокси → подписанные контактные листы `review/sheet_XX.jpg` + `index.md` (`--step`, `--range`, `--times`, `--tile`, `--src draft\\|proxy\\|PATH`) |
| `subs_chapters.py` | **субтитры RU + главы для отредактированного в Resolve таймлайна**: `--emit-dump` (Lua-дамп) → `export/<id>_subs_ru.srt`, `plan/chapters.json` (1 вызов DeepSeek), `export/chapters_youtube.txt`, Lua-применение (маркеры + дорожка Subtitle). Только добавляет, ничего не двигает | `--emit-dump`, `--force` |
| `make_cards.py` | инфо-карточки-оверлеи (`fact_cards`) → PNG RGBA 1920x1080 + `<id>_alpha.mov` (ProRes 4444) в `cards/` | `--force` |
| `to_fcpxml.py` | FCPXML 1.9 + SRT + manifest + маркеры + FX-слой | `--resolved`, `--out` |
| `render_draft.py` | черновик для отсмотра (480p, прокси по умолчанию; карточки/вставки тоже) | `--from-source`, `--height`, `--crf`, `--preset`, `--out`, `--no-audio-fx`, `--no-zoom`, `--dry-run` |
| `fx_audio.py` | FX-звук: синтез SFX + музыкальная подложка с дакингом (пересобрать без экспорта) | `<episode>` |
| `run_pipeline.py` | оркестратор + вызов DeepSeek | `--steps`, `--force`, `--no-llm` |

## Как устроен snap (главное)
1. `prep_audio.py` считает `db[i]` — RMS каждого 10-мс окна (моно 16 кГц).
2. Порог тишины измеряется на этом же файле: `floor = p10`, `voice = p90` (по окнам выше −80 dBFS),
   `th = max(floor + 0.4·(voice − floor), voice − 30)`.
3. Регионы речи: окна ≥ th, склейка пауз < 120 мс, выброс «блипов» < 80 мс.
4. `quiet_runs` — дополнение к речи (≥ 60 мс) с `min_db`, `mean_db`, `min_at` (самый тихий слайс).
5. `validate_plan.py` для каждой границы реза ищет в пределах ±`snap_search_ms` (300 мс) самый тихий
   10-мс слайс внутри quiet run → это и есть точка реза. Если после snap рез короче `min_removal_s` (0.4 с)
   или задевает речь — рез отклоняется (в `--fix`) либо это ошибка (в строгом режиме).

## Порог режима `vlog_keep_air`
`min_pause_keep_s=0.8`, `buffer_ms=300`, `min_removal_s=0.4`, `min_keep_segment_s=0.6`,
`max_removed_ratio=0.35` (warn 0.25, **по словам речи**), `max_cuts_per_min=10`, `snap_tolerance_ms=45`,
`fade_ms=4`, `lufs_target=-14`.

## Гарды валидатора
- `long_pause` — только тишина внутри окна; вырезать ≤ `gap − 0.8 с`.
- `duplicate|retake|stumble|filler|tech` — границы в тишине, речь внутри ожидаема, покрытие сверяется
  с `evidence` (речевые строки digest без `[?t]`).
- Анти-«пылесос» — по удалённым **словам** (≤ 35 %). Хронометраж b-roll можно сокращать свободно:
  клип без речи (60–100 с) → один рез `tech`, оставляющий 5–10 с (правило есть в промпте DeepSeek).
- Рез «в край» клипа (start ≤ 0.15 с / end в 0.15 с от конца) тишины не требует.
- **Фолбэк границ, когда тишины нет** (шумные клипы): (1) пауза между словами Whisper (`word_gap_snap`,
  ±`snap_search_ms`); (2) для речи в сплошном шуме — граница слова (`word_edge_snap`); (3) `kind: tech`
  по окну, где **нет речевых строк digest** (ветер/шум/запас b-roll/целый дубль-клип) — границы берутся как
  есть, без требования тишины. Всё это пишется в `warnings`, статус остаётся `ok`/`snapped`.
- `tech`-рез не проверяется на покрытие `evidence` (это техбрак: хвост ветра, лишний клип, запас b-roll).
- Пересекающиеся резы сливаются (`--fix`), кусок < 0.6 с без речи втягивается в соседний рез.
- Анкор вставки/карточки подтягивается к ближайшему тихому окну в радиусе 4 с (`after_t_snapped`),
  чтобы разрез куска не пришёлся на середину слова.

## План монтажа v1.1 (LLM — монтажёр)

Все поля ниже необязательные (планы v1.0 валидны без них); валидируются `validate_fx_fields()` и
пробрасываются в `plan.resolved.json`, `fx_audio.py`, `to_fcpxml.py`, `make_cards.py`:

| Поле | Что | Проверки |
|---|---|---|
| `teaser` | **тизер (холодное открытие)**: `[{clip, start, end, note}]` — нарезка лучших кусков в самое начало ролика (материал остаётся и на своих местах). Канон: 4–6 кадров по 0.8–2.5 с, суммарно 5–10 с (жёстко ≤ 12), разные сцены, кадры к концу короче, без спойлеров; заменяет `hook` | 2–8 кадров, каждый 0.7–3.0 с, сумма 5–12 с, окна внутри оставленного материала (`keep`), предупреждения по канону |
| `hook` | крючок (cold open): кусок речи 1.5–15 с в начало таймлайна, материал остаётся и на месте | клип из audio_index, окно внутри клипа, длина 1.5–15 с |
| `music` | `track` из `tooling/assets.json → music`, `gain_db` −36…−8, `duck_depth_db` 0…18, `fade_in/out_s` 0…8 | файл существует, трек в списке, диапазоны |
| `ambience` | `{clip, start, end, gain_db, duck_depth_db, fade_in/out_s}` — эмбиент-подложка из атмосферного отрезка исходника (`BROLL_CATALOG`); `gain_db` = **целевой RMS** подложки в dBFS (−44…−16) | клип из audio_index, отрезок 2–60 с внутри клипа, диапазоны |
| `sfx_cues` | `{clip, t(clip-time), kind: whoosh\|pop\|ding, gain_db}` | клип/t в пределах клипа, kind из списка, ≤ 40 шт. |
| `zoom` | `{clip, start, end, scale 1.0–1.25}` — окно пуш-ина | окно внутри клипа, ≤ 30 шт. |
| `broll_inserts` | `{id, file, in, out, after{clip,t}}` — `file` = файл `media/broll` **или ключ клипа выпуска** (`BROLL_CATALOG`) — вставка из исходника | файл существует и видео, отрезок 0.4–15 с в границах файла, anchor внутри клипа |
| `fact_cards` | `{id, style: fact\|place, title, text ≤ 220, duration_s 1.5–6, after{clip,t}, source}` — **инфо-карточка-оверлей** (полупрозрачная панель внизу кадра поверх идущего видео, PNG RGBA + `<id>_alpha.mov` для Resolve; таймлайн не прерывает) | id уникальны, текст/длительность, anchor внутри клипа |
| `brand.end_card` | `{asset (media/brand), duration_s}` — финальная картинка | только файлы из `assets.json → brand` (CTA-оверлей shorts — нельзя) |

Поведение:
- `sfx_cues` (непустой) **отключает** авто-SFX конфига (`at_start`, `at_clip_changes`) — все акценты задаёт LLM;
  `t` переводится clip-time → timeline-time (`fx_audio.map_clip_cues`), точка в вырезанном куске отбрасывается.
- `zoom` из плана имеет приоритет над авто-пуш-ином по b-roll (`to_fcpxml.zoom_map` берёт max scale).
- `music` из плана перекрывает `cfg.fx.audio.music` (трек/гейн/дакинг/фейды).
- **`teaser` → первые сегменты таймлайна** (до основного материала): `seg["teaser"] = true`, дальше материал
  идёт как обычно (дубли не вырезаются — тизер это анонс). `hook` при наличии тизера не ставится.
  Субтитры (`SRT`), маркеры b-roll и clip-time SFX (`sfx_cues`) на тизерные сегменты не распространяются;
  музыка при тизере входит с 0 с коротким фейд-ином (≤ 0.5 с), на выходе из тизера — whoosh из `fx.json`
  (`note: "teaser→main"`, ставит `teaser.py`).
- `hook`, `broll_inserts`, `brand.end_card` становятся сегментами таймлайна (`kind`: `src|insert|still`);
  FCPXML ссылается на 4K-исходники, финальная картинка — на файл из `media/brand`.
- **`fact_cards` — оверлеи, а не сегменты**: PNG с прозрачным фоном (панель внизу кадра) кладётся поверх
  идущего видео: в FCPXML — connected clip `lane="1"`, в черновике — `overlay=…:enable='between(t,a,b)'`,
  в Resolve — клип с альфой (`cards/<id>_alpha.mov`, ProRes 4444) на V2. Длительность таймлайна они
  не меняют (раньше были полноэкранными стоп-кадрами и «выключали» видео на 2.5–3.5 с).
  `manifest.json → overlays[]` = `{id, key, start_s, dur_s, start_frames}`.
- `run_pipeline.py` кладёт в промпт `ASSETS` (инвентарь из `tooling/assets.json`), `FACT_PACK`
  (`episodes/<id>/facts.md`), `CUTTABLE` и 9-й столбец `cut` (`BA`/`B-`/`-A`/`--`) в digest — где валидатор
  реально найдёт тишину. Строки `--` (ветер/шум) резать нельзя.
- Строгий режим для LLM-планов почти всегда падает (Δ границ > 45 мс), штатный путь — `run_pipeline.py` сам
  делает `--fix` (авто-snap + отбрасывание невозможных резов) и пишет `plan/validation.fix.json`.

## ASR: Vibe (по умолчанию)
`vibe-server.exe transcribe <ggml-модель> <wav> --word-timestamps -l ru --temperature 0 --beam-size 5 --vad-model tooling/models/ggml-silero-vad.bin --gpu-device 0`
→ stdout: `[hh:mm:ss.mmm --> hh:mm:ss.mmm] слово` (по слову на строку). **`--prompt` не передаётся**: он ломает
VAD-привязку таймкодов (слова растягиваются на паузах).
Пост-фильтры (в `transcribe.py`):
1. поддержка речью: слово должно перекрываться с регионами речи из `prep_audio.py` (маржа ±0.35 с);
2. правдоподобие: < 0.6 с «речи» или > 25 симв/с → все слова клипа — галлюцинация;
3. шаблоны галлюцинаций: «Продолжение следует…», «Субтитры сделал …», «Спасибо за просмотр» и т.п.;
4. серии из ≥ 8 одинаковых слов подряд;
5. `retime: true` (по умолчанию ВЫКЛ) — пропорциональная раскладка слов по регионам речи, только для
   клипов с одним компактным речевым блоком.

В `digest.tsv` строка, у которой длина не сходится с объёмом текста, получает метку `[?t]`
(whisper растянул таймкоды) — по таким строкам резы не планируются.

## Экспорт в Resolve
`File → Import → Timeline…` (или перетащить `.fcpxml`) → таймлайн `sequence` с `asset-clip` на каждый
оставленный кусок; исходники линкуются по абсолютным путям `file:///D:/Work/...` (percent-encoded).
B-roll — `<marker>` внутри `asset-clip` + дубль в `export/markers.csv`.
Громкость: целевые −14 LUFS / true peak ≤ −1.5 dBTP — доводится в Resolve (в FCPXML не задаётся).

## Нативный проект Resolve (`.drp`) — `to_resolve.py`

Внешний скриптовый API в **бесплатной** Resolve закрыт (`scriptapp` → nil из системного Python,
`ResolvePython.exe`/`fuscript.exe` тоже), поэтому проект собирается **скриптом внутри Resolve**:

1. `python skills/video-edit/scripts/to_resolve.py <episode> --emit-lua` — генерирует
   `export/resolve_build.lua` и кладёт копию в меню `Workspace → Scripts → Utility → vovs_build_<episode>`
   (положить в `%APPDATA%/Blackmagic Design/DaVinci Resolve/Support/Fusion/Scripts/Utility`).
2. В Resolve: **перезапустить Resolve** (меню читается на старте) → нажать пункт меню. Скрипт создаёт
   проект/таймлайн, импортирует медиа, ставит сегменты на V1 (видео+звук клипа на A1), подложки на
   A2 (музыка) / A3 (SFX/эмбиент) с `recordFrame=0`, карточки-оверлеи с альфой на V2 (`AddTrack("video")`,
   `trackIndex=2`), растворения `Cross Dissolve` по хендлам и маркеры b-roll, затем `SaveProject` +
   `ExportProject` → `media/resolve/<episode>.drp`.
3. Телеметрия — файлы-«крошки» в `C:/Temp/vovs_build/bc_*.drp` (`bc_05_clips_32_of_32_v1_32_miss0`,
   `bc_06_beds_2_a2_1_st0_0`, `bc_08_tr6_mk13_mem13`, `bc_09_reopen_mk13`): по имени видно, до какого шага
   дошёл скрипт и с какими числами (`print` из Lua до Console в этой сборке не доходит, `io`/`dofile` в
   песочнице нет).

Грабли, проверенные на Resolve 21.2.1 (free):
- **`AppendToTimeline` без `recordFrame`** дописывает клип в конец таймлайна → подложки надо ставить с
  `recordFrame=0`, иначе музыка/SFX уезжают «после видео».
- **Клипы без `mediaType`** тянут и видео (V1), и звук клипа (A1); `mediaType=1` — только видео (звук теряется).
- **Картинки (PNG/JPEG)**: `ImportMedia` не берёт PNG, а JPEG даёт «стандартную длительность проекта» (5 с)
  вместо нашей. Поэтому: карточки-оверлеи идут на V2 как `cards/<id>_alpha.mov` (ProRes 4444 **с альфой**),
  финальная картинка (`brand.end_card`) — mp4-дубль `cards/logo-2_resolve.mp4` с хендлами 15 кадров.
- **`AddTransition`** требует запаса исходника с обеих сторон склейки — растворения ставятся только там,
  где хендлы посчитаны (`transition_candidates`); после перевода карточек в оверлеи подходящих склеек
  на этом материале обычно нет (0 растворений — это нормально).
- **Маркеры**: `Timeline:AddMarker` работает и переживает `SaveProject` + `LoadProject` (после переоткрытия
  `GetMarkers()` отдаёт 13), но в экспортированный `.drp` они **не попадают** (проверено разбором zip:
  в `SeqContainer/*.xml` нет ни текста, ни zlib-блобов с именами). Поэтому: b-roll-сегменты дополнительно
  красятся синим (`SetClipColor("Blue")`, 6 клипов), а дубль маркеров лежит в `export/markers.csv`.
- `GetMediaFilePath()` после импорта возвращает пусто → поиск медиа идёт по имени (`GetClipList()`).

## Субтитры и главы после ручных правок в Resolve (`subs_chapters.py`)

Если выпуск доработан руками в Resolve, **источник правды — `media/resolve/<id>.drp`**, а не
`plan/plan.resolved.json`: пересборка таймлайна из плана уничтожила бы правки. `subs_chapters.py`
только ДОБАВЛЯЕТ к существующему проекту:

1. `python skills/video-edit/scripts/subs_chapters.py <id> --emit-dump` → Lua `vovs_dump_<id>`
   (в Resolve: Workspace → Scripts → Utility) → `export/timeline_dump.json`.
   Зачем: в `.drp` нет in-point'ов кусков (там только стартовый таймкод файла), а Resolve API
   отдаёт `TimelineItem:GetSourceStartFrame()`. Без дампа скрипт берёт in-point'ы из
   `export/manifest.json`, если `.drp` 1:1 совпал с манифестом (40 кусков, тот же порядок).
2. `python skills/video-edit/scripts/subs_chapters.py <id>` → `export/<id>_subs_ru.srt`
   (те же правила нарезки, что и в `to_fcpxml.build_srt`; тизерные куски — без субтитров),
   `plan/chapters.json` + `export/chapters_youtube.txt` (1 вызов DeepSeek, границы — только из
   кандидатов: 0:00 и начала фраз после паузы ≥ 0.6 с; ≥ 10 с на главу; 6–9 глав),
   `export/resolve_subs_chapters.lua` → меню `vovs_subs_<id>`.
3. В Resolve скрипт `vovs_subs_<id>`: жёлтые маркеры-главы (`AddMarker`, идемпотентно — повторный
   запуск не дублирует), дорожка `Subtitle` с именем `RU` и импорт SRT
   (`MediaPool:ImportMedia` → `AppendToTimeline`); если Resolve не принял SRT скриптом —
   в логе `export/subs_chapters_apply.log` печатается ручной путь (перетащить SRT в таймлайн).

Цвета маркеров: **синие** — b-roll (ставит `vovs_build_<id>`), **жёлтые** — главы (ставит
`vovs_subs_<id>`). Маркеры в экспортированный `.drp` не попадают (см. выше) — после
переоткрытия проекта скрипт можно просто запустить ещё раз.

Главы для YouTube: официально YouTube берёт главы из **описания ролика** — вставить блок из
`export/chapters_youtube.txt` (первая строка `0:00`, ≥ 3 глав, каждая ≥ 10 с — выполнено
валидацией). Субтитры для картинки: Deliver → Subtitles → `Export Subtitle: Burn into video`
(или `Embedded captions` / загрузить `*_subs_ru.srt` в YouTube отдельно).

## FX-слой (как в лайфстайл-влогах) — `cfg["fx"]`

Делается на шаге `export` (в `to_fcpxml.py`), настраивается в `tooling/pipeline.config.json → "fx"`.
Всё выключается одним флагом `fx.enabled=false` (или частями).

| Что | Где | Как |
|---|---|---|
| **Пуш-ин на b-roll** | FCPXML | `<adjust-transform scale="1.06"/>` внутри `asset-clip` (после `<marker>`) для сегментов, где b-roll покрывает ≥ `min_overlap` (0.6) и длина ≥ `min_seg_s` (1.0 с). Только статичный scale — без keyframes (надёжнее импорт) |
| **Музыкальная подложка** | `export/<id>_music_bed.wav` | трек из `media/music`, встык с кроссфейдом 0.6 с, `gain_db` (−18), fade in 1.5 с / out 2.5 с, **дакинг** под речь −7 дБ по словам Whisper (attack 0.15 / release 0.45 с) |
| **Эмбиент-подложка** | `export/<id>_ambience.wav` | отрезок реального шума из исходника (`plan.ambience`: клип + `start`–`end`), нормируется по RMS к `gain_db` (целевой RMS подложки, дБFS), зацикливается с кроссфейдом 1.2 с, дакинг под речь `duck_depth_db`, фейды 1.5/2.5 с |
| **SFX** | `export/<id>_sfx.wav` + `export/sfx/*.wav` | синтез «с нуля» (numpy, без чужих сэмплов): `whoosh` на смене исходника (за 0.2 с до стыка, не чаще `min_gap_s`, максимум `max_whooshes`), `pop` на старте, `ding` — по ручным cue |
| **Ручные акценты** | `episodes/<id>/fx.json` | `{"sfx_cues": [{"t": 812.0, "kind": "ding", "gain_db": -14}]}` — таймкод в секундах таймлайна |

Почему WAV-дорожками, а не connected-clips в FCPXML: детерминированно, проверяется числами
(`export/fx.json`: длительность = таймлайн ±0.05 с, peak/rms/наблюдаемый дакинг), не зависит от того, как
конкретная версия Resolve парсит вложенные элементы. В Resolve: `_music_bed.wav` → A2, `_sfx.wav` → A3, с 0:00.

Самопроверка (`verify_fcpxml`): число `adjust-transform` == числу сегментов с пуш-ином, `scale` в 1.0–1.5.
FX-ошибки (нет numpy, нет трека, длина WAV не сошлась) не валят экспорт, а пишутся в `manifest.json → fx.audio.problems`
и в лог (`[fx] ⚠️ …`). Пересобрать только FX без экспорта: `python skills/video-edit/scripts/fx_audio.py <episode>`.

## Чего не делать
- Не читать `media/` и `archive/` в контекст LLM; не листить их рекурсивно.
- Не менять `media/raw/**`; не «улучшать» план резами «для плотности».
- Не вызывать DeepSeek повторно без причины (один вызов на выпуск; повтор только при невалидном JSON).
- Не добавлять в FCPXML keyframes/transitions/`<title>` вслепую: сначала проверка импортом в Resolve.
