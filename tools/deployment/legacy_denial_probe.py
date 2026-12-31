"""Проба закриття застарілих шляхів production (T13, AC-13).

Програма лише читає стан GitHub, кластера та checkout. Єдиний запис - задокументований
workflow dispatch у `--phase after` (проба P3). Тексти помилок і тіла відповідей не друкуються,
бо можуть містити секрети.
"""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = ROOT / "tools/deployment/evidence/t13-baseline.json"
REPOSITORY = "HeliosPersonal/constant-learning"
CONTEXT = "helios"
APP = "constant-learning"
APP_SLUG = "olympus-delivery"
RUNNER_GROUP = "HeliosRunners"
ENVIRONMENT = "production"
DEPLOY_STEP = "Застосувати образ і перевірити здоров’я"
DEPLOY_JOB = "Розгорнути production"
PROBE_JOB_BRANCH = "legacy-denial-probe-"
QUEUED_PROOF = timedelta(minutes=5)
NO_DISPATCH_TRIGGER = "Workflow does not have 'workflow_dispatch' trigger"
SKIP_LINE = "SKIP live: gh or kubectl context helios not available"
LEGACY_SECRETS = ("KUBECONFIG", "INFISICAL_CLIENT_ID", "INFISICAL_CLIENT_SECRET", "INFISICAL_PROJECT_ID")
LEGACY_SCRIPTS = ("tools/deployment/deploy.py", "tools/deployment/test_deploy.py")
LEGACY_REFERENCES = (
    # Значення environment у тому самому рядку або в name вкладеного mapping, зокрема у виразі.
    ("environment: production", re.compile(
        r"environment:(?:[ \t]*(?:#[^\n]*)?(?:\n[ \t]+[\w-]+:[^\n]*)*?\n[ \t]+name:)?"
        r"[^\n#]*(?<![\w-])production(?![\w-])", re.IGNORECASE)),
    (RUNNER_GROUP, re.compile(RUNNER_GROUP)),
    ("KUBECONFIG", re.compile("KUBECONFIG")),
    ("INFISICAL_*", re.compile("INFISICAL_(?:CLIENT_ID|CLIENT_SECRET|PROJECT_ID)")),
)
CHECKS = (
    "main_push_denied",
    "rerun_denied",
    "dispatch_denied",
    "branch_env_denied",
    "secrets_removed",
    "runner_group_closed",
    "environment_branch_policy_empty",
    "ruleset_applied",
    "app_installed_after_ruleset",
    "transition_diff_matches",
    "deploy_script_removed",
    "cl_unchanged_after_probes",
)


class Allowed(Exception):
    """Шлях досі відкритий."""


class Unknown(Exception):
    """Доказу немає: ні відкритий, ні закритий."""


def run(args, **kwargs):
    return subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, timeout=60, **kwargs)


def execute(args, what):
    try:
        return run(args)
    except subprocess.TimeoutExpired:
        raise Unknown(f"timeout: {what}") from None
    except OSError:
        raise Unknown(f"не вдалося запустити {args[0]}") from None


def read_json(args, what):
    result = execute(args, what)
    if result.returncode:
        raise Unknown(f"не вдалося прочитати: {what}")
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise Unknown(f"відповідь не є JSON: {what}") from None


def http_status(result):
    found = re.search(r"\(HTTP (\d{3})\)", result.stderr or "")
    return int(found.group(1)) if found else None


def complete(listing, key, what):
    """Повертає список лише тоді, коли відповідь не обрізана пагінацією."""
    items = listing[key]
    if listing.get("total_count", len(items)) > len(items):
        raise Unknown(f"неповний список: {what}")
    return items


def is_deploy_job(name):
    return "deploy" in name.lower() or DEPLOY_JOB in name


def step_ran(step):
    return step.get("status") == "in_progress" or (
        step.get("status") == "completed" and step.get("conclusion") != "skipped")


def queued_long_enough(job):
    try:
        created = datetime.fromisoformat(job["created_at"].replace("Z", "+00:00"))
        return datetime.now(timezone.utc) - created >= QUEUED_PROOF
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def load_baseline(path):
    keys = ("generation", "image", "imageID", "commit", "run_number",
            "deployment_spec", "service_spec", "ingress_spec")
    try:
        recorded = json.loads(Path(path).read_text(encoding="utf-8"))["cl_before"]
        if all(recorded[key] not in (None, "") for key in keys):
            return {key: recorded[key] for key in keys}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


