"""Інструменти workflow candidate-build.yml: перевірка входів, manifest кандидата і докази для Olympus.

Лише стандартна бібліотека. Токени та інші секрети ніколи не потрапляють у вивід.
"""

import argparse
import http.client
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from datetime import datetime, timezone
from typing import Mapping, Optional

SOURCE_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
APPROVED_REF = "refs/heads/main"
# Рольова гілка Olympus; сегмент лише з `.` або `..` не підходить.
ROLE_REF_RE = re.compile(
    r"^refs/heads/olympus/(?!\.\.?(?:/|$))[A-Za-z0-9._-]+(?:/(?!\.\.?(?:/|$))[A-Za-z0-9._-]+)*$"
)
RUN_ID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
# ci_input з agent-delivery T6: <run_id>:<node_key>:<iteration>:ci:<sha>.
OPERATION_KEY_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r":[A-Za-z0-9_.-]{1,64}:[0-9]{1,6}:ci:[0-9a-f]{40}$"
)
TARGET = "constant-learning-production"
TIMESTAMP_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
SMOKE_KEYS = {"status", "fixture_id", "image_digest_run", "health_status", "cleanup", "started_at", "finished_at"}
TRX_NS = {"t": "http://microsoft.com/schemas/VisualStudio/TeamTest/2010"}
TIMEOUT_SECONDS = 30
# Помилки мережі, протоколу та некоректних значень; їхні тексти можуть містити токен.
REQUEST_ERRORS = (OSError, http.client.HTTPException, ValueError)


