"""Check the history of HEAD (or specified commit IDs) without printing matches."""

import re
import subprocess
import sys

NOREPLY = re.compile(rb"(?:\d+\+)?[a-z0-9-]+(?:\[bot\])?@users\.noreply\.github\.com", re.IGNORECASE)
PUBLIC_BOTS = {
    b"noreply@github.com": rb"github",
    b"support@github.com": rb"dependabot\[bot\]",
    b"noreply@openai.com": rb"codex",
    b"noreply@anthropic.com": rb"claude(?: code| (?:opus|sonnet|haiku|fable) \d+(?:\.\d+)*(?: \(1M context\))?)?",
}
TRAILER = re.compile(rb"[ \t]*(?:co-authored-by|signed-off-by)[ \t]*:(.*)", re.IGNORECASE)
PRIVATE_PATH = re.compile(
    rb"(?:^|/)(?:\.local-signing(?:/|$)|[^/]+\.(?:jks|keystore|p12|pfx)$"
    rb"|privacy-denylist\.txt$|\.env(?:\.|$)|\.dev\.vars(?:\.|$)|id_(?:rsa|ed25519)$)", re.IGNORECASE
)
PRIVATE_CONTENT = re.compile(
    rb"@(?:gmail|googlemail|hotmail|outlook|yahoo|icloud|protonmail|proton|aol)\.(?:com|me)\b"
    rb"|-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"
    rb"|-----BEGIN (?:PGP PRIVATE KEY BLOCK)-----"
    rb"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\b(?:gh[pousr]_[a-z0-9]{36,}|github_pat_[a-z0-9_]{82,})"
    rb"|\bsk-(?:ant|proj)-[a-z0-9_-]{20,}",
    re.IGNORECASE,
)


def git(*args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], stderr=subprocess.DEVNULL)


def public_identity(identity):
    match = re.fullmatch(rb"([^<>@\x00-\x1f]+)<([^<>\s]+)>", identity.strip())
    if not match:
        return False
    name, email = match.groups()
    bot = PUBLIC_BOTS.get(email.lower())
    return bool(NOREPLY.fullmatch(email) or (bot and re.fullmatch(bot, name.strip(), re.IGNORECASE)))


def metadata_issue(raw):
    headers, message = raw.split(b"\n\n", 1)
    # Signed tag merges can carry a tagger in the indented mergetag header.
    for role in (b"author", b"committer", b" tagger"):
        fields = [line for line in headers.split(b"\n") if line.startswith(role + b" ")]
        if role != b" tagger" and len(fields) != 1:
            return "commit identity"
        for field in fields:
            identity = field.removeprefix(role + b" ").rsplit(b" ", 2)[0]
            if not public_identity(identity):
                return "commit identity"
    for line in message.splitlines():
        trailer = TRAILER.fullmatch(line)
        if trailer and not public_identity(trailer[1]):
            return "identity trailer"
    if PRIVATE_CONTENT.search(raw):
        return "commit metadata or message"
    return None


def scan(heads):
    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("Incomplete history")
    if any(not re.fullmatch(r"[0-9a-f]{40}", head) for head in heads):
        raise ValueError("Expected commit IDs")
    commits = git("rev-list", *(heads or ["HEAD"])).decode("ascii").splitlines()
    seen = set()
    for commit in commits:
        issue = metadata_issue(git("cat-file", "commit", commit))
        if issue:
            return commit, issue
        # Check every path in each snapshot, even when a rename reuses a blob.
        for entry in git("ls-tree", "-rz", commit).split(b"\0"):
            if not entry:
                continue
            info, path = entry.split(b"\t", 1)
            if PRIVATE_PATH.search(path) or PRIVATE_CONTENT.search(path):
                return commit, "file path"
            _, kind, oid = info.split()
            if kind == b"blob" and oid not in seen:
                if PRIVATE_CONTENT.search(git("cat-file", "blob", oid.decode("ascii"))):
                    return commit, "file contents"
                seen.add(oid)
    print(f"Commit privacy passed for {len(commits)} commits and {len(seen)} distinct blobs.")
    return None


def main(heads):
    try:
        result = scan(heads)
    except (OSError, subprocess.CalledProcessError, ValueError):
        print("Could not inspect complete Git history. Details redacted.", file=sys.stderr)
        return 1
    if result:
        commit, issue = result
        print(f"Privacy check failed at {commit[:12]} ({issue}). Details redacted.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
