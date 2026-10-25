# Сборка и обслуживание

Здесь находятся исполняемые команды для упаковки и эксплуатации микросервиса.
Библиотечные функции проверки находятся в `pipeline/common/helpers/`.

- [build_runtime.py](build_runtime.py) — экспорт действующих `api/` и `pipeline/`
  с SHA-256-манифестом в новую или пустую папку вне репозитория. Архив,
  тестовое приложение, evals, тесты и приватные данные не экспортируются.
- [Dockerfile.runtime](Dockerfile.runtime) — образ экспортированного сервиса;
  устанавливает Python-зависимости и фиксированную версию KaTeX для валидации.
- [deploy/README.md](deploy/README.md) — локальный интерфейс Compose на сервере
  и вспомогательные файлы исходящего model gateway.

```sh
python3 scripts/build_runtime.py /absolute/path/to/new-runtime-directory
```

Для трёх локальных кабинетов используй `python3 run_testing.py` из корня.
Подробности находятся в [testing/app/prompt.md](../testing/app/prompt.md).
Офлайн-инструменты eval-наборов перенесены в `testing/tools/`; прежняя нативная
программа и устаревшие команды сохранены в `legacy/scripts/`.
