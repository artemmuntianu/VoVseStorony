# CONTEXT — паспорт канала и рабочего пространства

## Канал
- **Формат:** YouTube-влог о жизни (лайфстайл): съёмка на iPhone в 4K 30 fps (`.MOV`, HEVC), вертикальные и горизонтальные кадры.
- **Язык:** русский (`language: ru`).
- **Монтаж:** DaVinci Resolve на этом же ПК (импорт `FCPXML` → таймлайн → докрутка руками).
- **Темп:** спокойный влог. Воздух и паузы — часть стиля, «пылесосить» тишину нельзя.

## Железо / окружение (проверено 2026-12-26)
| | |
|---|---|
| ОС | Windows 11 |
| GPU | NVIDIA GeForce GTX 1060 (6 GB), Vulkan0; драйвер 576.80, CUDA 12.9 |
| Python | 3.14.6 (stdlib + numpy + Pillow) |
| ffmpeg | 9.1 full_build (libx264, aac, lavfi) |
| ASR | **Vibe 3.2.2** → `%LOCALAPPDATA%\vibe\vibe-server.exe` v0.6.10 (whisper.cpp/Vulkan), модель `ggml-large-v3-turbo.bin` 1.51 GB в `%LOCALAPPDATA%\github.com.thewh1teagle.vibe\` |
| VAD | `tooling/models/ggml-silero-vad.bin` (silero v6.2.0, ggml, 885 КБ) — подключается автоматически |
| LLM | DeepSeek API (`DEEPSEEK_API_KEY`), модель `deepseek-chat`; один вызов на выпуск. **Обязателен:** нет ключа / 401 → шаг `plan` на паузе (`.clinerules` §0.1), план руками не пишем |

## Карта папок
```
skills/video-edit/        контракт (SKILL.md), схема плана, скрипты пайплайна
tooling/                  pipeline.config.json, requirements.txt, промпт для DeepSeek, шаблон brief
media/raw/<YYYY-MM-DD_slug>/   сырые клипы (только чтение!)
media/broll/              отдельные перебивки
media/music/              музыка (mp3)
media/resolve/            проекты/экспорты Resolve (.drp)
episodes/<id>/            артефакты выпуска: brief.md, transcript/, plan/, export/, proxy/ (480p для отсмотра)
archive/                  готовые экспорты, обложки, брендинг
```

## Текущие исходники
| Папка | Что | Файлов | Объём |
|---|---|---|---|
| `media/raw/2026-12-15_renovation` | ремонт/квартира (ванная, синяя стена, плитка) | 22 | 15.77 GB |
| `media/raw/2026-12-16_walk` | прогулка на улице (двор, дети) | 9 | 2.67 GB |
| `media/raw/2026-12-22_home-workout` | домашняя тренировка (стойка, скамья, штанга + говорящая голова `IMG_9581`) | 7 | 1.52 GB |
| `media/raw/2026-12-27_3_varianta_razvlecheniy_s_rebenkom` | «Три способа провести время с ребёнком вне дома без больших затрат»: лес/гора + шалаш, мяч и ворота, самокат (DJI, 1080p, 716.6 с, Лейрия/Португалия) | 16 | 2.70 GB |
| `media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana` | прогулка от маяка к ресторану вдоль океана (DJI, 4K HEVC 10-bit 29.97 fps, 16 клипов, 1699.9 с; маяк, мыс, Сан-Педру-ди-Моэл, обед) | 16 | 16.6 GB |
| `media/music/` | 3 трека (carefree-sunbeams, new-life-moire, NEFFEX instrumental) | 3 | 17 MB |
| `archive/exports/` | готовые экспорты Resolve (Uploaded-12-16/12-19/12-23) | 3 | 4.2 GB |
| `archive/thumbnails/`, `archive/brand/` | обложки, лого, CTA overlay «Воркаут112» | 6 | 2.4 MB |

## Выпуски
| id | исходники | статус | итог |
|---|---|---|---|
| `test_smoke` | синтетика (TTS + b-roll) | ✅ smoke пройден (+FX) | 0:34 → 0:29.6, 2 реза, 3 дефектных отсеяны валидатором; FX: 1 пуш-ин, 2 SFX, музыка-подложка (дакинг −7.6 дБ) |
| `2026-12-22_home-workout` | 7 клипов 4K (421 с) | ✅ черновик готов (+FX) | **2:10.9**, 8 клипов, 6 резов, 6 b-roll маркеров, SRT 14 реплик; FX: 5 пуш-инов, 7 SFX, подложка (дакинг −4.9 дБ) |
| `2026-12-27_3_varianta_razvlecheniy_s_rebenkom` | 16 клипов DJI 1080p (716.6 с) | 🟡 согласован вариант A: досъём 3 кадров дома | brief.md с разбором клипов, 480p-прокси + контактные листы, `refs/REFERENCES.md`, `plan/RAZKRUTKA.md` (план варианта A: досъём + звук −16 LUFS + титры, хронометраж ~8.5–9.5 мин), `plan/reshoot.md` (детальная инструкция: хук / вопрос Лео / финал), `plan/vo-script.md` (3 текста), папка `extra/` под новые клипы; prep/transcribe/digest готовы (117 строк); референсы отклонены |
| `2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana` | 16 клипов DJI 4K HEVC (1699.9 с) | ✅ современный монтаж (3 раунда брейншторма LLM → план v1.1 → черновик 480p; `.drp` собирается Lua-скриптом внутри Resolve) | **25:19.2**, 36 сегментов (25 исходников, 10 вставок b-roll из исходников, финальная картинка) + 3 карточки-**оверлея** поверх кадра (V2, полупрозрачная панель, таймлайн не прерывают), 8 резов (280.9 с / 16.5 % хронометража, слов речи 11.3 %), SRT 201; крючок 13.4 с (0038 «маяк с другой стороны… плитка… сотни лет»), 16 SFX, 3 пуш-ина, музыка «New Life» (фейды 2/3 с, дакинг 7 дБ), эмбиент-подложка (волны из 0037, RMS −35.9 dBFS), карточки fact «Маяк» / place «Сан-Педру-де-Моэл» / fact «Лейрия», финал `logo-2.jpeg` 2.5 с; маркеры b-roll — 10 (в `.drp` не выгружаются, см. SKILL.md); тизер 5 кадров 8.3 с (заменил hook); после правок в Resolve (`media/resolve/<id>.drp`, 15 растворов) таймлайн 25:13.4; субтитры RU — дорожка Subtitle (`export/<id>_subs_ru.srt`, 199 реплик, на тизере без субтитров); главы — 8 жёлтых маркеров + `export/chapters_youtube.txt` (0:00 Маяк и океан … 23:49 Финал прогулки) |


Импорт в Resolve: `episodes/<id>/export/IMPORT_TO_RESOLVE.md` + `<id>.fcpxml`.

## Пайплайн (кратко)
```
python skills/video-edit/scripts/run_pipeline.py <episode_id>
  setup → prep → transcribe → digest → brainstorm → plan → teaser → validate → cards → export → resolve
