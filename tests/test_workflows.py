from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class WorkflowSafetyTests(unittest.TestCase):
    def test_pushes_run_only_ci_and_dispatch_is_opt_in_for_all_packages(self):
        workflows = ROOT / ".github/workflows"
        self.assertRegex((workflows / "ci.yml").read_text(), r"(?m)^  push:\s+branches: \[main\]")
        for folder in (ROOT / "automation/packages").iterdir():
            if not (folder / "nvchecker.toml").is_file():
                continue
            with self.subTest(pkgbase=folder.name):
                workflow = (workflows / f"{folder.name}.yml").read_text()
                self.assertNotRegex(workflow, r"(?m)^  push:")
                self.assertRegex(workflow, r"(?s)workflow_dispatch:.*?publish:.*?default: false")
                self.assertIn("manual: ${{ github.event_name == 'workflow_dispatch' }}", workflow)
                self.assertIn("publish: ${{ github.event_name == 'schedule' || inputs.publish }}", workflow)

    def test_automation_does_not_request_host_privileges_or_nested_systemd(self):
        files = list((ROOT / ".github/workflows").glob("*.yml"))
        files += list((ROOT / "automation").glob("*.sh"))
        for path in files:
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertNotRegex(path.read_text(),
                                    r"--privileged|--cap-add|--device(?:=|\s)|--pid[= ]host|"
                                    r"systemd-machine-id-setup|/systemd/systemd|extra-x86_64-build|arch-nspawn")


if __name__ == "__main__":
    unittest.main()
