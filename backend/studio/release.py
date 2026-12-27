"""Commit-bound binary and multi-component source releases."""
import io
import json
import zipfile
import tempfile
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def approved_commit(review, commit, release_digest=None, manifest_digest=None):
    current = review.get("current") or {}
    if (review.get("downstream_ready") and current.get("mode") == "live"
            and (release_digest is None or current.get("release_digest") == release_digest)
            and (manifest_digest is None or current.get("manifest_digest") in (None, manifest_digest))
            and current.get("status") == "approved" and current.get("commit_sha") == commit):
        return current.get("decision")
    return None


def candidate_archive(directory, workspace, report):
    guard = getattr(workspace, 'guard', None)
    if guard:
        from .chat_guard import require
        current = guard.engine.read(guard.rid)
        require(guard.engine, guard.rid, current)
        if report != current.get('report'):
            raise ValueError('交付报告与已验证版本不符')
    commit = report["commit_sha"]
    exe = report["exe"]
    key = hashlib.sha256(f"{commit}:{exe['sha256']}".encode()).hexdigest()
    target = Path(directory) / f"{key}.zip"
    if not target.exists():
        def verified_source():
            return (workspace.git("rev-parse", "HEAD") == commit
                    and not workspace.git("status", "--porcelain", "--untracked-files=no"))

        if not verified_source():
            raise ValueError("工作区与已验证提交不一致，请重新执行验证")
        data = workspace.archive(exe=exe)
        if not verified_source():
            raise ValueError("归档时工作区发生变化，请重新验证")
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        try:
            try:
                os.link(temporary, target)
            except FileExistsError:
                pass
        finally:
            temporary.unlink()
    data = target.read_bytes()
    if guard:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as cached, zipfile.ZipFile(
                    io.BytesIO(workspace.archive(exe=exe))) as fresh:
                if (cached.namelist() != fresh.namelist()
                        or any(cached.read(name) != fresh.read(name) for name in fresh.namelist())):
                    raise ValueError('候选包缓存与已验收文件不符')
        except zipfile.BadZipFile as exc:
            raise ValueError('候选包缓存已破坏') from exc
        require(guard.engine, guard.rid, current)
    return data

def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,indent=2).encode()


def pack(files,manifest):
    buf=io.BytesIO()
    if "release-manifest.json" in files:
        raise ValueError("交付清单路径冲突")
    with zipfile.ZipFile(buf,"w") as archive:
        for name,data in sorted({**files,"release-manifest.json":encode(manifest)}.items()):
            entry=zipfile.ZipInfo(name)
            entry.create_system=3
            archive.writestr(entry,data)
    return buf.getvalue()


def verify(data,expected):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names=archive.namelist()
            if sorted(names)!=sorted([*expected["files"],"release-manifest.json"]) or archive.read("release-manifest.json")!=encode(expected):
                raise ValueError("交付清单不一致")
            files={name:archive.read(name) for name in expected["files"]}
            if any(sha(content)!=expected["files"][name] for name,content in files.items()):
                raise ValueError("组件内容已变化")
            return files
    except zipfile.BadZipFile as exc:
        raise ValueError("交付包损坏") from exc


_PLATFORM_PACKAGING_NOTES = {
    "android.gradle": "需使用 Android Gradle SDK 与签名 keystore 在平台侧完成 APK/AAB 打包签名。",
    "desktop.windows": "需使用 .NET Framework / MSBuild 工具链在 Windows 平台侧完成 EXE 打包与签名。",
    "client.miniapp": "需使用对应小程序开发者工具与真实 AppID 在平台侧完成上传与提审打包。",
}


def _migration_version(path: str, order: int) -> str:
    import re

    name = Path(path).stem
    match = re.match(r"^[vV]?(\d+(?:\.\d+)*)", name)
    return f"v{match.group(1)}" if match else f"v{order}"


