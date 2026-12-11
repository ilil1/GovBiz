"""Bounded authenticated streaming; only ciphertext is ever staged on disk."""

import hashlib
import hmac
import os
import re
import selectors
import signal
import stat
import subprocess
import tempfile
import threading
from pathlib import Path

MAGIC = b"GOVBIZ-COMPOSE-MAINTENANCE-STREAM-1\n"
LABEL = b"govbiz-compose-maintenance-stream-authentication-v1"
CHUNK = 64 * 1024
MAX_PLAIN = 512 * 1024 * 1024
TIMEOUT = 180


class StreamError(ValueError):
    """A safe diagnostic that omits private process output and payload contents."""


def _key(value):
    if not isinstance(value, bytes) or not re.fullmatch(rb"[a-f0-9]{64}\n?", value):
        raise StreamError("Invalid snapshot key")
    return value.rstrip(b"\n")


def _limit(value):
    if type(value) is not int or not 0 <= value <= MAX_PLAIN:
        raise StreamError("Invalid snapshot size limit")
    return value


def _openssl(key, decrypt=False, stdin=subprocess.PIPE):
    executable = "openssl"
    if os.name == "nt":
        executable = str(
            Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/usr/bin/openssl.exe"
        )
    args = [
        executable,
        "enc",
        "-aes-256-cbc",
        "-pbkdf2",
        "-iter",
        "210000",
        "-md",
        "sha256",
    ]
    if decrypt:
        args.append("-d")
    env = os.environ.copy()
    pass_fds = ()
    reader = None
    if os.name == "nt":
        env["GOVBIZ_SNAPSHOT_KEY"] = key.decode("ascii")
        args += ["-pass", "env:GOVBIZ_SNAPSHOT_KEY"]
    else:
        reader, writer = os.pipe()
        try:
            os.write(writer, key + b"\n")
        finally:
            os.close(writer)
        args += ["-pass", f"fd:{reader}"]
        pass_fds = (reader,)
    try:
        return subprocess.Popen(
            args,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            pass_fds=pass_fds,
        )
    except OSError:
        raise StreamError("Snapshot cryptography process failed") from None
    finally:
        if reader is not None:
            os.close(reader)


def _timer(process):
    expired = threading.Event()

    def stop():
        expired.set()
        try:
            process.kill()
        except OSError:
            pass

    timer = threading.Timer(TIMEOUT, stop)
    timer.daemon = True
    timer.start()
    return timer, expired


def _finish(process, timer, expired):
    try:
        status = process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise StreamError("Snapshot cryptography timed out") from None
    finally:
        timer.cancel()
    if status != 0 or expired.is_set():
        raise StreamError("Snapshot cryptography failed")


def _encrypt(chunks, key, output, limit):
    # The WSL CLI runs this in its main thread. A signal deadline interrupts even
    # a blocked input generator without leaving an unkillable feeder thread.
    if os.name != "posix" or threading.current_thread() is not threading.main_thread():
        raise StreamError("Snapshot streaming requires the POSIX main thread")
    if signal.getitimer(signal.ITIMER_REAL) != (0.0, 0.0):
        raise StreamError("A process timer is already active")
    old_handler = signal.getsignal(signal.SIGALRM)

    def expired(_signum, _frame):
        raise StreamError("Snapshot input timed out")

    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, TIMEOUT)
    process = None
    iterator = None
    mac = hmac.new(hmac.digest(key, LABEL, "sha256"), MAGIC, "sha256")
    digest = hashlib.sha256()
    total = 0
    cipher_size = 0
    pending = memoryview(b"")
    try:
        try:
            iterator = iter(chunks)
        except Exception:
            raise StreamError("Snapshot input failed") from None
        process = _openssl(key)
        os.set_blocking(process.stdin.fileno(), False)
        os.set_blocking(process.stdout.fileno(), False)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdin, selectors.EVENT_WRITE)
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                for item, _ in selector.select():
                    if item.fileobj is process.stdout:
                        data = os.read(process.stdout.fileno(), CHUNK)
                        if not data:
                            selector.unregister(process.stdout)
                            process.stdout.close()
                            continue
                        cipher_size += len(data)
                        if cipher_size > limit + 32:
                            raise StreamError("Snapshot exceeds the ciphertext limit")
                        mac.update(data)
                        output.write(data)
                    else:
                        if not pending:
                            try:
                                data = next(iterator)
                            except StopIteration:
                                selector.unregister(process.stdin)
                                process.stdin.close()
                                continue
                            except Exception:
                                raise StreamError("Snapshot input failed") from None
                            if not isinstance(data, bytes) or not 0 < len(data) <= CHUNK:
                                raise StreamError("Invalid plaintext chunk")
                            total += len(data)
                            if total > limit:
                                raise StreamError("Snapshot exceeds the plaintext limit")
                            digest.update(data)
                            pending = memoryview(data)
                        written = os.write(process.stdin.fileno(), pending)
                        if written <= 0:
                            raise StreamError("Snapshot input failed")
                        pending = pending[written:]
        if process.wait(timeout=5) != 0 or cipher_size < 32:
            raise StreamError("Snapshot cryptography failed")
        return mac.digest(), total, digest.digest()
    except (OSError, subprocess.SubprocessError):
        raise StreamError("Snapshot cryptography failed") from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old_handler)
        if process is not None:
            if process.poll() is None:
                process.kill()
                process.wait()
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
            if process.stdout and not process.stdout.closed:
                process.stdout.close()
        close = getattr(iterator, "close", None)
        if close is not None:
            try:
                close()
            except Exception:
                pass


