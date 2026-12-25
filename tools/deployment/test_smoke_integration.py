"""Реальна перевірка точного digest через Docker; запускається лише з OLYMPUS_SMOKE_IMAGE і доступним Docker."""

import os
import subprocess
import time
import unittest


def _docker_available():
    """True, коли docker info завершується успішно за обмежений час."""
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class RealCandidateDigestTests(unittest.TestCase):
    """Справжній запуск образу з OLYMPUS_SMOKE_IMAGE=<repository>@sha256:<digest>."""

    def test_real_candidate_digest_passes(self):
        """Точний digest проходить smoke-перевірку і дає eligible запис."""
        reference = os.environ.get("OLYMPUS_SMOKE_IMAGE", "")
        if not reference or not _docker_available():
            raise unittest.SkipTest("SKIP: OLYMPUS_SMOKE_IMAGE not set or Docker unavailable")
        # Імпорт тут, а не на рівні модуля: без середовища тест має пропускатися, а не падати.
        import smoke_candidate

        image, digest = reference.split("@", 1)
        manifest = {"image": image, "image_digest": digest, "source_sha": "0" * 40}
        record = smoke_candidate.run_smoke(image, digest, manifest, smoke_candidate.default_docker,
                                           time.time, time.sleep)
        self.assertTrue(smoke_candidate.eligible(record, manifest), record)


if __name__ == "__main__":
    unittest.main()
