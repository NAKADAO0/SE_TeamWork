<h1 align="center">
  <img src="./frontend/src/chat/logo.svg" width="38" alt="" />
  SE Studio
</h1>

<p align="center"><strong>从圆桌讨论到 Git 交付的多智能体软件开发工作台</strong></p>

<p align="center">
  <a href="#送审">送审</a> ·
  <a href="#演示视频">演示视频</a> ·
  <a href="#工作流程">工作流程</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#工程文档">工程文档</a>
</p>

输入项目目标，附上业务规则。不同角色的 Agent 分别提出方案、互相评议，把需要取舍的问题交给负责人。方案确认后，SE Studio 拆分任务、安排并行开发，合并通过检查的代码，再从已验收的版本继续迭代。

**第十二组用 SE Studio 工作流开发并迭代了两个送审项目。** [苍穹外卖](https://github.com/NAKADAO0/sky-takeout)展示从下单到确认收货的业务流程。[3D 智能家居工作台](https://github.com/NAKADAO0/smart-home-3d)展示三维交互、设备模拟和设计方案的保存与恢复。

## 送审

《软件工程与项目实践》 · 第十二组　｜　[全部送审材料](./送审/)

| 材料 | 内容 |
| --- | --- |
| [预答辩 PPT](./送审/SE-Studio-预答辩.pptx?raw=true) · [在线预览 PDF](./送审/SE-Studio-预答辩.pdf) | 共 18 页，PowerPoint 备注栏有逐页讲稿 |
| [演示视频《从圆桌到第一单》](#演示视频) · [下载 1080p 视频](./送审/从圆桌到第一单.mp4?raw=true) | 2 分 40 秒，跟踪一笔订单从需求讨论到三端试用的过程 |
| [工程笔记](./送审/工程笔记/) | [如何进行圆桌会议生成文档](./送审/工程笔记/01-如何进行圆桌会议生成文档.md) · [怎么解决工作包阻塞](./送审/工程笔记/02-怎么解决工作包阻塞.md) · [在不同环境怎么确保生成的产品一致](./送审/工程笔记/03-在不同环境怎么确保生成的产品一致.md) |

### 送审案例项目

| 项目与源码 | 可以体验什么 | 运行与交付记录 |
| --- | --- | --- |
| [**苍穹外卖**](https://github.com/NAKADAO0/sky-takeout) | 顾客选店下单，商家接单配送，管理员审核门店。三端共用订单数据，支付与退款采用本地模拟。 | [V1.0 至 V1.3.1 的五次交付](./送审/苍穹外卖/) · [工作包与 Git 提交](./送审/苍穹外卖/verified-workstreams.csv) |
| [**3D 智能家居工作台**](https://github.com/NAKADAO0/smart-home-3d) | 用 Three.js 布置客厅和卧室，切换俯视布局与观影灯光，保存方案并在重启后加载。 | [V1.0 与 V1.1 的两次交付](./送审/3D智能家居工作台/) · [从文件写入追到提交](./送审/3D智能家居工作台/file-writes.csv) |

预答辩 PPT 和视频以苍穹外卖为例，展示 V1.0 开发过程和 V1.1 首页改版。3D 案例另附[工作台截图](https://github.com/NAKADAO0/smart-home-3d#三步看效果)与[本地试用步骤](https://github.com/NAKADAO0/smart-home-3d#本地试用)。

**苍穹外卖**　[需求规格](./送审/苍穹外卖/01-需求规格说明书.md) · [概要设计](./送审/苍穹外卖/02-概要设计说明书.md) · [详细设计](./送审/苍穹外卖/03-详细设计说明书.md) · [运行记录](./送审/苍穹外卖/workflow-runs.json) · [核对源码](./送审/苍穹外卖/README.md#在本地核对)

**3D 智能家居工作台**　[任务分工](./送审/3D智能家居工作台/README.md#从需求到工作包) · [运行记录](./送审/3D智能家居工作台/workflow-runs.json) · [工作包验证](./送审/3D智能家居工作台/verified-workstreams.csv) · [核对源码](./送审/3D智能家居工作台/README.md#在本地核对)

## 演示视频

**从圆桌到第一单**　·　02:40　·　[下载 1080p MP4](./送审/从圆桌到第一单.mp4?raw=true)　·　[按时间点看演示内容](./送审/README.md#从圆桌到第一单)

https://github.com/user-attachments/assets/6244a5a2-a269-4012-85ef-6aff1d89322d

顾客付完款，商家怎么知道该接哪一单？从第 32 秒的看板设计，到第 1 分 36 秒的代码审查，再到第 2 分 22 秒的商家接单，可以看到同一条需求在三个阶段的样子。Studio 部分按项目记录回放，三端试用使用本地测试数据。

## 工作流程

```mermaid
flowchart LR
    A["输入需求和规则"] --> B["多角色圆桌"]
    B --> C["文档审查与确认"]
    C --> D["任务计划与编排"]
    D --> E["L1 调度工作包"]
    E --> F["L2 并行开发与检查"]
    F --> G["Git 合并与验收"]
    F -. "跨包阻塞" .-> H["SuperAgent 定位责任包"]
    H -. "修复后重新调度" .-> E
```

**圆桌怎样补齐需求？** 苍穹外卖的初稿允许“确认收货”，接口清单却漏了这一步。需求评审指出冲突，负责人确认接口和权限，修订稿才通过。[看圆桌怎样生成三份文档](./送审/工程笔记/01-如何进行圆桌会议生成文档.md)

**哪些工作可以并行？** V1.0 的 17 项任务分成 8 个工作包。基础工程合入后，数据与鉴权、前端界面可以同步开工。订单服务需要用到订单表和购物车，必须等这两项准备好。[看任务依赖](./送审/苍穹外卖/04-任务计划.md)

**出错后谁来修？** WP5 的测试发现支付时限不足 15 分钟。SuperAgent 对照日志和文件归属，定位到 WP3 的时间计算。调试 Agent 修正后，经人工复核，工作流恢复执行。[看阻塞处理过程](./送审/工程笔记/02-怎么解决工作包阻塞.md)

## 快速开始

在已安装 Git、Python 3.11+ 和 Node.js 22 的环境中执行以下命令。Windows 下可使用 PowerShell。

```powershell
git clone https://github.com/NAKADAO0/SE_TeamWork.git
cd SE_TeamWork
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r backend/requirements.txt
python -m backend
```

macOS 和 Linux 用 `source .venv/bin/activate` 激活虚拟环境。启动后打开 [Studio 工作台](http://127.0.0.1:8010/)。如果只想试用生成的外卖系统，请按[案例仓库的启动说明](https://github.com/NAKADAO0/sky-takeout#快速开始)操作。

要让 Agent 实际调用模型，可在项目根目录的本地 `.env` 中设置 `PM_BASE_URL`、`PM_API_KEY` 和 `PM_MODEL`，或选择已登录的本地 CLI。模型配置、单独试跑和浏览器验收见[运行指南](./docs/studio-guide.md)。

## 工程文档

- [圆桌与需求输入](./docs/contracts/scenario-input.md) · [项目基线与需求跟踪](./docs/architecture/chat-delivery.md)
- [执行引擎](./docs/architecture/langgraph-execution-engine.md) · [工作包动态调度](./docs/architecture/rolling-dispatch.md) · [自动恢复与人工接管](./docs/architecture/studio-recovery.md)
- [多组件联调](./docs/architecture/component-runtime.md) · [代码审查缓存](./docs/review-cache.md) · [本地执行边界](./docs/security/sandbox-guardrails.md)
- [网页制作与验收](./docs/studio-web-tools.md) · [发布校验](./docs/architecture/release-and-observability.md) · [OMS 复跑记录](./examples/enterprise-supply-chain-oms/ACCEPTANCE.md)
