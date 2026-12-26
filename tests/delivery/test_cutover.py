"""Репетиція вимкнення legacy production-деплою (AC-07): патч накладається лише на тимчасовий клон."""

import atexit
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]
PATCH = ROOT / "tools" / "deployment" / "cutover" / "legacy-shutdown.patch"
RUNBOOK = ROOT / "tools" / "deployment" / "cutover" / "README.md"
FIXTURE = ROOT / "tests" / "delivery" / "legacy-files.json"

CI_CD = ".github/workflows/ci-cd.yml"
REMOVED = ["tools/deployment/deploy.py", "tools/deployment/test_deploy.py"]
DOCS = [
    "docs/deployment.md",
    "README.md",
    "docs/features/personal-trainer-mvp/pilot-runbook.md",
]
PATCH_PATHS = sorted(
    [CI_CD, "tests/delivery/legacy-files.json", "tests/delivery/test_legacy_files.py"]
    + REMOVED
    + DOCS
)
LEGACY_INSTRUCTIONS = (
    "deploy.py",
    "deploy-production",
    "KUBECONFIG",
    "HeliosRunners",
    "INFISICAL_CLIENT_ID",
    "INFISICAL_CLIENT_SECRET",
    "INFISICAL_PROJECT_ID",
)
HEADINGS = (
    "Застосування",
    "Зупинка rollout",
    "Відновлення",
    "Припущення цього переходу",
    "Що не доведено офлайн",
)

_tree = None
_tree_error = None


def _run(args, cwd):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        args, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", env=env
    )


def _build_tree() -> Path:
    holder = Path(tempfile.mkdtemp(prefix="cutover-"))
    atexit.register(shutil.rmtree, str(holder), ignore_errors=True)
    clone = holder / "r"
    cloned = _run(["git", "clone", "-q", str(ROOT), str(clone)], holder)
    if cloned.returncode != 0:
        raise AssertionError("git clone не вдався: " + cloned.stderr)
    check = _run(["git", "apply", "--check", str(PATCH)], clone)
    if check.returncode == 0:
        applied = _run(["git", "apply", str(PATCH)], clone)
        if applied.returncode != 0:
            raise AssertionError("git apply не вдався: " + applied.stderr)
    elif _run(["git", "apply", "--reverse", "--check", str(PATCH)], clone).returncode != 0:
        raise AssertionError("Патч cutover не накладається і ще не накладений: " + check.stderr.strip())
    return clone


def cutover_tree() -> Path:
    """Тимчасовий клон HEAD із накладеним патчем (один на модуль)."""
    global _tree, _tree_error
    if _tree_error is not None:
        raise AssertionError(_tree_error)
    if _tree is None:
        try:
            _tree = _build_tree()
        except AssertionError as error:
            _tree_error = str(error)
            raise
    return _tree


def _workflow_files(workflows_dir: Path) -> list:
    return sorted(p for p in Path(workflows_dir).iterdir() if p.suffix in (".yml", ".yaml"))


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _triggers(workflow: dict) -> dict:
    # PyYAML читає ключ `on:` як True.
    on = workflow.get(True, workflow.get("on"))
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return {name: None for name in on}
    return dict(on or {})


def _runs_on_push_to_main(workflow: dict) -> bool:
    triggers = _triggers(workflow)
    if "push" not in triggers:
        return False
    push = triggers["push"] or {}
    if "branches" in push:
        return any(fnmatch.fnmatch("main", pattern) for pattern in push["branches"])
    if "branches-ignore" in push:
        return not any(fnmatch.fnmatch("main", pattern) for pattern in push["branches-ignore"])
    return not ("tags" in push or "tags-ignore" in push)


def _uses_private_runner(runs_on) -> bool:
    if isinstance(runs_on, dict):
        return "group" in runs_on or "self-hosted" in str(runs_on.get("labels", ""))
    return "self-hosted" in str(runs_on)


