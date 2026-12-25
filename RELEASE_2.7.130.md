# Mini_app 2.7.130 — hotfix Google Sheets
24.12.2026. Реальная причина ошибки 2.7.129: файл google_production.py не попал в Docker-образ из-за Dockerfile COPY и .dockerignore. Обычное меню и планировщик Google получали ModuleNotFoundError.
- Добавлен файл в оба списка. Явный импорт в Docker build preflight.
- Тест открытия Google через Mini App API с точным Docker payload и пустой/ошибочной/правильной ENV, без сетевых записей.
- Бизнес-логика 2.7.129 и прежнее MEGA-восстановление не изменены.
- 45 тестов прошли; изолированный cold restore v128→v130: 9 баз, 6 изменений verified=True; повторный restore с рабочими настройками: 9 баз, 7 изменений verified=True.
- Не проверен настоящий Docker build; Render по инициативе владельца работает на 2.7.128, не запускать новый деплой до согласования.