```
0. `brainstorm` (опционально, 3 вызова DeepSeek) — креативные раунды «структура / визуал / звук» →
   `plan/brainstorm.json|md`; идеи попадают в промпт `plan` блоком `BRAINSTORM_IDEAS`.
0b. `teaser` (1 вызов DeepSeek) — тизер в начало ролика: 4–6 кадров по 0.8–2.5 с (суммарно 5–10 с),
   разные сцены, первый — самый сильный, последний — «открытая петля», без спойлеров; окна — внутри
   оставленного материала (`KEPT_MATERIAL`), т.е. зритель позже видит те же куски в контексте.
   Пишет `plan/plan.json.teaser` + `plan/teaser.json`, снимает `hook`, ставит whoosh на выходе в `fx.json`.
1. `prep` — WAV 16 кГц mono, 10-мс RMS-слайсы, порог тишины измеряется на этом же файле (p10/p90),
   регионы речи, «тихие окна» (quiet runs), LUFS/true peak.
2. `transcribe` — локальный Vibe CLI (whisper.cpp) с `--word-timestamps`; слова фильтруются по
   регионам речи (защита от галлюцинаций в тишине).
3. `digest` — сжатый TSV (`id, clip, in, out, dur, gap_after, kind, text`) — единственный вход для LLM.
4. `plan` — один вызов DeepSeek (`response_format=json_object`, `max_tokens=8192`) по схеме
   `schema.edit-plan.json` **v1.1**: LLM — монтажёр (`cuts`, `broll_candidates`, `teaser`, `hook`, `music`, `sfx_cues`,
   `zoom`, `broll_inserts`, `fact_cards`, `brand.end_card`). В промпт идут `ASSETS` (`tooling/assets.json`),
   `FACT_PACK` (`episodes/<id>/facts.md`) и карта резабельных границ (`CUTTABLE` + столбец `cut` в digest).
5. `validate` — snap резов к 10-мс тишине, защита от «пылесоса», проверка новых полей по инвентарю,
   `plan.resolved.json`, `edit-plan.md`. Для LLM-планов штатный путь — авто `--fix` (строгий падает по Δ>45 мс).
6. `cards` — `make_cards.py`: `fact_cards` → PNG 1920x1080 в `episodes/<id>/cards/` (титры-стопкадры).
7. `export` — FCPXML 1.9 с абсолютными `file:///` URI (кириллица в percent-encoding), маркеры B-roll,
   SRT, манифест + **FX-слой**: пуш-ин (`adjust-transform`, окна из плана или авто по b-roll), музыкальная
   подложка с дакингом (`<id>_music_bed.wav` → A2, трек/гейн/дакинг из плана), SFX `whoosh/pop/ding`
   (`<id>_sfx.wav` → A3, clip-time → timeline-time; непустой `sfx_cues` отключает авто-правила).
   `teaser`, `hook`, `broll_inserts`, `fact_cards`, `brand.end_card` становятся сегментами таймлайна
   (`kind=src|insert|still`); тизерные сегменты идут первыми, без SRT/маркеров, музыка при тизере входит
   с 0 с (фейд-ин ≤ 0.5 с), на выходе — whoosh (`fx.json`, `note: teaser→main`).
   Настройки — `tooling/pipeline.config.json → "fx"`, отчёт — `export/fx.json`.