def _verification_summary(report: dict, state: dict) -> dict:
    checks = report.get("checks") or []
    build_checks = [
        c for c in checks
        if c.get("action") == "build"
        or str(c.get("check_id") or "").endswith(".build")
        or c.get("check_id") == "main.verify"
    ]
    if checks:
        build_passed = all(c.get("status") == "passed" for c in build_checks) if build_checks else bool(report.get("passed"))
        mock_checks = [c for c in checks if (c.get("mode") or "local") in ("local", "mock") and c not in build_checks]
        mock_passed = all(c.get("status") == "passed" for c in mock_checks) if mock_checks else (bool(report.get("passed")) if build_checks else True)
        live_checks = [c for c in checks if c.get("mode") in ("test", "live")]
        live_passed = all(c.get("status") == "passed" for c in live_checks) if live_checks else None
        modes = sorted({str(c.get("mode") or "local") for c in checks})
    else:
        build_passed = bool(report.get("passed"))
        smoke = report.get("smoke_scenarios") or []
        mock_passed = bool(smoke) and all(bool(s.get("passed")) for s in smoke)
        live_passed = None
        modes = ["local"]
    return {
        "build_passed": build_passed,
        "mock_integration_passed": mock_passed,
        "live_integration_passed": live_passed,
        "awaiting_human_approval": state.get("status") in ("complete", "awaiting_approval"),
        "modes_covered": modes,
    }


def _attach_manifest_digest(manifest: dict) -> dict:
    payload = {k: v for k, v in manifest.items() if k != "manifest_digest"}
    return {**payload, "manifest_digest": sha(encode(payload))}


