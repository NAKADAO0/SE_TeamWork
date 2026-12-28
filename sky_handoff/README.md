# 苍穹外卖 Studio 续跑交接

2026-12-28 10:50:56 北京时间，基于 main 的 bb653a9。运行 RUN-b78014f4b182，事件 617，architecture / needs_resolution。已形成规格、详细设计及架构裁决，尚无 plan_ref，未完成产品开发或验收。此分支不是实时同步。原机已提交事件 618，接手前先确认原机停止推进，若有更新应优先迁移更新状态。不要双跑。

## 在全新目录恢复

公开仓库仅提供代码、规则、校验值与工具。运行记录没有公开。需要从项目负责人私下取得 sky-handoff-617.zip，在仓库根目录解压；缺少该文件只能运行 Studio 或从规则新建项目，无法恢复本次进度。请勿提交解压出的 JSON。

使用有 Codex CLI、已登录且可用 gpt-6-luna 的机器。使用 Python 3.12+ 和本机 Chromium 系浏览器。以下为 macOS / Linux 示例。

```sh
git clone -b codex/sky-studio-handoff-b78014 --single-branch https://github.com/NAKADAO0/SE_TeamWork.git sky-studio
cd sky-studio
unzip -n /path/to/sky-handoff-617.zip
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt pytest-cov playwright
codex login status
export LLM_PROVIDER=codex CODEX_MODEL=gpt-6-luna CODEX_EFFORT=low
export STUDIO_BROWSER="/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
python -m sky_handoff.restore
python -m sky_handoff.resume
python -m backend
```

把 STUDIO_BROWSER 改为真实可执行文件路径。恢复只写新的 .local/plans.sqlite3，校验两份 JSON，不覆盖已有库。resume 默认仅本地预览。服务默认在 http://127.0.0.1:8010 ，另开终端进入同一目录检查状态。

```sh
source .venv/bin/activate
curl -fsS http://127.0.0.1:8010/studio/runs/RUN-b78014f4b182 | python -c 'import json,sys;s=json.load(sys.stdin);print(s["sequence"],s["stage"],s["status"])'
```

确认接管且仍是 617 后，执行一次 `python -m sky_handoff.resume --submit`。这一步会消耗模型额度。脚本通过 Studio 命令接口提交原有 16 项处置和补充条款，保留安全扫描反例、数据库启动失败测试、API 404 与 SPA 回退测试及 Python 版本澄清。若序号改变或请求超时，先查询状态，禁止循环重试。后续每半小时检查序号、在途调用、预算和阻断条款。遇到 needs_resolution 先核对当前 review、hard_conflicts 和上传条款，交由 Studio / Super Agent 修复，不得直接写成品、放宽门禁或伪造通过。

## 迁移范围

- rules.json 是本次上传原件，和运行内 project_rules.structured 内容一致。不要用 docs 下的同名示例替换。SHA256SUMS 记录哈希。
- checkpoint.json 包含单次运行状态、最后一个真实事件、模型配置与账本、超额审批和占额。保留 184 次 settled 和 4 次 unknown。不要清账或自动加预算。省略账户限额提示详情、旧事件快照、其他运行、原始数据库、登录凭据和机器上的定时任务。无法回放 617 以前的事件。
- Studio 修复涉及人工基线保留、独立复核、规则矩阵、规划交接及 CLI 输出预留。先运行 `python -m pytest -q tests/test_design_refresh.py` 检查。Studio 自测不等于产品验收。最终须由 Studio 生成并实测交付物，按上传规则逐项检查，包括覆盖率、静态扫描、冷启动、浏览器和持久化，保留真实证据。