class CandidateError(Exception):
    """Очікувана відмова; єдиний аргумент — короткий код без секретів."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Забороняє редиректи, щоб токен не потрапив на інший хост."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


NO_REDIRECT_OPENER = urllib.request.build_opener(NoRedirect).open


def _is_ancestor_of_main(source_sha: str) -> bool:
    command = ["git", "merge-base", "--is-ancestor", source_sha, "origin/main"]
    return subprocess.run(command).returncode == 0


def _head_sha() -> str:
    result = subprocess.run(["git", "rev-parse", "HEAD"], stdout=subprocess.PIPE, universal_newlines=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def check_inputs(source_sha: str, olympus_run_id: str, ref: str, is_ancestor=None, head_of=None) -> None:
    """Приймає предка main на main або головку рольової гілки olympus/*."""
    if ref != APPROVED_REF and not ROLE_REF_RE.fullmatch(ref):
        raise CandidateError("ref_not_allowed")
    if not SOURCE_SHA_RE.fullmatch(source_sha):
        raise CandidateError("bad_sha")
    if not RUN_ID_RE.fullmatch(olympus_run_id):
        raise CandidateError("bad_run_id")
    if ref == APPROVED_REF:
        if not (is_ancestor or _is_ancestor_of_main)(source_sha):
            raise CandidateError("not_on_main")
    elif (head_of or _head_sha)() != source_sha:
        raise CandidateError("sha_not_branch_head")


def check_operation_key(key: str) -> None:
    if not OPERATION_KEY_RE.fullmatch(key):
        raise CandidateError("bad_operation_key")


def build_manifest(env: Mapping[str, str], source_sha: str, image: str, digest: str,
                   olympus_run_id: str, now: datetime) -> dict:
    if not RUN_ID_RE.fullmatch(olympus_run_id):
        raise CandidateError("bad_run_id")
    if not DIGEST_RE.fullmatch(digest):
        raise CandidateError("bad_digest")
    names = ("GITHUB_REPOSITORY", "GITHUB_WORKFLOW_REF", "GITHUB_REF",
             "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_SHA")
    if not all(env.get(name) for name in names):
        raise CandidateError("missing_env")
    repository = env["GITHUB_REPOSITORY"]
    if image != "ghcr.io/" + repository.lower():
        raise CandidateError("foreign_image")
    workflow = env["GITHUB_WORKFLOW_REF"].split("@", 1)[0]
    prefix = repository + "/"
    if workflow.startswith(prefix):
        workflow = workflow[len(prefix):]
    return {
        "schema": "olympus.candidate/v1",
        "target": TARGET,
        "source_sha": source_sha,
        "image": image,
        "image_digest": digest,
        "producer": {
            "repository": repository,
            "workflow": workflow,
            "ref": env["GITHUB_REF"],
            "run_id": env["GITHUB_RUN_ID"],
            "run_attempt": env["GITHUB_RUN_ATTEMPT"],
            "sha": env["GITHUB_SHA"],
        },
        "olympus_run_id": olympus_run_id,
        "built_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _write_json(path: str, value: dict) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(value, handle, sort_keys=True)


def write_manifest(path: str, manifest: dict) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    # Права виставляються і для вже наявного файлу, до запису вмісту.
    os.fchmod(descriptor, 0o600)
    os.close(descriptor)
    _write_json(path, manifest)


def _check_results(results) -> None:
    """Підсумок тестів надходить з job, де виконувався код кандидата: перевіряємо його форму."""
    counters = ("passed", "failed", "skipped")
    if not isinstance(results, dict) or set(results) != {"suite", *counters}:
        raise CandidateError("bad_results")
    # type, а не isinstance: bool є підкласом int.
    if results["suite"] != "dotnet-test" or not all(
            type(results[name]) is int and results[name] >= 0 for name in counters):
        raise CandidateError("bad_results")


def _check_smoke_record(record) -> None:
    """Запис smoke надходить з іншого job: перевіряємо його форму."""
    if not isinstance(record, dict) or set(record) != SMOKE_KEYS:
        raise CandidateError("bad_results")

    def matches(name, pattern):
        return isinstance(record[name], str) and pattern.fullmatch(record[name]) is not None

    if not (record["status"] in ("passed", "failed", "timeout")
            and record["cleanup"] in ("removed", "failed")
            and isinstance(record["fixture_id"], str) and record["fixture_id"]
            and matches("image_digest_run", DIGEST_RE)
            and type(record["health_status"]) is int and record["health_status"] >= 0
            and matches("started_at", TIMESTAMP_RE) and matches("finished_at", TIMESTAMP_RE)):
        raise CandidateError("bad_results")


def check_smoke(record, digest: str) -> None:
    _check_smoke_record(record)
    if not (record["status"] == "passed" and record["cleanup"] == "removed"
            and record["health_status"] == 200 and record["image_digest_run"] == digest):
        raise CandidateError("smoke_not_eligible")


def evidence_body(kind: str, manifest: dict, results: Optional[dict], olympus_run_id: str) -> dict:
    """Тіло T4; ідентичність виробника Olympus читає з OIDC-токена, а не з тіла."""
    if kind == "build":
        result = {"image": manifest["image"]}
    elif kind == "tests":
        if results is None:
            raise CandidateError("missing_results")
        _check_results(results)
        result = results
    elif kind == "smoke":
        if results is None:
            raise CandidateError("missing_results")
        _check_smoke_record(results)
        result = results
    else:
        raise CandidateError("bad_kind")
    return {
        "schema_version": 1,
        "target": manifest["target"],
        "kind": kind,
        "source_sha": manifest["source_sha"],
        "image_digest": manifest["image_digest"],
        "olympus_run_id": olympus_run_id,
        "result": result,
        "observed_at": manifest["built_at"],
    }


def post_evidence(url: str, id_token: str, body: dict, opener=None) -> int:
    if not url.startswith("https://"):
        raise CandidateError("bad_evidence_url")
    try:
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": "Bearer " + id_token, "Content-Type": "application/json"},
            method="POST",
        )
        with (opener or NO_REDIRECT_OPENER)(request, timeout=TIMEOUT_SECONDS) as response:
            status = response.status
    except REQUEST_ERRORS:
        # Без ланцюжка причин: вихідна помилка може містити заголовки.
        raise CandidateError("post_failed") from None
    if not 200 <= status < 300:
        raise CandidateError("post_failed")
    return status


def summarize_trx(path: str) -> dict:
    try:
        counters = ElementTree.parse(path).getroot().find("t:ResultSummary/t:Counters", TRX_NS)
        if counters is None:
            raise CandidateError("bad_trx")

        def total(*names):
            return sum(int(counters.get(name, "0")) for name in names)

        return {
            "suite": "dotnet-test",
            "passed": total("passed"),
            "failed": total("failed", "error", "timeout", "aborted"),
            "skipped": total("notExecuted", "inconclusive"),
        }
    except (OSError, ElementTree.ParseError, ValueError):
        raise CandidateError("bad_trx") from None


def fetch_oidc_token(env: Mapping[str, str], audience: str = "olympus", opener=None) -> str:
    url = env.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    request_token = env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not request_token:
        raise CandidateError("oidc_unavailable")
    try:
        request = urllib.request.Request(
            url + "&audience=" + urllib.parse.quote(audience),
            headers={"Authorization": "Bearer " + request_token},
        )
        with (opener or NO_REDIRECT_OPENER)(request, timeout=TIMEOUT_SECONDS) as response:
            answer = json.loads(response.read())
    except REQUEST_ERRORS:
        raise CandidateError("oidc_unavailable") from None
    token = answer.get("value") if isinstance(answer, dict) else None
    if not isinstance(token, str) or not token:
        raise CandidateError("oidc_unavailable")
    return token


def _read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _check_inputs_command(args) -> None:
    check_operation_key(args.olympus_operation_key)
    check_inputs(args.source_sha, args.olympus_run_id, args.ref)


def _summarize_trx_command(args) -> None:
    _write_json(args.out, summarize_trx(args.trx))


def _write_manifest_command(args) -> None:
    manifest = build_manifest(os.environ, args.source_sha, args.image, args.digest,
                              args.olympus_run_id, datetime.now(timezone.utc))
    write_manifest(args.out, manifest)


def _post_evidence_command(args) -> None:
    url = os.environ.get("OLYMPUS_EVIDENCE_URL")
    if not url:
        raise CandidateError("no_evidence_url")
    manifest = _read_json(args.manifest)
    results = _read_json(args.results) if args.results else None
    id_token = fetch_oidc_token(os.environ)
    body = evidence_body(args.kind, manifest, results, manifest["olympus_run_id"])
    post_evidence(url, id_token, body)


def _check_smoke_command(args) -> None:
    try:
        record = _read_json(args.results)
    except (OSError, ValueError):
        raise CandidateError("bad_results") from None
    check_smoke(record, args.digest)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Інструменти збірки кандидата.")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, handler, *options):
        sub = commands.add_parser(name)
        sub.set_defaults(handler=handler)
        for option in options:
            sub.add_argument(option, required=True)
        return sub

    command("check-inputs", _check_inputs_command,
            "--source-sha", "--olympus-run-id", "--olympus-operation-key", "--ref")
    command("summarize-trx", _summarize_trx_command, "--trx", "--out")
    command("write-manifest", _write_manifest_command,
            "--source-sha", "--image", "--digest", "--olympus-run-id", "--out")
    command("check-smoke", _check_smoke_command, "--results", "--digest")
    post = command("post-evidence", _post_evidence_command, "--manifest")
    post.add_argument("--kind", required=True, choices=("build", "tests", "smoke"))
    post.add_argument("--results")
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        args.handler(args)
    except CandidateError as error:
        print(error.args[0], file=sys.stderr)
        return 2
    except Exception as error:
        # Лише тип помилки: traceback і текст можуть розкрити секрети.
        print("unexpected_error: " + type(error).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
