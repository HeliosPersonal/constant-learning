# Вимірювання затримки пошуку у словнику

Фактичний прогін для [T22](../tasks/T22-dictionary-search-api.md), [AC-30](../PRD.md) та [ADR-0012](../adr/0012-search-via-a-precomputed-table-of-folded-word-forms.md).

- Час UTC: 2026-12-18T14:15:19.9268670+00:00.
- ОС процесу: macOS 27.3.0; архітектура: Arm64.
- CPU зі змінної середовища PROCESSOR_IDENTIFIER: не надано середовищем.
- Доступні логічні CPU: 14; пам’ять, доступна .NET GC: 24576 MiB.
- Runtime: .NET 10.0.11; конфігурація: Release.
- PostgreSQL у локальному Docker: PostgreSQL 16.16 on aarch64-unknown-linux-musl, compiled by gcc (Alpine 15.2.0) 15.2.0, 64-bit.
- HTTP через ASP.NET Core TestServer; справжня перевірка Telegram HMAC та запити EF Core до PostgreSQL; мережеву затримку зовнішнього клієнта не вимірює.
- Фікстура: 2 000 опублікованих approved-записів, 26 000 форм, 2 000 перекладів. ANALYZE після заповнення.
- 25 прогрівальних запитів не входять у вибірку. 500 послідовних запитів, паралельність 1, по 100 кожної довжини: `a`, `za`, `zab`, `zaba`, `zabam`.
- Серверний час: middleware від початку обробки HTTP до повернення pipeline, включно з автентифікацією, запитами БД і серіалізацією. Перцентиль: nearest rank.

| Довжина | Запити | p50 сервера, ms | p95 сервера, ms | Максимум сервера, ms | p95 клієнта, ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 100 | 4.431 | 5.656 | 12.169 | 6.003 |
| 2 | 100 | 7.880 | 9.709 | 14.863 | 9.756 |
| 3 | 100 | 8.130 | 10.076 | 12.692 | 10.181 |
| 4 | 100 | 8.676 | 11.117 | 12.895 | 11.235 |
| 5 | 100 | 9.614 | 10.975 | 21.039 | 11.065 |
| Усі | 500 | 8.129 | 10.468 | 21.039 | 10.525 |

Умова p95 сервера ≤ 300 ms: виконана. [Сирі вимірювання](dictionary-search-samples.csv).

Команда відтворення з кореня репозиторію (PowerShell):

```powershell
$env:DOCKER_HOST = 'npipe://./pipe/dockerDesktopLinuxEngine'
$env:CI = 'true'
dotnet test ConstantLearning.Tests/ConstantLearning.Tests.csproj --configuration Release --filter FullyQualifiedName~DictionarySearchBenchmarkTests
```
