# 10 · 我们的圆桌会议是怎么开的

> 体裁：机制深解 + 实战流程笔记
> 溯源：[`backend/studio/roundtable.py`](../../backend/studio/roundtable.py)、[`backend/studio/prompts.py`](../../backend/studio/prompts.py)、[`backend/studio/stage_proposal.py`](../../backend/studio/stage_proposal.py)、[`docs/sky-takeout-v1.2/01-requirements_spec.md`](../../docs/sky-takeout-v1.2/01-requirements_spec.md)

同一个外卖系统，产品 Agent 关心商家从哪里接单，交互设计 Agent 关心页面怎么排，设计 QA 还要追问窄屏能不能用。圆桌把这些意见放在一起，记录谁引用了哪份方案、为什么采纳，以及哪些问题需要负责人决定。

---

## 一、会议室里坐着哪些角色？（`LAB1_TEAM`）

[角色表](../../backend/studio/roundtable.py)定义了 **11 个具名角色**。协调 Agent 按议题安排发言，每个阶段只需要其中一部分角色。

| 类别 | 角色 | 职责定位 |
| :--- | :--- | :--- |
| **会务主持** | 协调 Agent（`coordinator`） | 主持议题、安排并行与接力批次并收束提案 |
| **独立把关** | 评审 Agent（`reviewer`） | 独立复核结论、证据和阻断项（不参与写提案） |
| **需求与产品** | 需求 Agent（`requirements`）、产品 Agent（`product`）、交互设计 Agent（`interaction`）、设计 QA Agent（`design_qa`） | 范围边界、业务规则、页面状态与可用性走查 |
| **架构与交付** | 架构 Agent（`architect`）、规划 Agent（`planner`）、开发 Agent（`developer`）、测试 Agent（`tester`）、交付 Agent（`delivery`） | 数据约束、接口契约、实施依赖、异常场景与交接资料 |

> 小细节：`prompts.py` 还会按阶段动态切换更细的视角（例如需求阶段的“业务分析 / 用户代表 / 验收分析”，架构阶段的“系统架构 / 技术可行性 / 安全与隐私”），并且**单独存放**，绝不篡改下游 PM 规划与代码审查的 Prompt。

---

## 二、一场圆桌会议完整怎么跑？（8 个步骤）

```text
原始需求材料
   ↓ ① 输入简报（逐字引用原文 + 仅真关键歧义追问 1 个问题）
   ↓ ② 协调人排议程（Agenda：分批并行 + 有依赖接力）
   ↓ ③ 首轮独立提案（replies=[]，必须给具体设计）
   ↓ ④ 交叉引用评议（必须引用 reply_targets 的精确提案 ID）
   ↓ ⑤ 有互斥方案时表决（ballot：独立投票，平票不算共识）
   ↓ ⑥ 主持人收束汇总（逐条写采纳 / 拒绝 / 待补证据 + 最多 5 个真问题）
   ↓ ⑦ 独立审查（blocking 才阻断，普通建议只标 warning）
   ↓ ⑧ 阶段确认（人工确认、退回修订，或按授权由 SuperAgent 确认）→ 下一阶段
```

整个会议会依次推进三个正式设计阶段：**`requirements`（需求分析） → `product`（产品设计） → `architecture`（系统架构）**，每个阶段各自产出版本化 Proposal，**分别确认**。

---

## 三、开会时真正好用的 6 条硬规则

### 1. 排议程防乱点名（`Agenda` 校验）
- `batches` 最多 `7` 批，**至少 2 位不同成员参与，每人只分派一次，每组不能为空**；
- 同批成员**独立并行**提案，有前置依赖的放后续批次接力；
- Prompt 里特别加了防呆警告：**`coordinator` 和 `reviewer` 绝对不能被写进 `batches`**，否则整轮作废。

### 2. 输入简报先分“事实”和“猜测”（`InputBrief`）
- `confirmed_facts` 必须附带 `material_id` 和**逐字原文片段 `quote`**；
- 团队推测和委托事项只能进 `assumptions`，不能冒充用户已确认的事实；
- 只有当材料不足以判断目标用户、核心场景、首版边界，且不同解释会明显改变项目方向时，才抛出**最值得问的 1 个澄清问题**（`clarification`）。

