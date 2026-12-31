# T13: докази закриття застарілих шляхів production

Скопіюй шаблон у `t13-<дата UTC>.md`. Не записуй значення секретів: лише назви, кількості та
ідентифікатори.

Вивід проби та `cl_before`/`cl_after` дає [legacy_denial_probe.py](../legacy_denial_probe.py)
з параметром `--out`.

## Дозволи власника

| Дозвіл | Час у чаті (UTC) | Текст |
|---|---|---|
| A0: знімок лише для читання | | |
| A1: перехід налаштувань | | |
| A2: merge cutover PR | | |
| A3: проби відмови | | |

## Вивід проби

### baseline (`--phase before`)

```text
```

### after (`--phase after`)

```text
```

## Знімки `gh api` (лише назви та кількості)

| Знімок | До | Після |
|---|---|---|
| environment `production` та правила гілок | | |
| назви секретів репозиторію | | |
| групи runner і репозиторії `HeliosRunners` | | |
| rulesets (ID, назва, ефективні налаштування) | | |

## Запуски проб

| Проба | Run id | Job id | Результат |
|---|---|---|---|
| P1: push у main | | | |
| P2: повторний запуск старого run | | | |
| P3: ручний dispatch | | | |
| P4: гілка з environment `production` | | | |

## Стан production

- `cl_before`:
- `cl_after`:
- SHA blob `.github/workflows/ci-cd.yml`:
- SHA коміту `main`:
- Репозиторії групи runner:

## R2a: фази Infisical (без значень)

| Фаза | Час (UTC) | Посилання на identity | Термін дії | Споживач і стан | Результат перевірки |
|---|---|---|---|---|---|
| | | | | | |

## Блокери

Якщо будь-яка проба дала `ALLOWED` або `UNKNOWN`, запиши
`BLOCKER: <probe> still permits an unauthorised write` і зупинись.
