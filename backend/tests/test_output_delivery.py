"""成果接收资格与交付回执业务规则验收测试。

场景：同名机构「绿野生态研究院」同时参与两个合作项目，
甲项目 6 月结束、乙项目全年在期。验证：
  1. 登记员按真实合作项目登记成果接收资格（交付窗口）；
  2. 甲项目先提交成果再结题，确认登记出具接收回执；
  3. 结题前已提交、审核中遇上结题的在途交付，从成果回执入口继续；
  4. 拿乙项目的资格补交甲项目的新成果被拒收（不得借用另一项目窗口）；
  5. 结题后未经收件的新交付不得冒用结题前资格，转结题补件；
  6. 同项目同一笔交付重复提交只生效一次，可核对原接收号；
  7. 已接收成果冻结合作条件，续约/改窗口不改变原接收年月。

直接运行：python3 backend/tests/test_output_delivery.py
"""
from __future__ import annotations

import copy
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import service_for
from app.services.base import BusinessRuleError
from app.store import store

ORG = "绿野生态研究院"
PROJECT_A = "验收-甲合作项目（6月结束）"
PROJECT_B = "验收-乙合作项目（全年在期）"
ELIG_A = "ZG-TEST-A-01"
ELIG_B = "ZG-TEST-B-01"


def _reset_tables() -> None:
    """清空本场景涉及的表，保证测试可重复执行。"""
    for module in ("cooperation_project", "output_eligibility",
                   "research_output", "output_receipt"):
        store.rows(module).clear()


TABLES = ("cooperation_project", "output_eligibility",
          "research_output", "output_receipt")


def _create_project(name: str, period: str, status: str) -> dict:
    svc = service_for("cooperation_project")
    project, missing = svc.create_entry({
        "项目名称": name,
        "合作机构": ORG,
        "项目周期": period,
        "负责人": f"{name}负责人",
        "项目状态": status,
    })
    assert not missing, missing
    project["status"] = status
    project["pending"] = status != "已结题"
    return project


def _create_eligibility(no: str, project: str, start: str, end: str) -> dict:
    svc = service_for("output_eligibility")
    row, missing = svc.create_entry({
        "资格编号": no,
        "归属项目": project,
        "合作机构": ORG,
        "窗口开放日期": start,
        "窗口截止日期": end,
        "资格状态": "待发布",
        "登记人": "验收登记员",
    })
    assert not missing, missing
    row, message = svc.run_action(row["id"], "确认发布")
    assert row is not None, message
    return row


def _create_output(title: str, project: str, eligibility: str = "",
                   submitted_at: str = "") -> tuple[dict | None, list[str]]:
    svc = service_for("research_output")
    values = {
        "成果标题": title,
        "研究主题": f"{title}主题",
        "作者团队": ORG,
        "归属项目": project,
        "合作机构": ORG,
        "关联资格": eligibility,
        "备注说明": "验收测试交付",
    }
    if submitted_at:
        values["提交日期"] = submitted_at
    try:
        return svc.create_entry(values)
    except BusinessRuleError as exc:
        # 业务规则违规与必填缺失统一成 (None, 原因列表)，方便断言
        return None, [str(exc)]


