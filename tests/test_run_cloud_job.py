import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "run_cloud_job_production.sh"

# Logs its arguments. Like the real one, `jobs execute` returns the result of
# the run (FAKE_RUN_RC) only with --wait; without it, it always succeeds.
FAKE_GCLOUD = """#!/bin/bash
echo "$*" >> "$GCLOUD_LOG"
if [[ "$*" == "run jobs execute"*"--wait"* ]]; then
    exit "$FAKE_RUN_RC"
fi
"""


@unittest.skipIf(os.name == "nt", "needs /bin/bash")
class TestRunCloudJobProduction(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        # Run a copy, so that the real gcp_config.sh is not loaded.
        self.script = self.folder / SCRIPT.name
        shutil.copy(SCRIPT, self.script)
        self.log = self.folder / "gcloud.log"
        self.log.touch()
        self.bin = self.folder / "bin"
        self.bin.mkdir()
        gcloud = self.bin / "gcloud"
        gcloud.write_text(FAKE_GCLOUD)
        gcloud.chmod(0o755)

    def run_script(
        self, run_rc: int = 0, ci: bool = True, answer: str = ""
    ) -> tuple[subprocess.CompletedProcess, list[str]]:
        """Run the script with the fake gcloud.

        Args:
            run_rc: Exit code of the Cloud Run run.
            ci: Set CI=1, as in Jenkins.
            answer: Text sent to the confirmation prompt.

        Returns:
            The finished process and the `gcloud run jobs execute` calls.
        """
        path = os.pathsep.join([str(self.bin), "/usr/bin", "/bin"])
        # Never run the script if it would find the real gcloud.
        self.assertEqual(shutil.which("gcloud", path=path), str(self.bin / "gcloud"))
        env = {
            "PATH": path,
            "GCLOUD_LOG": str(self.log),
            "FAKE_RUN_RC": str(run_rc),
            "PROJECT_ID": "fake-project",
            "REGION": "fake-region",
        }
        if ci:
            env["CI"] = "1"
        result = subprocess.run(
            ["/bin/bash", str(self.script)],
            env=env,
            input=answer,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
        calls = self.log.read_text().splitlines()
        return result, [c for c in calls if c.startswith("run jobs execute")]

    def test_waits(self):
        result, executions = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(executions), 1)
        self.assertIn("nba-training-prod", executions[0])
        self.assertIn("--wait", executions[0].split())
        self.assertIn("COMPLETE", result.stdout)
        self.assertNotIn("Job execution started", result.stdout)

    def test_failed_run(self):
        result, executions = self.run_script(run_rc=1)
        self.assertEqual(len(executions), 1)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("COMPLETE", result.stdout)

    def test_confirmation(self):
        result, executions = self.run_script(ci=False, answer="no\n")
        self.assertIn("Execution cancelled", result.stdout)
        self.assertEqual(executions, [])
        _, executions = self.run_script(ci=False, answer="yes\n")
        self.assertEqual(len(executions), 1)


if __name__ == "__main__":
    unittest.main()
