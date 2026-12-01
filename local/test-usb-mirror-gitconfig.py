"""usb-mirror-gitconfig.py maps locked projects to a CRUXBK-shaped mirror that checkout-from-lock.py can fetch from."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
TOOL = HERE / "usb-mirror-gitconfig.py"
CHECKOUT = HERE / "checkout-from-lock.py"
CHECK = HERE / "check_local_source.py"


def git(*argv, cwd=None):
    return subprocess.run(["git", *argv], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def bare(path, commits):
    """A bare repository with one commit per entry; returns the commit IDs in order."""
    work = path.with_suffix(".work")
    git("init", "--quiet", "-b", "main", str(work))
    revisions = []
    for index, text in enumerate(commits):
        (work / "file.txt").write_text(text)
        git("add", "-A", cwd=work)
        git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "--quiet", "-m", str(index),
            cwd=work)
        revisions.append(git("rev-parse", "HEAD", cwd=work))
    git("clone", "--quiet", "--bare", str(work), str(path))
    shutil.rmtree(work)
    return revisions


class UsbMirrorGitconfig(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="crux-usb-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.forks, self.objects = self.root / "pe13-pe-forks", self.root / "project-objects"
        (self.objects / "platform").mkdir(parents=True)
        self.forks.mkdir()
        # The locked PixelExperience commit is not the mirror's tip, so it is fetched by SHA.
        self.pe_rev, _ = bare(self.forks / "packages_apps_Demo.git", ["locked\n", "later\n"])
        # googlesource objects are stored without the platform/ prefix.
        self.aosp_rev, = bare(self.objects / "build/soong.git", ["soong\n"])
        moved_old, = bare(self.objects / "external/moved.git", ["old pin\n"])
        self.lock = {"projects": [
            {"path": "packages/apps/Demo", "url": "https://github.com/PixelExperience/packages_apps_Demo",
             "revision": self.pe_rev},
            {"path": "build/soong", "url": "https://android.googlesource.com/platform/build/soong",
             "revision": self.aosp_rev},
            {"path": "external/moved", "url": "https://android.googlesource.com/platform/external/moved",
             "revision": "1" * 40},
            {"path": "device/xiaomi/crux", "url": "https://github.com/coachpo/device_xiaomi_crux",
             "revision": "2" * 40},
        ], "layout": []}
        self.assertNotEqual(moved_old, "1" * 40)
        self.manifest = self.root / "lock.json"
        self.manifest.write_text(json.dumps(self.lock))

    def config(self, manifest):
        done = subprocess.run([sys.executable, str(TOOL), "--manifest", str(manifest), "--forks", str(self.forks),
                               "--objects", str(self.objects)], capture_output=True, text=True, check=True)
        return done.stdout, json.loads(done.stderr)

    def test_mirrors_only_projects_whose_pin_it_holds(self):
        text, report = self.config(self.manifest)
        self.assertIn(f'[url "{self.forks}/packages_apps_Demo.git"]\n'
                      "\tinsteadOf = https://github.com/PixelExperience/packages_apps_Demo\n", text)
        self.assertIn(f'[url "{self.objects}/build/soong.git"]\n'
                      "\tinsteadOf = https://android.googlesource.com/platform/build/soong\n", text)
        for url in ("https://android.googlesource.com/platform/external/moved",
                    "https://github.com/coachpo/device_xiaomi_crux"):
            self.assertIn(f'[url "{url}"]\n\tinsteadOf = {url}\n', text)
        self.assertEqual(report, {"projects": 4, "from_mirror": 2, "from_remote": {
            "external/moved": "pin not in mirror", "device/xiaomi/crux": "not in mirror"}})

    def test_checkout_from_lock_fetches_the_mirrored_pins(self):
        mirrored = dict(self.lock, projects=self.lock["projects"][:2])
        manifest = self.root / "mirrored.json"
        manifest.write_text(json.dumps(mirrored))
        gitconfig = self.root / "usb-mirror.gitconfig"
        gitconfig.write_text(self.config(manifest)[0])
        tree, kernel = self.root / "home/pe13", self.root / "home/kernel"
        env = dict(os.environ, GIT_CONFIG_GLOBAL=str(gitconfig), GIT_CONFIG_NOSYSTEM="1")
        done = subprocess.run([sys.executable, str(CHECKOUT), "--manifest", str(manifest), "--tree", str(tree),
                               "--kernel", str(kernel)], env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["problems"], [])
        self.assertEqual(git("-C", str(tree / "packages/apps/Demo"), "rev-parse", "HEAD"), self.pe_rev)
        check = subprocess.run([sys.executable, str(CHECK), "--manifest", str(manifest), "--tree", str(tree)],
                               capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)


if __name__ == "__main__":
    unittest.main()