def privileged_jobs(workflows_dir: Path) -> list:
    """`<file>::<job>::<reason>` для кожного правила, якому відповідає job."""
    found = []
    for path in _workflow_files(workflows_dir):
        workflow = _load(path)
        for job_id, job in (workflow.get("jobs") or {}).items():
            environment = job.get("environment")
            if isinstance(environment, dict):
                environment = environment.get("name")
            permissions = job["permissions"] if "permissions" in job else workflow.get("permissions")
            commands = [str(step.get("run", "")) for step in job.get("steps") or []]
            rules = (
                ("environment", environment == "production"),
                ("runner", _uses_private_runner(job.get("runs-on"))),
                ("secret", re.search(r"secrets\.(KUBECONFIG|INFISICAL_)", json.dumps(job, default=str))),
                (
                    "command",
                    any(
                        re.search(r"\b(kubectl|helm|terraform)\b", run) or "deploy.py" in run
                        for run in commands
                    ),
                ),
                (
                    "permission",
                    permissions == "write-all"
                    or (isinstance(permissions, dict) and permissions.get("deployments") == "write"),
                ),
            )
            found.extend(f"{path.name}::{job_id}::{reason}" for reason, matched in rules if matched)
    return found


class CutoverDiffTests(unittest.TestCase):
    def test_patch_touches_only_listed_files(self):
        result = _run(["git", "apply", "--numstat", str(PATCH)], ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)
        paths = [line.split("\t", 2)[2] for line in result.stdout.splitlines()]
        self.assertEqual(sorted(paths), PATCH_PATHS)

    def test_build_job_is_unchanged(self):
        patched = _load(cutover_tree() / CI_CD)
        base = json.loads(FIXTURE.read_text(encoding="utf-8"))["base"]
        shown = _run(["git", "show", f"{base}:{CI_CD}"], ROOT)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        original = yaml.safe_load(shown.stdout)
        self.assertEqual(patched["jobs"]["build-and-push"], original["jobs"]["build-and-push"])
        self.assertEqual(_triggers(patched), _triggers(original))
        self.assertEqual(patched["permissions"], original["permissions"])
        self.assertEqual(patched["env"], original["env"])


class CutoverDenialTests(unittest.TestCase):
    def test_push_main_runs_only_build_job(self):
        """E1: push у main лише збирає образ."""
        tree = cutover_tree()
        jobs = [
            (path.name, job_id)
            for path in _workflow_files(tree / ".github" / "workflows")
            for workflow in [_load(path)]
            if _runs_on_push_to_main(workflow)
            for job_id in workflow["jobs"]
        ]
        self.assertEqual(jobs, [("ci-cd.yml", "build-and-push")])
        self.assertEqual(_load(tree / CI_CD)["name"], "Перевірки та образ")

    def test_no_job_can_reach_production(self):
        """E1, E4, E5, E6: найгірший випадок (секрети наявні, група runner дозволяє репозиторій)."""
        self.assertEqual(privileged_jobs(cutover_tree() / ".github" / "workflows"), [])

    def test_detector_flags_legacy_deploy_job(self):
        legacy = """
on: push
jobs:
  deploy:
    runs-on:
      group: HeliosRunners
    environment: production
    steps:
      - run: kubectl apply -k k8s/overlays/production
"""
        others = """
on: push
permissions:
  deployments: write
jobs:
  inherits:
    runs-on: ubuntu-24.04
    steps:
      - run: echo ok
  replaces:
    runs-on: ubuntu-24.04
    permissions:
      contents: read
    steps:
      - run: echo ok
  everything:
    runs-on: [self-hosted, Linux]
    permissions: write-all
    environment:
      name: production
    env:
      KUBECONFIG_BASE64: ${{ secrets.KUBECONFIG }}
    steps:
      - run: python3 -u tools/deployment/deploy.py
"""
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "legacy.yml").write_text(legacy, encoding="utf-8")
            self.assertEqual(
                privileged_jobs(Path(directory)),
                [f"legacy.yml::deploy::{reason}" for reason in ("environment", "runner", "command")],
            )
            Path(directory, "legacy.yml").write_text(others, encoding="utf-8")
            self.assertEqual(
                privileged_jobs(Path(directory)),
                ["legacy.yml::inherits::permission"]
                + [
                    f"legacy.yml::everything::{reason}"
                    for reason in ("environment", "runner", "secret", "command", "permission")
                ],
            )

    def test_legacy_workflow_has_no_dispatch_trigger(self):
        """E3: legacy workflow не можна запустити вручну чи викликати ззовні."""
        self.assertEqual(set(_triggers(_load(cutover_tree() / CI_CD))), {"push"})

    def test_deploy_script_is_removed(self):
        """E7: у новому дереві немає скрипта, який пише у production."""
        tree = cutover_tree()
        self.assertEqual([path for path in REMOVED if (tree / path).exists()], [])

    def test_docs_hold_no_legacy_instruction(self):
        """E10: застарілу інструкцію нема звідки повторити."""
        tree = cutover_tree()
        found = [
            f"{doc}: {word}"
            for doc in DOCS
            for word in LEGACY_INSTRUCTIONS
            if word in (tree / doc).read_text(encoding="utf-8")
        ]
        self.assertEqual(found, [])
        deployment = (tree / "docs" / "deployment.md").read_text(encoding="utf-8")
        self.assertIn("olympus-deploy.yml", deployment)
        self.assertIn("docs/runbooks/constant-learning-break-glass-rollback.md", deployment)