def verify_package_bytes(data: bytes) -> dict:
    """Validate an archive strictly against its embedded release-manifest.json."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if "release-manifest.json" not in archive.namelist():
                raise ValueError("缺少 release-manifest.json")
            manifest = json.loads(archive.read("release-manifest.json").decode("utf8"))
            if "manifest_digest" in manifest:
                expected_digest = manifest["manifest_digest"]
                recomputed = sha(encode({k: v for k, v in manifest.items() if k != "manifest_digest"}))
                if expected_digest != recomputed:
                    raise ValueError("交付清单摘要不匹配")
            verify(data, manifest)
            return manifest
    except zipfile.BadZipFile as exc:
        raise ValueError("交付包损坏") from exc


def source_candidate(workspace,state):
    from .runners import env_key
    from .acceptance import valid_evidence
    from .sandbox import resolve_file
    guard = getattr(workspace, 'guard', None)
    if guard:
        from .chat_guard import require
        require(guard.engine, guard.rid, state)
    report=state["report"]
    commit=workspace.git("rev-parse","HEAD")
    opts=state["options"]
    if (state["status"]!="complete" or not report["passed"] or not report["cleanup"]
        or report["baseline"]!=opts["baseline"] or not valid_evidence(report,commit,opts["acceptance_digest"])
        or workspace.git("status","--porcelain")):
        raise ValueError("候选版本与验收基线不一致")
    spec=state["design"]["engineering_v2"]
    delivery_mode=spec.get("delivery_mode") or "source_only"
    files={}
    for item in state["design"]["repo_layout"]:
        name=item["path"]
        path=resolve_file(workspace.root,name)
        content=path.read_bytes()
        expected_blob=workspace.git("rev-parse",commit+":"+name)
        if workspace.git("hash-object","--no-filters","--",name)!=expected_blob:
            # Windows core.autocrlf can rewrite line endings on disk while the Git index remains clean.
            if workspace.git("hash-object","--",name)!=expected_blob:
                raise ValueError("文件与已验收提交不一致 "+name)
        files[name]=content
    hashes={k:sha(v) for k,v in files.items()}
    components=[]
    artifacts=[]
    packaging_required=[]
    for c in spec["components"]:
        subset={k:v for k,v in hashes.items() if c["root"]=="." or k.startswith(c["root"]+"/")}
        comp_sha=sha(encode(subset))
        c_delivery=c.get("delivery") or delivery_mode
        needs_platform_pack=(c_delivery=="source_only" and c["adapter"] in _PLATFORM_PACKAGING_NOTES)
        note=c.get("packaging_note") or (_PLATFORM_PACKAGING_NOTES.get(c["adapter"]) if needs_platform_pack else None)
        if needs_platform_pack:
            packaging_required.append(dict(component_id=c["id"],adapter=c["adapter"],note=note))
        components.append(dict(id=c["id"],root=c["root"],adapter=c["adapter"],sha256=comp_sha,
                               files=sorted(subset),requires=c.get("requires",[]),health_path=c.get("health_path"),
                               delivery=c_delivery,platform_packaging_required=needs_platform_pack))
        artifacts.append(dict(component_id=c["id"],adapter=c["adapter"],root=c["root"],
                              source_sha256=comp_sha,artifact_sha256=None,
                              delivery_mode=c_delivery,platform_packaging_required=needs_platform_pack,
                              platform_packaging_note=note))
    if workspace.git("status","--porcelain") or workspace.git("rev-parse","HEAD")!=commit:
        raise ValueError("归档期间工作区变化")
    ver_summary=_verification_summary(report,state)
    migrations=[dict(resource=r["id"],order=i+1,version=_migration_version(name,i+1),path=name,sha256=hashes[name])
                for r in spec.get("resources",[]) for i,name in enumerate(r.get("migrations",[]))]
    config_example={
        "PORT":"<assigned-port>",
        **{env_key(c["id"]):f"http://127.0.0.1:<{c['id']}-port>" for c in spec["components"] if c.get("health_path")},
        **{env_key(r["id"]):f"<secret-ref:{r['provider']}:{r['id']}>" for r in spec.get("resources",[])},
    }
    manifest=_attach_manifest_digest(dict(
        version=2,kind="source",delivery_mode=delivery_mode,commit=commit,profile=report["profile"],
        environment_mode=report["profile"],files=hashes,
        components=components,artifacts=artifacts,platform_packaging_required=packaging_required,
        acceptance_digest=opts["acceptance_digest"],
        checks=[{k:r.get(k) for k in ("check_id","driver","targets","mode","status","duration")} for r in report["checks"]],
        verification_summary=ver_summary,
        contracts=opts["baseline"].get("registry",{}),
        migrations=migrations,
        configuration={**{"PORT":"<assigned-port>"},**{env_key(c["id"]):"<runtime-url>" for c in spec["components"]+spec.get("resources",[])}},
        configuration_example=config_example,
        startup="按 build_order 构建，配置运行资源和端口，启动声明健康检查的服务并验证 health_path。",
        build_order=state.get("options",{}).get("flow",{}).get("engineering",{}).get("build_order") or build_order(spec),
        rollback="停止本次服务，恢复上一已验收包及配套配置，涉及迁移时从迁移前备份恢复数据，重新执行健康检查与验收。"))
    data=pack(files,manifest)
    verify(data,manifest)
    return data,manifest


def single_stack_manifest(workspace, state, candidate_sha=None):
    """Build a uniform release manifest summary for legacy single-stack runs."""
    report = state.get("report") or {}
    design = state.get("design") or {}
    stack = design.get("target_stack") or {}
    backend = str(stack.get("backend") or "legacy").lower()
    adapter = {
        "fastapi": "python.pytest",
        "python-cli": "python.pytest",
        "windows-desktop": "desktop.windows",
        "android-native": "android.gradle",
    }.get(backend, "jvm.maven" if "mvn" in str(stack.get("test_command") or "").lower() else backend)
    exe = report.get("exe")
    apk = report.get("apk")
    artifact_sha = (exe or {}).get("sha256") or (apk or {}).get("sha256") or candidate_sha
    needs_pack = not bool(exe or apk) and adapter in _PLATFORM_PACKAGING_NOTES
    packaging_required = (
        [dict(component_id="main", adapter=adapter, note=_PLATFORM_PACKAGING_NOTES[adapter])]
        if needs_pack
        else []
    )
    ver_summary = _verification_summary(report, state)
    return _attach_manifest_digest(dict(
        version=1,
        kind="artifact" if (exe or apk) else "source",
        delivery_mode="artifacts" if (exe or apk) else "source_only",
        commit=report.get("commit_sha"),
        profile="local",
        environment_mode="local",
        acceptance_digest=(state.get("options") or {}).get("acceptance_digest"),
        components=[dict(id="main", root=".", adapter=adapter, delivery="artifacts" if (exe or apk) else "source_only",
                         artifact_sha256=artifact_sha, platform_packaging_required=needs_pack)],
        artifacts=[dict(component_id="main", adapter=adapter, root=".", source_sha256=None,
                        artifact_sha256=artifact_sha,
                        delivery_mode="artifacts" if (exe or apk) else "source_only",
                        platform_packaging_required=needs_pack,
                        platform_packaging_note=_PLATFORM_PACKAGING_NOTES.get(adapter) if needs_pack else None)],
        platform_packaging_required=packaging_required,
        checks=[{k: r.get(k) for k in ("check_id", "status", "evidence", "duration")} for r in (report.get("checks") or [])],
        verification_summary=ver_summary,
        migrations=[],
        configuration_example={"PORT": "<assigned-port>"},
        startup=stack.get("start_command") or "按项目说明启动服务。",
        build_order=["main"],
        rollback="停止当前进程，恢复上一已验收版本及配套数据备份，复跑验收测试。",
    ))


def build_order(spec):
    from graphlib import TopologicalSorter
    return list(TopologicalSorter({c["id"]:c.get("build_after",[]) for c in spec["components"]}).static_order())


def rebuild(data,workspace,state,parent):
    from .sandbox import Sandbox,resolve_file
    from .blueprint import compile_design
    from .runners import execute
    original,manifest=source_candidate(workspace,state)
    if sha(original)!=sha(data):
        raise ValueError("候选包摘要不符")
    with tempfile.TemporaryDirectory() as tmp:
        clean=Sandbox(tmp)
        clean.initialize()
        for name,content in verify(data,manifest).items():
            path=resolve_file(clean.root,name)
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(content)
        clean.commit("Rebuild "+manifest["commit"])
        design=state["design"]
        report=execute(clean,design,compile_design(design,state["plan"]),state["options"],parent)
        if not report["passed"] or not report["cleanup"]:
            raise ValueError("干净目录复验失败 "+report["test_summary"]["stderr"][-600:])
        return dict(candidate=sha(data),source_commit=manifest["commit"],rebuild_commit=report["commit_sha"],
                    checks=report["checks"],cleanup=report["cleanup"])


def local_fastapi_candidate(engine, rid, state):
    """Local source only. No approval, remote upload or release side effects."""
    from .iteration_api import checked_report
    from .incident import check_pause
    commit = state["report"]["commit_sha"]
    checked_report(engine,rid,commit)
    check_pause(engine,rid)
    box = engine.workspace(rid)
    with zipfile.ZipFile(io.BytesIO(box.archive())) as archive:
        files = {name:archive.read(name) for name in archive.namelist()}
    manifest = single_stack_manifest(box,state)
    manifest.pop("manifest_digest",None)
    manifest["files"] = {k:sha(v) for k,v in files.items()}
    manifest = _attach_manifest_digest(manifest)
    data = pack(files,manifest)
    verify_package_bytes(data)
    checked_report(engine,rid,commit)
    check_pause(engine,rid)
    target = engine.directory / "release-candidates" / (sha(data)+".zip")
    target.parent.mkdir(parents=True,exist_ok=True)
    with NamedTemporaryFile(dir=target.parent,delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
    try:
        os.replace(temp,target)
    finally:
        temp.unlink(missing_ok=True)
    engine.emit(rid,"candidate.local",dict(commit=commit,sha256=sha(data),size=len(data),
                acceptance_digest=manifest["acceptance_digest"],manifest_digest=manifest["manifest_digest"]))
    return target
