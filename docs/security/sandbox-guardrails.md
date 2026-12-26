# 本地沙箱护栏与限制

## 隔离范围

每个生成项目位于 `workspaces/<run_id>/`，内部独立 Git main 和 `.worktrees/<workstream_id>`。
这些目录隔离并行源码、Git 分支和业务依赖，不是操作系统安全沙箱。生成的 Python/测试以当前用户权限执行，可以访问当前用户有权访问的系统资源。
只用于可信用户的本机开发演示；不应直接对公网开放执行接口。执行不可信模型代码前，应另加容器/低权限账户、网络与文件系统访问控制。

## 文件限制

运行/泳道编号只能使用限定长度的字母数字、下划线和连字符。
模型输出必须通过结构化校验，每个文件必须在上游计划绑定或验证任务绑定范围内。
拒绝绝对路径、盘符、`..`、反斜线、`.git`/环境文件、符号链接、Windows junction、保留设备名与尾随空格/点。
先校验整批所有文件，再写入；单文件最多 200000 字节。
这能拦截生成输出路径穿越，不是对运行中的恶意程序写盘行为的强制拦截，也不提供抗并发链接替换的完整防护。

## 命令限制

使用参数数组和 `shell=False`，不调用命令字符串 Shell。
测试允许 `python -m pytest`、`python -m ruff` 和 `ruff check`；预览只允许 uvicorn，必须绑定 127.0.0.1 和分配的随机端口，禁止 reload/workers。
拒绝 Shell 元字符、额外 Python 执行、pytest 动态插件和根目录/配置覆盖选项；不自动执行上游的安装命令。
门禁参数也采用允许列表，只接受常见终端显示选项和沙箱相对路径；拒绝 `--basetemp` 等能清理任意目录的参数。当前不支持任意 coverage 插件选项；需要覆盖率门禁时须先扩展受控命令配置并安装相应工具，不能伪造数值。
子进程工作目录固定在目标沙箱；环境变量仅继承系统运行必需项，避免将服务端模型 API Key 传给生成程序。
设置测试命令超时，Windows 用 `taskkill /T /F` 回收树，POSIX 用进程组 SIGKILL。输出限额避免无限日志填满内存。

## Git 与交付

Git 操作仅作用于生成仓库，禁用 hooks；自动合并前必须测试通过，冲突时记录文件并 abort，不自动选择 ours/theirs。
只有所有依赖完成且集成测试/冒烟通过，才能导出和启动预览；审查仍由现有审核系统决定，不自动代替人批准。
打包仅包含 Git 跟踪文件，拒绝链接及环境文件。预览输出保存在生成项目 `.preview.log`，不进入归档。
Worktree 强制移除接口仅供受控恢复/测试使用，删除前验证精确目标目录；不对用户暴露任意路径删除。

## 已知边界

命令白名单并不能阻止 pytest 加载的生成代码做恶意操作；LLM 也可能生成弱测试，真实执行成功不等于业务绝对正确。
最终质量仍需人工检查验收条件、测试断言和审查报告。当前实现支持单服务进程，不能跨多个 API worker 同时执行同一项目。

### P2 进程与补丁

Claude、Codex 和 Debug 通过公共监管器启动。WF_CLI_WATCHDOG=0 只保留硬超时。
POSIX 以进程组清理，Windows 调用 taskkill /T /F。进程观测失败时不依据静默停止。
Debug 只请求文本补丁，禁用完整权限，空列表禁止导入。宿主校验唯一匹配、
保护路径、链接、原始内容和 Python 语法。AGY 使用临时目录和 plan 模式，
Codex 使用 read-only。两者均不获授权在正式目录执行自主编辑。
这些 CLI 仍属于受信任的宿主软件，工作目录本身不提供操作系统隔离。

### P3 的 WP2 试点

支持 macOS 和已配置下述 WSL2 沙箱的 Windows，限有冻结基线的 FastAPI Python 业务文件。服务器设置
`WF_SUPER_AGENT_WORKER=1`，保持 `WF_CLI_WATCHDOG=1`，在执行请求中提供

```json
{"lane_config":{"WP2":{"coding_worker":"cli","max_local_repairs":3,"lane_timeout_s":1200}}}
```

