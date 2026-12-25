"""Приймальні тести smoke-перевірки точного digest без Docker, мережі та реального годинника.

Docker і годинник підмінені: FakeDocker записує кожен виклик і відповідає за сценарієм,
FakeClock просувається лише через sleep і через відповіді FakeDocker.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import smoke_candidate


SCRIPT = Path(__file__).resolve().with_name("smoke_candidate.py")
SHA = "0123456789abcdef0123456789abcdef01234567"
IMAGE = "ghcr.io/heliospersonal/constant-learning"
DIGEST = "sha256:" + "ab" * 32
OTHER_DIGEST = "sha256:" + "cd" * 32
EMPTY_DIGEST = "sha256:" + "0" * 64
T0 = 1798156800  # 2026-12-25T00:00:00Z
DB_IMAGE = "postgres:16-alpine"
PROBE_IMAGE = "curlimages/curl:8.11.1"
BOT_TOKEN = "123456789:LOCAL_TEST_TOKEN_NO_TELEGRAM_MESSAGES"
HEALTH_URL = "http://app:8888/api/telegram/health"
HEALTHY_OUTPUT = '{"status":"healthy"}\n200'
UNHEALTHY_OUTPUT = '{"status":"unhealthy"}\n503'
UNREACHABLE = (7, "curl: (7) Failed to connect to app port 8888\n000")
TIME_RE = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
APP_ENV_NAMES = {
    "ConnectionStrings__DefaultConnection",
    "Telegram__BotToken",
    "Telegram__WebhookUrl",
    "ASPNETCORE_ENVIRONMENT",
}
MANIFEST = {
    "schema": "olympus.candidate/v1",
    "target": "constant-learning-production",
    "source_sha": SHA,
    "image": IMAGE,
    "image_digest": DIGEST,
    "olympus_run_id": "123e4567-e89b-42d3-a456-426614174000",
    "built_at": "2026-12-25T10:30:05Z",
}


def _code(context):
    """Повертає код помилки SmokeError з першого аргументу."""
    return context.exception.args[0]


def _docker_argv(call):
    """Аргументи docker без початкового слова docker."""
    return list(call[1:]) if call[:1] == ["docker"] else list(call)


class FakeClock:
    """Годинник епохи в секундах; просувається лише через sleep."""

    def __init__(self, start=T0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def elapsed(self):
        return self.now - T0


class FakeDocker:
    """Записує кожен виклик docker і відповідає за налаштуваннями; реальних контейнерів немає."""

    def __init__(self, clock):
        self.clock = clock
        self.calls = []
        self.db_ready = True
        self.app_running = "true"
        self.repo_digests = [f"{IMAGE}@{DIGEST}"]
        self.probe_reply = (0, HEALTHY_OUTPUT)
        self.probe_delay = 0.0
        self.leftover = False

    def __call__(self, args, timeout=None):
        argv = _docker_argv(args)
        self.calls.append(argv)
        text = " ".join(argv)
        command = argv[0] if argv else ""
        if command == "pull":
            return 0, ""
        if argv[:2] == ["network", "create"]:
            return 0, argv[-1] + "\n"
        if argv[:2] == ["network", "rm"]:
            return 0, ""
        if argv[:2] == ["network", "ls"]:
            return 0, ("leftover-network\n" if self.leftover else "")
        if command == "ps":
            return 0, ("leftover-container\n" if self.leftover else "")
        if command == "rm":
            return 0, ""
        if command == "run":
            if "--rm" in argv:
                # Перевірка здоров'я: час запиту лишається в fake clock.
                self.clock.now += self.probe_delay
                return self.probe_reply
            return 0, "container-id\n"
        if command == "exec":
            return (0, "accepting connections\n") if self.db_ready else (2, "no response\n")
        if command == "inspect":
            if "{{.Image}}" in text:
                return 0, "sha256:" + "11" * 32 + "\n"
            if "State.Running" in text:
                return 0, self.app_running + "\n"
        if argv[:2] == ["image", "inspect"]:
            return 0, json.dumps(self.repo_digests) + "\n"
        raise AssertionError("неочікуваний виклик docker: " + text)


def run_fake(manifest=None, digest=DIGEST, run_kwargs=None, **fake_settings):
    """Запускає run_smoke з FakeDocker і повертає (запис, fake)."""
    clock = FakeClock()
    fake = FakeDocker(clock)
    for name, value in fake_settings.items():
        setattr(fake, name, value)
    record = smoke_candidate.run_smoke(
        IMAGE, digest, dict(MANIFEST) if manifest is None else manifest,
        fake, clock, clock.sleep, **(run_kwargs or {}),
    )
    return record, fake


def run_named(calls, name):
    """Повертає єдиний виклик docker run з --name name."""
    found = [call for call in calls if call[:1] == ["run"] and "--name" in call
             and call[call.index("--name") + 1] == name]
    if len(found) != 1:
        raise AssertionError(f"очікувався один docker run --name {name}, знайдено {len(found)}")
    return found[0]


def env_of(argv):
    """Значення з усіх -e у виклику docker run."""
    values = {}
    for index, token in enumerate(argv):
        if token == "-e":
            key, _, value = argv[index + 1].partition("=")
            values[key] = value
    return values


def record_with(**changes):
    """Запис SmokeRecord з успішними значеннями і вказаними змінами."""
    fields = {
        "status": "passed",
        "fixture_id": "smoke-0123456789",
        "image_digest_run": DIGEST,
        "health_status": 200,
        "cleanup": "removed",
        "started_at": "2026-12-25T10:29:00Z",
        "finished_at": "2026-12-25T10:29:30Z",
    }
    fields.update(changes)
    return smoke_candidate.SmokeRecord(**fields)


class SuccessTests(unittest.TestCase):
    """Успішний запуск точного digest."""

    def test_runs_image_at_digest_and_records_running_digest(self):
        """docker run отримує <image>@<digest>, а запис фіксує digest, що справді працює."""
        record, fake = run_fake()
        app = run_named(fake.calls, f"{record.fixture_id}-app")
        self.assertEqual(app[-1], f"{IMAGE}@{DIGEST}")
        self.assertEqual(record.status, "passed")
        self.assertEqual(record.image_digest_run, DIGEST)

    def test_pulls_by_digest_not_tag(self):
        """Образ застосунку тягнеться за digest; база і зонд тягнуться за своїми образами."""
        _, fake = run_fake()
        pulls = [call[1] for call in fake.calls if call[:1] == ["pull"]]
        self.assertIn(f"{IMAGE}@{DIGEST}", pulls)
        self.assertIn(DB_IMAGE, pulls)
        self.assertIn(PROBE_IMAGE, pulls)
        self.assertEqual([name for name in pulls if name.startswith(IMAGE) and "@" not in name], [])

    def test_passes_on_200_healthy(self):
        """Відповідь 200 з "status":"healthy" дає passed, health_status 200 і eligible."""
        record, _ = run_fake()
        self.assertEqual(record.status, "passed")
        self.assertEqual(record.health_status, 200)
        self.assertEqual(record.cleanup, "removed")
        self.assertRegex(record.fixture_id, r"^smoke-[0-9a-f]{10}$")
        self.assertRegex(record.started_at, TIME_RE)
        self.assertRegex(record.finished_at, TIME_RE)
        self.assertTrue(smoke_candidate.eligible(record, MANIFEST))


class IsolationTests(unittest.TestCase):
    """Ізольовані дані, облікові дані та відсутність маршруту до сервісів продукції."""

    def test_network_is_internal(self):
        """Мережа створюється з --internal, позначена fixture id і не має зовнішнього маршруту."""
        record, fake = run_fake()
        create = [call for call in fake.calls if call[:2] == ["network", "create"]]
        self.assertEqual(len(create), 1)
        self.assertIn("--internal", create[0])
        self.assertIn(f"olympus.smoke={record.fixture_id}", create[0])
        self.assertEqual(create[0][-1], record.fixture_id)
        for call in fake.calls:
            if call[:1] == ["run"] and "--network" in call:
                self.assertEqual(call[call.index("--network") + 1], record.fixture_id)

    def test_app_env_is_exactly_the_allowlist(self):
        """Застосунок отримує рівно чотири змінні; з'єднання веде до database з тим самим паролем."""
        record, fake = run_fake()
        app_env = env_of(run_named(fake.calls, f"{record.fixture_id}-app"))
        db_env = env_of(run_named(fake.calls, f"{record.fixture_id}-db"))
        self.assertEqual(set(app_env), APP_ENV_NAMES)
        self.assertEqual(app_env["Telegram__BotToken"], BOT_TOKEN)
        self.assertEqual(app_env["Telegram__WebhookUrl"], "")
        self.assertEqual(app_env["ASPNETCORE_ENVIRONMENT"], "Testing")
        connection = app_env["ConnectionStrings__DefaultConnection"]
        self.assertTrue(connection.startswith("Host=database;Database=smoke;Username=smoke;Password="), connection)
        self.assertEqual(connection.split("Password=", 1)[1], db_env["POSTGRES_PASSWORD"])

    def test_no_infisical_kubeconfig_or_host_network(self):
        """Жодного INFISICAL_*, KUBECONFIG, --env-file, томів, портів або мережі host."""
        record, fake = run_fake()
        text = "\n".join(" ".join(call) for call in fake.calls)
        for forbidden in ("INFISICAL", "KUBECONFIG", "--env-file", "--publish", "--privileged"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, text)
        # Томи перевіряються лише на docker run як окремі токени: rm --volumes є очищенням, а не монтуванням.
        mount_flags = ("-v", "--volume", "--mount")
        for call in fake.calls:
            if call[:1] != ["run"]:
                continue
            for token in call:
                with self.subTest(call=" ".join(call), token=token):
                    self.assertFalse(token in mount_flags or token.startswith(("--volume=", "--mount=")), token)
        for call in fake.calls:
            if "--network" in call:
                with self.subTest(call=" ".join(call)):
                    self.assertNotEqual(call[call.index("--network") + 1], "host")
        app = run_named(fake.calls, f"{record.fixture_id}-app")
        self.assertEqual([token for token in app if token.startswith("--env")], [])

    def test_database_password_is_random_per_run(self):
        """Пароль бази 32 hex і різний між двома запусками."""
        first, first_fake = run_fake()
        second, second_fake = run_fake()
        first_password = env_of(run_named(first_fake.calls, f"{first.fixture_id}-db"))["POSTGRES_PASSWORD"]
        second_password = env_of(run_named(second_fake.calls, f"{second.fixture_id}-db"))["POSTGRES_PASSWORD"]
        self.assertRegex(first_password, r"^[0-9a-f]{32}$")
        self.assertRegex(second_password, r"^[0-9a-f]{32}$")
        self.assertNotEqual(first_password, second_password)

    def test_secret_values_not_printed(self):
        """Пароль і токен не потрапляють ні в stdout, ні в stderr, ні в запис."""
        clock = FakeClock()
        fake = FakeDocker(clock)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            record = smoke_candidate.run_smoke(IMAGE, DIGEST, dict(MANIFEST), fake, clock, clock.sleep)
        password = env_of(run_named(fake.calls, f"{record.fixture_id}-db"))["POSTGRES_PASSWORD"]
        for secret in (password, BOT_TOKEN):
            self.assertNotIn(secret, out.getvalue())
            self.assertNotIn(secret, err.getvalue())
            self.assertNotIn(secret, repr(record))

    def test_every_created_object_is_labelled(self):
        """Мережа і контейнери бази та застосунку несуть мітку olympus.smoke=<fixture id>."""
        record, fake = run_fake()
        label = f"olympus.smoke={record.fixture_id}"
        created = [call for call in fake.calls
                   if call[:2] == ["network", "create"] or (call[:1] == ["run"] and "--detach" in call)]
        self.assertEqual(len(created), 3, created)
        for call in created:
            with self.subTest(call=" ".join(call)):
                self.assertIn(label, call)


class HealthTests(unittest.TestCase):
    """Перевірка здоров'я застосунку та запуск, що завершився одразу."""

    def test_probe_polls_app_health_url(self):
        """Зонд іде з того самого fixture-мережі на http://app:8888/api/telegram/health."""
        record, fake = run_fake()
        probes = [call for call in fake.calls if "--rm" in call]
        self.assertTrue(probes)
        for probe in probes:
            with self.subTest(probe=" ".join(probe)):
                self.assertIn(PROBE_IMAGE, probe)
                self.assertEqual(probe[probe.index("--network") + 1], record.fixture_id)
                self.assertEqual(probe[-1], HEALTH_URL)

    def test_non_200_is_failed(self):
        """Код 503 до дедлайну здоров'я дає failed з health_status 503, а не passed."""
        record, fake = run_fake(probe_reply=(0, UNHEALTHY_OUTPUT))
        self.assertEqual(record.status, "failed")
        self.assertEqual(record.health_status, 503)
        self.assertFalse(smoke_candidate.eligible(record, MANIFEST))
        self.assertGreater(len([call for call in fake.calls if "--rm" in call]), 1)

    def test_body_without_healthy_is_failed(self):
        """Код 200 без "status":"healthy" у тілі не проходить перевірку."""
        record, _ = run_fake(probe_reply=(0, '{"status":"degraded"}\n200'))
        self.assertEqual(record.status, "failed")
        self.assertFalse(smoke_candidate.eligible(record, MANIFEST))

    def test_container_exit_before_health_is_failed(self):
        """Контейнер, що вже зупинився до першої здорової відповіді, дає failed (launch failure), не timeout."""
        record, fake = run_fake(app_running="false", probe_reply=UNREACHABLE)
        self.assertEqual(record.status, "failed")
        self.assertFalse(smoke_candidate.eligible(record, MANIFEST))
        self.assertLess(fake.clock.elapsed(), smoke_candidate.HEALTH_DEADLINE_SECONDS)


