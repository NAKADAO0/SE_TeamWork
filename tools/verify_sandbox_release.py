"""Download a reviewed Studio Windows artifact and smoke-test in fresh app data."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from zipfile import ZipFile

import httpx


def verify_package(package, report):
    if not report.get("candidate") or sha256(package).hexdigest() != report["candidate"]["sha256"]:
        raise ValueError("ZIP checksum mismatch")
    with ZipFile(BytesIO(package)) as archive:
        path = "artifacts/StudioApp.exe"
        if archive.namelist().count(path) != 1:
            raise ValueError("Missing or ambiguous EXE")
        data = archive.read(path)
    if not data.startswith(b"MZ") or sha256(data).hexdigest() != report["exe"]["sha256"]:
        raise ValueError("EXE checksum mismatch")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    parser.add_argument("channel", choices=["candidate", "published"])
    args = parser.parse_args()
    if not re.fullmatch(r"RUN-[a-f0-9]{12}", args.run):
        parser.error("Invalid run ID")
    endpoint = "http://127.0.0.1:8015/studio/runs/" + args.run + "/release"
    with httpx.Client(timeout=60, trust_env=False) as client:
        report = client.get(endpoint).raise_for_status().json()
        if report["execution_status"] != "complete" or not all(report["test"].get(k)
                for k in ("build_passed", "smoke_passed")):
            raise ValueError("Incomplete Studio build or smoke check")
        if args.channel == "published" and not report.get("approval"):
            raise ValueError("Release not approved")
        package = client.get(endpoint + "/" + args.channel).raise_for_status().content
        binary = verify_package(package, report)
        if args.channel == "published":
            if client.get(endpoint + "/candidate").raise_for_status().content != package:
                raise ValueError("Published package differs from candidate")
    output = Path(".local/p0-erp") / args.run / report["candidate"]["sha256"] / args.channel
    output.mkdir(parents=True, exist_ok=True)
    (output/"package.zip").write_bytes(package)
    exe = (output/"StudioApp.exe").resolve()
    exe.write_bytes(binary)
    with tempfile.TemporaryDirectory(prefix="studio-erp-") as temp:
        env = {k:v for k,v in os.environ.items() if k.upper() in
               ("SYSTEMROOT","WINDIR","TEMP","TMP","PATH","COMSPEC","USERPROFILE","LOCALAPPDATA","APPDATA")}
        result = subprocess.run([str(exe), "--smoke-test"], cwd=temp, timeout=60,
                                env=dict(env, STUDIO_APP_DATA=temp), capture_output=True)
        ok = result.returncode == 0 and (Path(temp)/"smoke.ok").is_file()
        record = dict(run=args.run, channel=args.channel, commit=report["commit_sha"],
                      approval=report["approval"], sha256=report["exe"]["sha256"],
                      package=report["candidate"], exit_code=result.returncode, smoke=ok)
        (output/"verification.json").write_text(json.dumps(record, ensure_ascii=False, indent=2),encoding="utf8")
        (output/"smoke.log").write_bytes(result.stdout+result.stderr)
        print(output, ok)
        if not ok:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
