"""Перевірки файлу .github/workflows/candidate-build.yml без запуску GitHub Actions."""

import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "candidate-build.yml"
SHA = "0123456789abcdef0123456789abcdef01234567"
IMAGE = "ghcr.io/heliospersonal/constant-learning"
DIGEST = "sha256:" + "cd" * 32
ALLOWED_USES = (
    "actions/checkout@v7",
    "actions/setup-dotnet@v6",
    "docker/setup-buildx-action@v4",
    "docker/login-action@v4",
    "docker/build-push-action@v7",
    "actions/upload-artifact@v7.0.2",
    "actions/download-artifact@v7",
)
JOBS = ("gate", "test", "build", "publish", "smoke", "evidence")
MAIN_IF = "github.ref == 'refs/heads/main'"
NEEDS = {
    "gate": [],
    "test": ["gate"],
    "build": ["gate"],
    "publish": ["gate", "test", "build"],
    "smoke": ["publish"],
    "evidence": ["publish", "test", "smoke"],
}
PERMISSIONS = {
    "gate": {"contents": "read"},
    "test": {"contents": "read"},
    "build": {"contents": "read"},
    "publish": {"contents": "read", "packages": "write"},
    "smoke": {"contents": "read"},
    "evidence": {"contents": "read", "id-token": "write"},
}
TIMEOUTS = {"gate": 5, "test": 30, "build": 30, "publish": 10, "smoke": 15, "evidence": 5}
SMOKE_SCRIPTS = ("tools/deployment/candidate.py", "tools/deployment/smoke_candidate.py")
DOTNET_TEST_RUN = (
    "dotnet test ConstantLearning.Tests/ConstantLearning.Tests.csproj --no-build --configuration Release "
    '--logger "trx;LogFileName=tests.trx" --results-directory TestResults'
)
SCRIPT_CHECKOUT = {
    "uses": "actions/checkout@v7",
    "with": {
        "ref": "${{ github.sha }}",
        "sparse-checkout": "tools/deployment/candidate.py",
        "sparse-checkout-cone-mode": False,
        "persist-credentials": False,
    },
}
# Точні кроки за контрактом. Поля: uses, with, env, id, run (весь текст після strip),
# run_lines (непорожні рядки точно), run_contains (фрагменти), run_order (рядки в такому порядку).
GATE_STEPS = [
    {
        "uses": "actions/checkout@v7",
        "with": {"ref": "${{ github.sha }}", "fetch-depth": 0, "persist-credentials": False},
    },
    {
        "env": {
            "SOURCE_SHA": "${{ inputs.source_sha }}",
            "RUN_ID": "${{ inputs.olympus_run_id }}",
            "OPERATION_KEY": "${{ inputs.olympus_operation_key }}",
        },
        "run": 'python3 tools/deployment/candidate.py check-inputs --source-sha "$SOURCE_SHA" '
               '--olympus-run-id "$RUN_ID" --olympus-operation-key "$OPERATION_KEY" --ref "$GITHUB_REF"',
    },
    {
        "id": "meta",
        "run": 'echo "image=ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/constant-learning" >> "$GITHUB_OUTPUT"',
    },
]
PUBLISH_STEPS = [
    dict(SCRIPT_CHECKOUT),
    {
        "uses": "actions/download-artifact@v7",
        "with": {"name": "candidate-image", "path": "${{ runner.temp }}/image"},
    },
    {
        "uses": "docker/login-action@v4",
        "with": {
            "registry": "ghcr.io",
            "username": "${{ github.actor }}",
            "password": "${{ secrets.GITHUB_TOKEN }}",
        },
    },
    {
        "run_lines": [
            'docker load --input "$RUNNER_TEMP/image/candidate-image.tar"',
            'docker tag candidate:local "$IMAGE:candidate-$SOURCE_SHA"',
            'docker push "$IMAGE:candidate-$SOURCE_SHA"',
        ],
    },
    {
        "id": "push",
        "run_contains": [
            "docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "
            '"$IMAGE:candidate-$SOURCE_SHA"',
            "$GITHUB_OUTPUT",
        ],
    },
    {
        "env": {"DIGEST": "${{ steps.push.outputs.digest }}"},
        "run": 'python3 -I tools/deployment/candidate.py write-manifest --source-sha "$SOURCE_SHA" '
               '--image "$IMAGE" --digest "$DIGEST" --olympus-run-id "$RUN_ID" --out candidate.json',
    },
    {
        "uses": "actions/upload-artifact@v7.0.2",
        "with": {"name": "candidate-manifest", "path": "candidate.json"},
        "with_optional": ("if-no-files-found",),
    },
]
EVIDENCE_STEPS = [
    dict(SCRIPT_CHECKOUT),
    {
        "env": {
            "SOURCE_SHA": "${{ needs.publish.outputs.source_sha }}",
            "IMAGE": "${{ needs.publish.outputs.image }}",
            "DIGEST": "${{ needs.publish.outputs.digest }}",
            "RUN_ID": "${{ inputs.olympus_run_id }}",
            "TESTS_SUMMARY": "${{ needs.test.outputs.tests }}",
            "OLYMPUS_EVIDENCE_URL": "${{ vars.OLYMPUS_EVIDENCE_URL }}",
            "SMOKE_RECORD": "${{ needs.smoke.outputs.record }}",
        },
        "run_contains": ["::notice::", "exit 0", '-z "$OLYMPUS_EVIDENCE_URL"'],
        "run_order": [
            'python3 -I tools/deployment/candidate.py write-manifest --source-sha "$SOURCE_SHA" '
            '--image "$IMAGE" --digest "$DIGEST" --olympus-run-id "$RUN_ID" --out candidate.json',
            "printf '%s' \"$TESTS_SUMMARY\" > tests-summary.json",
            "python3 -I tools/deployment/candidate.py post-evidence --kind build --manifest candidate.json",
            "python3 -I tools/deployment/candidate.py post-evidence --kind tests --manifest candidate.json "
            "--results tests-summary.json",
            "printf '%s' \"$SMOKE_RECORD\" > smoke.json",
            "python3 -I tools/deployment/candidate.py post-evidence --kind smoke --manifest candidate.json "
            "--results smoke.json",
        ],
    },
    {
        "env": {
            "DIGEST": "${{ needs.publish.outputs.digest }}",
            "SMOKE_RECORD": "${{ needs.smoke.outputs.record }}",
        },
        "run_order": [
            "printf '%s' \"$SMOKE_RECORD\" > smoke.json",
            'python3 -I tools/deployment/candidate.py check-smoke --results smoke.json --digest "$DIGEST"',
        ],
    },
]


