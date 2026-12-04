from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


class PublicReportPolicyTest(unittest.TestCase):
    def run_tool(self, directory: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROOT / "tools" / "check_public_reports.py"), str(directory)],
            text=True,
            capture_output=True,
            check=False,
        )

    def test_cluster_commands_fail(self) -> None:
        samples = [
            "Run oc get pvc etcd-backup before deleting the claim.",
            "Use `kubectl apply -f values.yaml` to reconcile.",
            "PV=$(oc get pvc etcd-backup -n etcd-backup -o jsonpath='{.spec.volumeName}')",
            "Then run openshift-install destroy cluster.",
            "<code>oc adm release info --image-for=cli</code>",
        ]
        for sample in samples:
            with self.subTest(sample=sample), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "report.md"
                path.write_text(sample + "\n", encoding="utf-8")
                result = self.run_tool(Path(directory))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_repository_prose_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.md"
            path.write_text(
                "The ocp cluster uses OpenShift configuration from oac-apps.\n"
                "See the document and repository paths for details.\n",
                encoding="utf-8",
            )
            result = self.run_tool(Path(directory))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