class CutoverRunbookTests(unittest.TestCase):
    def section(self, heading: str) -> str:
        self.assertTrue(RUNBOOK.is_file(), f"немає runbook {RUNBOOK.relative_to(ROOT)}")
        parts = re.split(r"(?m)^## (.+?)[ \t]*$", RUNBOOK.read_text(encoding="utf-8"))
        self.assertEqual(sorted(parts[1::2]), sorted(HEADINGS))
        return dict(zip(parts[1::2], parts[2::2]))[heading]

    def assert_holds(self, heading: str, *literals: str):
        text = self.section(heading)
        for literal in literals:
            with self.subTest(literal=literal):
                self.assertIn(literal, text)

    def test_runbook_states_rerun_needs_live_probe(self):
        """E2: офлайн повторний запуск старого run не заборонено, це доводить лише проба T13."""
        self.assert_holds("Що не доведено офлайн", "E2", "T13", "rerun_denied")

    def test_halt_lists_disable_and_cancel(self):
        self.assert_holds(
            "Зупинка rollout",
            "gh workflow disable olympus-deploy.yml -R HeliosPersonal/infrastructure-helios",
            "gh run list -R HeliosPersonal/infrastructure-helios --workflow olympus-deploy.yml"
            " --status in_progress --json databaseId",
            "gh run cancel <id> -R HeliosPersonal/infrastructure-helios",
            "gh workflow disable ci-cd.yml -R HeliosPersonal/constant-learning",
        )

    def test_halt_never_enables_or_reruns(self):
        text = self.section("Зупинка rollout")
        self.assertIn("gh workflow disable", text)
        for command in ("workflow enable", "workflow run", "run rerun"):
            with self.subTest(command=command):
                self.assertNotIn(command, text)

    def test_recovery_requires_new_candidate_and_approval(self):
        self.assert_holds(
            "Відновлення",
            "кандидат",
            "Olympus",
            "deploy-production",
            "gh workflow enable olympus-deploy.yml -R HeliosPersonal/infrastructure-helios",
        )

    def test_assumptions_name_secret_and_public_host(self):
        self.assert_holds(
            "Припущення цього переходу",
            "constant-learning-infisical",
            "apps-production",
            "PUBLIC_HOST",
        )


class CutoverPatchedRepositoryTests(unittest.TestCase):
    def test_patched_tree_tests_pass(self):
        tree = cutover_tree()
        before = json.loads(FIXTURE.read_text(encoding="utf-8"))
        after = json.loads((tree / "tests" / "delivery" / "legacy-files.json").read_text(encoding="utf-8"))
        self.assertEqual(after["base"], before["base"])
        dropped = [CI_CD] + REMOVED
        self.assertEqual(
            after["sha256"],
            {path: digest for path, digest in before["sha256"].items() if path not in dropped},
        )
        self.assertEqual(after["cutover"]["removed"], REMOVED)
        self.assertEqual(list(after["cutover"]["changed"]), [CI_CD])
        for directory, pattern in (
            ("tests/delivery", "test_legacy_files.py"),
            ("tools/deployment", "test_candidate*.py"),
            ("tools/deployment", "test_smoke_candidate.py"),
        ):
            with self.subTest(pattern=pattern):
                result = _run(
                    [sys.executable, "-m", "unittest", "discover", "-s", directory, "-p", pattern], tree
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertRegex(result.stderr, r"Ran [1-9]\d* tests?")

    def test_patched_docs_links_resolve(self):
        document = cutover_tree() / "docs" / "deployment.md"
        links = [
            target.split("#", 1)[0]
            for target in re.findall(r"\]\(([^)\s]+)\)", document.read_text(encoding="utf-8"))
            if not re.match(r"[a-z]+:|#", target)
        ]
        self.assertIn("../tools/deployment/cutover/README.md", links)
        self.assertEqual([link for link in links if not (document.parent / link).exists()], [])


if __name__ == "__main__":
    unittest.main()
