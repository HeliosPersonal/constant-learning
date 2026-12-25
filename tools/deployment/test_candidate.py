"""Приймальні тести збірки кандидата без доступу до мережі, Docker, кластера або Git-віддаленого сховища."""

import contextlib
import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

import candidate


SCRIPT = Path(__file__).resolve().with_name("candidate.py")
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_SHA = "fedcba9876543210fedcba9876543210fedcba98"
RUN = "123e4567-e89b-42d3-a456-426614174000"
KEY = f"{RUN}:build:0:ci:{SHA}"
IMAGE = "ghcr.io/heliospersonal/constant-learning"
DIGEST = "sha256:" + "ab" * 32
OTHER_DIGEST = "sha256:" + "cd" * 32
APPROVED_REF = "refs/heads/main"
OLYMPUS_REF = "refs/heads/olympus/build-branch"
NOW = datetime(2026, 12, 25, 10, 30, 5, tzinfo=timezone.utc)
EVIDENCE_URL = "https://olympus.example.test/api/v1/machine/release-evidence"

GITHUB_ENV = {
    "GITHUB_REPOSITORY": "HeliosPersonal/constant-learning",
    "GITHUB_WORKFLOW_REF": "HeliosPersonal/constant-learning/.github/workflows/candidate-build.yml@refs/heads/main",
    "GITHUB_REF": "refs/heads/main",
    "GITHUB_RUN_ID": "424242",
    "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_SHA": SHA,
}
MANIFEST = {
    "schema": "olympus.candidate/v1",
    "target": "constant-learning-production",
    "source_sha": SHA,
    "image": IMAGE,
    "image_digest": DIGEST,
    "producer": {
        "repository": "HeliosPersonal/constant-learning",
        "workflow": ".github/workflows/candidate-build.yml",
        "ref": "refs/heads/main",
        "run_id": "424242",
        "run_attempt": "1",
        "sha": SHA,
    },
    "olympus_run_id": RUN,
    "built_at": "2026-12-25T10:30:05Z",
}


SMOKE_RECORD = {
    "status": "passed",
    "fixture_id": "smoke-0123456789",
    "image_digest_run": DIGEST,
    "health_status": 200,
    "cleanup": "removed",
    "started_at": "2026-12-25T10:29:00Z",
    "finished_at": "2026-12-25T10:29:30Z",
}


def _code(context):
    """Повертає код помилки CandidateError з першого аргументу."""
    return context.exception.args[0]


class FakeResponse:
    """Відповідь відкривача з полями status і read(), як у urlopen."""

    def __init__(self, status, body=b""):
        self.status = status
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        return self._body


class FakeOpener:
    """Записує запити і повертає заготовлену відповідь або кидає помилку."""

    def __init__(self, status=200, body=b"", error=None):
        self.status = status
        self.body = body
        self.error = error
        self.requests = []
        self.timeouts = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        self.timeouts.append(timeout)
        if self.error is not None:
            raise self.error
        return FakeResponse(self.status, self.body)


def run_cli(argv, env, post_status=201, post_error=None):
    """Запускає candidate.py як __main__ у цьому процесі; мережа підмінена відкривачем."""
    seen = []

    def fake_open(self, fullurl, data=None, timeout=None):
        request = fullurl if isinstance(fullurl, urllib.request.Request) else urllib.request.Request(fullurl, data=data)
        seen.append(request)
        if request.get_method() == "GET":
            return FakeResponse(200, json.dumps({"value": "jwt.value"}).encode("utf-8"))
        if post_error is not None:
            raise post_error
        return FakeResponse(post_status, b"")

    out, err = io.StringIO(), io.StringIO()
    code = 0
    with patch.dict(os.environ, env, clear=True), \
            patch.object(urllib.request.OpenerDirector, "open", fake_open), \
            patch.object(sys, "argv", ["candidate.py", *argv]), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            runpy.run_path(str(SCRIPT), run_name="__main__")
        except SystemExit as exc:
            code = 0 if exc.code is None else exc.code
    return code, out.getvalue(), err.getvalue(), seen


def run_script(args, cwd=None):
    """Запускає candidate.py окремим процесом з порожнім середовищем."""
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        cwd=cwd, env={"PATH": os.environ.get("PATH", "")}, capture_output=True, text=True,
    )


