"""Pinned passive assets only. Never pass model-selected URLs or run lifecycle scripts."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from .sandbox import resolve_file

TEMPLATE = "threejs-web"
PREFIX = "static/vendor/three/"
THREE = "three@0.170.0"
PACKAGES = {THREE: {
    "three.module.min.js":"08fd7545d13d2c7fb65ab691530a802dafefd638596501854f267d0fb13c39e7",
    "examples/jsm/controls/OrbitControls.js":"80efaadea4f8a636a65fb0bd08bfef62f3d93a0bb94e2e7500f23176c5c07f4e",
    "examples/jsm/controls/TransformControls.js":"9848ad589dfcf5f3769d0836472cb37cc46e6e0b36eb42ebcf7c898d0072e8ec",
    "examples/jsm/loaders/GLTFLoader.js":"45139faddd5aaf48ed2d62203d976e5cbd703db1a592de40527f9f6cf58abd44",
    "examples/jsm/exporters/GLTFExporter.js":"76526d2be01c3fdf17c8efcf7c1c67dfd1ef30ede3196865eb69fa49196f80aa",
    "examples/jsm/utils/BufferGeometryUtils.js":"c25b7930e570e9ec56173cd3b866ec8d2e10016630db3937efb439daf1cedbf6",
    "LICENSE":"4c40a1ef62450b857c3b2aaf294936304cd552d965fbcd9d32d4c5bcf4ba4454",
}}
DIRECTIVE = """Three.js r170。保持 FastAPI 与 SQLite，GET / 返回 static/index.html，挂载 /static。
Studio 自动供应 static/vendor/three/，不把此目录列入 repo_layout、生成任务或测试改动。
在任何模块前设置 <script type="importmap">{"imports":{"three":"/static/vendor/three/three.module.min.js","three/addons/":"/static/vendor/three/examples/jsm/"}}</script>。
用 ES 模块导入 three 和 three/addons/controls/OrbitControls.js。支持 TransformControls、GLTFLoader、GLTFExporter。
首屏自动显示真实 WebGL2 网格，非纯色、多角度可辨，主画布为首个 canvas，宽高至少 120 CSS 像素。
支持拖动旋转视图、缩放、容器自适应、窄屏工具栏与渲染失败提示。按需求实现选择、建模、变换和导入导出。
不得依赖 CDN、外网资源或 mock 渲染。"""


def cached(package, path, cache):
    digest = PACKAGES[package][path]
    dest = Path(cache) / digest
    if dest.is_file() and dest.stat().st_size <= 1500000:
        content = dest.read_bytes()
        if sha256(content).hexdigest() == digest:
            return content.decode("utf8")
    if os.getenv("STUDIO_ASSETS_OFFLINE") == "1":
        raise ValueError("离线依赖缺失或校验失败 "+path)
    remote = "build/"+path if path=="three.module.min.js" else path
    with httpx.stream("GET", f"https://cdn.jsdelivr.net/npm/{package}/{remote}",
                      timeout=15, follow_redirects=False) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_bytes(65536):
            data.extend(chunk)
            if len(data)>1500000:
                raise ValueError("依赖过大 "+path)
    if sha256(data).hexdigest()!=digest:
        raise ValueError("依赖 SHA-256 不一致 "+path)
    dest.parent.mkdir(parents=True,exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent,delete=False) as out:
        out.write(data)
    temp = Path(out.name)
    try:
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)
    return data.decode("utf8")


def approved(name, content):
    return (name.startswith(PREFIX) and PACKAGES[THREE].get(name[len(PREFIX):]) ==
            sha256(content.encode("utf8")).hexdigest())


def install(box, cache):
    paths = list(PACKAGES[THREE])
    with ThreadPoolExecutor(max_workers=4) as pool:
        items = [dict(path=PREFIX+p,content=text) for p,text in zip(
            paths,pool.map(lambda p: cached(THREE,p,cache),paths))]
    items.append(dict(path=PREFIX+"studio-lock.json", content=json.dumps(
        {THREE:PACKAGES[THREE]},sort_keys=True,indent=2)))
    box.write_files(items,[item["path"] for item in items],source="verified_dependency")


def pins(root):
    from .acceptance import fingerprint
    expected = dict(PACKAGES[THREE])
    expected["studio-lock.json"] = sha256(json.dumps({THREE:PACKAGES[THREE]},sort_keys=True,indent=2).encode()).hexdigest()
    result = {}
    for rel, digest in expected.items():
        path = PREFIX+rel
        file = resolve_file(root,path)
        if not file.is_file() or file.stat().st_size > 1500000:
            raise ValueError("缺少或超限的依赖 "+path)
        data = file.read_bytes().replace(b"\r\n",b"\n")
        if sha256(data).hexdigest()!=digest:
            raise ValueError("三维依赖已变化 "+path)
        result[path] = fingerprint(data.decode("utf8").replace("\r\n","\n"))
    return result


def verified_files(root):
    """Keep third-party code out of model context. Copy it only into the QA sandbox."""
    from .acceptance import fingerprint
    expected = pins(root)
    files = {p: resolve_file(root,p).read_text("utf8") for p in expected}
    if any(fingerprint(body) != expected[p] for p,body in files.items()):
        raise ValueError("浏览器依赖复制期间发生变化")
    return files
