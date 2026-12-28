"""One explicit, sequence-guarded Studio adjudication. No approval or retry loop."""
import argparse
import json
from pathlib import Path
from urllib.request import Request, urlopen

from backend.studio.api import Command
from backend.studio.design_refresh import adjudicate

parser = argparse.ArgumentParser()
parser.add_argument("--submit", action="store_true")
args = parser.parse_args()
s = json.loads(Path(__file__).with_name("checkpoint.json").read_bytes())["state"]
a = s["stages"]["architecture"]
receipt = a["operator_resolution"]
note = receipt["summary"] + "\n以下为本轮正式架构补充验收条款，纳入开发与测试交接。GATE-02.1 " + a["draft"]["supplemental_checks"]["GATE-02.1"] + """
ARCH-02.3 在 static/index.html 存在时，分别请求 GET /api/v1/nonexistent 断言 404、JSON 且非 HTML，GET /orders/1 断言 200、HTML 且为 SPA 入口。两项独立于 GATE-06.1 三项冷启动断言。
I15 启动失败反例测试：将 APP_DB_PATH 指向临时目录本身而非文件，启动全新应用进程，限时检查非零退出、记录初始化失败、无可用监听及无就绪信号。还原有效路径再启动，/health 应返回 200 和严格 JSON {"status":"ok"}。不引入 503 路由。
overview.dependencies 中 FastAPI 3.11+ 的版本号指 Python 3.11+，框架为 FastAPI，数据库为标准库 sqlite3。开发、依赖检查与验收都按此解释。
请独立评审现行设计的可实施性与可验证性。已排除的争议归入评审依据，保留真实阻断点。实测结果留待代码生成后验收，禁止提前宣称通过。"""
body = Command(action="adjudicate", expected_sequence=617, note=note, dispositions=receipt["decisions"])
if s["sequence"] != body.expected_sequence:
    raise SystemExit("检查点已变化")
adjudicate(s, body)
if args.submit:
    url = "http://127.0.0.1:8010/studio/runs/" + s["id"]
    with urlopen(url, timeout=10) as r:
        current = json.load(r)
    if current["sequence"] != 617 or current["status"] != "needs_resolution" or current["stages"]["architecture"] != a:
        raise SystemExit("现场已变化，请重新检查，不重复提交")
    req = Request(url + "/commands", data=body.model_dump_json(exclude_unset=True).encode(),
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=30) as r:
        result = json.load(r)
        print(result["sequence"], result["status"])
else:
    print("本地校验完成，未调用模型。", note)
