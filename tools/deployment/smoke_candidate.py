"""Smoke-перевірка точного digest кандидата в одноразовому ізольованому fixture.

Лише стандартна бібліотека, без імпортів сусідніх модулів: запускається з `python3 -I`.
Значення змінних середовища та вивід docker ніколи не друкуються.
"""

import argparse
import json
import re
import secrets
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Callable, Sequence, Tuple

SMOKE_DEADLINE_SECONDS = 300
HEALTH_DEADLINE_SECONDS = 120
HEALTH_POLL_SECONDS = 2
DB_READY_SECONDS = 60
DB_IMAGE = "postgres:16-alpine"
PROBE_IMAGE = "curlimages/curl:8.11.1"
APP_ENV_ALLOWLIST = (
    "ConnectionStrings__DefaultConnection",
    "Telegram__BotToken",
    "Telegram__WebhookUrl",
    "ASPNETCORE_ENVIRONMENT",
)
BOT_TOKEN = "123456789:LOCAL_TEST_TOKEN_NO_TELEGRAM_MESSAGES"
HEALTH_URL = "http://app:8888/api/telegram/health"
NO_DIGEST = "sha256:" + "0" * 64
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
SOURCE_SHA_RE = re.compile(r"[0-9a-f]{40}")

Docker = Callable[[Sequence[str], float], Tuple[int, str]]


class SmokeError(Exception):
    """Докази неповні: перевірка не запускалася; єдиний аргумент — короткий код."""


class _Stop(Exception):
    """Достроковий кінець перевірки; аргумент — статус запису."""


@dataclass
class SmokeRecord:
    status: str
    fixture_id: str
    image_digest_run: str
    health_status: int
    cleanup: str
    started_at: str
    finished_at: str


