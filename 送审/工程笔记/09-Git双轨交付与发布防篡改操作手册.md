# 09 · Git 双轨交付与发布防篡改操作手册

> 体裁：Runbook / 工程操作手册
> 溯源：[`backend/studio/workspace_git.py`](../../backend/studio/workspace_git.py)、[`backend/studio/git_delivery.py`](../../backend/studio/git_delivery.py)、[`backend/studio/release.py`](../../backend/studio/release.py)、[`docs/architecture/release-and-observability.md`](../../docs/architecture/release-and-observability.md)

## 一、先分清两条轨道：别推错仓库！

SE Studio 里有两套名字相近但**目标完全不同**的 Git 流程，新手最容易搞混，PR6 专门在界面上做了明确区分：

| 维度 | 轨道一：生成项目发布 | 轨道二：Studio 自迭代交付 |
| :--- | :--- | :--- |
| **对应模块** | [`backend/studio/workspace_git.py`](../../backend/studio/workspace_git.py) | [`backend/studio/git_delivery.py`](../../backend/studio/git_delivery.py) |
| **操作对象** | Studio 跑出来的**业务项目仓库**（`workspaces/<run_id>`） | **SE Studio 本仓库**（开发者自我迭代用） |
| **UI 入口表述** | 「绑定项目 Git 仓库 / 推送当前项目到 Git」 | 「Studio 自迭代（开发者）」 |
| **核心能力** | 远端校验、分支/标签校验、附带清单摘要发布与 PR | 独立分支检出、功能规划、CI 失败自动修、`rebase_job`、并发限流与清理 |

## 二、轨道一：生成项目发布与防篡改校验

### 1. 远端与命名护栏（`workspace_git.py`）
- **HTTPS 远端**：禁止内嵌用户名/密码/令牌（拦截 `@`）、禁止空白/控制字符/短横线前缀、禁止 `..`。
- **SSH 远端**：严格正则匹配 `ssh://git@` 或 `git@`。
- **本地仓库**：仅接受已真实存在的 Git / bare 仓库目录（必须含 `HEAD` 文件与 `objects` 目录）。
- **分支 / 标签**：拦截 `..`、`//`、`/` 结尾、`.` 结尾及 `.lock` 结尾。
- **禁止 hooks**：所有 Git 调用统一带 `-c core.hooksPath=<os.devnull>`。

### 2. 候选包与 `release-manifest.json` 绑定（`release.py`）
- **归档前双重校验（`candidate_archive`）**：打包前和打包后各验证一次 `HEAD == commit` 且工作区无已跟踪未提交改动，防止归档瞬间文件发生变化；
- **原子缓存与逐字节复核**：用 `NamedTemporaryFile` + `os.link` 写入缓存 ZIP，并在启用 guard 时将缓存 ZIP 与 fresh 归档**逐文件比对字节**；
- **清单校验（`verify`）**：严格检查文件列表完全等于 `expected["files"] + ["release-manifest.json"]`，清单字节和每个文件的 SHA-256 只要差 1 字节直接报错；
- **审批绑定（`approved_commit`）**：必须同时匹配 `commit_sha`、`release_digest`、`manifest_digest`（以及 `mode == "live"` 和 `downstream_ready`）。**替换任意文件或变更环境模式/迁移摘要，旧审批立即失效（正式下载返回 `409`）。**

### 3. 标准单期交付步骤
1. 打开 `GET /studio/runs/{rid}/release/manifest` 核对清单摘要；
2. 必要时调用 `POST /studio/runs/{rid}/release/rebuild-verify` 在干净临时目录复建复验；
3. 调用 `POST /studio/runs/{rid}/release/approve` 一键审批放行（复用同摘要的 `release.verified` 凭证，不再重复 rebuild）；
4. 推送至已绑定的业务项目仓库，PR 描述自动携带 `release_digest`、`manifest_digest` 与 `delivery_mode`（纯源码组件会额外标出 `platform_packaging_required`）。

## 三、轨道二：Studio 自迭代与 CI 自动修复（`git_delivery.py`）

适合用 Studio 自己维护自身功能：

1. **并发槽位保护**：默认 `STUDIO_GIT_MAX_CONCURRENT = 2`，同任务重复启动返回 `409`，满额提示等待；每个任务配有独立 `threading.Event` 支持随时取消（`CancelledRun`）。
2. **标准执行流**：`checkout` 独立分支 → `plan` 拆解功能 → `execute_feature`（默认 `max_attempts=3`）→ `verify` 跑回归（含基础测试 [`tests/test_agent_routes.py`](../../tests/test_agent_routes.py)、[`tests/test_sandbox_flow.py`](../../tests/test_sandbox_flow.py)）→ `commit` & `publish`。
3. **CI 失败救场**：`fetch_ci_failure_log()` 拉取失败日志 → `fix_ci_run()` 携带日志与人工备注定向修复并重跑验证。
4. **同步基线与回收**：`rebase_job()` 支持变基跟上主干；`cleanup_job_repo(..., keep_evidence=True)` 与 `prune_old_repos(keep_days=7)` 清理过期临时仓库但**保留审计证据**。

## 四、排障速查

- **下载报 `409`**：通常说明候选包、清单或环境模式在审批后发生过改动，重新执行验证与审批即可。
- **HTTPS 地址被拒**：检查 URL 中是否不小心带了 `token@github.com` 凭据。
- **并发任务被拒 `409`**：确认是否重复提交同一任务，或已达到 `STUDIO_GIT_MAX_CONCURRENT` 上限。
