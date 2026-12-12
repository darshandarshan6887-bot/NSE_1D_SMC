"""The 'keep only the newest 100 commits' step in scan.yml must trim a history that contains a merge.

The old version replayed commits with `git rebase`, which stopped on a merge conflict in shared-data/stocks.json
(workflow run of 11 Dec 2026). The step now rebuilds each commit from its saved files. This test runs the real
script from scan.yml against a throw-away repository. Skipped when git or bash is missing.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def trim_script():
    with open(os.path.join(ROOT, ".github", "workflows", "scan.yml"), encoding="utf-8") as fh:
        lines = fh.read().replace("\r\n", "\n").split("\n")
    start = next(i for i, ln in enumerate(lines) if "name: Keep only the newest" in ln)
    run = next(i for i in range(start, len(lines)) if re.match(r"\s+run: \|\s*$", lines[i]))
    indent = len(lines[run + 1]) - len(lines[run + 1].lstrip())
    body = []
    for ln in lines[run + 1:]:
        if ln.strip() and (len(ln) - len(ln.lstrip())) < indent:
            break
        body.append(ln[indent:] if ln.strip() else "")
    return "\n".join(body) + "\n"


def sh(cwd, *args, env=None, check=True):
    e = dict(os.environ, GIT_AUTHOR_NAME="bot", GIT_AUTHOR_EMAIL="bot@x", GIT_COMMITTER_NAME="bot",
             GIT_COMMITTER_EMAIL="bot@x", **(env or {}))
    res = subprocess.run(args, cwd=cwd, env=e, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise AssertionError("%s\n%s%s" % (" ".join(args), res.stdout, res.stderr))
    return res


def write_rows(path, tag):
    with open(os.path.join(path, "stocks.json"), "w") as fh:
        fh.write("".join("row%d %s\n" % (i, tag) for i in range(1, 6)))


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "git or bash is not installed")
class TrimHistory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nse_trim_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        origin = os.path.join(self.tmp, "origin.git")
        sh(self.tmp, "git", "init", "-q", "--bare", origin)
        self.work = os.path.join(self.tmp, "work")
        sh(self.tmp, "git", "clone", "-q", origin, self.work)
        sh(self.work, "git", "checkout", "-q", "-b", "main")

    def commit(self, tag, msg):
        write_rows(self.work, tag)
        sh(self.work, "git", "add", "-A")
        sh(self.work, "git", "commit", "-q", "-m", msg)

    def build(self, before, after, with_merge):
        for i in range(1, before + 1):
            self.commit("v%d" % i, "Automated scan: run %d" % i)
        if with_merge:                                   # a manual commit and a bot commit rewriting the same lines
            sh(self.work, "git", "checkout", "-q", "-b", "side")
            self.commit("SIDE", "manual change")
            sh(self.work, "git", "checkout", "-q", "main")
            self.commit("v%d" % (before + 1), "Automated scan: run %d" % (before + 1))
            sh(self.work, "git", "merge", "-q", "side", "-X", "ours", "-m", "Merge side")
        for i in range(before + 2 if with_merge else before + 1, after + 1):
            self.commit("v%d" % i, "Automated scan: run %d" % i)
        sh(self.work, "git", "push", "-q", "origin", "main")

    def run_step(self, keep):
        res = sh(self.work, "bash", "-e", "-c", trim_script(), check=False,
                 env={"KEEP": str(keep), "GITHUB_REF_NAME": "main"})
        return res

    def remote(self, *args):
        return sh(os.path.join(self.tmp, "origin.git"), "git", *args).stdout.strip()

    def test_trims_a_history_that_contains_a_merge(self):
        self.build(before=8, after=30, with_merge=True)
        self.assertEqual(sh(self.work, "git", "rev-list", "--merges", "--count", "HEAD").stdout.strip(), "1")
        old_tip_tree = sh(self.work, "git", "rev-parse", "HEAD^{tree}").stdout.strip()
        old_msgs = sh(self.work, "git", "log", "--first-parent", "--format=%s", "-24", "HEAD").stdout
        res = self.run_step(25)                           # the kept window (25) still contains the merge and both sides of it
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.remote("rev-list", "--count", "main"), "25")
        self.assertEqual(self.remote("rev-parse", "main^{tree}"), old_tip_tree)          # the files are unchanged
        self.assertEqual(self.remote("log", "--format=%s", "-24", "main") + "\n", old_msgs)  # newest messages are kept
        self.assertIn("history trimmed", self.remote("log", "--reverse", "--format=%s", "main").split("\n")[0])

    def test_nothing_to_trim_below_the_limit(self):
        self.build(before=3, after=6, with_merge=False)
        res = self.run_step(10)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("nothing to trim", res.stdout)
        self.assertEqual(self.remote("rev-list", "--count", "main"), "6")

    def test_second_run_has_nothing_left_to_trim(self):
        self.build(before=5, after=15, with_merge=False)
        self.assertEqual(self.run_step(10).returncode, 0)
        sh(self.work, "git", "fetch", "-q", "origin", "main")
        sh(self.work, "git", "checkout", "-q", "-B", "main", "origin/main")
        res = self.run_step(10)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("nothing to trim", res.stdout)


if __name__ == "__main__":
    unittest.main()
