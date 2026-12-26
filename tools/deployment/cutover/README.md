# Вимкнення legacy production-деплою

`legacy-shutdown.patch` прибирає з `ci-cd.yml` job `deploy-production`, видаляє `tools/deployment/deploy.py` разом з його тестами та оновлює документацію. Поки патч не накладений, push у `main` розгортає production як раніше. Налаштувань GitHub, Kubernetes та Infisical патч не змінює.

## Застосування

Лише в межах T13, після його погоджень:

1. `python3 -m unittest discover -s tests/delivery -p 'test_*.py' -v`
2. На гілці від `main`: `git apply tools/deployment/cutover/legacy-shutdown.patch`
3. Review і PR.

Якщо `git apply` не вдається, перегенерувати патч і провести review; нічого не накладати вручну.

## Зупинка rollout

Вимкнути захищений workflow, знайти запущений run і скасувати його:

```bash
gh workflow disable olympus-deploy.yml -R HeliosPersonal/infrastructure-helios
gh run list -R HeliosPersonal/infrastructure-helios --workflow olympus-deploy.yml --status in_progress --json databaseId
gh run cancel <id> -R HeliosPersonal/infrastructure-helios
```

До переходу також вимкнути legacy workflow:

```bash
gh workflow disable ci-cd.yml -R HeliosPersonal/constant-learning
```

Вимкнення не зупиняє вже запущений run: його треба знайти й скасувати так само, з `--workflow ci-cd.yml -R HeliosPersonal/constant-learning`. Run, що чекає черги або схвалення, не має статусу `in_progress`: перевірити `queued` і `waiting` та скасувати їх теж.

Скасований деплой залишає Deployment у тому стані rollout, якого встиг досягти Kubernetes: прочитати цей стан перед будь-якою наступною дією. Єдиний шлях назад — break-glass rollback власника за `docs/runbooks/constant-learning-break-glass-rollback.md` у `HeliosPersonal/infrastructure-helios`.

## Відновлення

Після переходу розгортати знову лише через новий кандидат і нове схвалення в Olympus. Job `deploy-production` ніколи не відновлювати. Захищений workflow знову вмикає тільки власник:

```bash
gh workflow enable olympus-deploy.yml -R HeliosPersonal/infrastructure-helios
```

## Припущення цього переходу

- Secret `constant-learning-infisical` уже існує в namespace `apps-production`: Pod читає Infisical з нього, а не з GitHub.
- Repository variable `PUBLIC_HOST` залишається.
- Патч не змінює жодних live-налаштувань.

## Що не доведено офлайн

- E2: повторний запуск старого run `ci-cd.yml` використовує workflow того коміту, де `deploy-production` ще є. Його забороняють лише live-налаштування, і доводить це тільки проба P2 у T13 (`rerun_denied`).
- E4–E6 та E11–E18 також залежать від live-налаштувань (T13, T14).