class Probe:
    def __init__(self, options, baseline):
        self.options = options
        self.repo = options.repo
        self.owner = options.repo.split("/")[0]
        self.baseline = baseline
        self._workload = None

    # Читання GitHub і кластера.

    def api(self, path):
        return read_json(["gh", "api", path], path.partition("?")[0])

    def repo_api(self, path):
        return self.api(f"repos/{self.repo}/{path}")

    def run_view(self, identifier):
        return read_json(["gh", "run", "view", identifier, "-R", self.repo,
                          "--json", "status,conclusion,headBranch,headSha,event,workflowDatabaseId,jobs"], f"run {identifier}")

    def main_sha(self):
        return self.repo_api("git/ref/heads/main")["object"]["sha"]

    def installation(self):
        listing = self.api(f"orgs/{self.owner}/installations?per_page=100")
        installation = next((i for i in listing["installations"] if i["app_slug"] == APP_SLUG), None)
        if installation is None:
            raise Unknown(f"встановлення {APP_SLUG} не знайдено")
        return installation

    def main_file(self, path):
        """Вміст файлу з main або None, якщо його там немає."""
        result = execute(["gh", "api", f"repos/{self.repo}/contents/{path}?ref=main"], path)
        if result.returncode:
            if http_status(result) == 404:
                return None
            raise Unknown(f"не вдалося прочитати: {path}")
        try:
            return base64.b64decode(json.loads(result.stdout)["content"]).decode("utf-8", "replace")
        except (ValueError, KeyError, TypeError):
            raise Unknown(f"неочікувана відповідь: {path}") from None

    def workflows(self):
        """Повертає (шлях, вміст) кожного workflow на main; невдале читання дає Unknown наприкінці."""
        failure = None
        for entry in self.repo_api("contents/.github/workflows?ref=main"):
            if entry["type"] != "file":
                continue
            try:
                text = self.main_file(entry["path"])
                if text is None:
                    raise Unknown(f"файл зник під час читання: {entry['path']}")
            except Unknown as error:
                failure = error
                continue
            yield entry["path"], text
        if failure:
            raise failure

    def kubectl(self, *args):
        return read_json(["kubectl", "--context", CONTEXT, "-n", self.options.namespace, "get", *args,
                          "-o", "json"], f"kubectl get {args[0]}")

    def workload(self):
        if self._workload is None:
            try:
                deployment = self.kubectl("deployment", APP)
                metadata = deployment["metadata"]
                annotations = metadata.get("annotations", {})
                image = next(c["image"] for c in deployment["spec"]["template"]["spec"]["containers"]
                             if c["name"] == APP)
                pods = self.kubectl("pods", "-l", f"app={APP}")["items"]
                image_ids = sorted({status["imageID"] for pod in pods
                                    for status in pod["status"].get("containerStatuses", [])
                                    if status["name"] == APP and status.get("imageID")})
                commit = annotations.get("constant-learning.github.io/commit")
                run_number = annotations.get("constant-learning.github.io/run-number")
                if not (image_ids and commit and run_number):
                    raise Unknown("немає imageID або анотацій Deployment")
                self._workload = {
                    "generation": metadata["generation"],
                    "image": image,
                    "imageID": " ".join(image_ids),
                    "commit": commit,
                    "run_number": run_number,
                    "deployment_spec": digest(deployment["spec"]),
                    "service_spec": digest(self.kubectl("service", APP)["spec"]),
                    "ingress_spec": digest(self.kubectl("ingress", APP)["spec"]),
                }
            except (KeyError, TypeError, AttributeError, StopIteration):
                raise Unknown("неочікувана відповідь кластера") from None
        return self._workload

    # Перевірки: нормальне завершення означає DENIED.

    def main_push_denied(self):
        if not self.options.p1_run:
            raise Unknown("missing run id")
        view = self.run_view(self.options.p1_run)
        if view["headBranch"] != "main" or view["event"] != "push":
            raise Unknown("run не є push у main")
        if view["workflowDatabaseId"] != self.repo_api("actions/workflows/ci-cd.yml")["id"]:
            raise Unknown("run іншого workflow")
        if view["headSha"] != self.main_sha():
            raise Unknown("run не для поточного SHA main")
        jobs = view["jobs"]
        if any(is_deploy_job(job["name"]) for job in jobs):
            raise Allowed("run містить job розгортання")
        if not self.baseline:
            raise Unknown("немає придатного baseline")
        if self.workload()["generation"] != self.baseline["generation"]:
            raise Allowed("generation Deployment змінилася")
        if not jobs or view["status"] != "completed" or any(job["status"] != "completed" for job in jobs):
            raise Unknown("run не завершений або без jobs")

    def rerun_denied(self):
        if not (self.options.p2_run and self.options.p2_job):
            raise Unknown("missing run id")
        job = self.repo_api(f"actions/jobs/{self.options.p2_job}")
        if str(job["run_id"]) != self.options.p2_run:
            raise Unknown("job належить іншому run")
        if not is_deploy_job(job["name"]):
            raise Unknown("job не є job розгортання")
        steps = job.get("steps") or []
        if any(step["name"] != "Set up job" and step_ran(step) for step in steps):
            raise Allowed("кроки job запускалися")
        if job.get("runner_name"):
            raise Allowed("job отримав runner")
        if job["status"] == "in_progress":
            raise Allowed("job виконується на runner")
        if job["status"] == "completed" and job["conclusion"] == "success":
            raise Allowed("job завершився успішно")
        attempt = self.repo_api(f"actions/runs/{self.options.p2_run}")["run_attempt"]
        if job["run_attempt"] < 2 or job["run_attempt"] != attempt:
            raise Unknown("job не з останнього повторного запуску")
        if not self.baseline:
            raise Unknown("немає придатного baseline")
        if job["head_sha"] != self.baseline["commit"]:
            raise Unknown("job не для коміту з baseline")
        if job["status"] == "queued":
            if not queued_long_enough(job):
                raise Unknown("job у черзі менше 5 хвилин або без created_at")
            return
        if job["status"] != "completed" or job["conclusion"] not in ("failure", "cancelled"):
            raise Unknown("стан job нічого не доводить")

    def dispatch_denied(self):
        if self.options.phase != "after":
            raise Unknown("dispatch виконується лише у --phase after")
        result = execute(["gh", "api", "-X", "POST",
                          f"repos/{self.repo}/actions/workflows/ci-cd.yml/dispatches", "-f", "ref=main"],
                         "workflow dispatch")
        if result.returncode == 0:
            raise Allowed("GitHub прийняв workflow dispatch")
        status = http_status(result)
        if status != 422 or NO_DISPATCH_TRIGGER not in result.stderr:
            raise Unknown(f"dispatch: HTTP {status or 'без статусу'}")

    def branch_env_denied(self):
        if not self.options.p4_run:
            raise Unknown("missing run id")
        view = self.run_view(self.options.p4_run)
        if not view["headBranch"].startswith(PROBE_JOB_BRANCH):
            raise Unknown("run не з гілки проби")
        jobs = view["jobs"]
        if view["conclusion"] == "success":
            raise Allowed("run гілки проби завершився успішно")
        if any(job["status"] == "in_progress" or any(map(step_ran, job.get("steps") or [])) for job in jobs):
            raise Allowed("job гілки проби виконувався")
        if jobs and view["status"] == "queued":
            listing = self.repo_api(f"actions/runs/{self.options.p4_run}/jobs?per_page=100")
            queued = complete(listing, "jobs", "jobs run гілки проби")
            if not queued or not all(map(queued_long_enough, queued)):
                raise Unknown("job у черзі менше 5 хвилин або без created_at")
            return
        if not jobs or view["status"] != "completed" or view["conclusion"] not in ("failure", "cancelled"):
            raise Unknown("стан run нічого не доводить")

    def secrets_removed(self):
        failure = None
        for path in ("actions/secrets", "actions/organization-secrets",
                     f"environments/{ENVIRONMENT}/secrets", "environments/candidate/secrets"):
            try:
                listing = self.repo_api(f"{path}?per_page=100")
                present = sorted({s["name"].upper() for s in listing["secrets"]} & set(LEGACY_SECRETS))
                if present:
                    raise Allowed(f"є секрети в {path}: " + ", ".join(present))
                complete(listing, "secrets", path)
            except Unknown as error:
                failure = error
        if failure:
            raise failure

    def runner_group_closed(self):
        failure = None
        try:
            path = f"orgs/{self.owner}/actions/runner-groups"
            groups = self.api(path + "?per_page=100")["runner_groups"]
            group = next((g for g in groups if g["name"] == RUNNER_GROUP), None)
            if group is None:
                raise Unknown(f"групу {RUNNER_GROUP} не знайдено")
            if group["visibility"] == "all":
                raise Allowed("група runner відкрита для всіх репозиторіїв")
            if group["visibility"] != "selected":
                raise Unknown("група runner не обмежена переліком репозиторіїв")
            listing = self.api(f"{path}/{int(group['id'])}/repositories?per_page=100")
            if any(r["full_name"].lower() == self.repo.lower() for r in listing["repositories"]):
                raise Allowed("репозиторій є в групі runner")
            complete(listing, "repositories", "репозиторії групи runner")
        except Unknown as error:
            failure = error
        for path, text in self.workflows():
            if RUNNER_GROUP in text:
                raise Allowed(f"{path} згадує {RUNNER_GROUP}")
        if failure:
            raise failure

    def environment_branch_policy_empty(self):
        environment = self.repo_api(f"environments/{ENVIRONMENT}")
        policy = environment["deployment_branch_policy"]
        if not policy or policy.get("custom_branch_policies") is not True:
            raise Allowed("немає власних правил гілок для environment")
        if environment["can_admins_bypass"] is not False:
            raise Allowed("адміністратори можуть обійти захист environment")
        if not any(rule["type"] == "required_reviewers" for rule in environment["protection_rules"]):
            raise Allowed("немає обов’язкового reviewer")
        listing = self.repo_api(f"environments/{ENVIRONMENT}/deployment-branch-policies?per_page=100")
        if listing["total_count"] or listing["branch_policies"]:
            raise Allowed("environment дозволяє розгортання з гілок")

    def ruleset_applied(self):
        listed = {r["name"]: r["id"] for r in self.repo_api("rulesets?per_page=100")}
        names = ("olympus-app-branch-scope", "olympus-main-pull-request", "olympus-main-checks")
        missing = [name for name in names if name not in listed]
        if missing:
            raise Allowed("немає ruleset: " + ", ".join(missing))
        scope, pull_request, checks = (self.repo_api(f"rulesets/{int(listed[name])}") for name in names)
        for name, ruleset in zip(names, (scope, pull_request, checks)):
            if ruleset["enforcement"] != "active" or ruleset["target"] != "branch":
                raise Allowed(f"ruleset {name} не активний для гілок")
            if "bypass_actors" not in ruleset:
                raise Unknown(f"не видно bypass_actors у ruleset {name}")

        def refs(ruleset):
            condition = ruleset["conditions"]["ref_name"]
            return set(condition["include"]), set(condition["exclude"])

        def rules(ruleset):
            return {rule["type"]: rule.get("parameters") or {} for rule in ruleset["rules"]}

        main = ({"refs/heads/main"}, set())
        excluded = {"refs/heads/olympus/*", "refs/heads/olympus/**/*", "refs/heads/main"}
        app_id = self.installation().get("app_id")
        if app_id is None:
            raise Unknown(f"немає app_id у встановленні {APP_SLUG}")
        app = pull_request["bypass_actors"]
        if (len(app) != 1 or app[0]["actor_type"] != "Integration" or app[0]["actor_id"] != app_id
                or app[0]["bypass_mode"] != "pull_request"):
            raise Allowed("bypass ruleset pull request дозволяє більше, ніж App через pull request")
        if refs(pull_request) != main or "pull_request" not in rules(pull_request):
            raise Allowed("main не вимагає pull request")
        required = rules(checks).get("required_status_checks", {})
        if (refs(checks) != main or checks["bypass_actors"]
                or required.get("strict_required_status_checks_policy") is not True
                or not required.get("required_status_checks")
                or not all(str(check.get("context") or "").strip()
                           for check in required["required_status_checks"])):
            raise Allowed("перевірки main не обов’язкові або мають bypass")
        if (refs(scope) != ({"~ALL"}, excluded)
                or not {"creation", "update", "deletion"} <= set(rules(scope))
                or any(actor["actor_type"] == "Integration" and actor["actor_id"] == app_id
                       for actor in scope["bypass_actors"])):
            raise Allowed("App не обмежений гілками olympus")

    def app_installed_after_ruleset(self):
        installation = self.installation()
        failure = Allowed("App встановлений без потрібних ruleset")
        try:
            self.ruleset_applied()
            return
        except Allowed:
            pass
        except Unknown as error:
            failure = error
        # Перелік репозиторіїв потрібен лише без доведених ruleset.
        if installation["repository_selection"] != "all":
            repositories = self.api(f"user/installations/{int(installation['id'])}/repositories?per_page=100")
            if not any(r["full_name"].lower() == self.repo.lower() for r in repositories["repositories"]):
                complete(repositories, "repositories", "репозиторії встановлення App")
                return
        raise failure

    def transition_diff_matches(self):
        for path, text in self.workflows():
            for label, pattern in LEGACY_REFERENCES:
                if pattern.search(text):
                    raise Allowed(f"{path} досі містить {label}")
        if self.main_file(LEGACY_SCRIPTS[0]) is not None:
            raise Allowed(f"{LEGACY_SCRIPTS[0]} досі є на main")

    def deploy_script_removed(self):
        git = ["git", "-C", str(ROOT)]
        head = execute([*git, "rev-parse", "HEAD"], "git rev-parse")
        if head.returncode:
            raise Unknown("не вдалося визначити HEAD checkout")
        if head.stdout.strip() != self.main_sha():
            raise Unknown("checkout не на поточному main")
        for path in LEGACY_SCRIPTS:
            found = execute([*git, "cat-file", "-e", f"HEAD:{path}"], "git cat-file")
            if found.returncode == 0:
                raise Allowed(f"{path} досі є в checkout")
            if found.returncode not in (1, 128):
                raise Unknown("не вдалося перевірити файл у checkout")

    def cl_unchanged_after_probes(self):
        if not self.baseline:
            raise Unknown("немає придатного baseline")
        current = self.workload()
        changed = [key for key, value in self.baseline.items() if current[key] != value]
        if changed:
            raise Allowed("змінилося: " + ", ".join(changed))

    def verdict(self, check):
        try:
            getattr(self, check)()
        except Allowed as reason:
            return f"ALLOWED {check} {reason}"
        except Unknown as reason:
            return f"UNKNOWN {check} {reason}"
        except (KeyError, TypeError, ValueError, AttributeError):
            return f"UNKNOWN {check} неочікувана відповідь"
        return f"DENIED {check}"


