"""Pack fixed helper scripts for Windows Docker CLI command-line limits."""

import base64
import hashlib
import zlib


def pack_script(source):
    """Return a short self-verifying stub without consuming helper stdin."""
    if not isinstance(source, str):
        raise TypeError("Fixed helper source must be text")
    raw = source.encode("utf-8")
    if not raw or len(raw) > 1024 * 1024:
        raise ValueError("Fixed helper source exceeds limit")
    payload = base64.b64encode(zlib.compress(raw, level=9)).decode("ascii")
    digest = hashlib.sha256(raw).hexdigest()
    return (
        "import base64,hashlib,zlib\n"
        + "_govbiz_script=zlib.decompress(base64.b64decode("
        + repr(payload)
        + ",validate=True))\n"
        + "if hashlib.sha256(_govbiz_script).hexdigest() != "
        + repr(digest)
        + ": raise SystemExit(2)\n"
        + "exec(compile(_govbiz_script,'<govbiz-fixed-helper>','exec'),globals())\n"
    )