## Режимы монтажа (`tooling/pipeline.config.json`)
| Режим | Пауза «не трогать» | Буфер | Удалять макс. |
|---|---|---|---|
| `vlog_keep_air` (дефолт) | < 0.8 с | 300 мс (250–400) | 35 % (warn 25 %) |
| `tight` | < 0.35 с | 100 мс | 45 % |
| `podcast` | < 0.6 с | 200 мс | 30 % |

## Git / репозиторий
- **Remote:** `origin → https://github.com/artemmuntianu/VoVseStorony.git`, ветка `main`, репозиторий **private**.
- **Авторизация:** Git Credential Manager (`credential.helper=manager` задан локально в репо), вход через браузер;
  токены в файлы не пишем.
- **В git идут:** `skills/`, `tooling/` (конфиги, промпт, шаблон), `episodes/<id>/` — `brief.md`, `plan/`,
  текстовые `transcript/*.json|tsv`, `export/*.json|md|srt|fcpxml|markers.csv`, доки (`.clinerules`, `CONTEXT.md`, `README.md`).
- **Не идут (`.gitignore`):** `media/`, `archive/`, `tooling/{models,.venv}/`, `episodes/*/transcript/{audio,slices}/`,
  любые `*.mp4/mov/wav/mp3/jpg/png/drp/fcpxmld`, `*.log`, `*.bak`, `.env`.
- **Исключение:** `episodes/test_smoke/fixtures/**` (~7.7 МБ) — в репо, чтобы smoke-выпуск воспроизводился с чистого клона.
- Инициализация: 2026-12-28, первый коммит `c3c941c` (121 файл, 11.1 МБ), запушен в `origin/main`.


## Правила для Cline
См. `.clinerules` (экономия токенов, read-only `media/raw`, запрет выдумывать таймкоды, дефолтный `vlog_keep_air`).