class CheckInputsTests(unittest.TestCase):
    """Вхід гілки кандидата: main, головка olympus/* або нічого іншого."""

    def check(self, sha=SHA, run=RUN, ref=APPROVED_REF, ancestor=True, head=SHA):
        return candidate.check_inputs(
            sha, run, ref, is_ancestor=lambda s: ancestor, head_of=lambda: head
        )

    def test_accepts_main_ancestor(self):
        """Предок origin/main приймається, перевірка предка викликається з тим самим SHA."""
        is_ancestor = MagicMock(return_value=True)
        candidate.check_inputs(SHA, RUN, APPROVED_REF, is_ancestor=is_ancestor, head_of=lambda: OTHER_SHA)
        is_ancestor.assert_called_once_with(SHA)

    def test_accepts_olympus_branch_head(self):
        """Головка olympus/* з тим самим SHA приймається; перевірка предка тут не застосовується."""
        is_ancestor = MagicMock(return_value=False)
        candidate.check_inputs(SHA, RUN, OLYMPUS_REF, is_ancestor=is_ancestor, head_of=lambda: SHA)
        is_ancestor.assert_not_called()

    def test_rejects_olympus_ref_with_other_sha(self):
        """На гілці olympus/* вхідний SHA має бути її головкою, інакше sha_not_branch_head."""
        with self.assertRaises(candidate.CandidateError) as context:
            self.check(ref=OLYMPUS_REF, head=OTHER_SHA)
        self.assertEqual(_code(context), "sha_not_branch_head")

    def test_rejects_other_refs(self):
        """Усі інші refs відхиляються з ref_not_allowed, навіть коли SHA є головкою і предком."""
        refs = [
            "refs/heads/feature/x",
            "refs/heads/olympus",
            "refs/heads/olympus/../main",
            "refs/heads/olympus/a/..",
            "refs/heads/olympus/./x",
            "refs/tags/v1",
            "refs/pull/1/merge",
        ]
        for ref in refs:
            with self.subTest(ref=ref):
                with self.assertRaises(candidate.CandidateError) as context:
                    self.check(ref=ref)
                self.assertEqual(_code(context), "ref_not_allowed")

    def test_rejects_short_or_upper_case_sha(self):
        """SHA короткий, довгий або у верхньому регістрі відхиляється як bad_sha."""
        for sha in (SHA[:39], SHA + "a", SHA.upper()):
            with self.subTest(sha=sha):
                with self.assertRaises(candidate.CandidateError) as context:
                    self.check(sha=sha)
                self.assertEqual(_code(context), "bad_sha")

    def test_rejects_sha_not_on_main(self):
        """Коміт, якого немає в origin/main, відхиляється як not_on_main."""
        with self.assertRaises(candidate.CandidateError) as context:
            self.check(ancestor=False)
        self.assertEqual(_code(context), "not_on_main")

    def test_rejects_non_uuid_run_id(self):
        """Ідентифікатор запуску Olympus має бути UUID."""
        for run in ("not-a-uuid", RUN[:-1], RUN + "0"):
            with self.subTest(run=run):
                with self.assertRaises(candidate.CandidateError) as context:
                    self.check(run=run)
                self.assertEqual(_code(context), "bad_run_id")


class OperationKeyTests(unittest.TestCase):
    """Ключ операції Olympus з T6: <run_id>:<node_key>:<iteration>:ci:<sha>."""

    def test_accepts_ci_input_shape(self):
        """Форма <uuid>:build:0:ci:<40 hex> приймається без помилки."""
        candidate.check_operation_key(KEY)

    def test_rejects_other_shapes(self):
        """Порожній рядок, відсутній :ci:, коротший або великий SHA, перенесення рядка, пробіл і 300 символів."""
        bad_keys = [
            "",
            f"{RUN}:build:0:{SHA}",
            f"{RUN}:build:0:ci:{SHA[:39]}",
            f"{RUN}:build:0:ci:{SHA.upper()}",
            KEY + "\n",
            f"{RUN}:bu ild:0:ci:{SHA}",
            "a" * 300,
        ]
        for key in bad_keys:
            with self.subTest(key=key[:60]):
                with self.assertRaises(candidate.CandidateError) as context:
                    candidate.check_operation_key(key)
                self.assertEqual(_code(context), "bad_operation_key")

    def test_cli_check_inputs_requires_operation_key(self):
        """CLI завершується з кодом 2, пише bad_operation_key і не відлунює сам ключ."""
        bad_key = "not-a-key-" + "z" * 20
        with tempfile.TemporaryDirectory() as tmp:
            result = run_script(
                ["check-inputs", "--source-sha", SHA, "--olympus-run-id", RUN,
                 "--olympus-operation-key", bad_key, "--ref", APPROVED_REF],
                cwd=tmp,
            )
        self.assertEqual(result.returncode, 2)
        self.assertIn("bad_operation_key", result.stderr)
        self.assertNotIn(bad_key, result.stderr)