def _plaintext(staged, key, limit):
    staged.seek(0)
    process = _openssl(key, decrypt=True, stdin=staged)
    timer, expired = _timer(process)
    total = 0
    try:
        while True:
            chunk = process.stdout.read(CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise StreamError("Snapshot exceeds the plaintext limit")
            yield chunk
        _finish(process, timer, expired)
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()


def open_stream(archive, key, max_plain_bytes):
    """Authenticate all ciphertext before yielding plaintext; close on early exit."""
    key = _key(key)
    limit = _limit(max_plain_bytes)
    path = Path(archive)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    if path.is_symlink():
        raise StreamError("Snapshot must not be a symbolic link")
    try:
        descriptor = os.open(path, flags)
    except OSError:
        raise StreamError("Cannot open snapshot") from None
    with (
        os.fdopen(descriptor, "rb") as source,
        tempfile.TemporaryFile("w+b", dir=path.parent) as staged,
    ):
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise StreamError("Snapshot must be a private regular file")
        if os.name != "nt" and info.st_mode & 0o077:
            raise StreamError("Snapshot must be private")
        if source.read(len(MAGIC)) != MAGIC:
            raise StreamError("Invalid snapshot format")
        expected = source.read(32)
        if len(expected) != 32:
            raise StreamError("Incomplete snapshot tag")
        mac = hmac.new(hmac.digest(key, LABEL, "sha256"), MAGIC, "sha256")
        size = 0
        while True:
            chunk = source.read(CHUNK)
            if not chunk:
                break
            size += len(chunk)
            if size > limit + 32:
                raise StreamError("Snapshot exceeds the ciphertext limit")
            staged.write(chunk)
            mac.update(chunk)
        if size < 32 or not hmac.compare_digest(expected, mac.digest()):
            raise StreamError("Snapshot authentication failed")
        staged.flush()
        # Validate padding and the final plaintext length before yielding any bytes.
        for _ in _plaintext(staged, key, limit):
            pass
        yield from _plaintext(staged, key, limit)


def seal_stream(chunks, key, private_output, max_plain_bytes):
    """Encrypt and authenticate before atomically publishing a new private archive."""
    key = _key(key)
    limit = _limit(max_plain_bytes)
    output = Path(private_output)
    parent = output.parent.resolve(strict=True)
    destination = parent / output.name
    if not output.name or output.name in {".", ".."}:
        raise StreamError("Invalid snapshot path")
    if os.path.lexists(destination):
        raise StreamError("Snapshot destination already exists")
    descriptor, name = tempfile.mkstemp(prefix=".govbiz-encrypted-", dir=parent)
    temp = Path(name)
    try:
        with os.fdopen(descriptor, "w+b") as target:
            target.write(MAGIC + b"\0" * 32)
            tag, size, input_digest = _encrypt(chunks, key, target, limit)
            target.seek(len(MAGIC))
            target.write(tag)
            target.flush()
            os.fsync(target.fileno())
        checked = 0
        restored_digest = hashlib.sha256()
        for chunk in open_stream(temp, key, limit):
            checked += len(chunk)
            restored_digest.update(chunk)
        if checked != size or not hmac.compare_digest(restored_digest.digest(), input_digest):
            raise StreamError("Snapshot verification failed")
        try:
            # Hard link is atomic and never replaces an existing archive.
            os.link(temp, destination)
        except OSError:
            raise StreamError("Cannot publish snapshot to this path") from None
        return {"plaintext_bytes": size}
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass
