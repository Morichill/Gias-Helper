# RB Tender Monitor

[![Сборка установщиков](https://github.com/Morichill/Gias-Helper/actions/workflows/installers.yml/badge.svg)](https://github.com/Morichill/Gias-Helper/actions/workflows/installers.yml)

Настольное приложение для продавцов и заказчиков в государственных закупках Беларуси. Оно собирает карточки и документы с ГИАС и Госзакупок, помогает разобрать требования и хранит рабочие данные в локальной базе SQLite.

[Установка](#установка) · [Сценарии](#сценарии) · [Скриншоты](#скриншоты) · [Разработка](#разработка)

## Установка

Таблица содержит файлы опубликованного релиза v1.2.1. Разделы ниже описывают рабочие сценарии текущей ветки `main`.

| Система | Архитектура | Скачать v1.2.1 |
|---|---|---|
| Windows 11 | x86‑64 и ARM64 через эмуляцию x64 | [Setup-Windows-x64.exe](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.1/Setup-Windows-x64.exe) |
| Ubuntu 24.04 | x86‑64 | [rb-tender-monitor_1.2.1_amd64.deb](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.1/rb-tender-monitor_1.2.1_amd64.deb) |
| Ubuntu 24.04 | ARM64 | [rb-tender-monitor_1.2.1_arm64.deb](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.1/rb-tender-monitor_1.2.1_arm64.deb) |

[Страница релиза](https://github.com/Morichill/Gias-Helper/releases/tag/v1.2.1) · [SHA-256](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.1/SHA256SUMS.txt) · [Отчёт проверки](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.1/verification-report.md) · [Журналы проверки](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.1/verification-logs.zip)

Установщики включают Python, Qt и Chromium Headless Shell. Для мониторинга порталов требуется интернет. Windows-версия включает Tesseract и 7-Zip, пакет Ubuntu устанавливает системные зависимости через `apt`.

**Windows.** Запустите скачанный установщик и откройте RB Tender Monitor через ярлык на рабочем столе или меню «Пуск». Удаление доступно через «Установленные приложения». Данные хранятся в `%LOCALAPPDATA%\RB Tender Monitor`.

**Ubuntu.** Выполните команду в каталоге со скачанным пакетом.

```bash
sudo apt install "./rb-tender-monitor_1.2.1_$(dpkg --print-architecture).deb"
```

Откройте RB Tender Monitor из меню приложений или выполните `rb-tender-monitor`. Для удаления используйте `sudo apt remove rb-tender-monitor`. База и архивы находятся в `~/.local/share/RB Tender Monitor`.

## Сценарии

- **Лента закупок.** Настройте поисковые профили и расписание. Отбирайте закупки по площадке, этапу, сроку подачи и наличию в портфеле. Сортируйте по сроку, баллу анализа или бюджету в BYN. Из карточки доступен локальный архив заказчика по УНП либо точному названию, если УНП отсутствует.
- **Портфель.** Добавьте закупку из ленты или анализа и задайте приоритет, метки, следующее действие, личный срок и заметки. Фильтры выделяют срочные закупки и карточки с непросмотренной редакцией. Сравнение редакций показывает изменения в полях закупки, позициях лотов и документах. Отфильтрованный портфель выгружается в CSV.
- **Продавец.** Разберите требования и выберите лоты для участия. В карточке заявки можно считать общую цену и затраты или ввести суммы по каждому лоту. Расчёт показывает прибыль, маржу и минимальную цену для указанной целевой маржи. Решение, чек-лист и расчёт выгружаются в TXT. Подача заявки выполняется на портале.
- **Покупатель.** Ищите цены лотов и документы по карточкам, названиям файлов и распознанному тексту локального архива. Отбирайте источники по виду, дате и префиксу ОКРБ. Скачанную копию можно открыть из результатов поиска. Тип документа определяется по имени файла. Источник можно оставить в подборке и отдельно исключить из расчёта.
- **Расчёт и выгрузка.** Диапазон и медиана рассчитываются отдельно по видам цены и единицам измерения в BYN. Исследование сохраняется как локальный черновик, переносится в JSON и выгружается в TXT или CSV вместе с реквизитами источников.
- **Календарь.** Показывает сроки подачи, торгов и разъяснений. Личные действия из портфеля экспортируются в ICS как события на весь день.

## Скриншоты

### Лента закупок

![Лента закупок и карточка выбранной процедуры](docs/screenshots/dashboard.png)

### Портфель закупок

![Портфель с фильтрами, приоритетом и следующим действием](docs/screenshots/portfolio.png)

### Исследование рынка

![Подборка покупателя с удельными ценами и исключением источника из расчёта](docs/screenshots/market.png)

### Подготовка заявки

![Лоты, целевая маржа и контрольный список продавца](docs/screenshots/bid.png)

[Цены по отдельным лотам](docs/screenshots/bid-lots.png) · [Поиск в тексте архива](docs/screenshots/market-search.png) · [Сравнение редакций на учебном примере](docs/screenshots/revisions.png) · [Календарь сроков](docs/screenshots/calendar.png)

## Разработка

Нужен CPython 3.13 и виртуальное окружение. После его активации выполните из корня репозитория.

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium --only-shell
python -m app.main --gui
python -m unittest discover -s tests -q
```

Команда `python -m unittest -v tests.test_scenarios` выводит 1000 пронумерованных проверок. [Методика проверки и обзор аналогов](docs/workflow-verification.md)

| Задание | Команда |
|---|---|
| Собрать Windows Setup.exe | `powershell -NoProfile -ExecutionPolicy Bypass -File .\build_scripts\build.ps1` |
| Собрать .deb на Ubuntu 24.04 | `bash build_scripts/build-linux.sh` |
| Проверить .deb на Ubuntu | `bash build_scripts/test-linux.sh "путь-к-пакету.deb" dist/linux-verification` |

Windows-сборке нужны Inno Setup, 7-Zip и Tesseract. Проверки CI включают установку, запуск из меню, запуск Chromium и удаление. Логи и результаты проверок доступны в артефактах соответствующего запуска. [Подробное руководство](docs/guide.md) · [Сценарий сборки и проверок](.github/workflows/installers.yml)

## Выпуск новой версии

Отправьте в GitHub тег версии для нужного коммита, например `v1.3.0`. GitHub Actions использует версию из тега для Windows и Ubuntu и публикует релиз после успешной проверки всех четырёх сред. Для обеих архитектур Windows в релиз входит один установщик x64, проверенный на ARM64 через эмуляцию. К релизу прикладываются `SHA256SUMS.txt`, отчёт и архив журналов. Запуски на `main` и вручную доступны для проверки сборки перед выпуском.
