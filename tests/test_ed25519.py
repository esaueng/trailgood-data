import base64
import subprocess

import pytest

from trailgood import ed25519

# Private key, public key, message and signature of the first three examples in RFC 8032, section 7.1.
RFC = [
    (
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
    (
        "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
        "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "af82",
        "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
    ),
]


@pytest.mark.parametrize("example", RFC)
def test_the_examples_of_the_standard(example):
    seed, public, message, signature = map(bytes.fromhex, example)
    assert ed25519.public_key(seed) == public and ed25519.sign(seed, message) == signature
    assert ed25519.verify(public, message, signature)


def test_anything_changed_is_refused():
    seed, message = bytes(range(32)), b"an index"
    public, signature = ed25519.public_key(seed), ed25519.sign(seed, message)
    assert not ed25519.verify(public, message + b" ", signature)
    assert not ed25519.verify(ed25519.public_key(bytes(32)), message, signature)
    for i in (0, 31, 32, 63):
        assert not ed25519.verify(public, message, signature[:i] + bytes([signature[i] ^ 1]) + signature[i + 1 :])
    # The same signature written with a larger number, which the standard forbids.
    more = int.from_bytes(signature[32:], "little") + ed25519.ORDER
    assert not ed25519.verify(public, message, signature[:32] + more.to_bytes(32, "little"))
    assert not ed25519.verify(public[:31], message, signature) and not ed25519.verify(public, message, b"")


def test_openssl_agrees(tmp_path):
    seed, message = bytes(range(1, 33)), b"a longer message " * 5000
    # The fixed bytes before a private and a public key in the form that OpenSSL reads.
    key = base64.encodebytes(bytes.fromhex("302e020100300506032b657004220420") + seed).decode()
    public = base64.encodebytes(bytes.fromhex("302a300506032b6570032100") + ed25519.public_key(seed)).decode()
    kind = "PRIVATE" + " KEY"
    (tmp_path / "key").write_text(f"-----BEGIN {kind}-----\n{key}-----END {kind}-----\n")
    (tmp_path / "public").write_text(f"-----BEGIN PUBLIC KEY-----\n{public}-----END PUBLIC KEY-----\n")
    (tmp_path / "message").write_bytes(message)

    def openssl(*command):
        return subprocess.run(["openssl", *command], cwd=tmp_path, capture_output=True, check=False)

    if openssl("pkey", "-in", "key", "-noout").returncode:
        pytest.skip("this openssl does not know Ed25519")
    assert openssl("pkeyutl", "-sign", "-inkey", "key", "-rawin", "-in", "message", "-out", "theirs").returncode == 0
    assert (tmp_path / "theirs").read_bytes() == ed25519.sign(seed, message)
    (tmp_path / "ours").write_bytes(ed25519.sign(seed, message))
    assert openssl("pkeyutl", "-verify", "-pubin", "-inkey", "public", "-rawin", "-in", "message", "-sigfile", "ours").returncode == 0
