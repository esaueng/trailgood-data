"""Synthetic regression cases for the read-only commit privacy check."""

import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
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


if __name__ == "__main__":
    unittest.main()
