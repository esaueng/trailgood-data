"""Synthetic regression cases for the read-only commit privacy check."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import commit_privacy as privacy

PUBLIC = b"Example <123+example@users.noreply.github.com>"
PRIVATE = b"Example <private@example.invalid>"


def metadata(author=PUBLIC, committer=PUBLIC, message=b"Update"):
    return (b"author " + author + b" 1 +0000\ncommitter " + committer + b" 1 +0000\n\n" + message)


class PrivacyTests(unittest.TestCase):
    def test_public_identities(self):
        self.assertIsNone(privacy.metadata_issue(metadata(
            committer=b"GitHub <noreply@github.com>",
            message=b"Co-authored-by: Claude <noreply@anthropic.com>\n"
                    b"Co-authored-by: Claude Opus 4.6 (1M context) <noreply@anthropic.com>\n"
                    b"Co-authored-by: Codex <noreply@openai.com>\n"
                    b"Signed-off-by: dependabot[bot] <support@github.com>",
        )))
        self.assertFalse(privacy.public_identity(b"Example <support@github.com>"))
        self.assertFalse(privacy.public_identity(b"Example <noreply@openai.com>"))

    def test_merge_tag(self):
        for tagger in (PUBLIC, PRIVATE):
            tag = b"\nmergetag object " + b"c" * 40 + b"\n type commit\n tag v1\n tagger " + tagger
            raw = metadata().replace(b"\n\n", tag + b" 1 +0000\n\n")
            self.assertEqual(privacy.metadata_issue(raw) is None, tagger == PUBLIC)

    def test_private_identities(self):
        for raw in (metadata(author=PRIVATE), metadata(committer=PRIVATE),
                    metadata(message=b"Update\n co-AUTHORED-by: " + PRIVATE + b"\nMore text"),
                    metadata(message=b"Signed-off-by: " + PRIVATE),
                    metadata(message=b"Co-authored-by: missing address")):
            self.assertIsNotNone(privacy.metadata_issue(raw))

    def test_common_mistakes(self):
        for value in (b"sample@" + b"gmail.com", b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----",
                      b"-----BEGIN " + b"PGP PRIVATE KEY BLOCK-----",
                      b"sk-ant-" + b"x" * 25, b"sk-proj-" + b"x" * 25,
                      b"AKIA" + b"0" * 16, b"ghp_" + b"x" * 36, b"ghp_" + b"x" * 37):
            self.assertIsNotNone(privacy.metadata_issue(metadata(message=value)))
        for path in (b".env", b"dir/.env.local", b".dev.vars", b"private.P12", b"privacy-denylist.txt"):
            self.assertTrue(privacy.PRIVATE_PATH.search(path))

    def test_history_and_redaction(self):
        # The parent contains a file which the tip renames or removes.
        tree = b"100644 blob " + b"c" * 40 + b"\t"
        tip, parent = "a" * 40, "b" * 40
        for current, previous, blob, reason in (
            (tree + b"safe\0", b"hidden/.env", b"safe", "file path"),
            (b"", b"hidden/data", b"hidden\x00sample@" + b"gmail.com", "file contents"),
        ):
            responses = {
                ("rev-parse", "--is-shallow-repository"): b"false",
                ("rev-list", tip): f"{tip}\n{parent}\n".encode(),
                ("cat-file", "commit", tip): metadata(),
                ("cat-file", "commit", parent): metadata(),
                ("ls-tree", "-rz", tip): current,
                ("ls-tree", "-rz", parent): tree + previous + b"\0",
                ("cat-file", "blob", "c" * 40): blob,
            }
            with self.subTest(reason=reason), patch.object(privacy, "git", lambda *args: responses[args]):
                output = io.StringIO()
                with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
                    self.assertEqual(privacy.main([tip]), 1)
                self.assertEqual(output.getvalue(),
                                 f"Privacy check failed at bbbbbbbbbbbb ({reason}). Details redacted.\n")

    def test_incomplete_history(self):
        with patch.object(privacy, "git", return_value=b"true"), self.assertRaises(ValueError):
            privacy.scan([])


class WorkflowTests(unittest.TestCase):
    """Runs the workflow's own fetch and check steps on a small repository made for the test."""

    SCANNER = (ROOT / "tools/commit_privacy.py").read_text()
    EMAIL = "sample@" + "gmail.com"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.origin = self.folder / "owner/repo"
        self.origin.mkdir(parents=True)
        self.git("init", "-q", "--bare", ".")
        self.base = self.commit("Start", {"tools/commit_privacy.py": self.SCANNER})

    def git(self, *args, **options):
        return subprocess.run(["git", *args], cwd=self.origin, check=True, capture_output=True, text=True,
                              **options).stdout.strip()

    def commit(self, message, files, *parents, branch="work"):
        """A commit with just these files, made from plain objects: no checkout and no hooks."""
        env = os.environ | {"GIT_INDEX_FILE": str(self.folder / "index")}
        for role in ("AUTHOR", "COMMITTER"):
            env |= {f"GIT_{role}_NAME": "example", f"GIT_{role}_EMAIL": "example@users.noreply.github.com"}
        self.git("read-tree", "--empty", env=env)
        for path, text in files.items():
            blob = self.git("hash-object", "-w", "--stdin", input=text)
            self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
        made = self.git("commit-tree", self.git("write-tree", env=env), "-m", message,
                        *(part for parent in parents for part in ("-p", parent)), env=env)
        self.git("update-ref", f"refs/heads/{branch}", made)
        return made

    def check(self, head, base="", fetched=None):
        """Whether the check passes, and all it prints. `fetched` stands in for the base in the fetch step only."""
        text = (ROOT / ".github/workflows/commit-privacy.yml").read_text()
        steps = [part.split("\n      - ")[0] for part in text.split("        run: |\n")[1:]]
        self.assertEqual(len(steps), 3)
        work = Path(tempfile.mkdtemp(dir=self.folder))
        env = os.environ | {"HEAD_SHA": head, "RUNNER_TEMP": str(self.folder), "GITHUB_REPOSITORY":
                            "owner/repo", "GITHUB_SERVER_URL": self.folder.as_uri()}
        printed = ""
        for step, known in ((steps[0], base if fetched is None else fetched), (steps[1], base)):
            done = subprocess.run(["bash", "-e", "-c", textwrap.dedent(step)], cwd=work, env=env | {"BASE": known},
                                  text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
            printed += done.stdout
            if done.returncode:
                return False, printed
        return True, printed

    def test_clean_history_passes(self):
        head = self.commit("Add a note", {"tools/commit_privacy.py": self.SCANNER, "note.txt": "hello"}, self.base)
        for base in (self.base, ""):
            passed, printed = self.check(head, base)
            self.assertTrue(passed, printed)
            self.assertIn("passed for 2 commits", printed)

    def test_nothing_private_is_printed(self):
        head = self.commit(f"Ask {self.EMAIL}", {"tools/commit_privacy.py": self.SCANNER}, self.base,
                           branch=f"for-{self.EMAIL}")
        for base in (self.base, ""):
            passed, printed = self.check(head, base)
            self.assertFalse(passed)
            self.assertEqual(printed, f"Privacy check failed at {head[:12]} (commit metadata or message). "
                                      "Details redacted.\n")

    def test_a_file_name_that_cannot_be_written_is_not_printed(self):
        files = {"tools/commit_privacy.py": self.SCANNER, "x" * 300 + self.EMAIL: ""}
        head = self.commit("Add a file", files, self.base)
        for base in (self.base, ""):
            self.assertEqual(self.check(head, base), (
                False, f"Privacy check failed at {head[:12]} (file path). Details redacted.\n"))

    def test_a_damaged_scanner_does_not_print_its_text(self):
        head = self.commit("Break the scanner", {"tools/commit_privacy.py": f"../{self.EMAIL}"}, self.base)
        self.assertEqual(self.check(head), (False, "The scanner printed something else. Details withheld.\n"))
        self.assertEqual(self.check(head, self.base), (
            False, f"Privacy check failed at {head[:12]} (file contents). Details redacted.\n"))

    def test_a_looser_scanner_still_meets_the_old_rules(self):
        head = self.commit("Loosen", {"tools/commit_privacy.py": "print('fine')", ".env": "made up"}, self.base)
        self.assertTrue(self.check(head)[0])
        self.assertFalse(self.check(head, self.base)[0])

    def test_a_missing_base_fails(self):
        head = self.commit("Loosen", {"tools/commit_privacy.py": "print('fine')"}, self.base)
        self.assertFalse(self.check(head, "1" * 40)[0])
        self.assertFalse(self.check(head, "1" * 40, fetched="")[0])

    def test_the_first_pull_request_has_no_scanner_on_its_base(self):
        base = self.commit("Before", {"note.txt": "hello"})
        head = self.commit("Add the check", {"tools/commit_privacy.py": self.SCANNER}, base)
        self.assertTrue(self.check(head, base)[0])


if __name__ == "__main__":
    unittest.main()