class TestOutputDeliveryAcceptance(unittest.TestCase):
    """同名机构两项目：甲6月结束、乙在期的端到端验收。"""

    def setUp(self) -> None:
        # store 是进程级单例，先快照种子数据，tearDown 还原，避免污染其他测试
        self._snapshot = {
            module: copy.deepcopy(store.rows(module)) for module in TABLES
        }
        _reset_tables()
        # 甲项目：周期到 6 月底，场景开始时已结题；乙项目：全年在期
        _create_project(PROJECT_A, "2026-01-01 至 2026-06-30", "已结题")
        _create_project(PROJECT_B, "2026-01-01 至 2026-12-31", "进行中")
        _create_eligibility(ELIG_A, PROJECT_A, "2026-01-01", "2026-06-30")
        _create_eligibility(ELIG_B, PROJECT_B, "2026-01-01", "2026-12-31")
        self.research = service_for("research_output")
        self.receipt_svc = service_for("output_receipt")

    def tearDown(self) -> None:
        for module in TABLES:
            store.rows(module)[:] = copy.deepcopy(self._snapshot[module])

    # 1. 资格按项目独立登记，窗口互不借用
    def test_eligibility_bound_to_real_project(self):
        rows = store.rows("output_eligibility")
        self.assertEqual(len(rows), 2)
        a = next(r for r in rows if r["资格编号"] == ELIG_A)
        b = next(r for r in rows if r["资格编号"] == ELIG_B)
        self.assertEqual(a["归属项目"], PROJECT_A)
        self.assertEqual(b["归属项目"], PROJECT_B)
        self.assertEqual(a["合作机构"], b["合作机构"])  # 同名机构
        self.assertEqual(a["资格状态"], "在期")

    def test_reject_nonexistent_project_and_org_mismatch(self):
        entry, missing = _create_output("无归属项目成果", "不存在的项目X")
        self.assertIsNone(entry)
        self.assertTrue(any("真实合作项目" in m for m in missing))

        svc = self.research
        try:
            bad = svc.create_entry({
                "成果标题": "机构不符成果",
                "研究主题": "主题",
                "作者团队": "其他团队",
                "归属项目": PROJECT_B,
                "合作机构": "别家研究院",  # 与乙项目登记机构不一致
            })
            problems = bad[1]
        except BusinessRuleError as exc:
            problems = [str(exc)]
        self.assertTrue(any("合作机构" in m for m in problems))

    # 2. 甲先提交（结题前）再结题：在途交付走回执，续办沿用冻结条件
    def test_in_flight_delivery_continues_from_receipt(self):
        entry, missing = _create_output(
            "甲项目期末在途成果", PROJECT_A, ELIG_A, submitted_at="2026-06-25")
        self.assertIsNotNone(entry, missing)
        output_id = entry["id"]

        # 确认登记时项目已结题，但提交于结题前 -> 在途接收回执
        confirmed, message = self.research.run_action(output_id, "确认登记")
        self.assertIsNotNone(confirmed, message)
        self.assertEqual(confirmed["交付状态"], "在途交付待续办")
        receipt_no = confirmed["接收回执"]
        self.assertTrue(receipt_no)
        self.assertEqual(confirmed["接收年月"], "2026-06")  # 按原合作期冻结

        receipt = next(r for r in store.rows("output_receipt")
                       if r["回执编号"] == receipt_no)
        self.assertEqual(receipt["回执类型"], "成果接收回执")
        self.assertEqual(receipt["处理状态"], "在途")
        self.assertEqual(receipt["冻结窗口截止"], "2026-06-30")

        # 成果组从成果回执入口继续本次在途交付
        done, msg = self.receipt_svc.run_action(receipt["id"], "继续在途交付")
        self.assertIsNotNone(done, msg)
        self.assertEqual(done["处理状态"], "已接收")
        refreshed = store.find("research_output", output_id)
        self.assertEqual(refreshed["status"], "已登记")
        self.assertEqual(refreshed["交付状态"], "在途续办已接收")
        # 续办不改变原接收年月
        self.assertEqual(refreshed["接收年月"], "2026-06")

    # 3. 拿乙的资格补交甲的新成果：归属不一致，直接拒收且不出回执
    def test_cannot_borrow_sibling_project_window(self):
        entry, missing = _create_output(
            "试图借用乙窗口的甲成果", PROJECT_A, submitted_at="2026-06-20")
        self.assertIsNotNone(entry, missing)

        # 强行挂上乙项目的资格再确认
        entry["关联资格"] = ELIG_B
        refused, message = self.research.run_action(entry["id"], "确认登记")
        self.assertIsNone(refused)
        self.assertIn("不得借用另一项目的开放日期", message)
        # 拒收不出具任何回执
        self.assertFalse(
            any(r.get("关联成果ID") == entry["id"]
                for r in store.rows("output_receipt"))
        )

    # 4. 结题后未经收件的新交付：不得冒用结题前资格，转结题补件
    def test_post_closure_new_delivery_becomes_supplement(self):
        entry, missing = _create_output(
            "甲结题后的新成果", PROJECT_A, ELIG_A, submitted_at="2026-11-10")
        self.assertIsNotNone(entry, missing)

        confirmed, message = self.research.run_action(entry["id"], "确认登记")
        self.assertIsNotNone(confirmed, message)
        self.assertEqual(confirmed["status"], "待补件")
        receipt = next(r for r in store.rows("output_receipt")
                       if r.get("关联成果ID") == entry["id"])
        self.assertEqual(receipt["回执类型"], "结题补件回执")
        self.assertEqual(receipt["处理状态"], "补件中")
        self.assertIn("结题补件", message)

    # 5. 乙项目窗口内正常接收
    def test_active_project_normal_acceptance(self):
        entry, missing = _create_output("乙项目常规成果", PROJECT_B, ELIG_B)
        self.assertIsNotNone(entry, missing)
        confirmed, message = self.research.run_action(entry["id"], "确认登记")
        self.assertIsNotNone(confirmed, message)
        self.assertEqual(confirmed["status"], "已登记")
        self.assertEqual(confirmed["接收年月"], date.today().strftime("%Y-%m"))
        receipt = next(r for r in store.rows("output_receipt")
                       if r["回执编号"] == confirmed["接收回执"])
        self.assertEqual(receipt["回执类型"], "成果接收回执")
        self.assertEqual(receipt["处理状态"], "已接收")
        self.assertEqual(receipt["项目负责人"], f"{PROJECT_B}负责人")

    # 6. 同项目同一笔交付重复提交只生效一次，续办可核对原接收号
    def test_duplicate_delivery_single_effect_with_receipt_no(self):
        entry, missing = _create_output("唯一交付一笔", PROJECT_B, ELIG_B)
        self.assertIsNotNone(entry, missing)
        confirmed, _ = self.research.run_action(entry["id"], "确认登记")
        original_receipt = confirmed["接收回执"]

        # 再次提交同一项目同一标题成果 -> 拒绝并回传原接收回执号
        dup, problems = _create_output("唯一交付一笔", PROJECT_B, ELIG_B)
        self.assertIsNone(dup)
        self.assertTrue(any(original_receipt in p for p in problems))

        # 对已登记成果重复确认登记 -> 幂等，不产生第二条回执
        again, message = self.research.run_action(entry["id"], "确认登记")
        self.assertIsNotNone(again)
        self.assertIn(original_receipt, message)
        receipt_count = sum(
            1 for r in store.rows("output_receipt")
            if r.get("关联成果ID") == entry["id"]
        )
        self.assertEqual(receipt_count, 1)

    # 7. 续约/改窗口不改变已接收成果的原接收年月与冻结条件
    def test_renewal_does_not_change_frozen_receipt(self):
        entry, _ = _create_output("冻结条件成果", PROJECT_B, ELIG_B)
        confirmed, _ = self.research.run_action(entry["id"], "确认登记")
        receipt_no = confirmed["接收回执"]
        frozen_month = confirmed["接收年月"]

        # 事后续约：项目周期延长、资格窗口改到明年
        project = next(r for r in store.rows("cooperation_project")
                       if r["项目名称"] == PROJECT_B)
        project["项目周期"] = "2026-01-01 至 2027-12-31"
        eligibility = next(r for r in store.rows("output_eligibility")
                           if r["资格编号"] == ELIG_B)
        eligibility["窗口开放日期"] = "2027-01-01"
        eligibility["窗口截止日期"] = "2027-12-31"

        refreshed = store.find("research_output", entry["id"])
        receipt = next(r for r in store.rows("output_receipt")
                       if r["回执编号"] == receipt_no)
        self.assertEqual(refreshed["接收年月"], frozen_month)
        self.assertEqual(receipt["接收年月"], frozen_month)
        self.assertEqual(receipt["冻结窗口截止"], "2026-12-31")
        self.assertEqual(receipt["冻结项目周期"], "2026-01-01 至 2026-12-31")

    # 8. 缺少资格或资格停用，确认登记被拒
    def test_missing_or_inactive_eligibility_rejected(self):
        entry, _ = _create_output("未选资格成果", PROJECT_B)
        refused, message = self.research.run_action(entry["id"], "确认登记")
        self.assertIsNone(refused)
        self.assertIn("成果接收资格", message)

        entry2, _ = _create_output("停用资格成果", PROJECT_B, ELIG_B)
        self.assertIsNotNone(entry2)
        eligibility = next(r for r in store.rows("output_eligibility")
                           if r["资格编号"] == ELIG_B)
        svc = service_for("output_eligibility")
        svc.run_action(eligibility["id"], "停用资格")
        refused2, message2 = self.research.run_action(entry2["id"], "确认登记")
        self.assertIsNone(refused2)
        self.assertIn("不在期", message2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
