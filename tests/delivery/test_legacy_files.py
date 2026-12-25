"""Перевірка, що застарілі файли релізу лишилися байт-у-байт незмінними."""

import hashlib
import json
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "delivery" / "legacy-files.json"
EXPECTED_PATHS = {
    ".github/workflows/ci-cd.yml",
    ".github/workflows/backend-tests.yml",
    ".github/workflows/load-report-artifact.yml",
    "tools/deployment/deploy.py",
    "tools/deployment/test_deploy.py",
    "k8s/base/deployment.yaml",
    "k8s/overlays/production/ingress.yaml",
}


class LegacyFilesTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_legacy_files_are_byte_identical(self):
        """Робоча копія і базовий коміт збігаються із записаним хешем; помилка git — це провал, не пропуск."""
        base = self.fixture["base"]
        self.assertRegex(base, r"^[0-9a-f]{40}$")
        self.assertEqual(set(self.fixture["sha256"]), EXPECTED_PATHS)
        for path, expected in sorted(self.fixture["sha256"].items()):
            with self.subTest(path=path):
                self.assertRegex(expected, r"^[0-9a-f]{64}$")
                working = (ROOT / path).read_bytes()
                self.assertEqual(hashlib.sha256(working).hexdigest(), expected)
                shown = subprocess.run(
                    ["git", "show", f"{base}:{path}"], cwd=str(ROOT), capture_output=True
                )
                self.assertEqual(shown.returncode, 0, shown.stderr.decode("utf-8", "replace"))
                self.assertEqual(hashlib.sha256(shown.stdout).hexdigest(), expected)
                self.assertEqual(working, shown.stdout)


if __name__ == "__main__":
    unittest.main()
