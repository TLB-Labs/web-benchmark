"""Release asset transport for local publication and explicitly enabled GitHub uploads."""

from abc import ABC, abstractmethod
from collections import defaultdict
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import json
from urllib.request import HTTPRedirectHandler, build_opener

from wb.results.format import check_file, index_unique, require


class ReleaseTarget(ABC):
    @abstractmethod
    def locator(self, tag, name):
        """Return the public immutable locator."""

    @abstractmethod
    def publish(self, directory, descriptors, commit):
        """Stage the exact asset set, verify uploaded bytes, and seal it."""


class LocalRelease(ReleaseTarget):
    def __init__(self, root):
        self.root = root

    def locator(self, tag, name):
        return f"assets/{tag}/{name}"

    def publish(self, directory, descriptors, commit):
        self.root.mkdir(parents=True, exist_ok=True)
        for tag, assets in release_groups(descriptors).items():
            target = self.root / tag
            if not target.exists():
                with TemporaryDirectory(dir=self.root, prefix=".draft-") as temporary:
                    draft = Path(temporary) / tag
                    draft.mkdir()
                    for asset in assets:
                        name = asset["name"]
                        copyfile(directory / name, draft / name)
                        check_file(draft / name, asset)
                    draft.rename(target)
            require(not target.is_symlink() and target.is_dir()
                    and {file.name for file in target.iterdir()} == {asset["name"] for asset in assets},
                    "local release contains a different asset set")
            for asset in assets:
                check_file(target / asset["name"], asset)


def release_groups(descriptors):
    releases = defaultdict(list)
    for asset in descriptors:
        releases[asset["release"]].append(asset)
    return releases


class GitHubRelease(ReleaseTarget):
    def __init__(self, repository):
        self.repository = repository

    def locator(self, tag, name):
        return f"https://github.com/{self.repository}/releases/download/{tag}/{name}"

    def gh(self, *args):
        response = run(("gh", *args), capture_output=True, check=False)
        require(response.returncode == 0, f"GitHub release operation failed ({args[0]} {args[1]})")
        return response.stdout

    def view(self, tag):
        return json.loads(self.gh("release", "view", tag, "--repo", self.repository,
                                  "--json", "isDraft,isImmutable,assets,targetCommitish"))

    def verify_assets(self, directory, tag, descriptors, *, allowed_missing=False):
        release = self.view(tag)
        existing = index_unique(release["assets"], lambda row: row["name"])
        expected = index_unique(descriptors, lambda row: row["name"])
        require(existing.keys() <= expected.keys() and (allowed_missing or existing.keys() == expected.keys()),
                "GitHub release contains a different asset set")
        with TemporaryDirectory(dir=directory.parent, prefix=".verify-release-") as temporary:
            scratch = Path(temporary)
            for name in existing:
                path = scratch / name
                self.gh("release", "download", tag, "--repo", self.repository, "--pattern", name, "--output", str(path))
                check_file(path, expected[name])
                path.unlink()
        return release, expected.keys() - existing.keys()

    def publish(self, directory, descriptors, commit):
        enabled = json.loads(self.gh("api", f"repos/{self.repository}/immutable-releases",
                                     "-H", "X-GitHub-Api-Version: 2026-03-10"))
        require(enabled.get("enabled") is True, "enable immutable releases before publication")
        groups = release_groups(descriptors)
        # Operators provision the tags and drafts. Validate every target before
        # the first upload so a misspelled or absent companion cannot go unnoticed.
        for tag in groups:
            release = self.view(tag)
            require(release["isDraft"] or release["isImmutable"], "release must be a draft or immutable")
            ref = self.gh("api", f"repos/{self.repository}/commits/{tag}", "--jq", ".sha").decode().strip()
            require(ref == commit, "release tag does not point to the publication's analysis commit")
        for tag, assets in groups.items():
            release, missing = self.verify_assets(directory, tag, assets, allowed_missing=True)
            if release["isDraft"]:
                for name in sorted(missing):
                    self.gh("release", "upload", tag, str(directory / name), "--repo", self.repository)
                self.verify_assets(directory, tag, assets)
                self.gh("release", "edit", tag, "--draft=false", "--latest=false", "--repo", self.repository)
            public, _ = self.verify_assets(directory, tag, assets)
            require(public["isImmutable"] and not public["isDraft"], "GitHub did not make the release immutable")


class HttpsRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require(newurl.startswith("https://"), "release download redirected outside HTTPS")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(asset, path):
    with build_opener(HttpsRedirect()).open(asset["locator"], timeout=60) as response, path.open("xb") as target:
        remaining = asset["bytes"]
        while remaining and (data := response.read(min(1024 * 1024, remaining))):
            target.write(data)
            remaining -= len(data)
        require(remaining == 0 and not response.read(1), "release download byte count differs from manifest")
    check_file(path, asset)
