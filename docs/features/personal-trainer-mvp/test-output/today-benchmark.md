# Вимірювання затримки екрана «Сьогодні»

Фактичний прогін для [T19](../tasks/T19-today-api.md), [AC-28](../PRD.md), [AC-29](../PRD.md) та контракту [getToday](../contracts/openapi.yaml).

- Час UTC: 2026-12-18T14:16:12.0926020+00:00.
- ОС процесу: macOS 27.3.0; архітектура: Arm64.
- CPU: не надано середовищем; доступні логічні CPU: 14.
- Пам’ять, доступна .NET GC: 24576 MiB; runtime: .NET 10.0.11; конфігурація: Release.
- PostgreSQL у локальному Docker: PostgreSQL 16.16 on aarch64-unknown-linux-musl, compiled by gcc (Alpine 15.2.0) 15.2.0, 64-bit.
- HTTP через ASP.NET Core TestServer; справжня перевірка Telegram HMAC, scoped EF Core й PostgreSQL. Зовнішню мережеву затримку не вимірює.
- Фікстура: 1 000 learner words, 1 000 опублікованих approved-записів і перекладів, 100 спроб поточної доби, 3 завершені session. Лічильники кожної відповіді перевірено: 600 due, 400 recalled, 3 completed.
- ANALYZE після заповнення; 25 прогрівальних запитів виключено; 200 послідовних GET, паралельність 1.
- Час сервера: middleware від початку HTTP до повернення pipeline, включно з автентифікацією, блокуванням learner, транзакцією, запитами БД, серіалізацією. Перцентилі: nearest rank.

| Запити | p50 сервера, ms | p95 сервера, ms | Максимум сервера, ms | p95 клієнта, ms |
| ---: | ---: | ---: | ---: | ---: |
| 200 | 6.252 | 7.565 | 8.847 | 7.588 |

Умова p95 сервера ≤ 300 ms: виконана. [Сирі вимірювання](today-samples.csv).

Команда відтворення з кореня репозиторію (PowerShell):

```powershell
$env:DOCKER_HOST = 'npipe://./pipe/dockerDesktopLinuxEngine'
$env:CI = 'true'
dotnet test ConstantLearning.Tests/ConstantLearning.Tests.csproj --configuration Release --filter FullyQualifiedName~ConstantLearning.Tests.Learning.Today.TodayBenchmarkTests
```
