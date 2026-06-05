# MAS Benchmark

Бенчмарк для оценки мультиагентных систем, которые выполняют полный цикл разработки приложений: от анализа требований и проектирования архитектуры до реализации, тестирования, исправления дефектов и подготовки итоговых артефактов.

Проект ориентирован на исследование темы «Разработка бенчмарка, покрывающего полный цикл разработки приложений через мультиагентные системы». В отличие от задач, где оценивается только финальный патч, здесь проверяется вся цепочка SDLC-артефактов: требования, архитектура, план реализации, код, тесты, отчеты и журнал взаимодействий между агентами.

## Возможности

- запуск последовательного SDLC-пайплайна на базе ролей мультиагентной системы;
- поддержка baseline-конфигураций: single-agent, multi-agent, multi-agent with artifacts, multi-agent with recovery;
- фиксация снапшотов рабочей области и manifest-файлов в `.mas/`;
- проверка обязательных артефактов по стадиям;
- подключение метрик BERTScore, HumanEval, MBPP, LLM-as-a-judge, SWE-bench, линтеров и покрытия тестами;
- хранение benchmark-задач как воспроизводимых рабочих пространств в каталоге `benchmark/`;
- генерация итогового отчета запуска в `.mas/final_report.md`.

## Структура проекта

```text
.
├── benchmark/                 # Наборы benchmark-задач и эталонных артефактов
├── config/                    # Конфигурации benchmark-наборов
├── docs/                      # Технический отчет и исследовательская документация
├── multi-agent-system/        # Реализация пайплайна, агентов, runner и валидаторов
├── scripts/                   # Вспомогательные сценарии запуска
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```

## Установка

Требования:

- Python `>=3.12,<3.15`;
- Poetry 2.x;
- ключ и модель LLM, совместимые с OpenHands SDK;
- Docker и Docker Compose, если нужен контейнерный запуск.

Установка зависимостей:

```bash
poetry install
```

Минимальный `.env`:

```bash
OPENHANDS_MODEL=your-model
OPENHANDS_API_KEY=your-api-key
OPENHANDS_BASE_URL=optional-base-url
```

## Быстрый старт

Запуск справки:

```bash
poetry run python multi-agent-system/main.py --help
```

Запуск всех стадий для benchmark-задачи `task-tracker`:

```bash
poetry run python multi-agent-system/main.py --benchmark task-tracker --all-stages
```

Запуск через helper-скрипт:

```bash
scripts/run_pipeline.sh --prompt "Разработать FastAPI-приложение для Kanban-доски" --pipeline-id demo-run
```

Контейнерный запуск:

```bash
docker compose run --rm mas-benchmark --help
```

После выполнения результаты сохраняются в рабочей области `run/<benchmark>/<run-id>/` или в явно переданном `--workspace`:

- `.mas/artifact_manifest.json` — список снапшотов и артефактов;
- `.mas/messages/<run-id>.jsonl` — A2A-сообщения между пайплайном и агентами;
- `.mas/final_report.md` — агрегированный отчет валидации.

## Как устроен пайплайн

По умолчанию задача проходит семь стадий:

1. `requirements_analyst` — формирует или обновляет `docs/requirements.md`.
2. `architect` — проектирует решение в `docs/architecture.md`.
3. `implementation_planner` — готовит `docs/implementation_plan.md`.
4. `developer` — реализует изменения в коде.
5. `test_engineer` — добавляет или обновляет тесты.
6. `defect_repairer` — исправляет дефекты, найденные валидацией.
7. `release_manager` — готовит `docs/delivery_report.md` и `.mas/artifact_manifest.json`.

Каждая стадия получает исходную задачу, список обязательных входных артефактов, ожидаемые выходные артефакты и, в режимах с учетом артефактов, результаты предыдущих проверок.

## Конфигурация benchmark-задач

Наборы задач описываются в `config/benchmark.json`. Пример текущей задачи:

```json
{
  "id": "task-tracker",
  "benchmark_type": "feature",
  "prompt": "Create FastAPI web application to task management on Kanban board",
  "reference_response": {
    "architecture_file": "benchmark/task-tracker/docs/architecture.md",
    "implementation_plan_file": "benchmark/task-tracker/docs/implementation_plan.md",
    "requirements_file": "benchmark/task-tracker/docs/requirements.md"
  }
}
```

Рабочие материалы задачи лежат в `benchmark/<id>/`. Такой формат позволяет хранить исходный контекст, эталонные документы, код, тесты и дополнительные настройки оценки рядом друг с другом.

## Документация

- [Технический отчет](docs/README.md)
- [Описание проекта](docs/project.md)
- [Архитектура](docs/architecture.md)
- [Методика бенчмарков](docs/benchmarks.md)
- [Результаты и ограничения](docs/results.md)
- [Дорожная карта НИР](docs/nir_roadmap_full_cycle.md)

## Статус

Текущий репозиторий реализует MVP-инфраструктуру: SDLC-роли, LangGraph-оркестрацию, запуск OpenHands-агентов, снапшоты артефактов, базовую валидацию документов и пилотную feature-задачу `task-tracker`. Часть валидаторов уже описана в конфигурации, но пока возвращает статус `skipped`, если интеграция не подключена в `StageValidator`.

## Лицензия

См. файл [LICENSE](LICENSE).
