"""Tests verifying structured Design QA rendering and placement at the end of detailed design."""
import unittest

from backend.studio.documents import _detailed_design_md, parse_ui_acceptance_items
from backend.studio.stage_proposal import detailed_design_html


SAMPLE_UI_ACCEPTANCE = [
    {
        "title": "可落地验收标准（走查结论）",
        "content": (
            "1.【首屏与信息密度】顾客打开店铺列表页（1280px宽），首屏须同时可见顶部导航、H1「选择店铺」。"
            "操作：加载完成后直接观察。结果：无横向滚动、无内容溢出。（REQ-BIZ-01、REQ-FUNC-04）\n"
            "2.【文字对比度】抽查店铺卡片状态标签与价格 #DC2626。"
            "操作：用对比度工具测量。结果：正文与关键信息≥4.5:1。（REQ-BIZ-05、REQ-AC-08）\n"
            "3.【焦点与操作可达性】键盘Tab走查菜单页。"
            "操作：Tab 遍历并按 Esc 关闭确认框。结果：无焦点丢失。（REQ-FUNC-02、REQ-BIZ-03）\n"
            "4.【窗口缩小】浏览器缩放至200%（1024px）。"
            "操作：走查列表与看板。结果：降为单列且按钮≥36×36px。（REQ-FUNC-02、REQ-AC-02）\n"
            "5.【错误恢复】构造地址为空、重复支付、并发冲突。"
            "操作：触发三类失败。结果：红字聚焦且状态一致。（REQ-BIZ-02、REQ-AC-06、REQ-AC-07）"
        ),
        "requirement_ids": [
            "REQ-BIZ-01",
            "REQ-BIZ-02",
            "REQ-BIZ-03",
            "REQ-BIZ-05",
            "REQ-FUNC-02",
            "REQ-FUNC-04",
            "REQ-AC-02",
            "REQ-AC-06",
            "REQ-AC-07",
            "REQ-AC-08",
        ],
    }
]


def _make_state():
    return {
        "spec": {"product": {"name": "苍穹外卖"}},
        "detailed_design": {
            "title": "苍穹外卖 Web 系统 详细设计说明书",
            "summary": "详细设计摘要",
            "introduction": {"purpose": "验证设计 QA 位置与结构", "terms": []},
            "overview": {"scope": "三端外卖闭环", "dependencies": []},
            "entities": [{"name": "orders", "description": "订单表", "fields": [{"name": "id", "type": "INTEGER", "required": True, "description": "主键"}]}],
            "interfaces": [{"name": "健康检查", "path": "GET /health", "input_params": [], "output_result": "200 ok", "error_codes": []}],
            "flows": [{"name": "下单流程", "steps": ["校验", "落库"], "exception_branches": []}],
            "db_ddl": [{"table": "orders", "sql": "CREATE TABLE orders (id INTEGER);", "indexes": []}],
            "api_contracts": [{"name": "health", "method": "GET", "path": "/health"}],
            "smoke_scenarios": [{"name": "SCEN-01", "steps": []}],
            "ui_acceptance": SAMPLE_UI_ACCEPTANCE,
        },
    }


class TestDesignQaLayout(unittest.TestCase):
    def test_parse_ui_acceptance_items_extracts_five_rows(self):
        rows = parse_ui_acceptance_items(SAMPLE_UI_ACCEPTANCE)
        self.assertEqual(len(rows), 5)
        self.assertEqual([r["dimension"] for r in rows], [
            "首屏与信息密度",
            "文字对比度",
            "焦点与操作可达性",
            "窗口缩小",
            "错误恢复",
        ])
        self.assertEqual(rows[0]["index"], "UI-QA-01")
        self.assertIn("REQ-BIZ-01", rows[0]["reqs"])
        self.assertNotEqual(rows[0]["operation"], "-")
        self.assertNotEqual(rows[0]["expected"], "-")

    def test_markdown_places_structured_qa_table_at_end(self):
        md, ready, _ = _detailed_design_md(_make_state())
        self.assertTrue(ready)
        qa_heading = "## 设计 QA · 界面验收标准"
        self.assertIn(qa_heading, md)
        self.assertIn("| 编号 | 检查维度 | 验收要求 | 操作方法 | 预期结果 | 关联需求 |", md)
        pos_flow = md.index("## 5. 处理流程与核心逻辑")
        pos_contract = md.index("## 7. 机器契约与冒烟场景")
        pos_qa = md.index(qa_heading)
        self.assertGreater(pos_qa, pos_flow)
        self.assertGreater(pos_qa, pos_contract)

    def test_html_places_structured_qa_table_after_flows(self):
        html = detailed_design_html(_make_state())
        pos_flow = html.index("<h2>5. 处理流程与核心逻辑</h2>")
        pos_qa = html.index("<h2>设计 QA · 界面验收标准</h2>")
        self.assertGreater(pos_qa, pos_flow)
        self.assertIn("<th>检查维度</th><th>验收要求</th><th>操作方法</th><th>预期结果</th><th>关联需求</th>", html)
        self.assertIn("首屏与信息密度", html)
        self.assertIn("错误恢复", html)


if __name__ == "__main__":
    unittest.main()
