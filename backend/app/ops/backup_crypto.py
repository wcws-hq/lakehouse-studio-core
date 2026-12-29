# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Passphrase encryption of backup archives (format `LHBK1`), streamed in 1 MiB chunks, and a standalone decrypt entry point.

    python -m app.ops.backup_crypto decrypt <encrypted file> <output .tar.gz>

File layout (all integers big endian):

    magic        5 bytes   b"LHBK1"
    log2(n)      1 byte    scrypt cost, 2**log2(n)
    r            1 byte    scrypt block size
    p            1 byte    scrypt parallelism
    salt         16 bytes
    nonce prefix 8 bytes   random per file
    chunk bits   1 byte    plaintext chunk size is 2**bits (20 = 1 MiB)
    chunks       each AES-256-GCM(key, nonce prefix + 4-byte chunk counter, plaintext chunk), 16 byte tag appended

The key is scrypt(passphrase, salt) with 32 bytes of output. The associated data of every chunk is the header plus one byte that is 1 for
the last chunk and 0 for all others, so a file that was cut, reordered, extended or edited fails to decrypt. A wrong passphrase fails at
the first chunk. The passphrase is never stored anywhere; only the `encrypted` flag is recorded in the manifest.
"""
import getpass
import hashlib
import io
import os
import struct
import sys
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"LHBK1"
HEADER_FORMAT = ">5sBBB16s8sB"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)
LOG_N, R, P, CHUNK_BITS = 15, 8, 1, 20
MAX_LOG_N = 18  # a header read from an untrusted file must not ask for an unbounded amount of memory
MIN_LOG_N = 14
TAG = 16
ENV_PASSPHRASE = "LAKEHOUSE_BACKUP_PASSPHRASE"


class CryptoError(Exception):
    """The archive cannot be read; the message is meant for the user."""


def is_encrypted(path: str | os.PathLike[str]) -> bool:
    with open(path, "rb") as f:
        return f.read(len(MAGIC)) == MAGIC


def _key(passphrase: str, salt: bytes, log_n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=2 ** log_n, r=r, p=p).derive(passphrase.encode())


def _nonce(prefix: bytes, counter: int) -> bytes:
    return prefix + struct.pack(">I", counter)


class EncryptWriter:
    """Write-only file object: plaintext in, a `LHBK1` stream out to `sink`. `close()` writes the final chunk and does not close `sink`."""

    def __init__(self, sink: BinaryIO, passphrase: str) -> None:
        salt, self._prefix = os.urandom(16), os.urandom(8)
        self._header = struct.pack(HEADER_FORMAT, MAGIC, LOG_N, R, P, salt, self._prefix, CHUNK_BITS)
        self._aead = AESGCM(_key(passphrase, salt, LOG_N, R, P))
        self._sink = sink
        self._sink.write(self._header)
        self._buf = bytearray()
        self._counter = 0
        self._size = 1 << CHUNK_BITS
        self.closed = False

    def writable(self) -> bool:
        return True

    def _emit(self, data: bytes, final: bool) -> None:
        if self._counter >= 2 ** 32:
            raise CryptoError("the archive is too large for this format")
        self._sink.write(self._aead.encrypt(_nonce(self._prefix, self._counter), data, self._header + (b"\x01" if final else b"\x00")))
        self._counter += 1

    def write(self, data: bytes) -> int:
        self._buf += data
        while len(self._buf) > self._size:  # strictly more than a chunk: the last chunk is always written by close()
            self._emit(bytes(self._buf[:self._size]), False)
            del self._buf[:self._size]
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._emit(bytes(self._buf), True)
            self._buf.clear()


class DecryptReader(io.RawIOBase):
    """Read-only file object over an `LHBK1` stream: plaintext out. Raises `CryptoError` for a wrong passphrase or a damaged, cut or edited file."""

    def __init__(self, source: BinaryIO, passphrase: str) -> None:
        super().__init__()
        header = source.read(HEADER_SIZE)
        if len(header) < HEADER_SIZE or not header.startswith(MAGIC):
            raise CryptoError("This file is not an encrypted Lakehouse Studio backup.")
        _magic, log_n, r, p, salt, self._prefix, bits = struct.unpack(HEADER_FORMAT, header)
        if not MIN_LOG_N <= log_n <= MAX_LOG_N or r != R or p != P or bits != CHUNK_BITS:
            raise CryptoError("The backup header is damaged or uses settings this version does not support.")
        self._header = header
        self._aead = AESGCM(_key(passphrase, salt, log_n, r, p))
        self._source = source
        self._enc_size = (1 << bits) + TAG
        self._counter = 0
        self._pending = source.read(self._enc_size)
        self._plain = b""
        self._pos = 0
        self._done = False

    def readable(self) -> bool:
        return True

    def _next_chunk(self) -> None:
        if not self._pending:
            raise CryptoError("The archive is truncated: it ends before its last block.")
        following = self._source.read(self._enc_size)
        final = not following
        try:
            self._plain = self._aead.decrypt(_nonce(self._prefix, self._counter), self._pending, self._header + (b"\x01" if final else b"\x00"))
        except InvalidTag:
            if self._counter == 0:
                raise CryptoError("The passphrase is wrong, or the archive is damaged.") from None
            raise CryptoError(f"The archive is damaged, cut short or was changed (block {self._counter + 1}).") from None
        self._pos, self._counter, self._pending, self._done = 0, self._counter + 1, following, final

    def readinto(self, b: bytearray | memoryview) -> int:  # type: ignore[override]
        while self._pos >= len(self._plain):
            if self._done:
                return 0
            self._next_chunk()
        n = min(len(b), len(self._plain) - self._pos)
        b[:n] = self._plain[self._pos:self._pos + n]
        self._pos += n
        return n


class HashingWriter:
    """Pass-through writer that counts bytes and computes the SHA-256 of everything written (the archive as it is stored)."""

    def __init__(self, sink: BinaryIO) -> None:
        self._sink = sink
        self.digest = hashlib.sha256()
        self.size = 0

    def write(self, data: bytes) -> int:
        self.digest.update(data)
        self.size += len(data)
        return self._sink.write(data)

    def flush(self) -> None:
        self._sink.flush()


def sha256_file(path: str | os.PathLike[str]) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _decrypt_cli(src: str, dst: str) -> None:
    passphrase = os.environ.get(ENV_PASSPHRASE) or getpass.getpass("Passphrase: ")
    try:
        with open(src, "rb") as fin, open(dst, "wb") as fout:
            reader = io.BufferedReader(DecryptReader(fin, passphrase), 1 << 20)
            while block := reader.read(1 << 20):
                fout.write(block)
    except CryptoError as e:
        os.unlink(dst)
        sys.exit(f"error: {e}")
    print(f"wrote {dst}; list it with: tar tzf {dst}")


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "decrypt":
        sys.exit(f"usage: python -m app.ops.backup_crypto decrypt <encrypted file> <output .tar.gz>   (passphrase from ${ENV_PASSPHRASE} or a prompt)")
    _decrypt_cli(sys.argv[2], sys.argv[3])
