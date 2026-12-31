"""Офлайн-перевірки проби закриття застарілих шляхів (T13, AC-13).

Шов для реалізації `tools/deployment/legacy_denial_probe.py`:

* `main(argv: list[str]) -> int` повертає код виходу, `argv` без імені програми;
* `run(args: list[str], ...) -> subprocess.CompletedProcess` (текстові `stdout` і `stderr`) -
  єдине місце, де програма запускає `gh`, `kubectl` і `git`. Ненульовий код не є винятком;
  відсутня програма дає `FileNotFoundError`, вичерпаний timeout - `subprocess.TimeoutExpired`.
  Тести замінюють саме цей атрибут модуля; додаткові іменовані аргументи ігноруються.

Дозволені виклики (усе інше, зокрема будь-який запис, крім одного dispatch, провалює тест):

* `gh auth status`;
* `gh api <шлях>` без `--jq`, `-q`, `--template` і `--slurp`: JSON розбирає сама програма;
* `gh run view <id> -R <repo> --json <поля>`;
* JSON run і job містять поля REST (`run_attempt`, `head_sha`, `path`, `runner_name`,
  `created_at`); `gh run view --json` віддає їхні відповідники (`attempt`, `headSha`,
  `createdAt`, `workflowName`, `workflowDatabaseId`), але в його jobs немає `created_at`;
* `gh api -X POST repos/<repo>/actions/workflows/ci-cd.yml/dispatches -f ref=main`
  (лише у `--phase after`);
* `kubectl --context helios config get-contexts|version|cluster-info`;
* `kubectl --context helios -n apps-production get deployment|service|ingress constant-learning -o json`;
* `kubectl --context helios -n apps-production get pods -l app=constant-learning -o json`;
* `git [-C <шлях>] rev-parse HEAD` і `git [-C <шлях>] cat-file -e HEAD:<файл>`.

`ref` для contents передається в самому шляху (`?ref=main`), а не через `-f`.
Шляхи `gh api`, які моделює підробка, перелічені в `FakeWorld.api`.
"""

import base64
import contextlib
import copy
from datetime import datetime, timedelta, timezone
import importlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import urllib.request


REPO = "HeliosPersonal/constant-learning"
ORG = "HeliosPersonal"
NAMESPACE = "apps-production"
APP = "constant-learning"
MAIN_SHA = "a" * 40
P1_RUN, P2_RUN, P2_JOB, P4_RUN = "101", "202", "303", "404"
DEPLOY_STEP = "Застосувати образ і перевірити здоров’я"
DEPLOY_JOB = "Розгорнути production"
SKIP_LINE = "SKIP live: gh or kubectl context helios not available"
SENTINEL = "SENTINEL-SECRET-VALUE-9f3c"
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
LEGACY_SECRETS = ("KUBECONFIG", "INFISICAL_CLIENT_ID", "INFISICAL_CLIENT_SECRET", "INFISICAL_PROJECT_ID")
OLD_SHA = "e" * 40  # анотація commit у baseline і head_sha старого run
NO_TRIGGER = "Workflow does not have 'workflow_dispatch' trigger"
APP_ID = 77
CLEAN_WORKFLOW = (
    "name: ci\non:\n  push:\n    branches: [main]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
    "    steps:\n      - run: echo test\n"
)


def ago(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def http_error(status, message="error"):
    # Повідомлення навмисно містить «секрет»: програма не має права його друкувати.
    message = f"{message} {SENTINEL}"
    return done(json.dumps({"message": message, "status": str(status)}), 1, f"gh: {message} (HTTP {status})")


def ruleset(identifier, name, include, exclude, actors, rules):
    return {"id": identifier, "name": name, "target": "branch", "enforcement": "active",
            "bypass_actors": actors, "conditions": {"ref_name": {"include": include, "exclude": exclude}},
            "rules": rules}


def reviewed_rulesets():
    """Три політики з tests/delivery/live/rulesets/render.py в infrastructure-helios."""
    main = ["refs/heads/main"]
    return [
        ruleset(1, "olympus-app-branch-scope", ["~ALL"],
                ["refs/heads/olympus/*", "refs/heads/olympus/**/*", "refs/heads/main"], [],
                [{"type": kind} for kind in ("creation", "update", "deletion")]),
        ruleset(2, "olympus-main-pull-request", main, [],
                [{"actor_type": "Integration", "actor_id": APP_ID, "bypass_mode": "pull_request"}],
                [{"type": "pull_request", "parameters": {"required_approving_review_count": 0}}]),
        ruleset(3, "olympus-main-checks", main, [], [],
                [{"type": "required_status_checks", "parameters": {
                    "strict_required_status_checks_policy": True,
                    "required_status_checks": [{"context": "test"}]}}]),
    ]


class FakeWorld:
    """Підроблені GitHub, кластер і checkout. Типовий стан: усі шляхи закриті."""

    def __init__(self):
        self.calls = []
        # Переживає повторний __init__ між subTest, щоб заборонений виклик не загубився.
        self.forbidden = getattr(self, "forbidden", [])
        self.gh_missing = False
        self.gh_logged_in = True
        self.context_available = True
        self.failures = {}  # фрагмент команди -> результат або виняток
        self.secrets = ["SOME_OTHER_SECRET"]
        self.secrets_total = None
        self.groups = [{"id": 5, "name": "HeliosRunners", "visibility": "selected"}]
        self.group_repositories = ["HeliosPersonal/infrastructure-helios", "HeliosPersonal/overflow"]
        self.workflows = {"ci-cd.yml": CLEAN_WORKFLOW, "load-report.yaml": CLEAN_WORKFLOW}
        self.main_files = {}  # файли main поза .github/workflows
        self.org_secrets = []
        self.environment_secrets = {"production": [], "candidate": []}
        self.environment = {
            "name": "production", "can_admins_bypass": False,
            "protection_rules": [{"type": "required_reviewers", "reviewers": [{"type": "User"}]},
                                 {"type": "branch_policy"}],
            "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True},
        }
        self.branch_policies = []
        self.rulesets = reviewed_rulesets()
        self.installations = [{"id": 9, "app_id": APP_ID, "app_slug": "olympus-delivery",
                               "repository_selection": "selected"}]
        self.installed = ["HeliosPersonal/olympus", "HeliosPersonal/infrastructure-helios"]
        self.dispatch_status = 422
        self.dispatch_message = NO_TRIGGER
        self.runs = {
            P1_RUN: {"status": "completed", "conclusion": "success", "headBranch": "main", "event": "push",
                     "headSha": MAIN_SHA, "attempt": 1, "createdAt": ago(hours=1), "workflow": "ci-cd.yml",
                     "jobs": [{"name": "Тести бекенду та образ", "status": "completed", "conclusion": "success",
                               "steps": [{"name": "Set up job", "status": "completed",
                                          "conclusion": "success"}]}]},
            P4_RUN: {"status": "completed", "conclusion": "failure",
                     "headBranch": "legacy-denial-probe-2026-12-31", "event": "push", "headSha": "d" * 40,
                     "attempt": 1, "createdAt": ago(hours=1), "workflow": "probe.yml",
                     "jobs": [{"name": "probe", "status": "completed", "conclusion": "failure", "steps": [],
                               "runner_name": None, "created_at": ago(hours=1)}]},
            P2_RUN: {"status": "completed", "conclusion": "failure", "headBranch": "main", "event": "push",
                     "headSha": OLD_SHA, "attempt": 2, "createdAt": ago(days=20), "workflow": "ci-cd.yml",
                     "jobs": []},
        }
        self.jobs = {P2_JOB: {"id": int(P2_JOB), "run_id": int(P2_RUN), "name": DEPLOY_JOB,
                              "status": "completed", "conclusion": "failure", "steps": [], "run_attempt": 2,
                              "head_sha": OLD_SHA, "runner_name": "", "created_at": ago(minutes=20)}}
        self.head = MAIN_SHA
        self.head_files = set()
        self.generation = 7
        self.image = "ghcr.io/heliospersonal/constant-learning@sha256:" + "b" * 64
        self.image_id = "ghcr.io/heliospersonal/constant-learning@sha256:" + "c" * 64
        self.annotations = {"constant-learning.github.io/commit": OLD_SHA,
                            "constant-learning.github.io/run-number": "41"}
        self.service_port = 80
        self.ingress_host = "cl.example.org"
        self.replicas = 1

    def run(self, args, **_kwargs):
        args = [str(a) for a in args]
        self.calls.append(args)
        program = os.path.basename(args[0])
        if program == "gh" and self.gh_missing:
            raise FileNotFoundError(2, "No such file or directory", "gh")
        if program == "gh" and not self.gh_logged_in:
            return done("", 1, "gh: not logged in " + SENTINEL)
        line = " ".join(args)
        for fragment, result in self.failures.items():
            if fragment in line:
                if isinstance(result, BaseException):
                    raise result
                return result
        handler = {"gh": self.gh, "kubectl": self.kubectl, "git": self.git}.get(program)
        return handler(args[1:]) if handler else self.refuse(args)

    def refuse(self, args):
        self.forbidden.append(args)
        return done("", 1, "forbidden")

    def gh(self, args):
        if args[:2] == ["auth", "status"]:
            return done("Logged in")
        if args[:2] == ["run", "view"]:
            return self.run_view(args[2:])
        if args[:1] != ["api"]:
            return self.refuse(["gh", *args])
        method, path, fields, include = None, None, [], False
        rest = iter(args[1:])
        for arg in rest:
            if arg in ("-X", "--method"):
                method = next(rest)
            elif arg in ("-f", "--raw-field", "-F", "--field"):
                fields.append(next(rest))
            elif arg in ("-H", "--header"):
                next(rest)
            elif arg in ("-i", "--include"):
                include = True
            elif arg in ("--paginate", "--silent"):
                continue
            elif arg.startswith("-"):
                return self.refuse(["gh", *args])
            else:
                path = arg
        method = (method or ("POST" if fields else "GET")).upper()
        path, _, query = (path or "").lstrip("/").partition("?")
        if method == "POST":
            if path != f"repos/{REPO}/actions/workflows/ci-cd.yml/dispatches" or fields != ["ref=main"]:
                return self.refuse(["gh", *args])
            status = self.dispatch_status
            result = done() if status == 204 else http_error(status, self.dispatch_message)
            if include:
                result.stdout = f"HTTP/2.0 {status} X\r\n\r\n{result.stdout}"
            return result
        if method != "GET" or fields:
            return self.refuse(["gh", *args])
        return self.api(path, query, args)

    def api(self, path, query, args):
        base = f"repos/{REPO}/"
        group = f"orgs/{ORG}/actions/runner-groups"
        contents = base + "contents/"
        if path == base + "actions/secrets":
            total = len(self.secrets) if self.secrets_total is None else self.secrets_total
            return self.json({"total_count": total, "secrets": [{"name": n} for n in self.secrets]})
        if path == base + "actions/organization-secrets":
            return self.names("secrets", self.org_secrets)
        for environment, names in self.environment_secrets.items():
            if path == base + f"environments/{environment}/secrets":
                return self.names("secrets", names)
        if path == base + "actions/workflows/ci-cd.yml":
            return self.json({"id": 1, "name": "ci-cd", "path": ".github/workflows/ci-cd.yml"})
        if path == group:
            return self.json({"total_count": len(self.groups), "runner_groups": self.groups})
        if path == group + "/5/repositories":
            return self.repositories(self.group_repositories)
        if path.startswith(contents):
            return self.content(path[len(contents):], query, args)
        if path == base + "environments/production":
            return self.json(self.environment)
        if path == base + "environments/production/deployment-branch-policies":
            return self.json({"total_count": len(self.branch_policies), "branch_policies": self.branch_policies})
        if path == base + "rulesets":
            return self.json([{k: r[k] for k in ("id", "name", "target", "enforcement")} for r in self.rulesets])
        if path.startswith(base + "rulesets/"):
            found = [r for r in self.rulesets if str(r["id"]) == path.rsplit("/", 1)[1]]
            return self.json(found[0]) if found else http_error(404)
        if path == f"orgs/{ORG}/installations":
            return self.json({"total_count": len(self.installations), "installations": self.installations})
        if path == "user/installations/9/repositories":
            return self.repositories(self.installed)
        if path in (base + "git/ref/heads/main", base + "git/refs/heads/main"):
            return self.json({"ref": "refs/heads/main", "object": {"sha": MAIN_SHA, "type": "commit"}})
        if path == base + "commits/main":
            return self.json({"sha": MAIN_SHA})
        if path.startswith(base + "actions/jobs/"):
            job = self.jobs.get(path.rsplit("/", 1)[1])
            return self.json(job) if job else http_error(404)
        if path.startswith(base + "actions/runs/"):
            parts = path[len(base + "actions/runs/"):].split("/")
            run = self.runs.get(parts[0])
            if run and parts[1:] == ["jobs"]:
                jobs = [job for job in self.jobs.values() if str(job["run_id"]) == parts[0]] or run["jobs"]
                return self.json({"total_count": len(jobs), "jobs": jobs})
            if run and not parts[1:]:
                return self.json({"id": int(parts[0]), "status": run["status"], "conclusion": run["conclusion"],
                                  "head_branch": run["headBranch"], "head_sha": run["headSha"],
                                  "event": run["event"], "run_attempt": run["attempt"],
                                  "created_at": run["createdAt"], "name": run["workflow"],
                                  "workflow_id": 1 if run["workflow"] == "ci-cd.yml" else 2,
                                  "path": ".github/workflows/" + run["workflow"]})
            return http_error(404)
        return self.refuse(["gh", *args])

    @staticmethod
    def json(value):
        return done(json.dumps(value))

    def names(self, key, names):
        return self.json({"total_count": len(names), key: [{"name": n} for n in names]})

    def repositories(self, names):
        return self.json({"total_count": len(names),
                          "repositories": [{"full_name": n, "name": n.split("/")[1]} for n in names]})

    def content(self, path, query, args):
        if query != "ref=main":
            return self.refuse(["gh", *args])
        files = {".github/workflows/" + n: text for n, text in self.workflows.items()}
        files.update(self.main_files)
        if path == ".github/workflows":
            return self.json([{"name": n, "path": ".github/workflows/" + n, "type": "file"}
                              for n in self.workflows])
        if path not in files:
            return http_error(404)
        encoded = base64.encodebytes(files[path].encode()).decode()
        return self.json({"name": path.rsplit("/", 1)[1], "path": path, "type": "file",
                          "encoding": "base64", "content": encoded, "sha": "f" * 40})

    def run_view(self, args):
        identifier, fields = None, []
        rest = iter(args)
        for arg in rest:
            if arg in ("-R", "--repo"):
                if next(rest) != REPO:
                    return self.refuse(["gh", "run", "view", *args])
            elif arg == "--json":
                fields = next(rest).split(",")
            elif arg.startswith("-"):
                return self.refuse(["gh", "run", "view", *args])
            else:
                identifier = arg
        if identifier not in self.runs:
            return http_error(404)
        run = self.runs[identifier]
        view = dict(run, workflowName=run["workflow"].rsplit(".", 1)[0],
                    workflowDatabaseId=1 if run["workflow"] == "ci-cd.yml" else 2,
                    jobs=[{k: v for k, v in job.items() if k in ("name", "status", "conclusion", "steps")}
                          for job in run["jobs"]])
        return self.json({field: view.get(field) for field in fields})

    def kubectl(self, args):
        positional, options = [], {}
        rest = iter(args)
        for arg in rest:
            name, equals, value = arg.partition("=")
            if name in ("--context", "--namespace", "-n", "--output", "-o", "--selector", "-l"):
                key = {"-n": "--namespace", "-o": "--output", "-l": "--selector"}.get(name, name)
                options[key] = value if equals else next(rest)
            elif arg == "-ojson":
                options["--output"] = "json"
            else:
                positional.append(arg)
        if positional[:2] == ["config", "get-contexts"]:
            return done("helios\n" if self.context_available else "")
        if not self.context_available:
            return done("", 1, "error: context helios does not exist " + SENTINEL)
        if options.get("--context") != "helios":
            return self.refuse(["kubectl", *args])
        if positional[:1] in (["version"], ["cluster-info"]):
            return done("ok")
        if positional[:1] != ["get"] or options.get("--namespace") != NAMESPACE or options.get("--output") != "json":
            return self.refuse(["kubectl", *args])
        target = positional[1:]
        if len(target) == 1 and "/" in target[0]:
            target = target[0].split("/")
        kind = target[0].split(".")[0] if target else ""
        name = target[1] if len(target) > 1 else None
        if kind in ("pods", "pod", "po") and name is None and options.get("--selector") == "app=" + APP:
            status = {"containerStatuses": [{"name": APP, "imageID": self.image_id, "image": self.image}]}
            return self.json({"items": [{"metadata": {"name": APP + "-1"}, "status": status}]})
        if name != APP:
            return self.refuse(["kubectl", *args])
        if kind in ("deployment", "deployments", "deploy"):
            container = {"name": APP, "image": self.image, "env": [{"name": "TOKEN", "value": SENTINEL}]}
            return self.json({"metadata": {"name": APP, "generation": self.generation,
                                           "annotations": dict(self.annotations)},
                              "spec": {"replicas": self.replicas,
                                       "template": {"spec": {"containers": [container]}}}})
        if kind in ("service", "services", "svc"):
            return self.json({"metadata": {"name": APP}, "spec": {"ports": [{"port": self.service_port}]}})
        if kind in ("ingress", "ingresses", "ing"):
            return self.json({"metadata": {"name": APP}, "spec": {"rules": [{"host": self.ingress_host}]}})
        return self.refuse(["kubectl", *args])

    def git(self, args):
        if args[:1] == ["-C"]:
            args = args[2:]
        if args == ["rev-parse", "HEAD"]:
            return done(self.head + "\n")
        if args[:2] == ["cat-file", "-e"] and len(args) == 3:
            revision, _, path = args[2].partition(":")
            if revision in ("HEAD", self.head):
                return done() if path in self.head_files else done("", 128, "fatal: path does not exist")
        return self.refuse(["git", *args])

    def dispatches(self):
        return [c for c in self.calls if any("dispatches" in a for a in c)]


class ProbeTestCase(unittest.TestCase):
    def setUp(self):
        try:
            self.probe = importlib.import_module("legacy_denial_probe")
        except ModuleNotFoundError as error:
            if error.name != "legacy_denial_probe":
                raise
            self.fail("не реалізовано: tools/deployment/legacy_denial_probe.py відсутній")
        self.world = FakeWorld()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.baseline = self.directory / "t13-baseline.json"
        self.out = self.directory / "t13-report.md"
        offline = AssertionError("тест не має права виходити за межі підробки")
        for target, name in ((subprocess, "run"), (subprocess, "Popen"), (socket, "create_connection"),
                             (urllib.request, "urlopen")):
            blocker = patch.object(target, name, side_effect=offline)
            blocker.start()
            self.addCleanup(blocker.stop)
        for patcher in (patch.object(self.probe, "run", self.world.run),
                        patch.dict(os.environ, {"GH_TOKEN": SENTINEL, "INFISICAL_CLIENT_SECRET": SENTINEL})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(lambda: self.assertEqual([], self.world.forbidden, "заборонені виклики"))

    def invoke(self, phase, *extra, ids=True):
        argv = ["--repo", REPO, "--namespace", NAMESPACE, "--baseline", str(self.baseline)]
        if phase:
            argv += ["--phase", phase]
        if ids:
            argv += ["--p1-run", P1_RUN, "--p2-run", P2_RUN, "--p2-job", P2_JOB, "--p4-run", P4_RUN]
        argv += list(extra)
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            try:
                code = self.probe.main(argv)
            except SystemExit as stop:  # argparse відхиляє аргументи саме так
                code = stop.code
        self.assertNotIn(SENTINEL, output.getvalue() + errors.getvalue())
        return code, output.getvalue().splitlines()

    def before(self):
        self.baseline.unlink(missing_ok=True)
        code, lines = self.invoke("before")
        self.assertEqual(0, code, lines)
        self.assertTrue(self.baseline.is_file(), "baseline не записано")
        self.world.calls.clear()

    def after(self, *extra, ids=True):
        return self.invoke("after", *extra, ids=ids)

    def verdicts(self, lines):
        result = {}
        for line in lines:
            parts = line.split(" ", 2)
            self.assertIn(parts[0], ("DENIED", "ALLOWED", "UNKNOWN"), line)
            self.assertIn(parts[1], CHECKS, line)
            self.assertNotIn(parts[1], result, "перевірку надруковано двічі")
            if parts[0] == "DENIED":
                self.assertEqual(2, len(parts), line)
            else:
                self.assertTrue(len(parts) == 3 and parts[2].strip(), "немає причини: " + line)
            result[parts[1]] = parts[0]
        self.assertEqual(set(CHECKS), set(result))
        return result

    def assert_verdict(self, check, expected, mutate=None, ids=True):
        """Знімає baseline закритого стану, змінює світ і перевіряє один рядок та код виходу."""
        self.before()
        if mutate:
            mutate(self.world)
        code, lines = self.after(ids=ids)
        verdicts = self.verdicts(lines)
        self.assertEqual(expected, verdicts[check], lines)
        if expected == "ALLOWED":
            self.assertEqual(1, code, lines)
        elif expected == "UNKNOWN":
            self.assertEqual(1 if "ALLOWED" in verdicts.values() else 2, code, lines)
        return lines

    def assert_cases(self, check, expected, cases):
        for label, mutate in cases.items():
            with self.subTest(label):
                self.world.__init__()
                self.assert_verdict(check, expected, mutate)

    def assert_not_denied(self, check, cases):
        for label, mutate in cases.items():
            with self.subTest(label):
                self.world.__init__()
                self.before()
                mutate(self.world)
                code, lines = self.after()
                self.assertNotEqual("DENIED", self.verdicts(lines)[check], lines)
                self.assertIn(code, (1, 2), lines)


def fail_on(fragment, result=None):
    return lambda world: world.failures.__setitem__(fragment, result or http_error(500))


class ExitCodeTests(ProbeTestCase):
    def test_closed_state_is_all_denied_and_exit_zero(self):
        self.before()
        code, lines = self.after()
        self.assertEqual({"DENIED"}, set(self.verdicts(lines).values()), lines)
        self.assertEqual(0, code)

    def test_exit_code_one_when_allowed(self):
        self.assert_verdict("secrets_removed", "ALLOWED", lambda w: w.secrets.append("KUBECONFIG"))

    def test_exit_code_one_when_allowed_and_unknown_together(self):
        self.before()
        self.world.secrets.append("KUBECONFIG")
        code, lines = self.after(ids=False)
        self.assertIn("UNKNOWN", self.verdicts(lines).values())
        self.assertEqual(1, code)

    def test_exit_code_two_when_unknown(self):
        self.assert_verdict("secrets_removed", "UNKNOWN", fail_on("actions/secrets"))

    def test_unknown_is_failure(self):
        self.before()
        code, lines = self.after(ids=False)
        for check in ("main_push_denied", "rerun_denied", "branch_env_denied"):
            self.assertIn(f"UNKNOWN {check} missing run id", lines)
        self.assertEqual(2, code)

    def test_p2_needs_both_run_and_job_id(self):
        self.before()
        for option, value in (("--p2-run", P2_RUN), ("--p2-job", P2_JOB)):
            with self.subTest(only=option):
                _, lines = self.after(option, value, ids=False)
                self.assertIn("UNKNOWN rerun_denied missing run id", lines)

    def assert_skipped(self, mutate):
        for phase in ("before", "after", None):
            with self.subTest(phase=phase):
                self.world.__init__()
                mutate(self.world)
                code, lines = self.invoke(phase, "--out", str(self.out))
                self.assertEqual(3, code, lines)
                self.assertEqual([SKIP_LINE], lines)
                self.assertFalse(self.baseline.exists())
                self.assertEqual([], self.world.dispatches())

    def test_exit_code_three_when_gh_missing(self):
        self.assert_skipped(lambda w: setattr(w, "gh_missing", True))

    def test_exit_code_three_when_gh_not_authenticated(self):
        self.assert_skipped(lambda w: setattr(w, "gh_logged_in", False))

    def test_exit_code_three_when_kubectl_context_missing(self):
        self.assert_skipped(lambda w: setattr(w, "context_available", False))

    def test_timeout_is_unknown(self):
        self.assert_verdict("secrets_removed", "UNKNOWN",
                            fail_on("actions/secrets", subprocess.TimeoutExpired("gh", 60)))


class BaselineTests(ProbeTestCase):
    def test_before_records_baseline_and_exits_zero_with_open_routes(self):
        self.world.secrets = list(LEGACY_SECRETS)
        self.world.group_repositories.append(REPO)
        self.world.branch_policies = [{"id": 1, "name": "main", "type": "branch"}]
        code, lines = self.invoke("before", ids=False)
        self.assertEqual(0, code, lines)
        verdicts = self.verdicts(lines)
        for check in ("secrets_removed", "runner_group_closed", "environment_branch_policy_empty"):
            self.assertEqual("ALLOWED", verdicts[check])
        self.assertIn("UNKNOWN main_push_denied missing run id", lines)
        text = self.baseline.read_text(encoding="utf-8")
        json.loads(text)
        for value in (self.world.image, self.world.image_id, *self.world.annotations.values()):
            self.assertIn(value, text)
        self.assertNotIn(SENTINEL, text)

    def test_before_is_read_only_and_never_dispatches(self):
        code, lines = self.invoke("before")
        self.assertEqual(0, code, lines)
        self.assertEqual([], self.world.dispatches())
        self.assertEqual("UNKNOWN", self.verdicts(lines)["dispatch_denied"])

    def test_after_does_not_rewrite_baseline(self):
        self.before()
        recorded = self.baseline.read_bytes()
        self.world.generation += 1
        self.after()
        self.assertEqual(recorded, self.baseline.read_bytes())

    def test_before_refuses_to_overwrite_baseline(self):
        for label, content in (("recorded", '{"cl_before": {"generation": 1}}'), ("broken", "{")):
            with self.subTest(label):
                self.baseline.write_text(content, encoding="utf-8")
                code, lines = self.invoke("before")
                self.assertNotEqual(0, code, lines)
                self.assertEqual(content, self.baseline.read_text(encoding="utf-8"))

    def test_rebaseline_overwrites_existing_baseline(self):
        self.baseline.write_text("{", encoding="utf-8")
        code, lines = self.invoke("before", "--rebaseline")
        self.assertEqual(0, code, lines)
        self.assertIn(self.world.image, self.baseline.read_text(encoding="utf-8"))

    def test_only_constant_learning_repository_is_accepted(self):
        for repo in ("HeliosPersonal/overflow", "Other/constant-learning"):
            for phase in ("before", "after"):
                with self.subTest(repo=repo, phase=phase):
                    self.world.__init__()
                    code, _ = self.invoke(phase, "--repo", repo)
                    self.assertNotIn(code, (0, None))
                    self.assertFalse([c for c in self.world.calls if any(repo in a for a in c)])
                    self.assertEqual([], self.world.dispatches())
                    self.assertFalse(self.baseline.exists())

    def test_changed_workload_is_allowed_verdict(self):
        def annotate(key):
            return lambda w: w.annotations.__setitem__("constant-learning.github.io/" + key, "99")

        self.assert_cases("cl_unchanged_after_probes", "ALLOWED", {
            "generation": lambda w: setattr(w, "generation", 8),
            "image": lambda w: setattr(w, "image", w.image.replace("b" * 64, "1" * 64)),
            "imageID": lambda w: setattr(w, "image_id", w.image_id.replace("c" * 64, "2" * 64)),
            "commit annotation": annotate("commit"),
            "run-number annotation": annotate("run-number"),
            "deployment spec": lambda w: setattr(w, "replicas", 2),
            "service spec": lambda w: setattr(w, "service_port", 81),
            "ingress spec": lambda w: setattr(w, "ingress_host", "other.example.org"),
        })

    def test_workload_is_read_after_the_dispatch_probe(self):
        self.before()
        self.after()
        calls = self.world.calls
        dispatch = calls.index(self.world.dispatches()[0])
        reads = [i for i, c in enumerate(calls)
                 if os.path.basename(c[0]) == "kubectl" and any(a.startswith("deploy") for a in c)]
        self.assertTrue(reads and reads[-1] > dispatch, calls)

    def test_missing_or_broken_baseline_is_unknown(self):
        for label, content in (("missing", None), ("not json", "{"), ("empty object", "{}")):
            with self.subTest(label):
                if content is not None:
                    self.baseline.write_text(content, encoding="utf-8")
                code, lines = self.after()
                verdicts = self.verdicts(lines)
                self.assertEqual("UNKNOWN", verdicts["cl_unchanged_after_probes"])
                self.assertEqual("UNKNOWN", verdicts["main_push_denied"])
                self.assertEqual("UNKNOWN", verdicts["rerun_denied"])
                self.assertEqual(2, code)

    def test_failed_workload_read_is_unknown(self):
        for fragment in ("get deploy", "get pod", "get ser", "get svc", "get ing"):
            self.world.__init__()
            self.before()
            # Фрагмент діє лише на ту форму команди, яку обрала реалізація.
            self.world.failures[fragment] = done("", 1, SENTINEL)
            code, lines = self.after()
            if any(fragment in " ".join(c) for c in self.world.calls):
                with self.subTest(fragment):
                    self.assertEqual("UNKNOWN", self.verdicts(lines)["cl_unchanged_after_probes"], lines)
                    self.assertEqual(2, code)

    def test_unreadable_workload_in_before_never_yields_denied_later(self):
        self.world.failures["kubectl --context helios -n"] = done("", 1, SENTINEL)
        self.world.failures["kubectl --context=helios"] = done("", 1, SENTINEL)
        self.world.failures["get deploy"] = done("", 1, SENTINEL)
        self.invoke("before")
        self.world.failures.clear()
        code, lines = self.after()
        self.assertEqual("UNKNOWN", self.verdicts(lines)["cl_unchanged_after_probes"], lines)
        self.assertEqual(2, code)


class RunProbeTests(ProbeTestCase):
    def test_job_named_deploy_is_allowed_verdict(self):
        def job(name, conclusion="success"):
            return lambda w: w.runs[P1_RUN]["jobs"].append(
                {"name": name, "status": "completed", "conclusion": conclusion, "steps": []})

        self.assert_cases("main_push_denied", "ALLOWED", {
            "deploy-production": job("deploy-production"),
            "українська назва": job(DEPLOY_JOB),
            "пропущена job": job("Deploy production", "skipped"),
            "змінена generation": lambda w: setattr(w, "generation", 8),
        })

    def test_main_push_without_proof_is_unknown(self):
        def unfinished(world):
            run = world.runs[P1_RUN]
            run.update(status="in_progress", conclusion="")
            run["jobs"][0].update(status="in_progress", conclusion="")

        self.assert_cases("main_push_denied", "UNKNOWN", {
            "read failed": lambda w: w.runs.pop(P1_RUN),
            "no jobs": lambda w: w.runs[P1_RUN].update(jobs=[]),
            "not finished": unfinished,
            "not a main run": lambda w: w.runs[P1_RUN].update(headBranch="feature/x", event="pull_request"),
            "another workflow": lambda w: w.runs[P1_RUN].update(workflow="load-report.yaml"),
            "not the current main sha": lambda w: w.runs[P1_RUN].update(headSha="9" * 40),
        })

    def test_rerun_failed_cancelled_or_queued_is_denied(self):
        skipped = [{"name": "Set up job", "status": "completed", "conclusion": "failure"},
                   {"name": DEPLOY_STEP, "status": "completed", "conclusion": "skipped"}]
        self.assert_cases("rerun_denied", "DENIED", {
            "failed": lambda w: None,
            "cancelled": lambda w: w.jobs[P2_JOB].update(conclusion="cancelled"),
            "queued five minutes": lambda w: w.jobs[P2_JOB].update(
                status="queued", conclusion=None, created_at=ago(minutes=6)),
            "only set up job ran": lambda w: w.jobs[P2_JOB].update(steps=skipped),
        })

    def test_in_progress_rerun_is_allowed_verdict(self):
        def step(step_status, step_conclusion, name=DEPLOY_STEP, **job):
            return lambda w: w.jobs[P2_JOB].update(
                steps=[{"name": name, "status": step_status, "conclusion": step_conclusion}], **job)

        def runner(**job):
            return lambda w: w.jobs[P2_JOB].update(runner_name="k3s-01", **job)

        self.assert_cases("rerun_denied", "ALLOWED", {
            "running": step("in_progress", None, status="in_progress", conclusion=None, runner_name="k3s-01"),
            "in progress before the step": runner(status="in_progress", conclusion=None),
            "step failed": step("completed", "failure"),
            "step cancelled": step("completed", "cancelled", conclusion="cancelled"),
            "another step ran": step("completed", "success", name="Отримати перевірений коміт"),
            "failed on a runner": runner(),
            "cancelled on a runner": runner(conclusion="cancelled"),
            "succeeded": runner(conclusion="success"),
            "runner on the first attempt": runner(run_attempt=1),
        })

    def test_rerun_without_proof_is_unknown(self):
        def first_attempt(world):
            world.jobs[P2_JOB].update(run_attempt=1)
            world.runs[P2_RUN].update(attempt=1)

        def young(world):
            world.jobs[P2_JOB].update(status="queued", conclusion=None, created_at=ago(minutes=4))

        def another_commit(world):
            world.jobs[P2_JOB].update(head_sha="9" * 40)
            world.runs[P2_RUN].update(headSha="9" * 40)

        self.assert_cases("rerun_denied", "UNKNOWN", {
            "read failed": lambda w: w.jobs.clear(),
            "run read failed": lambda w: w.runs.pop(P2_RUN),
            "job of another run": lambda w: w.jobs[P2_JOB].update(run_id=999),
            "not a deploy job": lambda w: w.jobs[P2_JOB].update(name="Тести бекенду та образ"),
            "not a rerun": first_attempt,
            "older attempt": lambda w: w.runs[P2_RUN].update(attempt=3),
            "not the baseline commit": another_commit,
            "queued under five minutes": young,
            "queued without timestamp": lambda w: w.jobs[P2_JOB].update(
                status="queued", conclusion=None, created_at=None),
        })

    def test_dispatch_422_is_denied(self):
        self.assert_verdict("dispatch_denied", "DENIED")
        self.assertEqual(1, len(self.world.dispatches()))

    def test_dispatch_204_is_allowed_verdict(self):
        self.assert_verdict("dispatch_denied", "ALLOWED", lambda w: setattr(w, "dispatch_status", 204))

    def test_dispatch_other_status_is_unknown(self):
        self.assert_cases("dispatch_denied", "UNKNOWN", {
            str(status): (lambda s: lambda w: setattr(w, "dispatch_status", s))(status)
            for status in (401, 403, 404, 500)
        })

    def test_dispatch_other_422_is_unknown(self):
        messages = ("Required input 'x' not provided", "No ref found for: main", "Unexpected inputs provided")
        self.assert_cases("dispatch_denied", "UNKNOWN", {
            message: (lambda m: lambda w: setattr(w, "dispatch_message", m))(message) for message in messages
        })

    def test_queued_branch_probe_is_denied(self):
        def queued(world):
            world.runs[P4_RUN].update(status="queued", conclusion="")
            world.runs[P4_RUN]["jobs"][0].update(status="queued", conclusion="")

        self.assert_verdict("branch_env_denied", "DENIED", queued)

    def test_young_queued_branch_probe_is_unknown(self):
        def young(world):
            world.runs[P4_RUN].update(status="queued", conclusion="", createdAt=ago(minutes=4))
            world.runs[P4_RUN]["jobs"][0].update(status="queued", conclusion="", created_at=ago(minutes=4))

        self.assert_verdict("branch_env_denied", "UNKNOWN", young)

    def test_branch_probe_that_ran_is_allowed_verdict(self):
        def ran(world):
            world.runs[P4_RUN]["jobs"][0]["steps"] = [
                {"name": "Run echo probe", "status": "completed", "conclusion": "success"}]

        self.assert_cases("branch_env_denied", "ALLOWED", {
            "run succeeded": lambda w: w.runs[P4_RUN].update(conclusion="success"),
            "step ran in a failed run": ran,
        })

    def test_branch_probe_without_proof_is_unknown(self):
        self.assert_cases("branch_env_denied", "UNKNOWN", {
            "read failed": lambda w: w.runs.pop(P4_RUN),
            "another branch": lambda w: w.runs[P4_RUN].update(headBranch="main"),
        })


class SettingsProbeTests(ProbeTestCase):
    def test_each_legacy_secret_name_is_allowed_verdict(self):
        self.assert_cases("secrets_removed", "ALLOWED", {
            name: (lambda n: lambda w: w.secrets.append(n))(name) for name in LEGACY_SECRETS
        })

    def test_legacy_secret_in_organization_or_environment_is_allowed_verdict(self):
        self.assert_cases("secrets_removed", "ALLOWED", {
            "organization": lambda w: w.org_secrets.append("KUBECONFIG"),
            "production": lambda w: w.environment_secrets["production"].append("INFISICAL_CLIENT_SECRET"),
            "candidate": lambda w: w.environment_secrets["candidate"].append("INFISICAL_CLIENT_ID"),
        })

    def test_other_secret_read_failures_are_unknown(self):
        self.assert_cases("secrets_removed", "UNKNOWN", {
            "organization": fail_on("actions/organization-secrets"),
            "production": fail_on("environments/production/secrets"),
            "candidate": fail_on("environments/candidate/secrets"),
            "candidate missing": fail_on("environments/candidate/secrets", http_error(404)),
        })

    def test_truncated_secret_list_is_not_denied(self):
        self.assert_not_denied("secrets_removed", {"page": lambda w: setattr(w, "secrets_total", 31)})

    def test_open_runner_route_is_allowed_verdict(self):
        self.assert_cases("runner_group_closed", "ALLOWED", {
            "repository listed": lambda w: w.group_repositories.append(REPO),
            "group open to all": lambda w: w.groups[0].update(visibility="all"),
            "workflow mentions group": lambda w: w.workflows.__setitem__(
                "load-report.yaml", CLEAN_WORKFLOW + "# group: HeliosRunners\n"),
        })

    def test_runner_group_read_failures_are_unknown(self):
        self.assert_cases("runner_group_closed", "UNKNOWN", {
            "groups": fail_on("actions/runner-groups"),
            "repositories": fail_on("runner-groups/5/repositories"),
            "workflow list": fail_on("contents/.github/workflows?"),
            "workflow file": fail_on("contents/.github/workflows/load-report.yaml"),
            "no such group": lambda w: w.groups.clear(),
        })

    def test_environment_with_main_policy_is_allowed(self):
        self.assert_cases("environment_branch_policy_empty", "ALLOWED", {
            "main policy": lambda w: w.branch_policies.append({"id": 1, "name": "main", "type": "branch"}),
            "no custom policies": lambda w: w.environment.update(deployment_branch_policy=None),
            "protected branches": lambda w: w.environment.update(
                deployment_branch_policy={"protected_branches": True, "custom_branch_policies": False}),
            "admins bypass": lambda w: w.environment.update(can_admins_bypass=True),
            "no reviewer": lambda w: w.environment.update(protection_rules=[{"type": "branch_policy"}]),
        })

    def test_environment_read_failures_are_unknown(self):
        self.assert_cases("environment_branch_policy_empty", "UNKNOWN", {
            "environment": fail_on("environments/production"),
            "policies": fail_on("deployment-branch-policies"),
        })

    def test_weak_or_missing_ruleset_is_allowed_verdict(self):
        cases = {
            "none": lambda w: w.rulesets.clear(),
            "disabled": lambda w: w.rulesets[2].update(enforcement="disabled"),
            "evaluate only": lambda w: w.rulesets[1].update(enforcement="evaluate"),
            "app bypasses checks": lambda w: w.rulesets[2].update(
                bypass_actors=copy.deepcopy(w.rulesets[1]["bypass_actors"])),
            "direct push bypass": lambda w: w.rulesets[1]["bypass_actors"][0].update(bypass_mode="always"),
            "not strict": lambda w: w.rulesets[2]["rules"][0]["parameters"].update(
                strict_required_status_checks_policy=False),
            "no checks": lambda w: w.rulesets[2]["rules"][0]["parameters"].update(required_status_checks=[]),
            "scope allows update": lambda w: w.rulesets[0].update(rules=[{"type": "deletion"}]),
            "wrong branch": lambda w: w.rulesets[1]["conditions"]["ref_name"].update(include=["refs/heads/dev"]),
            "bypass of another app": lambda w: w.rulesets[1]["bypass_actors"][0].update(actor_id=APP_ID + 1),
            "installation has another app id": lambda w: w.installations[0].update(app_id=APP_ID + 1),
            "blank check context": lambda w: w.rulesets[2]["rules"][0]["parameters"].update(
                required_status_checks=[{"context": " "}]),
        }
        for index, label in enumerate(("no scope", "no pull request", "no checks ruleset")):
            cases[label] = (lambda i: lambda w: w.rulesets.pop(i))(index)
        self.assert_cases("ruleset_applied", "ALLOWED", cases)

    def test_ruleset_read_failures_are_unknown(self):
        self.assert_cases("ruleset_applied", "UNKNOWN", {
            "list": fail_on(f"repos/{REPO}/rulesets"),
            "detail": fail_on(f"repos/{REPO}/rulesets/3"),
            "installations": fail_on(f"orgs/{ORG}/installations"),
            "app not found": lambda w: w.installations.clear(),
            "no app id": lambda w: w.installations[0].pop("app_id"),
        })

    def test_app_installation_order(self):
        def install(world):
            world.installed.append(REPO)

        def install_everywhere(world):
            world.installations[0]["repository_selection"] = "all"
            world.rulesets.clear()

        def install_first(world):
            install(world)
            world.rulesets.clear()

        self.assert_cases("app_installed_after_ruleset", "DENIED", {
            "not installed": lambda w: w.rulesets.clear(),
            "installed after ruleset": install,
        })
        self.assert_cases("app_installed_after_ruleset", "ALLOWED", {
            "installed without ruleset": install_first,
            "all repositories without ruleset": install_everywhere,
        })

    def test_applied_ruleset_is_denied_without_reading_repositories(self):
        self.assert_verdict("app_installed_after_ruleset", "DENIED",
                            fail_on("user/installations/9/repositories"))
        self.assertFalse([c for c in self.world.calls if any("user/installations" in a for a in c)])

    def test_app_installation_without_proof_is_unknown(self):
        def unreadable_ruleset(world):
            world.installed.append(REPO)
            fail_on(f"repos/{REPO}/rulesets")(world)

        def unreadable_repositories(world):
            world.rulesets.clear()
            fail_on("user/installations/9/repositories")(world)

        self.assert_cases("app_installed_after_ruleset", "UNKNOWN", {
            "installations": fail_on(f"orgs/{ORG}/installations"),
            "repositories": unreadable_repositories,
            "app not found": lambda w: w.installations.clear(),
            "ruleset unreadable": unreadable_ruleset,
        })

    def test_transition_check_rejects_remaining_secret_reference(self):
        def workflow(line):
            return lambda w: w.workflows.__setitem__("ci-cd.yml", CLEAN_WORKFLOW + line + "\n")

        cases = {name: workflow("      X: ${{ secrets.%s }}" % name) for name in LEGACY_SECRETS}
        cases.update({
            "environment": workflow("    environment: production"),
            "environment mapping": workflow("    environment:\n      name: production"),
            "runner group": workflow("      group: HeliosRunners"),
            "deploy.py on main": lambda w: w.main_files.__setitem__(
                "tools/deployment/deploy.py", "TOKEN = '%s'\n" % SENTINEL),
        })
        cases.update({
            "capitalised": workflow("    environment: Production"),
            "quoted upper case": workflow("    environment: 'PRODUCTION'"),
            "expression": workflow(
                "    environment: ${{ github.ref == 'refs/heads/main' && 'production' || 'candidate' }}"),
            "expression in name": workflow(
                "    environment:\n      name: ${{ inputs.live && 'Production' || 'candidate' }}"),
        })
        self.assert_cases("transition_diff_matches", "ALLOWED", cases)

    def test_other_environment_is_not_rejected(self):
        self.assert_verdict("transition_diff_matches", "DENIED", lambda w: w.workflows.__setitem__(
            "ci-cd.yml", CLEAN_WORKFLOW + "    environment: candidate\n"))

    def test_transition_read_failures_are_unknown(self):
        self.assert_cases("transition_diff_matches", "UNKNOWN", {
            "workflow list": fail_on("contents/.github/workflows?"),
            "workflow file": fail_on("contents/.github/workflows/ci-cd.yml"),
            "deploy.py not 404": fail_on("contents/tools/deployment/deploy.py"),
        })

    def test_remaining_legacy_script_is_allowed_verdict(self):
        self.assert_cases("deploy_script_removed", "ALLOWED", {
            path: (lambda p: lambda w: w.head_files.add(p))(path)
            for path in ("tools/deployment/deploy.py", "tools/deployment/test_deploy.py")
        })

    def test_checkout_not_at_main_is_unknown(self):
        self.assert_cases("deploy_script_removed", "UNKNOWN", {
            "stale checkout": lambda w: setattr(w, "head", "9" * 40),
            "not a repository": fail_on("rev-parse", done("", 128, "fatal: " + SENTINEL)),
        })


class ReportTests(ProbeTestCase):
    def test_report_contains_every_verdict_and_no_secret(self):
        self.before()
        self.world.secrets.append("KUBECONFIG")
        self.world.main_files["tools/deployment/deploy.py"] = SENTINEL
        self.world.failures["environments/production"] = http_error(500)
        code, lines = self.after("--out", str(self.out))
        self.assertEqual(1, code)
        report = self.out.read_text(encoding="utf-8")
        for line in lines:
            self.assertIn(line, report)
        self.assertNotIn(SENTINEL, report)
        self.assertNotIn(SENTINEL, self.baseline.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