常规执行 API 开启 recovery 后才会选择 Worker。调度时再次校验字段，不能在泳道配置中传命令、
扩展可写路径或覆盖基线。默认使用 CLAUDE_BIN 对应的宿主 Claude Code，禁用工具、
MCP 项目配置和会话保存，按白名单传递认证和代理环境。宿主 CLI 需要受信任。
本地测试可将 WF_WORKER_CLI 指向绝对路径的 Python 脚本，读取 stdin 请求后
向 stdout 输出 `{"files":{"app/example.py":"完整源码"}}`。脚本在只读沙箱中执行。

启动探针必须证明沙箱中不能写入文件，也不能读取临时目录外的探针文件。
候选由宿主写到临时目录，Python 检查进程只读，禁止联网及派生进程。
在内存编译后执行可用的 Ruff 和已有的相关 pytest，pytest 使用一次性临时数据目录。
仅通过检查且基座、冻结文件和来源内容未变时，才经 Sandbox.write_files 导入。
后续仍须通过原有独立门禁、审核与审批。该限制不扩展到既有宿主门禁或构建工具。

首次派发缺少能力时记录 worker.fallback。已登记任务后停用开关、预算耗尽或状态不明均转人工。
worker_jobs 持久记录每个 run 和泳道的绝对截止时间、调用余量与结果，首次调用加上至多三次修复。
只对已清理且没有输出的生成挂起允许一次重启，额外消耗一次额度。worker_restarts 防止通过
恢复流程重复重启。关闭开关只在新任务边界恢复传统生成。

### Windows 上的 WP2 与 P4.5 集成修复

已验证环境为 Windows Python 3.12、WSL2 Ubuntu 24.04 x86_64、发行版自带 Python 3.12 和 libseccomp2。WSL 内需有 uv、可用的 APT 索引及非特权用户命名空间。默认发行版名称为 Ubuntu。主机在仓库根目录执行以下命令，安装脚本只写 WSL 用户目录，不需要管理员权限。

```powershell
$env:WF_WSL_DISTRO = "Ubuntu"
wsl.exe -d $env:WF_WSL_DISTRO --exec bash tools/setup-windows-worker.sh
if ($LASTEXITCODE -ne 0) { throw "WSL worker setup failed" }
python -c "from backend.studio.coding_worker import isolation_available; assert isolation_available()"
if ($LASTEXITCODE -ne 0) { throw "Worker isolation unavailable" }
$env:WF_SUPER_AGENT_WORKER = "1"
$env:WF_CLI_WATCHDOG = "1"
$env:WF_SUPERVISOR_MODE = "bounded"
$env:WF_INTEGRATION_REPAIR = "1"
python -m backend
```

从同一 PowerShell 启动后端，新执行请求须包含 recovery=true 与上面的 WP2 泳道配置。首次启用检查 repair.routed、repair.finished、worker.fallback 和 recovery.integration_repair 记录。旧运行不会自动重配。缺少隔离能力时，WP2 派发前记录回退，集成修复转接管，禁止直接在宿主执行受限脚本。

- 受信任的 Windows 主机只把候选副本、参数和本次输入传给 WSL 启动器。拒绝重解析点、硬链接、超过 10000 文件或超过 64 MiB 的候选目录。Windows 业务工作树和数据库不挂入 Bubblewrap。
- WSL 用户目录 ~/.local/share/se-team-isolation 保存 Bubblewrap 与固定版本的 Python 依赖。每次命令单独创建只读 /work、独立网络与进程空间。测试使用临时 /tmp，容量上限 128 MiB。Python 进程用 seccomp 限制派生进程，保留 FastAPI 线程。Ruff 直接执行沙箱内的受信任二进制。
- 超时或取消时主机关闭控制管道，WSL 启动器回收沙箱并清理临时副本。Windows Job Object 管理宿主 CLI 进程树。保留上文受信任的 Claude 传输层、独立门禁及交付审批边界。宿主原有测试和最终集成命令仍按原有权限执行。
- 本地回归使用脚本模拟模型输出，真实运行隔离、Git、pytest、覆盖率与 HTTP 场景。运行 python -m pytest -q tests/test_windows_isolation.py tests/test_cli_runner.py tests/test_candidate_boundary.py tests/test_coding_worker.py tests/test_integration_repair.py 验证。
