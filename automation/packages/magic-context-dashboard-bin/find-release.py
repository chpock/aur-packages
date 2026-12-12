"""Find the first published stable Dashboard release in GitHub's list order."""

from http.client import HTTPException
from itertools import count
import json
import os
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen


REPOSITORY = "cortexkit/magic-context"
DASHBOARD_TAG = re.compile(r"dashboard-v([0-9]+\.[0-9]+\.[0-9]+)")
NEXT_PAGE = re.compile(r';\s*rel="next"\s*(?:,|$)')


def fetch_page(page, token):
    request = Request(f"https://api.github.com/repos/{REPOSITORY}/releases?page={page}",
                      headers={"Accept": "application/vnd.github+json"})
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    context = f"GitHub release page {page} for {REPOSITORY}"
    try:
        with urlopen(request, timeout=15) as response:
            payload = response.read()
            has_next = NEXT_PAGE.search(response.headers.get("Link", "")) is not None
    except HTTPError as error:
        with error:
            try:
                body = json.load(error)
            except (ValueError, OSError, HTTPException):
                body = None
        message = body.get("message") if isinstance(body, dict) else None
        raise ValueError(f"{context}: HTTP {error.code}: {message or error.reason}") from error
    except (OSError, HTTPException) as error:
        raise ValueError(f"{context}: {error}") from error
    except ValueError:
        raise ValueError(f"{context}: invalid HTTP request") from None
    try:
        releases = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f"{context}: invalid JSON: {error}") from error
    if not isinstance(releases, list):
        raise ValueError(f"{context}: expected a list of releases")
    return releases, has_next


def find_version():
    token = os.environ.get("GITHUB_TOKEN")
    if token and not re.fullmatch(r"[!-~]+", token):
        raise ValueError("GITHUB_TOKEN contains invalid characters")

    for page in count(1):
        releases, has_next = fetch_page(page, token)
        for release in releases:
            if (not isinstance(release, dict) or not isinstance(release.get("tag_name"), str)
                    or not isinstance(release.get("draft"), bool) or not isinstance(release.get("prerelease"), bool)):
                raise ValueError(f"GitHub release page {page} for {REPOSITORY}: invalid release metadata")
            if not (release["draft"] or release["prerelease"]):
                if match := DASHBOARD_TAG.fullmatch(release["tag_name"]):
                    return match[1]
        if not has_next:
            raise ValueError(f"No published stable Dashboard release in {REPOSITORY} after checking {page} page(s)")


if __name__ == "__main__":
    try:
        print(find_version())
    except ValueError as error:
        raise SystemExit(str(error)) from error
