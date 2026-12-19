# Спостережуваність

Сервіс віддає телеметрію за спільним [стандартом observability Olympus](https://github.com/HeliosPersonal/olympus/blob/main/docs/foundation/observability-standard.md): трейси та метрики через OpenTelemetry (OTLP), логи — структурованим JSON у stdout.

## Що віддає сервіс

| Сигнал | Джерело | Доставка |
|---|---|---|
| Трейси | інструментація ASP.NET Core і `HttpClient` | OTLP, лише коли задано `OTEL_EXPORTER_OTLP_ENDPOINT` |
| Метрики | інструментація ASP.NET Core, `HttpClient` та meter `ConstantLearning` ([`TrainerMetrics`](../ConstantLearning/Platform/Metrics/TrainerMetrics.cs)) | OTLP, лише коли задано `OTEL_EXPORTER_OTLP_ENDPOINT` |
| Логи | JSON-форматер консолі ([`ContractJsonConsoleFormatter`](../ConstantLearning/Platform/Telemetry/ContractJsonConsoleFormatter.cs)) | stdout; їх збирає Alloy з логів контейнера |

Ручного експортера метрик і ендпоінта `GET /metrics` більше немає: експорт виконує OpenTelemetry. Конфігурація — у [`TelemetryModule`](../ConstantLearning/Platform/Telemetry/TelemetryModule.cs).

## Метрики trainer

Усі тривалості записуються в секундах (одиниця `s`). Межі кошиків — `TrainerMetrics.BucketBoundaries`: 0,005 … 60 с, зокрема 1,5 с для NFR перемикання мови (≤ 1,5 с). Дротовий контракт браузера із сервером (`today_ready_ms`, `language_switch_ms`, `value_ms`) не змінено: сервер перераховує мілісекунди клієнта в секунди.

| Стара назва | Нова назва | Тип |
|---|---|---|
| `trainer_today_ready_ms` | `trainer_today_ready_seconds` | гістограма |
| `trainer_language_switch_ms` | `trainer_language_switch_seconds` | гістограма |
| `trainer_answer_duration_ms` | `trainer_answer_duration_seconds` | гістограма |
| `trainer_dictionary_search_duration_ms` | `trainer_dictionary_search_duration_seconds` | гістограма |
| `trainer_progress_reset_total{outcome}` | `trainer_progress_reset_total{outcome}` | лічильник |
| `trainer_progress_reset_duration_ms` | `trainer_progress_reset_duration_seconds` | гістограма |
| `trainer_extra_word_start_ms` | `trainer_extra_word_start_seconds` | гістограма |
| `trainer_extra_practice_start_ms` | `trainer_extra_practice_start_seconds` | гістограма |
| `trainer_stats_query_ms` | `trainer_stats_query_seconds` | гістограма |

Таблиця показує назви в Prometheus-формі (так їх пише знімок навантажувального стенда). У OpenObserve серії, що надходять через OTLP, зберігаються без суфікса одиниці: наприклад, `trainer_today_ready_bucket`, `trainer_today_ready_count`, `trainer_today_ready_sum`; одиниця `s` лежить у метаданих метрики. Запити в OpenObserve пишіть за назвами без `_seconds`.

Старі назви збережено лише в історичних записах і артефактах минулих прогонів (`test-output`); їх не переписують.

## Resource-атрибути

| Атрибут | Значення |
|---|---|
| `service.name` | `OTEL_SERVICE_NAME`, інакше `constant-learning` |
| `service.namespace` | `constant-learning` (константа) |
| `service.version` | версія збірки без build metadata |
| `deployment.environment.name` | відображене середовище ASP.NET Core |

Додаткові атрибути можна задати через `OTEL_RESOURCE_ATTRIBUTES`; [`ResourceAttributes`](../ConstantLearning/Platform/Telemetry/ResourceAttributes.cs) дає пріоритет `OTEL_SERVICE_NAME` лише для `service.name`.

## Production

Значення `OTEL_*` застосунок отримує з Infisical (`production`, шлях `/app`), як і решту прикладної конфігурації ([деплой](deployment.md)). Експорт трейсів і метрик увімкнено лише за наявності `OTEL_EXPORTER_OTLP_ENDPOINT`; без нього застосунок працює без експорту. Логи йдуть у stdout, їх збирає Alloy.

## Перевірка локально

1. Запустіть тести телеметрії: `dotnet test ConstantLearning.Tests/ConstantLearning.Tests.csproj`.
2. Щоб побачити експорт, підніміть OpenTelemetry Collector (OTLP/gRPC на `4317`) і запустіть застосунок із `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317`.
3. Навантажувальний стенд пише знімок метрик у Prometheus-форматі з новими назвами у `metrics-latest.prom` через `MeterListener`; див. [навантажувальні тести](../tests/load/README.md).