### 3. 禁止“光挑刺不干活”，也禁止“泛泛附和”
- 首轮提案 `replies=[]`，但 `sections` 至少要有一节**可落地的具体设计**，不能只列风险和问题；
- 交叉评议阶段，只要存在同伴发言（`reply_targets`），就**必须引用至少一个精确提案 ID**，标明 `agree / object / supplement`，并且写清“对方的哪个具体论点让我调整了自己的方案（`change`）”。

### 4. 有实质分歧可以发起正式表决（`ballot`）
- 当出现互斥方案时，角色可附带 `alternatives`（`issue` + 互斥 `options`）；
- 独立投票时 `counts[0]` 固定代表“全部否决”，后续从 `1` 起对应各选项；
- 硬规则：**平票、全部否决及未过半的事项，绝不允许写成“已达成共识”。**

### 5. 主持人收束必须给理由，且不能把鸡毛蒜皮甩给用户
- 每个实际提案都必须有明确处置：`accepted`（采纳）、`rejected`（拒绝）或 `needs_evidence`（待补证据），并附带 `reason`；
- 普通默认细节由团队自行决定并记入 `ai_decisions`；
- 真正阻止阶段推进的 `decision_requests` **最多 5 个**，且要求带稳定英文 `topic_key`（跨轮不换词重复问！）。

### 6. 设计 QA 走查：只有“被采纳”的检查项才变硬约束
- 产品阶段引入 `design_qa` 对照初稿做可用性、焦点、窗口缩小与错误恢复走查；
- `roundtable.py` 中的 `design_checks()` 明确规定：**只有主持人标记为 `accepted` 的 `design_qa` 提案**，才会提取进 `ui_acceptance` 并一路传给详细设计与代码生成。

---

## 四、角色记忆隔离与防“意见被覆盖”

1. **按 Run 隔离的公开记忆（`remember` / `role_memories`）**：
   - 每个角色的发言只在本 Run 内与节点成功同事务写入；
   - 每个角色最多保留最近 **`MEMORY_LIMIT = 8`** 条公开发言（含摘要、最多 3 节正文、最多 3 条回应），控制上下文长度又保持前后连贯。
2. **上下文拼装（`model_context`）**：
   - 只注入本阶段及上游的 `roundtable_messages`（人工发言）、当前角色自己的 `role_memory`，以及上游已人工确认的 `approved_outcomes`（含“你上次提案是被采纳还是被拒绝”）。
3. **人工意见晚于 Proposal 的保护**：
   - 在进行中的模型调用返回后，后续调用会读取最新人工意见；
   - 如果人工意见的提交时间晚于当前 Proposal，必须先纳入修订生成新版本后才能确认，防止负责人“拍板确认了一份没包含自己新意见的旧稿”。

---

## 五、苍穹外卖圆桌的一段历史记录

下面的“第三轮、第四轮”沿用历史文档中角色发言的原称。PPT 第 4 页使用的是单次讨论的内部编号。V1.0 产品设计讨论经历了第 0 轮独立提案和第 1 轮评议，随后进入独立审查。[查看这次实际讨论](./11-苍穹外卖从圆桌到验收.md)

在 [`docs/sky-takeout-v1.2/01-requirements_spec.md`](../../docs/sky-takeout-v1.2/01-requirements_spec.md) §6 中，能直接看到真实的圆桌收束记录：

- **需求 Agent 第 3 轮**（采纳）：依据用户对“多店铺列表、维持 MVP 裁剪”的两项答复定稿需求基线，沿用状态机、模拟支付、价格快照；
- **产品 Agent 第 3 轮**（采纳）：落实多店铺模型，细化顾客端店铺列表、跨店加购拦截与按店分组结算流程；
- **需求 Agent 第 4 轮**（采纳）：**显式评议产品第 3 轮提案**，补充顾客取消订单可观察口径与店铺列表可见性规则；
- **产品 Agent 第 4 轮**（采纳）：输出顾客端页面状态与交互流程定稿，并将 `store_id` 归属列为实现细节、不新增多余验收条目。

每一轮谁说了什么、引用了哪份提案、为什么采纳、哪些留给人工拍板，最后都会通过 `stage_proposal.py` 渲染成带完整审核记录的 HTML 提案书（`proposal_html`），**随时可以回查对账。**