def default_docker(args: Sequence[str], timeout: float) -> Tuple[int, str]:
    try:
        result = subprocess.run(["docker", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, ""
    except OSError:
        return 127, ""
    return result.returncode, result.stdout


def _matches(pattern, value) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _rfc3339(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_probe(output: str) -> Tuple[str, int]:
    """Ділить вивід curl на тіло та HTTP-код з останнього рядка (0, коли коду немає)."""
    body, _, last = output.rstrip().rpartition("\n")
    return body, int(last) if re.fullmatch(r"[0-9]{3}", last) else 0


def run_smoke(image: str, digest: str, manifest: dict, docker: Docker,
              clock: Callable[[], float], sleep: Callable[[float], None], *,
              timeout_seconds: int = SMOKE_DEADLINE_SECONDS,
              health_timeout_seconds: int = HEALTH_DEADLINE_SECONDS) -> SmokeRecord:
    if not (_matches(DIGEST_RE, digest) and isinstance(manifest, dict)
            and manifest.get("image_digest") == digest and manifest.get("image") == image
            and _matches(SOURCE_SHA_RE, manifest.get("source_sha"))):
        raise SmokeError("incomplete_evidence")

    entry = clock()
    fixture = "smoke-" + secrets.token_hex(5)
    label = "olympus.smoke=" + fixture
    database, app = fixture + "-db", fixture + "-app"
    password = secrets.token_hex(16)
    reference = image + "@" + digest
    image_digest_run = NO_DIGEST
    health_status = 0

    def attempt(*args):
        """Виклик docker з перевіркою загального дедлайну після нього."""
        answer = docker(list(args), max(1.0, timeout_seconds - (clock() - entry)))
        if clock() - entry > timeout_seconds:
            raise _Stop("timeout")
        return answer

    def required(*args):
        code, output = attempt(*args)
        if code != 0:
            raise _Stop("failed")
        return output.strip()

    def start(name, alias, env, target):
        options = []
        for key, value in env:
            options += ["-e", key + "=" + value]
        required("run", "--detach", "--name", name, "--network", fixture, "--network-alias", alias,
                 "--label", label, *options, target)

    try:
        for reference_to_pull in (DB_IMAGE, PROBE_IMAGE, reference):
            required("pull", reference_to_pull)
        required("network", "create", "--internal", "--label", label, fixture)

        start(database, "database",
              (("POSTGRES_DB", "smoke"), ("POSTGRES_USER", "smoke"), ("POSTGRES_PASSWORD", password)),
              DB_IMAGE)
        db_started = clock()
        # -h: тимчасовий сервер ініціалізації слухає лише сокет і не має вважатися готовим.
        while attempt("exec", database, "pg_isready", "-h", "127.0.0.1", "-U", "smoke", "-d", "smoke")[0] != 0:
            if clock() - db_started >= DB_READY_SECONDS:
                raise _Stop("timeout")
            sleep(1)

        start(app, "app", zip(APP_ENV_ALLOWLIST, (
            "Host=database;Database=smoke;Username=smoke;Password=" + password, BOT_TOKEN, "", "Testing",
        )), reference)
        app_started = clock()

        image_id = required("inspect", "--format", "{{.Image}}", app)
        try:
            found = json.loads(required("image", "inspect", image_id, "--format", "{{json .RepoDigests}}"))
            digests = [item.split("@", 1)[1] for item in found or [] if item.startswith(image + "@")]
        except (ValueError, TypeError, AttributeError):
            raise _Stop("failed") from None
        if digests:
            image_digest_run = digest if digest in digests else digests[0]
        if image_digest_run != digest:
            raise _Stop("failed")

        while True:
            _, output = attempt("run", "--rm", "--network", fixture, "--label", label, PROBE_IMAGE,
                                "-sS", "--max-time", "5", "-o", "/dev/stdout", "-w", "\\n%{http_code}",
                                HEALTH_URL)
            body, code = _parse_probe(output)
            health_status = code or health_status
            if code == 200 and '"status":"healthy"' in body:
                status = "passed"
                break
            if required("inspect", "--format", "{{.State.Running}}", app) != "true":
                raise _Stop("failed")
            if clock() - app_started >= health_timeout_seconds:
                raise _Stop("failed" if health_status else "timeout")
            sleep(HEALTH_POLL_SECONDS)
    except _Stop as stop:
        status = stop.args[0]
    finally:
        cleanup = _remove_fixture(docker, fixture, label, (app, database))

    return SmokeRecord(status, fixture, image_digest_run, health_status, cleanup,
                       _rfc3339(entry), _rfc3339(clock()))


def _remove_fixture(docker: Docker, fixture: str, label: str, containers: Sequence[str]) -> str:
    """Видаляє лише об'єкти свого fixture і перевіряє за міткою, що нічого не лишилося."""
    docker(["rm", "--force", "--volumes", *containers], 60)
    docker(["network", "rm", fixture], 60)
    for command in (["ps", "-a"], ["network", "ls"]):
        code, output = docker([*command, "--filter", "label=" + label, "-q"], 60)
        if code != 0 or output.strip():
            return "failed"
    return "removed"


def eligible(record: SmokeRecord, manifest: dict) -> bool:
    return (record.status == "passed" and record.cleanup == "removed" and record.health_status == 200
            and record.image_digest_run == manifest["image_digest"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-перевірка точного digest кандидата.")
    for option in ("--image", "--digest", "--manifest", "--out"):
        parser.add_argument(option, required=True)
    parser.add_argument("--timeout-seconds", type=int, default=SMOKE_DEADLINE_SECONDS)
    parser.add_argument("--health-timeout-seconds", type=int, default=HEALTH_DEADLINE_SECONDS)
    args = parser.parse_args()
    try:
        try:
            with open(args.manifest, encoding="utf-8") as handle:
                manifest = json.load(handle)
        except (OSError, ValueError):
            raise SmokeError("incomplete_evidence") from None
        record = run_smoke(args.image, args.digest, manifest, default_docker, time.time, time.sleep,
                           timeout_seconds=args.timeout_seconds,
                           health_timeout_seconds=args.health_timeout_seconds)
    except SmokeError as error:
        print(error.args[0], file=sys.stderr)
        return 2
    text = json.dumps(asdict(record))
    with open(args.out, "w", encoding="utf-8") as handle:
        handle.write(text)
    print(text)
    return 0 if eligible(record, manifest) else 1


if __name__ == "__main__":
    sys.exit(main())
