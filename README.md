# RB Tender Monitor

[![Сборка установщиков](https://github.com/Morichill/Gias-Helper/actions/workflows/installers.yml/badge.svg)](https://github.com/Morichill/Gias-Helper/actions/workflows/installers.yml)

Настольное приложение для продавцов и заказчиков в государственных закупках Беларуси. Оно собирает карточки и документы с ГИАС и Госзакупок, помогает разобрать требования и хранит рабочие данные в локальной базе SQLite.

[Установка](#установка) · [Сценарии](#сценарии) · [Скриншоты](#скриншоты) · [Разработка](#разработка)

## Установка

| Система | Архитектура | Скачать v1.2.0 |
|---|---|---|
| Windows 11 | x86‑64 | [Setup-Windows-11-x64.exe](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.0/Setup-Windows-11-x64.exe), проверен на чистой Windows 11 без Python |
| Windows 11 | ARM64 | [Setup-Windows-x64.exe](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.0/Setup-Windows-x64.exe), запуск через эмуляцию x64 |
| Ubuntu 24.04 | x86‑64 | [rb-tender-monitor_1.2.0_amd64.deb](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.0/rb-tender-monitor_1.2.0_amd64.deb) |
| Ubuntu 24.04 | ARM64 | [rb-tender-monitor_1.2.0_arm64.deb](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.0/rb-tender-monitor_1.2.0_arm64.deb) |

[Страница релиза](https://github.com/Morichill/Gias-Helper/releases/tag/v1.2.0) · [SHA-256](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.0/SHA256SUMS.txt) · [Отчёт проверки](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.0/verification-report.md) · [Журналы проверки](https://github.com/Morichill/Gias-Helper/releases/download/v1.2.0/verification-logs.zip)

Установщики включают Python, Qt и Chromium Headless Shell. Для мониторинга порталов требуется интернет. Windows-версия включает Tesseract и 7-Zip, пакет Ubuntu устанавливает системные зависимости через `apt`.

**Windows.** Запустите скачанный установщик и откройте RB Tender Monitor через ярлык на рабочем столе или меню «Пуск». Удаление доступно через «Установленные приложения». Данные хранятся в `%LOCALAPPDATA%\RB Tender Monitor`.

**Ubuntu.** Распакуйте артефакт и установите пакет из его каталога.

```bash
sudo apt install "./rb-tender-monitor_1.2.0_$(dpkg --print-architecture).deb"
```

Откройте RB Tender Monitor из меню приложений или выполните `rb-tender-monitor`. Для удаления используйте `sudo apt remove rb-tender-monitor`. База и архивы находятся в `~/.local/share/RB Tender Monitor`.

## Сценарии

- **Мониторинг закупок.** Настройте поисковые профили и расписание, открывайте карточки и скачанные материалы. Календарь показывает сроки подачи, торгов и разъяснений и экспортирует события в ICS.
- **Продавец.** Разберите документы и требования по лотам, выберите лоты для участия и откройте «Подготовить заявку». Карточка хранит решение, цену, затраты, контрольный список и заметки. Подача заявки выполняется на портале.
- **Покупатель.** Откройте «Исследование рынка», найдите цены сопоставимых лотов, договоры, протоколы и другие приложения. Добавьте в подборку строки из разных закупок и цены проверенных договоров или коммерческих предложений. Для выбранных источников приложение показывает диапазон и медиану по видам цены и единицам измерения. Подборку можно сохранить в JSON, расчёт и реквизиты источников выгрузить в TXT. Тип найденного документа определяется по названию файла.

## Скриншоты

### Лента закупок

![Лента закупок и карточка выбранной процедуры](docs/screenshots/dashboard.png)

### Исследование рынка

![Подборка покупателя с ценами лотов и расчётом за единицу](docs/screenshots/market.png)

### Подготовка заявки

![Лоты, расчёт маржи и контрольный список продавца](docs/screenshots/bid.png)

[Календарь сроков](docs/screenshots/calendar.png)

## Разработка

Нужен CPython 3.13 и виртуальное окружение. После его активации выполните из корня репозитория.

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium --only-shell
python -m app.main --gui
python -m unittest discover -s tests -q
```

| Задание | Команда |
|---|---|
| Собрать Windows Setup.exe | `powershell -NoProfile -ExecutionPolicy Bypass -File .\build_scripts\build.ps1` |
| Собрать .deb на Ubuntu 24.04 | `bash build_scripts/build-linux.sh` |
| Проверить .deb на Ubuntu | `bash build_scripts/test-linux.sh "путь-к-пакету.deb" dist/linux-verification` |

Windows-сборке нужны Inno Setup, 7-Zip и Tesseract. Проверки CI включают установку, запуск из меню, запуск Chromium и удаление. Логи и результаты проверок доступны в артефактах соответствующего запуска. [Подробное руководство](docs/guide.md) · [Сценарий сборки и проверок](.github/workflows/installers.yml)

## Выпуск новой версии

Отправьте в GitHub тег `v*` для нужного коммита, например `v1.2.1`. GitHub Actions использует версию из тега для Windows и Ubuntu и публикует релиз после успешной проверки всех четырёх сред. Для обеих архитектур Windows в релиз входит один установщик x64, проверенный на ARM64 через эмуляцию. К релизу прикладываются `SHA256SUMS.txt`, отчёт и архив журналов. Запуски на `main` и вручную доступны для проверки сборки перед выпуском.
