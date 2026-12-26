"""Windows host transport. Only data crosses stdin, never a shell command."""

import base64
import json
import os
import stat
from pathlib import Path


def prepare(root, args, limits):
    if not args or args[0] not in ("-c", "-m"):
        raise ValueError("unsupported isolated Python invocation")
    files = {}
    size = 0
    for path in root.rglob("*"):
        info = path.lstat()
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("candidate contains a reparse point")
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("invalid candidate file")
        size += info.st_size
        if size > 64 * 1024 * 1024 or len(files) >= 10000:
            raise ValueError("candidate exceeds isolation transport limit")
        files[path.relative_to(root).as_posix()] = base64.b64encode(
            path.read_bytes()
        ).decode()
    packet = (
        json.dumps(
            {
                "args": args,
                "files": files,
                "test": bool(limits.get("test_data")),
                "timeout": limits["timeout"],
                "stdin": base64.b64encode(limits.get("input", b"")).decode(),
            }
        ).encode()
        + b"\n"
    )
    launcher = (
        Path(__file__).with_name("wsl_launcher.py").read_text(encoding="utf-8-sig")
    )
    exe = Path(os.environ["SystemRoot"]) / "System32" / "wsl.exe"
    return [
        str(exe),
        "-d",
        os.getenv("WF_WSL_DISTRO", "Ubuntu"),
        "--cd",
        "/",
        "--exec",
        "/usr/bin/python3",
        "-I",
        "-S",
        "-c",
        launcher,
    ], packet
