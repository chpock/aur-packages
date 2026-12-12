from contextlib import redirect_stdout
from http.client import HTTPConnection, HTTPMessage
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler
from urllib.response import addinfourl


DASHBOARD = Path(__file__).resolve().parents[1] / "automation/packages/magic-context-dashboard-bin"
CHECK = DASHBOARD / "check.py"


class DashboardPackageTests(unittest.TestCase):
    def archive(self, root, executable=True, desktop=True):
        archive = root / "dashboard.pkg.tar.gz"
        files = {
            "usr/bin/magic-context-dashboard": (b"ELF fixture", 0o755 if executable else 0o644),
            "usr/share/licenses/magic-context-dashboard-bin/LICENSE": (b"MIT License\n", 0o644),
        }
        if desktop:
            files["usr/share/applications/Magic Context Dashboard.desktop"] = (
                b"[Desktop Entry]\nType=Application\nExec=magic-context-dashboard\n", 0o644)
        with tarfile.open(archive, "w:gz") as stream:
            for name, (data, mode) in files.items():
                entry = tarfile.TarInfo(name)
                entry.size, entry.mode = len(data), mode
                stream.addfile(entry, io.BytesIO(data))
        return archive

    def test_packaged_executable_desktop_and_license(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive = self.archive(Path(temporary))
            result = subprocess.run([sys.executable, str(CHECK), str(archive)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_desktop_and_non_executable_binary_fail(self):
        for executable, desktop in ((False, True), (True, False)):
            with self.subTest(executable=executable, desktop=desktop), tempfile.TemporaryDirectory() as temporary:
                archive = self.archive(Path(temporary), executable, desktop)
                check = runpy.run_path(str(CHECK))["check"]
                with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                    check(archive)

    def test_invalid_desktop_target_and_license_fail(self):
        check = runpy.run_path(str(CHECK))["check"]
        for target in ("desktop", "license"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                archive = self.archive(root)
                content = root / "content"
                content.mkdir()
                with tarfile.open(archive) as stream:
                    stream.extractall(content, filter="data")
                if target == "desktop":
                    (content / "usr/share/applications/Magic Context Dashboard.desktop").write_text(
                        "[Desktop Entry]\nExec=unrelated-program\n")
                else:
                    (content / "usr/share/licenses/magic-context-dashboard-bin/LICENSE").write_text("changed license")
                with tarfile.open(archive, "w:gz") as stream:
                    stream.add(content / "usr", arcname="usr")
                with self.assertRaises(ValueError):
                    check(archive)


class DashboardReleaseTests(unittest.TestCase):
    def release(self, tag, *, prerelease=False, draft=False):
        return {"tag_name": tag, "prerelease": prerelease, "draft": draft}

    def page(self, *releases, next_page=None):
        headers = HTTPMessage()
        if next_page is not None:
            headers["Link"] = (
                f'<https://api.github.com/repositories/1/releases?page={next_page}>; rel="next", '
                '<https://api.github.com/repositories/1/releases?page=5>; rel="last"'
            )
        return addinfourl(io.BytesIO(json.dumps(releases).encode()), headers, "https://api.github.com/", 200)

    def detect(self, *pages):
        output = io.StringIO()
        with patch.dict(os.environ, {"GITHUB_TOKEN": ""}), \
                patch("urllib.request.urlopen", side_effect=pages) as request, redirect_stdout(output):
            runpy.run_path(str(DASHBOARD / "find-release.py"), run_name="__main__")
        requested_pages = [int(parse_qs(urlsplit(call.args[0].full_url).query).get("page", ["1"])[0])
                           for call in request.call_args_list]
        return output.getvalue(), requested_pages

    def test_scans_until_the_first_published_stable_dashboard_release(self):
        result = self.detect(
            self.page(*(self.release(f"v1.0.{index}") for index in range(30)), next_page=2),
            self.page(self.release("dashboard-v1.3.0", draft=True),
                      self.release("dashboard-v1.2.0", prerelease=True),
                      self.release("dashboard-v1.2.0-rc.1"), next_page=3),
            self.page(self.release("dashboard-v1.1.0"), self.release("dashboard-v1.1.1"), next_page=4),
        )
        self.assertEqual(result, ("1.1.0\n", [1, 2, 3]))

    def test_a_match_on_the_first_page_does_not_fetch_more_pages(self):
        self.assertEqual(self.detect(self.page(self.release("dashboard-v1.2.0"), next_page=2)),
                         ("1.2.0\n", [1]))

    def test_exhausting_the_release_list_reports_the_missing_dashboard(self):
        with self.assertRaisesRegex(SystemExit, r"No published stable Dashboard release"):
            self.detect(self.page(self.release("v1.0.0"), next_page=2), self.page())

    def test_http_failure_on_a_later_page_is_not_reported_as_a_missing_release(self):
        url = "https://api.github.com/repos/cortexkit/magic-context/releases?page=2"
        failure = HTTPError(url, 403, "Forbidden", HTTPMessage(), io.BytesIO(b'{"message":"API rate limit exceeded"}'))
        with self.assertRaisesRegex(SystemExit, r"page 2.*HTTP 403.*API rate limit exceeded"):
            self.detect(self.page(self.release("v1.0.0"), next_page=2), failure)

    def test_malformed_token_is_not_logged(self):
        token = "invalid-dummy-token\ninvalid"

        def check_header(request, *, timeout):
            connection = HTTPConnection("api.github.com")
            connection.putrequest("GET", "/")
            connection.putheader("Authorization", request.get_header("Authorization"))
            self.fail("The invalid Authorization value was not rejected")

        with patch.dict(os.environ, {"GITHUB_TOKEN": token}), patch("urllib.request.urlopen", side_effect=check_header):
            with self.assertRaises(SystemExit) as failure:
                runpy.run_path(str(DASHBOARD / "find-release.py"), run_name="__main__")
        self.assertIn("GITHUB_TOKEN contains invalid characters", str(failure.exception))
        self.assertNotIn("invalid-dummy-token", str(failure.exception))

    def test_redirects_do_not_forward_the_github_token(self):
        response = self.page(self.release("dashboard-v1.2.0"))

        def check_redirect(request, *, timeout):
            self.assertEqual(request.get_header("Authorization"), "Bearer dummy-token")
            redirected = HTTPRedirectHandler().redirect_request(
                request, response, 302, "Found", HTTPMessage(), "https://redirect.example.invalid/releases"
            )
            assert redirected is not None
            self.assertFalse(redirected.has_header("Authorization"))
            return response

        with patch.dict(os.environ, {"GITHUB_TOKEN": "dummy-token"}), \
                patch("urllib.request.urlopen", side_effect=check_redirect), redirect_stdout(io.StringIO()):
            runpy.run_path(str(DASHBOARD / "find-release.py"), run_name="__main__")


if __name__ == "__main__":
    unittest.main()
