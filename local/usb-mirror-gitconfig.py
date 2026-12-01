#!/usr/bin/env python3
"""Write the Git config that points checkout-from-lock.py at the CRUXBK USB source mirror.

    usb-mirror-gitconfig.py --forks USB/pe13-pe-forks --objects BASELINE/pe13/.repo/project-objects \
        [--manifest LOCK] > usb-mirror.gitconfig

Run it in the build VM, where the USB drive and the extracted baseline objects are
visible, and pass the result to checkout-from-lock.py as GIT_CONFIG_GLOBAL. Each locked
project gets one exact `url.<target>.insteadOf <url>` entry: the mirror repository when
it holds the locked commit, otherwise the project's own URL, so a shorter prefix never
rewrites it to another project. PixelExperience projects come from the full bare mirrors
in pe13-pe-forks/, googlesource and GitLab projects from the baseline package's shallow
object store. Projects whose pin moved after the mirror was made, and projects the
mirror never held, are fetched from their original remote. The report on stderr names
the projects that stay on their remote and why.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

MANIFEST = Path(__file__).resolve().parents[1] / "config" / "cloud-source-manifest.json"
PIXEL = "https://github.com/PixelExperience/"
GOOGLE = "https://android.googlesource.com/"
GITLAB = "https://gitlab.com/"


def candidates(url, forks, objects):
    if url.startswith(PIXEL):
        return [forks / f"{url.removeprefix(PIXEL)}.git"]
    if url.startswith(GOOGLE):
        name = url.removeprefix(GOOGLE)
        return [objects / f"{name}.git", objects / f"{name.removeprefix('platform/')}.git"]
    if url.startswith(GITLAB):
        return [objects / f"{url.removeprefix(GITLAB)}.git"]
    return []


def holds(repository, revision):
    return subprocess.run(["git", "--git-dir", str(repository), "cat-file", "-e", f"{revision}^{{commit}}"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--forks", type=Path, required=True, help="the USB drive's pe13-pe-forks/")
    parser.add_argument("--objects", type=Path, required=True,
                        help="pe13/.repo/project-objects/ extracted from the baseline package")
    args = parser.parse_args()
    for directory in (args.forks, args.objects):
        if not directory.is_dir():
            sys.exit(f"usb-mirror-gitconfig: {directory} is not a directory")

    sections, remote = [], {}
    for project in json.loads(args.manifest.read_text())["projects"]:
        url, revision = project["url"], project["revision"]
        present = [path for path in candidates(url, args.forks, args.objects) if path.is_dir()]
        target = next((path for path in present if holds(path, revision)), None)
        if target is None:
            remote[project["path"]] = "pin not in mirror" if present else "not in mirror"
        sections.append(f'[url "{target or url}"]\n\tinsteadOf = {url}\n')

    sys.stdout.write("[uploadpack]\n\tallowAnySHA1InWant = true\n" + "".join(sections))
    print(json.dumps({"projects": len(sections), "from_mirror": len(sections) - len(remote),
                      "from_remote": remote}, indent=2), file=sys.stderr)


if __name__ == "__main__":
    main()
