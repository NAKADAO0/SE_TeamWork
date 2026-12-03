export const PRIMITIVE_META = {
  context: { code: "CTX", label: "Context Node", short: "Context", bg: "#eff6ff", color: "#1d4ed8", border: "#93c5fd" },
  generator: { code: "GEN", label: "Generator Node", short: "Generator", bg: "#ecfdf5", color: "#047857", border: "#6ee7b7" },
  verifier: { code: "GATE", label: "Gate / Verifier", short: "Gate", bg: "#eef2ff", color: "#4338ca", border: "#a5b4fc" },
  reflection: { code: "LOOP", label: "Reflection Loop", short: "Reflection", bg: "#fffbeb", color: "#b45309", border: "#fcd34d" },
  hitl: { code: "HITL", label: "Human-in-the-Loop", short: "HITL Gate", bg: "#fdf2f8", color: "#be185d", border: "#f9a8d4" },
};

export const STATUS_META = {
  waiting: { label: "待处理", dot: "#94a3b8" },
  running: { label: "运行中", dot: "#2563eb" },
  active: { label: "运行中", dot: "#2563eb" },
  done: { label: "门禁通过", dot: "#16a34a" },
  retrying: { label: "自愈重试中", dot: "#eab308" },
  awaiting_approval: { label: "待人工审批", dot: "#f97316" },
  blocked: { label: "待人工审批", dot: "#f97316" },
  paused: { label: "已暂停", dot: "#f97316" },
  rejected: { label: "已打回", dot: "#ef4444" },
  failed: { label: "彻底失败", dot: "#dc2626" },
};

export const DEFAULT_CONFIG_BY_PRIMITIVE = {
  context: { scope_paths: "backend/**, frontend/**", token_budget: 12000, include_contracts: true },
  generator: { prompt_template: "se-custom-generator@v1", target_model: "deepseek-chat", output_rule: "src/**" },
  verifier: { verify_command: "python -m pytest -q", coverage_threshold: 80, fail_fast: true },
  reflection: { max_retries: 3, fallback_strategy: "escalate_to_hitl" },
  hitl: { approver_role: "项目负责人", timeout_policy: "suspend_until_approved", editable_scope: "all_generated_artifacts" },
};

export const CONFIG_FIELD_META = {
  scope_paths: { label: "上下文检索目录范围", type: "text" },
  token_budget: { label: "Token 预算上限", type: "number" },
  include_contracts: { label: "注入全局接口与 Schema 契约", type: "checkbox" },
  prompt_template: { label: "提示词模板 ID", type: "text" },
  target_model: { label: "目标生成模型", type: "text" },
  output_rule: { label: "产物输出路径规则", type: "text" },
  verify_command: { label: "Shell 门禁校验命令", type: "text" },
  coverage_threshold: { label: "单测覆盖率阈值 (%)", type: "number" },
  max_retries: { label: "最大自愈重试次数 (Max Retries)", type: "number" },
  fallback_strategy: { label: "自愈耗尽降级策略", type: "text" },
  fail_fast: { label: "门禁失败立即阻断合并", type: "checkbox" },
  approver_role: { label: "审批角色", type: "text" },
  timeout_policy: { label: "挂起超时策略", type: "text" },
  editable_scope: { label: "在线可编辑范围", type: "text" },
};
