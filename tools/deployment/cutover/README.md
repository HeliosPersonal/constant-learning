# Вимкнення legacy production-деплою

`legacy-shutdown.patch` прибирає з `ci-cd.yml` job `deploy-production`, видаляє `tools/deployment/deploy.py` разом з його тестами та оновлює документацію. Поки патч не накладений, push у `main` розгортає production як раніше. Налаштувань GitHub, Kubernetes та Infisical патч не змінює.

## Застосування

Лише в межах T13, після його погоджень:

1. `python3 -m unittest discover -s tests/delivery -p 'test_*.py' -v`
2. На гілці від `main`: `git apply tools/deployment/cutover/legacy-shutdown.patch`
3. Review і PR.

`tests/delivery/test_cutover.py` чинний, доки файли з патча після накладання не змінювалися. PR, який змінює будь-який із них, видаляє цей тест разом із патчем.

Якщо `git apply` не вдається, перегенерувати патч і провести review; нічого не накладати вручну.

## Зупинка rollout

Спочатку вимкнути захищений workflow. Потім переглянути й скасувати всі run, що ще не почалися (`pending`, `queued`, `waiting`, `requested`), і лише після них `in_progress`: `olympus-deploy.yml` має concurrency group, тому другий run чекає як `pending` і стартує, щойно скасувати перший.

```bash
gh workflow disable olympus-deploy.yml -R HeliosPersonal/infrastructure-helios
for status in pending queued waiting requested; do
  gh run list -R HeliosPersonal/infrastructure-helios --workflow olympus-deploy.yml --status "$status" --json databaseId
done
gh run list -R HeliosPersonal/infrastructure-helios --workflow olympus-deploy.yml --status in_progress --json databaseId
```

Кожен знайдений run скасувати в тому самому порядку:

```bash
gh run cancel <id> -R HeliosPersonal/infrastructure-helios
```

Повторювати перегляд усіх п’яти статусів і скасування, доки кожен список не буде порожнім.

До переходу також вимкнути legacy workflow:

```bash
gh workflow disable ci-cd.yml -R HeliosPersonal/constant-learning
```

Вимкнення не зупиняє вже запущені run: їх треба знайти й скасувати так само (спочатку ті, що чекають, потім `in_progress`), з `--workflow ci-cd.yml -R HeliosPersonal/constant-learning`.

Скасований деплой залишає Deployment у тому стані rollout, якого встиг досягти Kubernetes: прочитати цей стан перед будь-якою наступною дією. Єдиний шлях назад — break-glass rollback власника за `docs/runbooks/constant-learning-break-glass-rollback.md`. Цей файл з’явиться лише в T14; до того власник виконує кроки з розділу Rollback в [документі про деплой](../../../docs/deployment.md#rollback).

## Відновлення

Після переходу розгортати знову лише через новий кандидат і нове схвалення в Olympus. Job `deploy-production` ніколи не відновлювати. Захищений workflow знову вмикає тільки власник:

```bash
gh workflow enable olympus-deploy.yml -R HeliosPersonal/infrastructure-helios
```

Legacy `ci-cd.yml`, якщо його вимикали, власник вмикає лише після того, як PR з патчем змерджено і в `main` немає `deploy-production` (старі run на той момент скасовані):

```bash
gh workflow enable ci-cd.yml -R HeliosPersonal/constant-learning
```

Поки workflow вимкнений, merge нічого не збирає; перша збірка буде на наступному push у `main`.

## Припущення цього переходу

- Secret `constant-learning-infisical` уже існує в namespace `apps-production`: Pod читає Infisical з нього, а не з GitHub.
- Після видалення `deploy.py` цей Secret ніщо не створює й не оновлює автоматично: відтворює та ротує його лише власник вручну через `kubectl` (ротація identity — кроки T13 і T14), після чого перезапускає Pod.
- Repository variable `PUBLIC_HOST` залишається.
- Патч не змінює жодних live-налаштувань.

## Що не доведено офлайн

- E2: повторний запуск старого run `ci-cd.yml` використовує workflow того коміту, де `deploy-production` ще є. Його забороняють лише live-налаштування, і доводить це тільки проба P2 у T13 (`rerun_denied`).
- E4–E6 та E11–E18 також залежать від live-налаштувань (T13, T14).