def as_list(value):
    """Приводить needs до списку: відсутнє значення дає порожній список, рядок дає один елемент."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return list(value)


class WorkflowTests(unittest.TestCase):
    """Жорсткі правила candidate-build.yml; кожне правило є окремим тестом."""

    def setUp(self):
        # Відсутній файл дає помилку в кожному тесті: це очікувана червона фаза.
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.doc = yaml.safe_load(self.text)
        self.assertIsInstance(self.doc, dict)
        self.assertIn("jobs", self.doc)
        self.jobs = self.doc["jobs"]

    def job(self, name):
        """Повертає завдання за іменем і перевіряє, що воно існує."""
        self.assertIn(name, self.jobs)
        return self.jobs[name]

    def steps(self, name):
        """Повертає кроки завдання."""
        return self.job(name).get("steps", [])

    def find_step(self, name, step_id):
        """Повертає єдиний крок із заданим id у завданні."""
        found = [step for step in self.steps(name) if step.get("id") == step_id]
        self.assertEqual(len(found), 1, f"крок id={step_id} у завданні {name}")
        return found[0]

    def checkouts(self, name):
        """Повертає кроки actions/checkout у завданні."""
        return [step for step in self.steps(name) if str(step.get("uses", "")).startswith("actions/checkout@")]

    def run_blocks(self):
        """Повертає (завдання, текст run) для кожного кроку з run."""
        return [
            (name, step["run"])
            for name, job in self.jobs.items()
            for step in job.get("steps", [])
            if "run" in step
        ]

    def uses_values(self):
        """Повертає (завдання, значення uses) для кожного кроку з uses."""
        return [
            (name, step["uses"])
            for name, job in self.jobs.items()
            for step in job.get("steps", [])
            if "uses" in step
        ]

    def test_only_workflow_dispatch_trigger(self):
        """Єдиний тригер — workflow_dispatch; push, pull_request, schedule і workflow_run відсутні."""
        self.assertIn(True, self.doc, "ключ on має розібратися як True")
        triggers = self.doc[True]
        self.assertEqual(set(triggers), {"workflow_dispatch"})
        for forbidden in ("push", "pull_request", "schedule", "workflow_run"):
            self.assertNotIn(forbidden, triggers)

    def test_dispatch_inputs_are_the_three_required_ones(self):
        """Входи — рівно source_sha, olympus_run_id і olympus_operation_key, усі обов'язкові рядки."""
        inputs = self.doc[True]["workflow_dispatch"]["inputs"]
        self.assertEqual(set(inputs), {"source_sha", "olympus_run_id", "olympus_operation_key"})
        for name, spec in inputs.items():
            with self.subTest(input=name):
                self.assertIs(spec.get("required"), True)
                self.assertEqual(spec.get("type"), "string")

    def test_run_name_is_olympus_plus_operation_key(self):
        """Назва запуску точно дорівнює «olympus» і ключу операції."""
        self.assertEqual(self.doc["run-name"], "olympus ${{ inputs.olympus_operation_key }}")

    def test_operation_key_only_reaches_run_through_env(self):
        """Ключ операції не потрапляє в блоки run напряму, лише через env."""
        for name, run in self.run_blocks():
            with self.subTest(job=name):
                self.assertNotIn("${{ inputs.olympus_operation_key }}", run)
        gate_check = [step for step in self.steps("gate") if "check-inputs" in step.get("run", "")]
        self.assertEqual(len(gate_check), 1)
        self.assertEqual(gate_check[0].get("env", {}).get("OPERATION_KEY"), "${{ inputs.olympus_operation_key }}")

    def test_every_other_job_needs_gate(self):
        """Кожне завдання, крім gate, досягає gate через ланцюг needs і не має if, що дозволяє запуск після збою."""
        self.assertEqual(set(self.jobs), set(JOBS))
        self.assertEqual(as_list(self.job("gate").get("needs")), [])
        for name in JOBS[1:]:
            with self.subTest(job=name):
                reached = set()
                pending = list(as_list(self.job(name).get("needs")))
                while pending:
                    dependency = pending.pop()
                    self.assertIn(dependency, self.jobs)
                    if dependency not in reached:
                        reached.add(dependency)
                        pending.extend(as_list(self.job(dependency).get("needs")))
                self.assertIn("gate", reached)
                condition = str(self.job(name).get("if", ""))
                for function in ("always()", "failure()", "cancelled()"):
                    self.assertNotIn(function, condition)

    def test_gate_runs_check_inputs_on_dispatch_checkout(self):
        """Gate робить dispatch checkout з fetch-depth 0 і запускає check-inputs з точними аргументами."""
        checkout = self.checkouts("gate")
        self.assertEqual(len(checkout), 1)
        self.assertEqual(checkout[0]["with"]["ref"], "${{ github.sha }}")
        self.assertEqual(checkout[0]["with"]["fetch-depth"], 0)
        self.assertIs(checkout[0]["with"]["persist-credentials"], False)
        check = [step for step in self.steps("gate") if "check-inputs" in step.get("run", "")]
        self.assertEqual(len(check), 1)
        self.assertIn(
            'python3 tools/deployment/candidate.py check-inputs --source-sha "$SOURCE_SHA" '
            '--olympus-run-id "$RUN_ID" --olympus-operation-key "$OPERATION_KEY" --ref "$GITHUB_REF"',
            check[0]["run"],
        )
        self.assertEqual(check[0]["env"]["SOURCE_SHA"], "${{ inputs.source_sha }}")
        self.assertEqual(check[0]["env"]["RUN_ID"], "${{ inputs.olympus_run_id }}")
        meta = self.find_step("gate", "meta")
        self.assertIn("image=ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/constant-learning", meta["run"])
        self.assertIn("$GITHUB_OUTPUT", meta["run"])
        self.assertEqual(self.job("gate")["outputs"], {"image": "${{ steps.meta.outputs.image }}"})

    def test_six_jobs_with_exact_needs_and_permissions(self):
        """Ровно шість завдань з точними needs, if і permissions; верхній рівень лише contents: read."""
        self.assertEqual(set(self.jobs), set(JOBS))
        self.assertEqual(self.doc["permissions"], {"contents": "read"})
        for name in JOBS:
            with self.subTest(job=name):
                job = self.job(name)
                self.assertEqual(sorted(as_list(job.get("needs"))), sorted(NEEDS[name]))
                self.assertEqual(job.get("permissions"), PERMISSIONS[name])
                if name in ("publish", "smoke", "evidence"):
                    self.assertEqual(job.get("if"), MAIN_IF)
                else:
                    self.assertNotIn("if", job)

    def test_source_checkout_only_in_test_and_build(self):
        """Ref ${{ inputs.source_sha }} є лише у checkout завдань test і build."""
        with_source = {
            name
            for name in self.jobs
            for step in self.checkouts(name)
            if step.get("with", {}).get("ref") == "${{ inputs.source_sha }}"
        }
        self.assertEqual(with_source, {"test", "build"})
        test_checkouts = {step["with"].get("path"): step["with"] for step in self.checkouts("test")}
        self.assertEqual(test_checkouts["trusted"]["ref"], "${{ github.sha }}")
        self.assertEqual(test_checkouts["source"]["ref"], "${{ inputs.source_sha }}")

    def test_privileged_jobs_check_out_only_the_script(self):
        """Publish і evidence мають один checkout лише candidate.py; кожен python3 має -I."""
        for name in ("publish", "evidence"):
            with self.subTest(job=name):
                checkout = self.checkouts(name)
                self.assertEqual(len(checkout), 1)
                self.assertEqual(checkout[0]["with"]["ref"], "${{ github.sha }}")
                self.assertEqual(checkout[0]["with"]["sparse-checkout"], "tools/deployment/candidate.py")
                self.assertIs(checkout[0]["with"]["sparse-checkout-cone-mode"], False)
                self.assertIs(checkout[0]["with"]["persist-credentials"], False)
                python_lines = [
                    line
                    for step in self.steps(name)
                    for line in step.get("run", "").splitlines()
                    if "python3" in line
                ]
                self.assertTrue(python_lines, "очікувався хоча б один python3")
                for line in python_lines:
                    self.assertRegex(line, r"python3 -I ")

    def test_privileged_jobs_never_build_test_or_run_candidate(self):
        """Publish і evidence не збирають, не тестують і не запускають кандидата."""
        for name in ("publish", "evidence"):
            with self.subTest(job=name):
                for step in self.steps(name):
                    run = step.get("run", "")
                    self.assertNotIn("dotnet", run)
                    self.assertNotRegex(run, r"docker (build|run)\b")
                    uses = str(step.get("uses", ""))
                    self.assertFalse(uses.startswith("docker/build-push-action"), uses)
                    self.assertFalse(uses.startswith("docker/setup-buildx-action"), uses)
                    self.assertFalse(uses.startswith("actions/setup-dotnet"), uses)

    def test_build_exports_archive_and_never_pushes(self):
        """Збірка експортує архів, без push, провенансу і входу в реєстр."""
        build_steps = [
            step for step in self.steps("build")
            if str(step.get("uses", "")).startswith("docker/build-push-action@")
        ]
        self.assertEqual(len(build_steps), 1)
        step = build_steps[0]
        self.assertEqual(step["uses"], "docker/build-push-action@v7")
        with_ = step["with"]
        self.assertEqual(with_["context"], ".")
        self.assertEqual(with_["file"], "./ConstantLearning/Dockerfile")
        self.assertEqual(with_["tags"], "candidate:local")
        self.assertEqual(with_["outputs"], "type=docker,dest=${{ runner.temp }}/candidate-image.tar")
        self.assertIs(with_["provenance"], False)
        self.assertNotIn("push", with_)
        for step in self.steps("build"):
            self.assertFalse(str(step.get("uses", "")).startswith("docker/login-action@"))
        upload = [step for step in self.steps("build") if str(step.get("uses", "")).startswith("actions/upload-artifact@")]
        self.assertEqual(len(upload), 1)
        self.assertEqual(upload[0]["uses"], "actions/upload-artifact@v7.0.2")
        self.assertEqual(upload[0]["with"]["name"], "candidate-image")
        self.assertEqual(upload[0]["with"]["path"], "${{ runner.temp }}/candidate-image.tar")
        self.assertEqual(upload[0]["with"]["retention-days"], 1)
        self.assertEqual(upload[0]["with"]["if-no-files-found"], "error")

    def test_test_job_runs_docker_tests_on_every_ref(self):
        """Завдання test без if, з CI=true, Docker-перевіркою, dotnet і підсумком TRX."""
        job = self.job("test")
        self.assertNotIn("if", job)
        self.assertEqual(job.get("env"), {"CI": "true"})
        self.assertEqual(job["outputs"], {"tests": "${{ steps.summary.outputs.tests }}"})
        setup = [step for step in self.steps("test") if str(step.get("uses", "")).startswith("actions/setup-dotnet@")]
        self.assertEqual(len(setup), 1)
        self.assertEqual(setup[0]["uses"], "actions/setup-dotnet@v6")
        self.assertEqual(setup[0]["with"]["dotnet-version"], "10.0.x")
        runs = [step.get("run", "") for step in self.steps("test")]
        self.assertIn("docker info", runs)
        build = [step for step in self.steps("test") if step.get("run") == "dotnet build ConstantLearning.slnx --configuration Release"]
        self.assertEqual(len(build), 1)
        self.assertEqual(build[0]["working-directory"], "source")
        test = [step for step in self.steps("test") if "dotnet test ConstantLearning.Tests/ConstantLearning.Tests.csproj" in step.get("run", "")]
        self.assertEqual(len(test), 1)
        self.assertEqual(
            test[0]["run"].strip(),
            "dotnet test ConstantLearning.Tests/ConstantLearning.Tests.csproj --no-build --configuration Release "
            '--logger "trx;LogFileName=tests.trx" --results-directory TestResults',
        )
        self.assertEqual(test[0]["working-directory"], "source")
        summarize = [step for step in self.steps("test") if "summarize-trx" in step.get("run", "")]
        self.assertEqual(len(summarize), 1)
        self.assertEqual(
            summarize[0]["run"].strip(),
            "python3 trusted/tools/deployment/candidate.py summarize-trx --trx source/TestResults/tests.trx "
            "--out tests-summary.json",
        )
        summary = self.find_step("test", "summary")
        self.assertEqual(
            summary["run"].strip(),
            'echo "tests=$(python3 -c \'import json;print(json.dumps(json.load(open("tests-summary.json")),'
            'separators=(",",":")))\')" >> "$GITHUB_OUTPUT"',
        )

    def test_oidc_only_in_evidence_job(self):
        """id-token: write є лише у завданні evidence."""
        holders = {name for name, job in self.jobs.items() if (job.get("permissions") or {}).get("id-token") == "write"}
        self.assertEqual(holders, {"evidence"})

    def test_packages_write_only_in_publish_job(self):
        """packages: write є лише у завданні publish."""
        holders = {name for name, job in self.jobs.items() if (job.get("permissions") or {}).get("packages") == "write"}
        self.assertEqual(holders, {"publish"})

    def test_publish_and_evidence_run_only_on_main(self):
        """Publish, smoke і evidence мають if лише для refs/heads/main; інші завдання if не мають."""
        self.assertEqual(self.job("publish").get("if"), MAIN_IF)
        self.assertEqual(self.job("smoke").get("if"), MAIN_IF)
        self.assertEqual(self.job("evidence").get("if"), MAIN_IF)
        for name in ("gate", "test", "build"):
            self.assertNotIn("if", self.job(name))

    def test_environment_candidate_only_on_evidence_job(self):
        """Лише evidence оголошує environment, і це саме candidate."""
        holders = {name: job["environment"] for name, job in self.jobs.items() if "environment" in job}
        self.assertEqual(holders, {"evidence": "candidate"})

    def test_only_github_token_secret(self):
        """Єдине посилання на секрет — secrets.GITHUB_TOKEN, і лише у publish."""
        references = re.findall(r"secrets\.(\w+)", self.text)
        self.assertEqual(references, ["GITHUB_TOKEN"])
        self.assertNotRegex(self.text, r"secrets\[")
        login = [step for step in self.steps("publish") if str(step.get("uses", "")).startswith("docker/login-action@")]
        self.assertEqual(len(login), 1)
        self.assertEqual(login[0]["with"]["password"], "${{ secrets.GITHUB_TOKEN }}")

    def test_no_production_environment_or_self_hosted_runner(self):
        """Немає environment production, self-hosted runner і групи HeliosRunners."""
        for name, job in self.jobs.items():
            self.assertNotEqual(job.get("environment"), "production", name)
        self.assertNotRegex(self.text, r"environment:\s*production")
        self.assertNotIn("self-hosted", self.text)
        self.assertNotIn("HeliosRunners", self.text)

    def test_no_cluster_tooling_steps(self):
        """Жоден крок не запускає deploy.py, kubectl, helm або terraform."""
        for name, run in self.run_blocks():
            with self.subTest(job=name):
                self.assertNotIn("deploy.py", run)
                self.assertNotRegex(run, r"\b(kubectl|helm|terraform)\b")
        for name, uses in self.uses_values():
            with self.subTest(job=name, uses=uses):
                self.assertNotRegex(uses, r"kubectl|helm|terraform|k8s|deploy")

    def test_permissions_are_least_privilege(self):
        """Жодних actions: write, deployments: write або contents: write; contents лише read."""
        blobs = [self.doc.get("permissions") or {}] + [job.get("permissions") or {} for job in self.jobs.values()]
        for perms in blobs:
            self.assertEqual(perms.get("contents"), "read")
            self.assertNotEqual(perms.get("actions"), "write")
            self.assertNotEqual(perms.get("deployments"), "write")
            self.assertNotIn("actions: write", str(perms))
        for name in JOBS:
            with self.subTest(job=name):
                self.assertEqual(self.job(name).get("permissions"), PERMISSIONS[name])

    def test_every_uses_is_in_allow_list(self):
        """Кожне значення uses є в ALLOWED_USES."""
        values = self.uses_values()
        self.assertTrue(values)
        for name, uses in values:
            with self.subTest(job=name, uses=uses):
                self.assertIn(uses, ALLOWED_USES)

    def test_job_outputs_map_to_steps(self):
        """Виходи gate, test, publish і smoke точно відповідають кроках; інші завдання виходів не мають."""
        self.assertEqual(self.job("gate")["outputs"], {"image": "${{ steps.meta.outputs.image }}"})
        self.assertEqual(self.job("test")["outputs"], {"tests": "${{ steps.summary.outputs.tests }}"})
        self.assertEqual(self.job("publish")["outputs"], {
            "image": "${{ needs.gate.outputs.image }}",
            "digest": "${{ steps.push.outputs.digest }}",
            "source_sha": "${{ inputs.source_sha }}",
        })
        self.find_step("publish", "push")
        self.assertEqual(self.job("smoke")["outputs"], {"record": "${{ steps.run.outputs.record }}"})
        self.find_step("smoke", "run")
        for name in ("build", "evidence"):
            self.assertNotIn("outputs", self.job(name))

    def test_every_checkout_disables_credentials(self):
        """Кожен checkout має persist-credentials: false, і checkout є в кожному завданні, що його використовує."""
        for name in ("gate", "test", "build", "publish", "smoke", "evidence"):
            checkouts = self.checkouts(name)
            self.assertTrue(checkouts, name)
            for step in checkouts:
                with self.subTest(job=name):
                    self.assertIs(step["with"]["persist-credentials"], False)
                    self.assertEqual(step["uses"], "actions/checkout@v7")

    def test_runners_and_timeouts(self):
        """Кожне завдання на ubuntu-24.04 з таймаутом, заданим у контракті."""
        for name in JOBS:
            with self.subTest(job=name):
                self.assertEqual(self.job(name).get("runs-on"), "ubuntu-24.04")
                self.assertEqual(self.job(name).get("timeout-minutes"), TIMEOUTS[name])

    def test_no_inputs_or_needs_expressions_in_run_blocks(self):
        """Блоки run не містять виразів ${{ }}; входи і needs доходять лише через env."""
        for name, run in self.run_blocks():
            with self.subTest(job=name):
                self.assertNotIn("${{", run)

    def test_push_step_takes_digest_from_repo_digests(self):
        """Крок push бере рядок RepoDigests з $IMAGE@, пише digest і падає без такого рядка."""
        push = self.find_step("publish", "push")
        run = push["run"]
        self.assertIn("docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}'", run)
        self.assertIn('"$IMAGE:candidate-$SOURCE_SHA"', run)
        self.assertIn("digest=", run)
        self.assertIn("$GITHUB_OUTPUT", run)
        matching = f"{IMAGE}@{DIGEST}"
        other = "ghcr.io/other-owner/constant-learning@sha256:" + "ef" * 32
        ok_lines = [other, matching]
        bad_lines = [other]
        with tempfile.TemporaryDirectory() as tmp:
            fakebin = os.path.join(tmp, "bin")
            os.mkdir(fakebin)
            docker = os.path.join(fakebin, "docker")
            with open(docker, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\n")
                handle.write("printf '%s\\n' " + " ".join(f"'{line}'" for line in ok_lines) + "\n")
            os.chmod(docker, 0o755)
            output = os.path.join(tmp, "github-output")
            env = {
                "PATH": fakebin + os.pathsep + os.environ.get("PATH", ""),
                "IMAGE": IMAGE,
                "SOURCE_SHA": SHA,
                "GITHUB_OUTPUT": output,
                "RUNNER_TEMP": tmp,
            }
            result = subprocess.run(["bash", "-e", "-c", run], env=env, cwd=tmp, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            with open(output, encoding="utf-8") as handle:
                self.assertEqual(handle.read().splitlines(), [f"digest={DIGEST}"])

            with open(docker, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\n")
                handle.write("printf '%s\\n' " + " ".join(f"'{line}'" for line in bad_lines) + "\n")
            os.remove(output)
            result = subprocess.run(["bash", "-e", "-c", run], env=env, cwd=tmp, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0, "без рядка $IMAGE@ крок має падати")
            if os.path.exists(output):
                with open(output, encoding="utf-8") as handle:
                    self.assertEqual(handle.read().strip(), "", "без digest GITHUB_OUTPUT не має отримувати запис")

    def test_publish_logs_in_to_ghcr_as_actor(self):
        """Вхід у ghcr.io від імені github.actor з GITHUB_TOKEN і без інших параметрів."""
        login = [step for step in self.steps("publish") if str(step.get("uses", "")).startswith("docker/login-action@")]
        self.assertEqual(len(login), 1)
        self.assertEqual(login[0]["uses"], "docker/login-action@v4")
        self.assertEqual(login[0]["with"], {
            "registry": "ghcr.io",
            "username": "${{ github.actor }}",
            "password": "${{ secrets.GITHUB_TOKEN }}",
        })

    def test_concurrency_group_differs_from_production(self):
        """Група конкурентності для кандидата, не production, без скасування поточного запуску."""
        self.assertEqual(self.doc["concurrency"], {
            "group": "candidate-${{ inputs.source_sha }}",
            "cancel-in-progress": False,
        })
        self.assertNotIn("constant-learning-production", self.text)

    def assert_steps_exact(self, name, expected):
        """Перевіряє кожен крок завдання: uses, with, env, id і текст run за контрактом."""
        steps = self.steps(name)
        self.assertEqual(len(steps), len(expected), f"кількість кроків у {name}")
        for index, (step, want) in enumerate(zip(steps, expected)):
            with self.subTest(job=name, step=index):
                self.assertEqual(step.get("uses"), want.get("uses"))
                with_ = dict(step.get("with") or {})
                for key in want.get("with_optional", ()):
                    with_.pop(key, None)
                self.assertEqual(with_ or None, want.get("with"))
                self.assertEqual(step.get("env", {}), want.get("env", {}))
                self.assertEqual(step.get("id"), want.get("id"))
                text = step.get("run") if isinstance(step.get("run"), str) else ""
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                if "run" in want:
                    self.assertIn("run", step)
                    self.assertEqual(text.strip(), want["run"])
                if "run_lines" in want:
                    self.assertEqual(lines, want["run_lines"])
                for fragment in want.get("run_contains", ()):
                    self.assertIn(fragment, text)
                position = -1
                for command in want.get("run_order", ()):
                    self.assertIn(command, lines)
                    self.assertGreater(lines.index(command), position, command)
                    position = lines.index(command)
                if not any(key in want for key in ("run", "run_lines", "run_contains", "run_order")):
                    self.assertNotIn("run", step)

    def test_gate_publish_and_evidence_steps_are_exact(self):
        """Кроки gate, publish і evidence точно відповідають контракту; evidence не завантажує артефактів."""
        self.assert_steps_exact("gate", GATE_STEPS)
        self.assert_steps_exact("publish", PUBLISH_STEPS)
        self.assert_steps_exact("evidence", EVIDENCE_STEPS)

    def test_dotnet_test_step_run_is_exact(self):
        """Крок dotnet test має точний текст, каталог source і без continue-on-error чи if."""
        found = [step for step in self.steps("test") if str(step.get("run", "")).strip().startswith("dotnet test ")]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["run"].strip(), DOTNET_TEST_RUN)
        self.assertEqual(found[0].get("working-directory"), "source")
        self.assertNotIn("continue-on-error", found[0])
        self.assertNotIn("if", found[0])

    def test_smoke_steps_are_exact(self):
        """Job smoke: checkout двох скриптів з github.sha, один крок run з env і без docker чи artifact."""
        steps = self.steps("smoke")
        self.assertEqual(len(steps), 2)
        checkout = steps[0]
        self.assertEqual(checkout.get("uses"), "actions/checkout@v7")
        self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
        lines = [line.strip() for line in str(checkout["with"]["sparse-checkout"]).splitlines() if line.strip()]
        self.assertEqual(lines, list(SMOKE_SCRIPTS))
        self.assertIs(checkout["with"]["sparse-checkout-cone-mode"], False)
        self.assertIs(checkout["with"]["persist-credentials"], False)
        run_step = steps[1]
        self.assertEqual(run_step.get("id"), "run")
        self.assertEqual(run_step.get("env"), {
            "SOURCE_SHA": "${{ needs.publish.outputs.source_sha }}",
            "IMAGE": "${{ needs.publish.outputs.image }}",
            "DIGEST": "${{ needs.publish.outputs.digest }}",
            "RUN_ID": "${{ inputs.olympus_run_id }}",
        })
        run_lines = [line.strip() for line in run_step["run"].splitlines() if line.strip()]
        position = -1
        for command in (
            'python3 -I tools/deployment/candidate.py write-manifest --source-sha "$SOURCE_SHA" '
            '--image "$IMAGE" --digest "$DIGEST" --olympus-run-id "$RUN_ID" --out candidate.json',
            "status=0",
            'python3 -I tools/deployment/smoke_candidate.py --image "$IMAGE" --digest "$DIGEST" '
            "--manifest candidate.json --out smoke.json || status=$?",
            'if [[ ! -s smoke.json ]]; then exit "$status"; fi',
            "echo \"record=$(python3 -I -c 'import json;print(json.dumps(json.load(open(\"smoke.json\")),"
            "separators=(\",\",\":\")))')\" >> \"$GITHUB_OUTPUT\"",
        ):
            with self.subTest(command=command):
                self.assertIn(command, run_lines)
                self.assertGreater(run_lines.index(command), position)
                position = run_lines.index(command)
        self.assertNotRegex(run_step["run"], r"\bdocker\b")
        self.assertEqual(
            [step for step in steps if "download-artifact" in str(step.get("uses", ""))], [])
        self.assertNotIn("environment", self.job("smoke"))
        self.assertNotIn("id-token", self.job("smoke").get("permissions", {}))

    def test_evidence_checks_smoke_last(self):
        """Evidence шле smoke у пості, а останній крок перевіряє запис через check-smoke."""
        steps = self.steps("evidence")
        checks = [step for step in steps if "check-smoke" in str(step.get("run", ""))]
        self.assertEqual(len(checks), 1)
        self.assertIs(steps[-1], checks[0])
        self.assertIn('check-smoke --results smoke.json --digest "$DIGEST"', checks[0]["run"])

    def test_no_staging_target(self):
        """Жодного staging-середовища чи kubectl; єдине environment у файлі — candidate."""
        self.assertNotIn("staging", self.text.lower())
        self.assertNotIn("kubectl", self.text)
        environments = {name: job["environment"] for name, job in self.jobs.items() if "environment" in job}
        self.assertEqual(set(environments.values()), {"candidate"})

    def test_no_continue_on_error_or_step_conditions(self):
        """Жодного continue-on-error у файлі; жоден крок не має if; жодного '|| true' у run."""
        self.assertNotIn("continue-on-error", self.text)
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertNotIn("continue-on-error", job)
                for step in job.get("steps", []):
                    self.assertNotIn("if", step)
        for name, run in self.run_blocks():
            with self.subTest(job=name):
                self.assertNotIn("|| true", run)

    def test_no_dispatch_or_deploy_step(self):
        """Жоден крок не викликає gh workflow run, API диспетчеризації, deploy.py або repository_dispatch."""
        for name, run in self.run_blocks():
            with self.subTest(job=name):
                self.assertNotRegex(run, r"gh workflow|gh api|deploy\.py|repository_dispatch|/dispatches")
        for name, uses in self.uses_values():
            with self.subTest(job=name, uses=uses):
                self.assertNotRegex(uses, r"dispatch|workflow")
        self.assertNotIn("repository_dispatch", self.text)
        self.assertNotIn("/dispatches", self.text)


if __name__ == "__main__":
    unittest.main()