class TimeoutTests(unittest.TestCase):
    """Дедлайни: база, здоров'я і загальний ліміт 300 с."""

    def test_health_never_ready_is_timeout(self):
        """Жодної відповіді (код 0) до дедлайну 120 с дає timeout; годинник пройшов 120 с."""
        record, fake = run_fake(probe_reply=UNREACHABLE)
        self.assertEqual(record.status, "timeout")
        self.assertEqual(record.health_status, 0)
        self.assertGreaterEqual(fake.clock.elapsed(), smoke_candidate.HEALTH_DEADLINE_SECONDS)
        self.assertFalse(smoke_candidate.eligible(record, MANIFEST))

    def test_database_never_ready_is_timeout(self):
        """База не готова за 60 с дає timeout, а застосунок не запускається."""
        record, fake = run_fake(db_ready=False)
        self.assertEqual(record.status, "timeout")
        self.assertGreaterEqual(fake.clock.elapsed(), smoke_candidate.DB_READY_SECONDS)
        app_runs = [call for call in fake.calls if call[:1] == ["run"] and "--name" in call
                    and call[call.index("--name") + 1].endswith("-app")]
        self.assertEqual(app_runs, [])

    def test_total_deadline_300s(self):
        """Успішний зонд, що закінчився після 300 с загалом, дає timeout; очищення все одно виконується."""
        record, fake = run_fake(probe_delay=301.0)
        self.assertEqual(record.status, "timeout")
        self.assertEqual(record.cleanup, "removed")
        self.assertFalse(smoke_candidate.eligible(record, MANIFEST))
        self.assertGreater(fake.clock.elapsed(), smoke_candidate.SMOKE_DEADLINE_SECONDS)