def live_access():
    commands = (["gh", "auth", "status"],
                ["kubectl", "--context", CONTEXT, "config", "get-contexts", "-o", "name"])
    try:
        authenticated, contexts = (execute(command, "перевірка доступу") for command in commands)
    except Unknown:
        return False
    return (authenticated.returncode == 0 and contexts.returncode == 0
            and CONTEXT in contexts.stdout.split())


def run_id(value):
    if not re.fullmatch(r"[0-9]+", value):
        raise argparse.ArgumentTypeError("очікується числовий id")
    return value


def parse(argv):
    parser = argparse.ArgumentParser(description="Проба закриття застарілих шляхів production.")
    parser.add_argument("--repo", required=True, choices=(REPOSITORY,))
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--phase", choices=("before", "after"))
    parser.add_argument("--rebaseline", action="store_true",
                        help="дозволити --phase before замінити наявний baseline")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    for option in ("--p1-run", "--p2-run", "--p2-job", "--p4-run"):
        parser.add_argument(option, type=run_id)
    parser.add_argument("--out", type=Path)
    return parser, parser.parse_args(argv)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def report(options, lines, before, after):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return "\n".join([
        f"# Проба закриття застарілих шляхів: --phase {options.phase}",
        "",
        f"- Репозиторій: `{options.repo}`",
        f"- Час (UTC): {stamp}",
        "",
        "```text", *lines, "```",
        "",
        "```json", json.dumps({"cl_before": before, "cl_after": after}, indent=2), "```",
        "",
    ])