class ManifestTests(unittest.TestCase):
    """Манифест candidate.json з закріпленим дайджестом і ідентифікаторами."""

    def test_manifest_has_source_sha_digest_and_producer_ids(self):
        """Манифест збігається з контрактом до останнього поля, включно з built_at у UTC."""
        manifest = candidate.build_manifest(GITHUB_ENV, SHA, IMAGE, DIGEST, RUN, NOW)
        self.assertEqual(manifest, MANIFEST)

    def test_tag_instead_of_digest_is_rejected(self):
        """Тег, порожнє значення і дайджест у верхньому регістрі відхиляються як bad_digest."""
        bad_digests = [IMAGE + ":candidate-" + SHA, "", "sha256:" + "AB" * 32]
        for digest in bad_digests:
            with self.subTest(digest=digest):
                with self.assertRaises(candidate.CandidateError) as context:
                    candidate.build_manifest(GITHUB_ENV, SHA, IMAGE, digest, RUN, NOW)
                self.assertEqual(_code(context), "bad_digest")

    def test_foreign_image_is_rejected(self):
        """Образ з іншого репозиторію або іншим іменем відхиляється як foreign_image."""
        for image in ("ghcr.io/someone-else/constant-learning", "ghcr.io/heliospersonal/other"):
            with self.subTest(image=image):
                with self.assertRaises(candidate.CandidateError) as context:
                    candidate.build_manifest(GITHUB_ENV, SHA, image, DIGEST, RUN, NOW)
                self.assertEqual(_code(context), "foreign_image")

    def test_manifest_file_mode_is_0600(self):
        """Файл манифесту записується з правами 0600 і містить той самий JSON."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "candidate.json")
            candidate.write_manifest(path, MANIFEST)
            mode = stat.S_IMODE(os.stat(path).st_mode)
            with open(path, encoding="utf-8") as handle:
                stored = json.load(handle)
        self.assertEqual(mode, 0o600)
        self.assertEqual(stored, MANIFEST)

    def test_manifest_carries_olympus_run_id(self):
        """Ідентифікатор запуску Olympus записується в манифест як є."""
        manifest = candidate.build_manifest(GITHUB_ENV, SHA, IMAGE, DIGEST, RUN, NOW)
        self.assertEqual(manifest["olympus_run_id"], RUN)

    def test_non_uuid_run_id_is_rejected_in_manifest(self):
        """Не-UUID у манифесті відхиляється як bad_run_id."""
        with self.assertRaises(candidate.CandidateError) as context:
            candidate.build_manifest(GITHUB_ENV, SHA, IMAGE, DIGEST, "not-a-uuid", NOW)
        self.assertEqual(_code(context), "bad_run_id")

    def test_missing_github_variable_is_rejected(self):
        """Відсутня змінна GITHUB_* відхиляється як missing_env."""
        env = dict(GITHUB_ENV)
        del env["GITHUB_RUN_ATTEMPT"]
        with self.assertRaises(candidate.CandidateError) as context:
            candidate.build_manifest(env, SHA, IMAGE, DIGEST, RUN, NOW)
        self.assertEqual(_code(context), "missing_env")


class CliTests(unittest.TestCase):
    """Підкоманди CLI: коди виходу, файли і відсутність токена у виводі."""

    def test_write_manifest_takes_source_image_digest_and_run_id(self):
        """write-manifest завершується з кодом 0 і створює правильний файл."""
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "candidate.json")
            env = dict(GITHUB_ENV, PATH=os.environ.get("PATH", ""))
            result = subprocess.run(
                [sys.executable, "-I", str(SCRIPT), "write-manifest", "--source-sha", SHA,
                 "--image", IMAGE, "--digest", DIGEST, "--olympus-run-id", RUN, "--out", out],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with open(out, encoding="utf-8") as handle:
                stored = json.load(handle)
        self.assertEqual(stored["schema"], "olympus.candidate/v1")
        self.assertEqual(stored["source_sha"], SHA)
        self.assertEqual(stored["image"], IMAGE)
        self.assertEqual(stored["image_digest"], DIGEST)
        self.assertEqual(stored["olympus_run_id"], RUN)
        self.assertRegex(stored["built_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_post_evidence_reads_run_id_from_manifest(self):
        """post-evidence бере olympus_run_id з манифесту; у середовищі його немає."""
        env = {
            "OLYMPUS_EVIDENCE_URL": EVIDENCE_URL,
            "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.actions.example.test/tok?api-version=2.0",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "req-token-secret",
        }
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = os.path.join(tmp, "candidate.json")
            with open(manifest_path, "w", encoding="utf-8") as handle:
                json.dump(MANIFEST, handle)
            code, out, err, seen = run_cli(
                ["post-evidence", "--kind", "build", "--manifest", manifest_path], env
            )
        self.assertEqual(code, 0, err)
        posts = [request for request in seen if request.get_method() == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].full_url, EVIDENCE_URL)
        self.assertEqual(posts[0].get_header("Authorization"), "Bearer jwt.value")
        body = json.loads(posts[0].data.decode("utf-8"))
        self.assertEqual(body["olympus_run_id"], RUN)
        self.assertEqual(body["kind"], "build")
        self.assertEqual(body["result"], {"image": IMAGE})
        self.assertEqual(body["observed_at"], MANIFEST["built_at"])

    def test_errors_never_print_the_token(self):
        """Після помилки відправки код 2, код post_failed, і жоден токен не виводиться."""
        env = {
            "OLYMPUS_EVIDENCE_URL": EVIDENCE_URL,
            "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.actions.example.test/tok?api-version=2.0",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "req-token-secret",
        }
        error = urllib.error.HTTPError(EVIDENCE_URL, 500, "boom", {}, None)
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = os.path.join(tmp, "candidate.json")
            with open(manifest_path, "w", encoding="utf-8") as handle:
                json.dump(MANIFEST, handle)
            code, out, err, _ = run_cli(
                ["post-evidence", "--kind", "build", "--manifest", manifest_path], env, post_error=error
            )
        self.assertEqual(code, 2)
        self.assertIn("post_failed", err)
        self.assertNotIn("jwt.value", out + err)
        self.assertNotIn("req-token-secret", out + err)

    def test_missing_evidence_url_is_rejected(self):
        """Без OLYMPUS_EVIDENCE_URL CLI завершується з кодом 2 і нічого не відправляє."""
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = os.path.join(tmp, "candidate.json")
            with open(manifest_path, "w", encoding="utf-8") as handle:
                json.dump(MANIFEST, handle)
            code, out, err, seen = run_cli(
                ["post-evidence", "--kind", "build", "--manifest", manifest_path], {}
            )
        self.assertEqual(code, 2)
        self.assertIn("no_evidence_url", err)
        self.assertEqual(seen, [])

    def test_post_evidence_smoke_uses_manifest_olympus_run_id(self):
        """post-evidence --kind smoke шле тіло з kind smoke, результатом-записом і run id з манифесту."""
        env = {
            "OLYMPUS_EVIDENCE_URL": EVIDENCE_URL,
            "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.actions.example.test/tok?api-version=2.0",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "req-token-secret",
        }
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = os.path.join(tmp, "candidate.json")
            results_path = os.path.join(tmp, "smoke.json")
            with open(manifest_path, "w", encoding="utf-8") as handle:
                json.dump(MANIFEST, handle)
            with open(results_path, "w", encoding="utf-8") as handle:
                json.dump(SMOKE_RECORD, handle)
            code, out, err, seen = run_cli(
                ["post-evidence", "--kind", "smoke", "--manifest", manifest_path, "--results", results_path], env
            )
        self.assertEqual(code, 0, err)
        posts = [request for request in seen if request.get_method() == "POST"]
        self.assertEqual(len(posts), 1)
        body = json.loads(posts[0].data.decode("utf-8"))
        self.assertEqual(body["kind"], "smoke")
        self.assertEqual(body["olympus_run_id"], RUN)
        self.assertEqual(body["result"], SMOKE_RECORD)

    def test_check_smoke_exit_codes(self):
        """check-smoke: 0 лише для eligible запису; незадовільний запис — smoke_not_eligible, зіпсований — bad_results."""
        not_eligible = [
            dict(SMOKE_RECORD, status="failed"),
            dict(SMOKE_RECORD, status="timeout", health_status=0),
            dict(SMOKE_RECORD, cleanup="failed"),
            dict(SMOKE_RECORD, health_status=503),
            dict(SMOKE_RECORD, image_digest_run=OTHER_DIGEST),
        ]
        malformed = [
            {key: value for key, value in SMOKE_RECORD.items() if key != "cleanup"},
            dict(SMOKE_RECORD, extra=1),
            dict(SMOKE_RECORD, health_status=True),
            dict(SMOKE_RECORD, status="passed-ish"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "smoke.json")

            def check(record, digest=DIGEST):
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(record, handle)
                return run_script(["check-smoke", "--results", path, "--digest", digest])

            ok = check(SMOKE_RECORD)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            for record in not_eligible:
                with self.subTest(record=record):
                    result = check(record)
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stderr.strip(), "smoke_not_eligible")
            digest_result = check(SMOKE_RECORD, digest=OTHER_DIGEST)
            self.assertEqual(digest_result.returncode, 2)
            self.assertEqual(digest_result.stderr.strip(), "smoke_not_eligible")
            for record in malformed:
                with self.subTest(record=record):
                    result = check(record)
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stderr.strip(), "bad_results")


class SummaryTests(unittest.TestCase):
    """Перетворення TRX у короткий підсумок тестів .NET."""

    NS = "http://microsoft.com/schemas/VisualStudio/TeamTest/2010"

    def write_trx(self, directory, counters):
        """Записує TRX з <Counters>; None означає відсутній елемент Counters."""
        if counters is None:
            summary = '<ResultSummary outcome="Failed"/>'
        else:
            attrs = " ".join(f'{name}="{value}"' for name, value in counters.items())
            summary = f"<ResultSummary outcome=\"Failed\"><Counters {attrs}/></ResultSummary>"
        path = os.path.join(directory, "tests.trx")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f'<?xml version="1.0" encoding="utf-8"?>\n<TestRun xmlns="{self.NS}" id="x" name="x">{summary}</TestRun>')
        return path

    def test_trx_counters_map_to_summary(self):
        """passed=@passed; failed=@failed+@error+@timeout+@aborted; skipped=@notExecuted+@inconclusive."""
        counters = {
            "passed": 7, "failed": 2, "error": 3, "timeout": 5, "aborted": 11,
            "inconclusive": 13, "notExecuted": 17, "passedButRunAborted": 99,
        }
        with tempfile.TemporaryDirectory() as tmp:
            summary = candidate.summarize_trx(self.write_trx(tmp, counters))
        self.assertEqual(summary, {"suite": "dotnet-test", "passed": 7, "failed": 21, "skipped": 30})

    def test_failed_error_timeout_aborted_count_as_failed(self):
        """Кожен із лічильників error, timeout і aborted окремо дає одну помилку."""
        for name in ("failed", "error", "timeout", "aborted"):
            with self.subTest(counter=name), tempfile.TemporaryDirectory() as tmp:
                summary = candidate.summarize_trx(self.write_trx(tmp, {name: 1}))
                self.assertEqual(summary, {"suite": "dotnet-test", "passed": 0, "failed": 1, "skipped": 0})

    def test_trx_without_counters_is_rejected(self):
        """TRX без елемента Counters відхиляється як bad_trx."""
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(candidate.CandidateError) as context:
                candidate.summarize_trx(self.write_trx(tmp, None))
        self.assertEqual(_code(context), "bad_trx")

    def test_missing_or_broken_trx_file_is_rejected(self):
        """Відсутній файл і зламаний XML теж відхиляються як bad_trx."""
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(candidate.CandidateError) as context:
                candidate.summarize_trx(os.path.join(tmp, "absent.trx"))
            self.assertEqual(_code(context), "bad_trx")
            broken = os.path.join(tmp, "broken.trx")
            with open(broken, "w", encoding="utf-8") as handle:
                handle.write("<TestRun><ResultSummary")
            with self.assertRaises(candidate.CandidateError) as context:
                candidate.summarize_trx(broken)
            self.assertEqual(_code(context), "bad_trx")


class OidcTests(unittest.TestCase):
    """Запит OIDC-токена для аудиторії olympus."""

    REQUEST_URL = "https://token.actions.example.test/tok?api-version=2.0"

    def test_requests_audience_olympus_with_bearer_request_token(self):
        """GET на URL з &audience=olympus, заголовок Bearer з токеном запиту, таймаут 30 с."""
        env = {"ACTIONS_ID_TOKEN_REQUEST_URL": self.REQUEST_URL, "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "req-token"}
        opener = FakeOpener(body=json.dumps({"value": "jwt.value"}).encode("utf-8"))
        token = candidate.fetch_oidc_token(env, opener=opener)
        self.assertEqual(token, "jwt.value")
        self.assertEqual(len(opener.requests), 1)
        request = opener.requests[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, self.REQUEST_URL + "&audience=olympus")
        self.assertEqual(request.get_header("Authorization"), "Bearer req-token")
        self.assertEqual(opener.timeouts, [30])

    def test_missing_request_env_raises_oidc_unavailable(self):
        """Без одного з двох змінних запиту токена виклик завершується oidc_unavailable."""
        envs = [
            {},
            {"ACTIONS_ID_TOKEN_REQUEST_URL": self.REQUEST_URL},
            {"ACTIONS_ID_TOKEN_REQUEST_TOKEN": "req-token"},
        ]
        for env in envs:
            with self.subTest(env=sorted(env)):
                with self.assertRaises(candidate.CandidateError) as context:
                    candidate.fetch_oidc_token(env, opener=FakeOpener(body=b'{"value":"x"}'))
                self.assertEqual(_code(context), "oidc_unavailable")

    def test_failed_request_or_missing_value_raises_oidc_unavailable(self):
        """Помилка запиту або відповідь без поля value теж дають oidc_unavailable."""
        env = {"ACTIONS_ID_TOKEN_REQUEST_URL": self.REQUEST_URL, "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "req-token"}
        cases = [
            FakeOpener(error=urllib.error.URLError("down")),
            FakeOpener(body=b'{"other":"x"}'),
        ]
        for opener in cases:
            with self.subTest(opener=opener):
                with self.assertRaises(candidate.CandidateError) as context:
                    candidate.fetch_oidc_token(env, opener=opener)
                self.assertEqual(_code(context), "oidc_unavailable")


class EvidenceBodyTests(unittest.TestCase):
    """Тіло POST для Olympus (T4) без ідентичності виробника."""

    def test_build_body_shape(self):
        """Тіло build містить точно поля T4 і observed_at з built_at манифесту."""
        body = candidate.evidence_body("build", MANIFEST, None, RUN)
        self.assertEqual(body, {
            "schema_version": 1,
            "target": "constant-learning-production",
            "kind": "build",
            "source_sha": SHA,
            "image_digest": DIGEST,
            "olympus_run_id": RUN,
            "result": {"image": IMAGE},
            "observed_at": "2026-12-25T10:30:05Z",
        })

    def test_tests_body_requires_results(self):
        """Тіло tests містить результати; без них missing_results."""
        results = {"suite": "dotnet-test", "passed": 7, "failed": 0, "skipped": 1}
        body = candidate.evidence_body("tests", MANIFEST, results, RUN)
        self.assertEqual(body["kind"], "tests")
        self.assertEqual(body["result"], results)
        with self.assertRaises(candidate.CandidateError) as context:
            candidate.evidence_body("tests", MANIFEST, None, RUN)
        self.assertEqual(_code(context), "missing_results")

    def test_tests_results_shape_is_enforced(self):
        """Результати tests мають рівно ключі suite, passed, failed, skipped; інакше bad_results."""
        valid = {"suite": "dotnet-test", "passed": 1, "failed": 0, "skipped": 0}
        self.assertEqual(candidate.evidence_body("tests", MANIFEST, valid, RUN)["result"], valid)
        bad_results = [
            dict(valid, extra=1),
            {key: value for key, value in valid.items() if key != "skipped"},
            dict(valid, passed="1"),
            dict(valid, failed=-1),
            dict(valid, passed=True),
            dict(valid, skipped=False),
            dict(valid, suite="xunit"),
            dict(valid, passed=1.5),
            [1, 2, 3, 4],
            "dotnet-test",
        ]
        for results in bad_results:
            with self.subTest(results=results):
                with self.assertRaises(candidate.CandidateError) as context:
                    candidate.evidence_body("tests", MANIFEST, results, RUN)
                self.assertEqual(_code(context), "bad_results")

    def test_producer_identity_is_not_in_body(self):
        """Ідентичність виробника (producer, run_id, workflow) не потрапляє в тіло ні для одного типу."""
        results = {"suite": "dotnet-test", "passed": 1, "failed": 0, "skipped": 0}
        for body in (
            candidate.evidence_body("build", MANIFEST, None, RUN),
            candidate.evidence_body("tests", MANIFEST, results, RUN),
        ):
            self.assertNotIn("producer", body)
            dumped = json.dumps(body)
            self.assertNotIn("424242", dumped)
            self.assertNotIn("candidate-build.yml", dumped)

    def test_unknown_kind_is_rejected(self):
        """Невідомий вид доказу відхиляється як bad_kind."""
        with self.assertRaises(candidate.CandidateError) as context:
            candidate.evidence_body("deploy", MANIFEST, None, RUN)
        self.assertEqual(_code(context), "bad_kind")

    def test_smoke_body_matches_olympus_shape(self):
        """Тіло smoke містить точні поля T4, kind smoke і запис перевірки як result."""
        body = candidate.evidence_body("smoke", MANIFEST, SMOKE_RECORD, RUN)
        self.assertEqual(body, {
            "schema_version": 1,
            "target": "constant-learning-production",
            "kind": "smoke",
            "source_sha": SHA,
            "image_digest": DIGEST,
            "olympus_run_id": RUN,
            "result": SMOKE_RECORD,
            "observed_at": "2026-12-25T10:30:05Z",
        })

    def test_smoke_results_shape_is_enforced(self):
        """Запис smoke має рівно сім ключів у допустимих значеннях; без запису — missing_results."""
        with self.assertRaises(candidate.CandidateError) as context:
            candidate.evidence_body("smoke", MANIFEST, None, RUN)
        self.assertEqual(_code(context), "missing_results")
        bad_records = [
            {key: value for key, value in SMOKE_RECORD.items() if key != "cleanup"},
            dict(SMOKE_RECORD, extra=1),
            dict(SMOKE_RECORD, status="ok"),
            dict(SMOKE_RECORD, status="failed-ish"),
            dict(SMOKE_RECORD, cleanup="kept"),
            dict(SMOKE_RECORD, fixture_id=""),
            dict(SMOKE_RECORD, image_digest_run="sha256:abc"),
            dict(SMOKE_RECORD, health_status=True),
            dict(SMOKE_RECORD, health_status="200"),
            dict(SMOKE_RECORD, health_status=-1),
            dict(SMOKE_RECORD, started_at="2026-12-25 10:29:00"),
            dict(SMOKE_RECORD, finished_at=None),
            [1, 2, 3, 4, 5, 6, 7],
        ]
        for record in bad_records:
            with self.subTest(record=record):
                with self.assertRaises(candidate.CandidateError) as context:
                    candidate.evidence_body("smoke", MANIFEST, record, RUN)
                self.assertEqual(_code(context), "bad_results")


class RealGitTests(unittest.TestCase):
    """Перевірка предка main і головки гілки olympus/* через справжній git у тимчасовому репозиторії."""

    def git(self, *args):
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.test",
             "-c", "commit.gpgsign=false", *args],
            check=True, capture_output=True,
        )

    def rev(self, name):
        return subprocess.run(
            ["git", "rev-parse", name], check=True, capture_output=True, text=True
        ).stdout.strip()

    def setUp(self):
        # Тимчасовий каталог видаляється після тесту; поточний каталог повертається.
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        previous = os.getcwd()
        os.chdir(workdir.name)
        self.addCleanup(os.chdir, previous)
        self.git("init", "-q")
        self.git("commit", "-q", "--allow-empty", "-m", "основа")
        self.base = self.rev("HEAD")
        # origin/main вказує на основу; наступний коміт уже не є предком origin/main.
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.git("commit", "-q", "--allow-empty", "-m", "нова головка")
        self.head_only = self.rev("HEAD")

    def test_main_ancestor_is_accepted(self):
        """Предок origin/main приймається на main, без ін'єкцій."""
        candidate.check_inputs(self.base, RUN, APPROVED_REF)

    def test_commit_not_on_origin_main_is_rejected(self):
        """Коміт, якого немає в origin/main, відхиляється як not_on_main; перевірка не завжди істинна."""
        with self.assertRaises(candidate.CandidateError) as context:
            candidate.check_inputs(self.head_only, RUN, APPROVED_REF)
        self.assertEqual(_code(context), "not_on_main")

    def test_role_branch_head_is_accepted(self):
        """Головка рольової гілки (HEAD чекауту) приймається, навіть якщо вона не в origin/main."""
        candidate.check_inputs(self.head_only, RUN, OLYMPUS_REF)

    def test_role_branch_with_other_sha_is_rejected(self):
        """SHA, що не є головкою HEAD, відхиляється як sha_not_branch_head."""
        with self.assertRaises(candidate.CandidateError) as context:
            candidate.check_inputs(self.base, RUN, OLYMPUS_REF)
        self.assertEqual(_code(context), "sha_not_branch_head")


class PostTests(unittest.TestCase):
    """Відправка доказу: HTTPS, токен у заголовку, без переходів за редиректом."""

    BODY = {"schema_version": 1, "kind": "build"}

    def test_posts_json_with_bearer_token(self):
        """POST JSON з Bearer-токеном, таймаут 30 с, повертається статус відповіді."""
        opener = FakeOpener(status=201)
        status = candidate.post_evidence(EVIDENCE_URL, "id-token-xyz", self.BODY, opener=opener)
        self.assertEqual(status, 201)
        self.assertEqual(len(opener.requests), 1)
        request = opener.requests[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, EVIDENCE_URL)
        self.assertEqual(request.get_header("Authorization"), "Bearer id-token-xyz")
        self.assertTrue(request.get_header("Content-type").startswith("application/json"))
        self.assertEqual(json.loads(request.data.decode("utf-8")), self.BODY)
        self.assertEqual(opener.timeouts, [30])

    def test_non_https_url_sends_nothing(self):
        """Не-HTTPS адреса відхиляється як bad_evidence_url, і запит не відправляється."""
        for url in ("http://olympus.example.test/api/v1/machine/release-evidence", ""):
            opener = MagicMock()
            with self.subTest(url=url):
                with self.assertRaises(candidate.CandidateError) as context:
                    candidate.post_evidence(url, "id-token-xyz", self.BODY, opener=opener)
                self.assertEqual(_code(context), "bad_evidence_url")
            opener.assert_not_called()

    def test_non_2xx_raises_post_failed(self):
        """Будь-який статус поза 2xx або помилка мережі дає post_failed."""
        cases = [
            FakeOpener(status=302),
            FakeOpener(status=404),
            FakeOpener(status=500),
            FakeOpener(error=urllib.error.HTTPError(EVIDENCE_URL, 500, "boom", {}, None)),
            FakeOpener(error=urllib.error.URLError("down")),
        ]
        for opener in cases:
            with self.subTest(opener=opener.status if opener.error is None else repr(opener.error)):
                with self.assertRaises(candidate.CandidateError) as context:
                    candidate.post_evidence(EVIDENCE_URL, "id-token-xyz", self.BODY, opener=opener)
                self.assertEqual(_code(context), "post_failed")

    def test_default_opener_follows_no_redirect(self):
        """Типовий відкривач має єдиний обробник редиректів, що повертає None і не переходить за 3xx."""
        opener = candidate.NO_REDIRECT_OPENER.__self__
        redirect_handlers = [
            handler for handler in opener.handlers
            if isinstance(handler, urllib.request.HTTPRedirectHandler)
        ]
        self.assertEqual(len(redirect_handlers), 1)
        request = urllib.request.Request(EVIDENCE_URL)
        for code in (301, 302, 307, 308):
            with self.subTest(code=code):
                followed = redirect_handlers[0].redirect_request(
                    request, None, code, "Moved", {}, "https://elsewhere.example.test/"
                )
                self.assertIsNone(followed)


if __name__ == "__main__":
    unittest.main()