class DigestTests(unittest.TestCase):
    """Запущений digest має збігатися з digest маніфесту."""

    def test_other_digest_in_repo_digests_is_failed(self):
        """Інший digest у RepoDigests образу, що запущено, дає failed з цим digest у записі."""
        record, _ = run_fake(repo_digests=[f"{IMAGE}@{OTHER_DIGEST}"])
        self.assertEqual(record.status, "failed")
        self.assertEqual(record.image_digest_run, OTHER_DIGEST)
        self.assertFalse(smoke_candidate.eligible(record, MANIFEST))

    def test_no_repo_digest_is_failed(self):
        """Без RepoDigests запис failed і digest є нульовим sha256."""
        record, _ = run_fake(repo_digests=[])
        self.assertEqual(record.status, "failed")
        self.assertEqual(record.image_digest_run, EMPTY_DIGEST)
        self.assertFalse(smoke_candidate.eligible(record, MANIFEST))

    def test_manifest_digest_mismatch_is_incomplete_evidence(self):
        """Digest маніфесту, що не дорівнює аргументу, відхиляється до будь-якого виклику docker."""
        clock = FakeClock()
        fake = FakeDocker(clock)
        with self.assertRaises(smoke_candidate.SmokeError) as context:
            smoke_candidate.run_smoke(IMAGE, DIGEST, dict(MANIFEST, image_digest=OTHER_DIGEST), fake, clock, clock.sleep)
        self.assertEqual(_code(context), "incomplete_evidence")
        self.assertEqual(fake.calls, [])


