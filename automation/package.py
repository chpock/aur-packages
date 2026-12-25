#!/usr/bin/env python3
"""Prepare an AUR recipe in a build directory or publish its checked files."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from typing import NamedTuple

MAINTAINER = ["-c", "user.name=Kostiantyn Kushnir", "-c", "user.email=chpock@gmail.com"]


def run(args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, check=True).stdout.strip()


def git(repo, *args):
    return run(["git", "-C", str(repo), *map(str, args)])


def check_pkgbase(name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9@._+-]*", name):
        raise ValueError(f"Invalid pkgbase: {name!r}")


def check_version(version):
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+~]*", version):
        raise ValueError(f"Unsupported pkgver: {version!r}")
    return version


def bump_version(recipe, version):
    check_version(version)
    for field, pattern, value in (("pkgver", r"[A-Za-z0-9._+~]+", version),
                                  ("pkgrel", r"[0-9]+(?:\.[0-9]+)?", "1")):
        assignments = re.findall(rf"(?m)^{field}=.*$", recipe)
        literal = rf"{field}=(?:{pattern}|'{pattern}'|\"{pattern}\")[ \t]*"
        if len(assignments) != 1 or not re.fullmatch(literal, assignments[0]):
            raise ValueError(f"{field} needs one literal assignment; provide a package-specific updater")
        recipe = recipe.replace(assignments[0], f"{field}={value}", 1)
    return recipe


def is_upgrade(current, available):
    comparison = int(run(["vercmp", check_version(available), current]))
    if comparison < 0:
        raise ValueError(f"Upstream version {available} is older than packaged version {current}")
    return comparison > 0


def checked_version(output, pkgbase):
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    failure_levels = {"error", "critical"}
    if any(event.get("level") in failure_levels for event in events):
        diagnostics = [": ".join(str(event[field]) for field in ("event", "error") if event.get(field))
                       for event in events if event.get("level") in failure_levels | {"warning"}]
        raise ValueError(f"nvchecker failed for {pkgbase}:\n" + "\n".join(filter(None, diagnostics)))
    versions = [event["version"] for event in events
                if event.get("name") == pkgbase and event.get("event") == "updated"]
    if len(versions) != 1:
        raise ValueError(f"nvchecker must return exactly one version for {pkgbase}")
    return check_version(versions[0])


def detect_version(config, pkgbase):
    content = config.read_text()
    if set(tomllib.loads(content)) != {pkgbase}:
        raise ValueError(f"{config} must contain only the [{pkgbase}] source")
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        if token := os.environ.get("GITHUB_TOKEN"):
            keyfile = directory / "keys.toml"
            keyfile.write_text("[keys]\ngithub = " + json.dumps(token) + "\n")
            keyfile.chmod(0o600)
            content += "\n[__config__]\nkeyfile = " + json.dumps(str(keyfile)) + "\n"
        runtime_config = directory / "nvchecker.toml"
        runtime_config.write_text(content)
        result = subprocess.run(["nvchecker", "-c", str(runtime_config), "--logger=json"],
                                cwd=config.parent, text=True, capture_output=True, check=True)
        return checked_version(result.stdout + "\n" + result.stderr, pkgbase)


def srcinfo_version(text, pkgbase):
    bases = re.findall(r"(?m)^\s*pkgbase = (.+)$", text)
    versions = re.findall(r"(?m)^\s*pkgver = (.+)$", text)
    if bases != [pkgbase] or len(versions) != 1:
        raise ValueError(f"Invalid .SRCINFO identity for {pkgbase}")
    return check_version(versions[0])


def package_version(text, pkgbase):
    version = srcinfo_version(text, pkgbase)
    releases = re.findall(r"(?m)^\s*pkgrel = (.+)$", text)
    epochs = re.findall(r"(?m)^\s*epoch = (.+)$", text)
    if len(releases) != 1 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", releases[0]):
        raise ValueError(f"Invalid .SRCINFO pkgrel for {pkgbase}")
    if epochs and (len(epochs) != 1 or not re.fullmatch(r"[0-9]+", epochs[0])):
        raise ValueError(f"Invalid .SRCINFO epoch for {pkgbase}")
    return f"{epochs[0] if epochs else '0'}:{version}-{releases[0]}"


def package_tip(repo, pkgbase):
    # Compare the history aurpublish actually exports, not the monorepo's HEAD.
    return git(repo, "subtree", "split", f"--prefix={pkgbase}")


def aur_tip(repo, remote):
    heads = git(repo, "ls-remote", "--heads", remote)
    if not heads:
        return "empty"
    if not any(line.endswith("\trefs/heads/master") for line in heads.splitlines()):
        raise ValueError("AUR repository has branches but no master")
    git(repo, "fetch", "--no-tags", remote, "refs/heads/master")
    return git(repo, "rev-parse", "FETCH_HEAD")


def direction(repo, pkgbase, remote):
    if remote == "empty":
        return "initial"
    local = package_tip(repo, pkgbase)
    if local == remote:
        return "synced"
    for older, newer, side in ((local, remote, "aur"), (remote, local, "github")):
        result = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", older, newer],
                                text=True, capture_output=True)
        if result.returncode == 0:
            return side
        if result.returncode != 1:
            result.check_returncode()
    changes = git(repo, "diff", "--stat", local, remote)
    raise ValueError(f"Divergent history for {pkgbase}: GitHub {local}, AUR {remote}. "
                     f"Reconcile manually.\n{changes}")


class Preparation(NamedTuple):
    action: str
    aur_head: str
    version: str | None = None


def import_recipe(repo, commit, directory):
    # Materialize only this recipe in the unprivileged job, never in the checkout.
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "archive", "--format=tar", commit], cwd=repo, stdout=archive, check=True)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as files:
            files.extractall(directory, filter="data")
    check_recipe_paths(directory)


def check_recipe_paths(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Expected a recipe directory")
    for name in ("PKGBUILD", ".SRCINFO"):
        if (directory / name).is_symlink() or not (directory / name).is_file():
            raise ValueError(f"Recipe must contain a regular {name}")
    for path in directory.rglob("*"):
        if path.name.lower() == ".git" or (path.is_symlink() and not path.resolve().is_relative_to(directory.resolve())):
            raise ValueError(f"Unsafe recipe path: {path}")


def check_release(repo, pkgbase, remote, metadata):
    candidate = package_version(metadata, pkgbase)
    if remote != "empty":
        published = package_version(git(repo, "show", f"{remote}:.SRCINFO"), pkgbase)
        if int(run(["vercmp", candidate, published])) < 0:
            raise ValueError(f"{pkgbase} {candidate} is older than AUR {published}")


def prepare(repo, pkgbase, workdir, aur_url=None, *, manual=False, check_only=False, defer_checksums=False):
    check_pkgbase(pkgbase)
    source = Path(repo).resolve() / pkgbase
    workdir = Path(workdir).resolve()
    if workdir.is_relative_to(source):
        raise ValueError("Build directory must be outside the package directory")
    workdir.mkdir(parents=True)
    directory = workdir / "recipe"
    if check_only and not manual:
        raise ValueError("Local checks require --manual")
    (workdir / "sources").mkdir()
    if manual:
        shutil.copytree(source, directory, symlinks=True)
        check_recipe_paths(directory)
        metadata = (directory / ".SRCINFO").read_text()
        package_version(metadata, pkgbase)
        if check_only:
            return Preparation("check", "unchecked")
        # A failed synchronization check must not prevent a manual build.
        try:
            remote = aur_tip(repo, aur_url or f"https://aur.archlinux.org/{pkgbase}.git")
            state = direction(repo, pkgbase, remote)
            if state == "aur":
                raise ValueError("AUR is ahead; wait for scheduled import before publishing from main")
            check_release(repo, pkgbase, remote, metadata)
        except (ValueError, subprocess.CalledProcessError) as error:
            print(f"{pkgbase}: publication blocked: {error}", file=sys.stderr)
            return Preparation("blocked", "unchecked")
        return Preparation("check" if state == "synced" else "publish", remote)

    # Reconcile already published commits before considering any newer release.
    remote = aur_tip(repo, aur_url or f"https://aur.archlinux.org/{pkgbase}.git")
    state = direction(repo, pkgbase, remote)
    if state == "aur":
        import_recipe(repo, remote, directory)
        metadata = (directory / ".SRCINFO").read_text()
        package_version(metadata, pkgbase)
        # Even --printsrcinfo sources PKGBUILD. Only validate.sh may run it
        # on an import, after the decision and recipe have been sealed.
        return Preparation("import", remote)
    if state != "synced":
        print(f"{pkgbase}: waiting for manual publication of the committed recipe")
        return Preparation("skip", remote)

    configuration = Path(repo) / "automation/packages" / pkgbase
    current = srcinfo_version((source / ".SRCINFO").read_text(), pkgbase)
    version = detect_version(configuration / "nvchecker.toml", pkgbase)
    if not is_upgrade(current, version):
        print(f"{pkgbase}: already at {current}")
        return Preparation("skip", remote)
    shutil.copytree(source, directory, symlinks=True)
    updater = configuration / "update"
    if updater.is_file():
        run([str(updater), str(directory), version])
    else:
        recipe = directory / "PKGBUILD"
        recipe.write_text(bump_version(recipe.read_text(), version))
    check_recipe_paths(directory)
    if defer_checksums:
        # Both commands below source the recipe, including on the first update
        # after an import. CI hands them to an account that cannot set outputs.
        return Preparation("publish", remote, version)
    refresh(repo, pkgbase, workdir, version)
    return Preparation("publish", remote)


def refresh(repo, pkgbase, workdir, version):
    check_pkgbase(pkgbase)
    check_version(version)
    source = Path(repo).resolve() / pkgbase
    directory = workdir / "recipe"
    check_recipe_paths(directory)
    environment = dict(os.environ, SRCDEST=str(workdir / "sources"))
    for name in ("GITHUB_TOKEN", "GITHUB_OUTPUT"):
        environment.pop(name, None)
    run(["updpkgsums"], directory, env=environment)
    metadata = run(["makepkg", "--printsrcinfo"], directory, env=environment) + "\n"
    if srcinfo_version(metadata, pkgbase) != version or not package_version(metadata, pkgbase).endswith("-1"):
        raise ValueError(f"Updated PKGBUILD must produce {version}-1")
    check_recipe_paths(directory)
    (directory / ".SRCINFO").write_text(metadata)
    # A custom updater can change helpers as well as PKGBUILD. Fail here if
    # any updated file cannot be read, before handing off to the build.
    comparison = subprocess.run(["diff", "-qr", "--no-dereference", str(source), str(directory)],
                                text=True, capture_output=True)
    if comparison.returncode != 1:
        comparison.check_returncode()
        raise ValueError("Updated recipe did not change")


def checked_main(repo, base, branch, pkgbase):
    git(repo, "fetch", "origin", f"refs/heads/{branch}")
    relevant = [pkgbase, "automation/package.py", "automation/validate.sh", "automation/aur_known_hosts",
                f"automation/packages/{pkgbase}", ".github/workflows/_update-aur-package.yml",
                f".github/workflows/{pkgbase}.yml"]
    target = git(repo, "rev-parse", "FETCH_HEAD")
    # A change followed by a revert can leave identical files but a different
    # package history. Unrelated packages are free to advance meanwhile.
    if (git(repo, "merge-base", base, target) != base
            or git(repo, "log", "-1", "--format=%H", f"{base}..{target}", "--", *relevant)):
        raise ValueError("Package or its automation changed after preparation; rerun validation")
    return target


def confirm_aur(repo, url, expected):
    remote = aur_tip(repo, url)
    if remote != expected:
        raise ValueError(f"AUR changed after preparation ({expected} -> {remote}); rerun validation")
    return remote


def publish(repo, pkgbase, archive, branch, aur_root=None, *, expected_aur, manual=False):
    check_pkgbase(pkgbase)
    if git(repo, "status", "--porcelain"):
        raise ValueError("Publication requires a clean checkout")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "check-ref-format", f"refs/heads/{branch}")
    target = checked_main(repo, base, branch, pkgbase)
    git(repo, "checkout", "--detach", target)
    git(repo, "config", "core.hooksPath", "/dev/null")
    root = aur_root or "ssh://aur@aur.archlinux.org"
    url = f"{root}/{pkgbase}.git"
    remote = confirm_aur(repo, url, expected_aur)
    state = direction(repo, pkgbase, remote)
    if manual and state not in ("initial", "github"):
        raise ValueError("Manual publication requires a pending recipe on main; synchronize AUR first")
    with tempfile.TemporaryDirectory() as temporary:
        with tarfile.open(archive) as files:
            files.extractall(temporary, filter="data")
        directory = Path(temporary) / "recipe"
        check_recipe_paths(directory)
        srcinfo_version((directory / ".SRCINFO").read_text(), pkgbase)
        shutil.rmtree(Path(repo) / pkgbase)
        shutil.copytree(directory, Path(repo) / pkgbase, symlinks=True)
    git(repo, "add", "--force", "--all", "--", pkgbase)
    metadata = git(repo, "show", f":{pkgbase}/.SRCINFO")
    tree = git(repo, "rev-parse", f"{git(repo, 'write-tree')}:{pkgbase}")
    if state == "aur" and not manual:
        if tree != git(repo, "rev-parse", f"{remote}^{{tree}}"):
            raise ValueError("Checked recipe does not match the AUR commit")
        git(repo, "restore", "--staged", "--worktree", "--", pkgbase)
        # Rejoin first so the merge has a common ancestor even for a package
        # created in this repository rather than imported from AUR.
        git(repo, *MAINTAINER, "subtree", "split", f"--prefix={pkgbase}", "--rejoin")
        git(repo, *MAINTAINER, "subtree", "merge", f"--prefix={pkgbase}", remote)
        if git(repo, "diff", "--name-only", target, "HEAD", "--", ".", f":(exclude){pkgbase}"):
            raise ValueError("AUR import changed files outside the package")
        if package_tip(repo, pkgbase) != remote or git(repo, "rev-parse", f"HEAD:{pkgbase}") != tree:
            raise ValueError("Imported history or recipe does not match AUR")
        expected_tip = remote
    else:
        check_release(repo, pkgbase, remote, metadata)
        if manual:
            if tree != git(repo, "rev-parse", f"HEAD:{pkgbase}"):
                raise ValueError("Manual publication requires a pending, unchanged recipe from main")
        else:
            current = srcinfo_version(git(repo, "show", f"HEAD:{pkgbase}/.SRCINFO"), pkgbase)
            if (state != "synced" or not package_version(metadata, pkgbase).endswith("-1")
                    or not is_upgrade(current, srcinfo_version(metadata, pkgbase))):
                raise ValueError("Scheduled publication requires a new release and synchronized history")
            git(repo, *MAINTAINER, "commit", "-m", f"chore({pkgbase}): update package")
        # aurpublish exports Git history without executing PKGBUILD or installing hooks.
        expected_tip = package_tip(repo, pkgbase)
        # Subtree operations can take time. Check both peers again just before
        # writing; normal fast-forward pushes still guard each individual ref.
        confirm_aur(repo, url, remote)
        latest = checked_main(repo, target, branch, pkgbase)
        if not manual and latest != target:
            # Even an unrelated commit would make our generated commit a
            # non-fast-forward push. Don't start a known partial publication.
            raise ValueError(f"{branch} advanced during export; rerun before writing to AUR")
        try:
            run(["aurpublish", "--url", root, pkgbase], repo)
        except subprocess.CalledProcessError:
            # A lost reply is not proof that AUR rejected the commit.
            if aur_tip(repo, url) != expected_tip:
                raise
            print(f"AUR accepted {expected_tip} despite the failed response; not retrying")
    if git(repo, "rev-parse", "HEAD") != target:
        # A maintainer may have advanced AUR during either the merge or the
        # export. Never report a stale synchronization as successful.
        confirm_aur(repo, url, expected_tip)
        try:
            git(repo, "push", "origin", f"HEAD:refs/heads/{branch}")
        except subprocess.CalledProcessError:
            print(f"GitHub push failed for {pkgbase}. The next scheduled run will import AUR "
                  "unless the histories diverged; reconcile independent changes manually.", file=sys.stderr)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preparation = commands.add_parser("prepare")
    preparation.add_argument("--workdir", type=Path, required=True)
    preparation.add_argument("--check-only", action="store_true", help="Check the manual recipe without contacting AUR")
    preparation.add_argument("--defer-checksums", action="store_true", help="Leave recipe evaluation to refresh in CI")
    refresh_command = commands.add_parser("refresh")
    refresh_command.add_argument("pkgbase")
    refresh_command.add_argument("version")
    refresh_command.add_argument("--workdir", type=Path, required=True)
    publication = commands.add_parser("publish")
    publication.add_argument("--archive", type=Path, required=True)
    publication.add_argument("--branch", default="main")
    publication.add_argument("--expected-aur", required=True)
    for command in (preparation, publication):
        command.add_argument("--manual", action="store_true", help="Build the committed recipe without upstream lookup")
        command.add_argument("pkgbase")
        command.add_argument("--aur-url")
    args = parser.parse_args()
    if args.command == "prepare":
        result = prepare(Path.cwd(), args.pkgbase, args.workdir, args.aur_url,
                         manual=args.manual, check_only=args.check_only, defer_checksums=args.defer_checksums)
        outputs = f"action={result.action}\naur_head={result.aur_head}\n"
        if result.version:
            outputs += f"version={result.version}\n"
        print(outputs, end="")
        if target := os.environ.get("GITHUB_OUTPUT"):
            with open(target, "a") as stream:
                stream.write(outputs)
    elif args.command == "refresh":
        refresh(Path.cwd(), args.pkgbase, args.workdir.resolve(), args.version)
    else:
        publish(Path.cwd(), args.pkgbase, args.archive, args.branch, args.aur_url,
                expected_aur=args.expected_aur, manual=args.manual)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"Command failed: {error.cmd}\n{error.stdout or ''}\n{error.stderr or ''}") from error
    except (ValueError, OSError, tarfile.TarError) as error:
        raise SystemExit(str(error)) from error