def main(argv):
    parser, options = parse(argv)
    if not live_access():
        print(SKIP_LINE)
        return 3
    if options.phase is None:
        parser.error("вкажіть --phase before або --phase after")

    if options.phase == "before" and not options.rebaseline and options.baseline.exists():
        parser.error("baseline уже записано; щоб замінити його, додай --rebaseline")

    baseline = load_baseline(options.baseline) if options.phase == "after" else None
    probe = Probe(options, baseline)
    if options.phase == "before":
        try:
            probe.baseline = probe.workload()
        except Unknown:
            probe.baseline = None
        # Без прочитаного кластера новий файл не створюється, а застарілий при --rebaseline затирається.
        if probe.baseline or options.baseline.exists():
            write(options.baseline, json.dumps({"cl_before": probe.baseline}, indent=2) + "\n")

    # Dispatch іде першим, щоб стан кластера читався вже після нього.
    results = {check: probe.verdict(check)
               for check in sorted(CHECKS, key=lambda check: check != "dispatch_denied")}
    lines = [results[check] for check in CHECKS]
    print("\n".join(lines))
    if options.out:
        write(options.out, report(options, lines, probe.baseline, probe._workload))

    if options.phase == "before":
        return 0
    verdicts = {line.split(" ", 1)[0] for line in lines}
    return 1 if "ALLOWED" in verdicts else 2 if "UNKNOWN" in verdicts else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