class EvidenceTests(unittest.TestCase):
    """Неповні докази відхиляються до будь-якого виклику docker."""

    def test_missing_manifest_field_raises_before_docker(self):
        """Відсутнє або хибне поле маніфесту чи digest дають incomplete_evidence; docker не викликано."""
        broken = []
        for field in ("source_sha", "image", "image_digest"):
            manifest = dict(MANIFEST)
            del manifest[field]
            broken.append((f"without-{field}", manifest, DIGEST))
        broken.append(("short-sha", dict(MANIFEST, source_sha="abc"), DIGEST))
        broken.append(("upper-sha", dict(MANIFEST, source_sha=SHA.upper()), DIGEST))
        broken.append(("tag-digest", dict(MANIFEST, image_digest="latest"), "latest"))
        broken.append(("short-digest", dict(MANIFEST, image_digest="sha256:abc"), "sha256:abc"))
        for label, manifest, digest in broken:
            with self.subTest(case=label):
                clock = FakeClock()
                fake = FakeDocker(clock)
                with self.assertRaises(smoke_candidate.SmokeError) as context:
                    smoke_candidate.run_smoke(IMAGE, digest, manifest, fake, clock, clock.sleep)
                self.assertEqual(_code(context), "incomplete_evidence")
                self.assertEqual(fake.calls, [])

    def test_cli_exit_code_2(self):
        """CLI з неповним маніфестом або хибним digest завершується з кодом 2 і не пише smoke.json."""
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = os.path.join(tmp, "candidate.json")
            out = os.path.join(tmp, "smoke.json")
            incomplete = {key: value for key, value in MANIFEST.items() if key != "source_sha"}
            with open(manifest_path, "w", encoding="utf-8") as handle:
                json.dump(incomplete, handle)
            # PATH порожній: docker недоступний, тож валідація мала б зупинити запуск раніше.
            result = subprocess.run(
                [sys.executable, "-I", str(SCRIPT), "--image", IMAGE, "--digest", DIGEST,
                 "--manifest", manifest_path, "--out", out],
                env={"PATH": ""}, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(result.stderr.strip(), "incomplete_evidence")
            self.assertFalse(os.path.exists(out))
            bad = subprocess.run(
                [sys.executable, "-I", str(SCRIPT), "--image", IMAGE, "--digest", "sha256:xyz",
                 "--manifest", manifest_path, "--out", out],
                env={"PATH": ""}, capture_output=True, text=True,
            )
            self.assertEqual(bad.returncode, 2, bad.stderr)
            self.assertEqual(bad.stderr.strip(), "incomplete_evidence")
            self.assertFalse(os.path.exists(out))

    def test_eligible_requires_all_four_conditions(self):
        """eligible істинне лише для passed, removed, 200 і збіжного digest; кожна зміна робить його хибним."""
        self.assertTrue(smoke_candidate.eligible(record_with(), MANIFEST))
        for changes in (
            {"status": "failed"},
            {"status": "timeout"},
            {"cleanup": "failed"},
            {"health_status": 503},
            {"health_status": 0},
            {"image_digest_run": OTHER_DIGEST},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(smoke_candidate.eligible(record_with(**changes), MANIFEST))


class CleanupTests(unittest.TestCase):
    """Очищення завжди виконується і зачіпає лише об'єкти свого fixture."""

    def test_cleanup_after_success(self):
        """Після успіху видаляються контейнери, мережа і перевіряються залишки з міткою."""
        record, fake = run_fake()
        fid = record.fixture_id
        self.assertIn(["rm", "--force", "--volumes", f"{fid}-app", f"{fid}-db"], fake.calls)
        self.assertIn(["network", "rm", fid], fake.calls)
        self.assertTrue([call for call in fake.calls if call[:1] == ["ps"] and f"label=olympus.smoke={fid}" in call])
        self.assertTrue([call for call in fake.calls if call[:2] == ["network", "ls"]
                         and f"label=olympus.smoke={fid}" in call])
        self.assertEqual(record.cleanup, "removed")

    def test_cleanup_after_launch_failure(self):
        """Після збою запуску очищення все одно виконується."""
        record, fake = run_fake(app_running="false", probe_reply=UNREACHABLE)
        self.assertEqual(record.status, "failed")
        self.assertIn(["rm", "--force", "--volumes", f"{record.fixture_id}-app", f"{record.fixture_id}-db"], fake.calls)
        self.assertEqual(record.cleanup, "removed")

    def test_cleanup_after_timeout(self):
        """Після timeout очищення все одно виконується."""
        record, fake = run_fake(probe_reply=UNREACHABLE)
        self.assertEqual(record.status, "timeout")
        self.assertIn(["rm", "--force", "--volumes", f"{record.fixture_id}-app", f"{record.fixture_id}-db"], fake.calls)
        self.assertEqual(record.cleanup, "removed")

    def test_cleanup_failure_makes_ineligible(self):
        """Залишок з міткою після очищення дає cleanup failed; такий запис не eligible."""
        record, _ = run_fake(leftover=True)
        self.assertEqual(record.cleanup, "failed")
        self.assertFalse(smoke_candidate.eligible(record, MANIFEST))

    def test_only_labelled_objects_are_removed(self):
        """Видалення стосується лише імен із fixture id; жодних prune і жодних чужих об'єктів."""
        record, fake = run_fake()
        fid = record.fixture_id
        removals = [call for call in fake.calls if call[:1] == ["rm"] or call[:2] == ["network", "rm"]]
        self.assertTrue(removals)
        for call in removals:
            operands = call[2:] if call[0] == "network" else call[1:]
            for name in (token for token in operands if not token.startswith("-")):
                with self.subTest(call=" ".join(call)):
                    self.assertTrue(name.startswith(fid), name)
        self.assertEqual([call for call in fake.calls if "prune" in " ".join(call)], [])


if __name__ == "__main__":
    unittest.main()
