"""研究成果领域服务：合作机构成果交付、接收资格校验与业务回执。

业务规则：
  1. 成果必须归属到真实合作项目；同名机构在两个项目里的成果按归属项目核对，
     不能借用另一项目的开放窗口。
  2. 确认登记必须引用一条「在期」的成果接收资格，且资格的归属项目、合作机构
     与成果一致，否则直接拒收（不出具回执）。
  3. 资格窗口有效则出具「成果接收回执」；项目已结题后的新交付不得冒用结题前
     资格，转「结题补件回执」。
  4. 结题前已提交、审核尚未结束即遇上结题的在途交付，成果组从回执入口继续，
     沿用接收时冻结的合作条件与接收年月。
  5. 同一项目同一笔交付重复提交只生效一次，续办时凭原接收回执号核对。
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from app.store import store
from app.services.base import BaseModuleService, BusinessRuleError

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _parse_iso(value: Any) -> date | None:
    text = str(value or "").strip()
    match = _ISO_DATE.search(text)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(0), "%Y-%m-%d").date()
    except ValueError:
        return None


def _project_end_date(project: dict[str, Any]) -> date | None:
    """项目周期形如「2026-01-01 至 2026-06-30」，取其中最后一个日期为期末。"""
    dates = _ISO_DATE.findall(str(project.get("项目周期", "")))
    if not dates:
        return None
    try:
        return datetime.strptime(dates[-1], "%Y-%m-%d").date()
    except ValueError:
        return None


class ResearchOutputService(BaseModuleService):
    MODULE = "research_output"
    ENTITY = "研究产出"
    OPERATION_TERM = "确认登记"
    LIST_FIELDS = [
        "成果标题", "研究主题", "作者团队", "发表渠道", "发表年份", "引用次数",
        "登记人", "归属项目", "合作机构", "关联资格", "提交日期", "接收年月",
        "交付状态", "接收回执", "备注说明",
    ]
    REQUIRED_FIELDS = ["成果标题", "研究主题", "作者团队", "归属项目", "合作机构"]
    STATUS_ORDER = ["待登记", "已登记", "已发表", "已引用", "待补件"]
    ACTION_RULES = {"确认登记": "已登记", "标记发表": "已发表", "记录引用": "已引用", "转结题补件": "待补件"}
    NEGATIVE_ACTIONS = ["转结题补件"]

    # ------------------------------------------------------------------ 提交
    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        project = self._find_project(str(values.get("归属项目", "")))
        if project is None:
            raise BusinessRuleError(
                f"归属项目「{values.get('归属项目')}」不存在，请选择真实合作项目")
        if str(values.get("合作机构", "")).strip() != str(project.get("合作机构", "")).strip():
            raise BusinessRuleError(
                f"合作机构「{values.get('合作机构')}」与项目「{project.get('项目名称')}」"
                f"登记的合作机构「{project.get('合作机构')}」不一致，成果归属无法核对"
            )

        # 项目内同一笔交付（同项目同标题）重复提交只生效一次
        duplicate = self._find_duplicate(
            str(values.get("归属项目", "")), str(values.get("成果标题", ""))
        )
        if duplicate is not None:
            receipt_no = duplicate.get("接收回执") or "（尚未出具回执）"
            raise BusinessRuleError(
                f"该交付在项目「{values.get('归属项目')}」内已提交过（成果 #{duplicate['id']}），"
                f"重复提交不重复生效，原接收回执号：{receipt_no}"
            )

        # 提交阶段若已指定资格，先做归属核对，杜绝拿另一项目的窗口占位
        eligibility_no = str(values.get("关联资格") or "").strip()
        if eligibility_no:
            eligibility = self._find_eligibility(eligibility_no)
            problem = self._eligibility_problem(eligibility, project, str(values.get("合作机构") or ""))
            if problem:
                raise BusinessRuleError(problem)

        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        entry["提交日期"] = str(values.get("提交日期") or date.today().isoformat())
        entry["接收年月"] = ""
        entry["交付状态"] = "已提交待审核"
        entry["接收回执"] = ""
        rows.append(entry)
        return entry, []

    # ------------------------------------------------------------------ 动作
    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action != "确认登记":
            return super().run_action(entry_id, action)

        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        # 幂等：已经确认登记的成果重复确认只生效一次，回传原接收回执号
        if entry.get("接收回执") and entry.get("status") in ("已登记", "已发表", "已引用"):
            return entry, (
                f"成果已确认登记，重复操作不重复生效，原接收回执号：{entry['接收回执']}，"
                f"原接收年月：{entry.get('接收年月') or '—'}"
            )

        project = self._find_project(str(entry.get("归属项目", "")))
        if project is None:
            return None, f"归属项目「{entry.get('归属项目')}」不存在，无法校验接收资格"

        eligibility_no = str(entry.get("关联资格") or "").strip()
        if not eligibility_no:
            return None, "缺少成果接收资格：请按真实合作项目选择适用的交付窗口后再确认登记"
        eligibility = self._find_eligibility(eligibility_no)
        if eligibility is None:
            return None, f"成果接收资格「{eligibility_no}」不存在，请选择已登记的在期资格"
        problem = self._eligibility_problem(eligibility, project, str(entry.get("合作机构") or ""))
        if problem:
            # 资格不符（含借用同名机构另一项目窗口）一律拒收，不出具回执
            return None, problem

        today = date.today()
        submitted_at = _parse_iso(entry.get("提交日期")) or today
        project_closed = str(project.get("status", "")) == "已结题"
        project_end = _project_end_date(project)

        # 结题后才出现的新交付（提交时间晚于合作期末）：不得冒用结题前的接收资格
        is_post_closure_delivery = project_closed and (
            project_end is None or submitted_at > project_end
        )
        # 结题前已提交、审核中遇上结题：属于在途交付，沿用原合作条件
        is_in_flight = project_closed and not is_post_closure_delivery

        window_open = _parse_iso(eligibility.get("窗口开放日期"))
        window_close = _parse_iso(eligibility.get("窗口截止日期"))
        window_valid = (
            window_open is not None and window_close is not None
            and window_open <= today <= window_close
        )

        if is_post_closure_delivery:
            receipt = self._issue_receipt(
                entry, project, eligibility,
                receipt_type="结题补件回执", receipt_status="补件中",
                receive_month=submitted_at.strftime("%Y-%m"),
                note="项目结题归档后的新交付，不得冒用结题前接收资格，转结题补件",
            )
            entry["status"] = "待补件"
            entry["pending"] = True
            entry["abnormal"] = True
            entry["交付状态"] = "转结题补件"
            entry["接收年月"] = receipt["接收年月"]
            entry["接收回执"] = receipt["回执编号"]
            return entry, (
                f"项目「{project.get('项目名称')}」已结题，该笔交付提交于结题之后，"
                f"不予正式接收，已出具结题补件回执 {receipt['回执编号']}，由项目负责人按归属接办"
            )

        if not is_in_flight and not window_valid:
            return None, (
                f"资格「{eligibility_no}」交付窗口未在期"
                f"（开放 {eligibility.get('窗口开放日期')} ~ 截止 {eligibility.get('窗口截止日期')}），"
                "当前不能确认登记"
            )

        # 正式接收：冻结接收时适用的合作条件，续约/改窗口都不影响本回执
        if is_in_flight:
            receipt = self._issue_receipt(
                entry, project, eligibility,
                receipt_type="成果接收回执", receipt_status="在途",
                receive_month=submitted_at.strftime("%Y-%m"),
                note="合作期末提交、审核中项目结题的在途交付，按原合作条件冻结，待成果组续办",
            )
            entry["交付状态"] = "在途交付待续办"
            entry["pending"] = True
            entry["接收年月"] = receipt["接收年月"]
            entry["接收回执"] = receipt["回执编号"]
            return entry, (
                f"成果属结题前已提交的在途交付，已出具在途接收回执 {receipt['回执编号']}，"
                "请成果组从成果回执入口继续本次交付"
            )

        receipt = self._issue_receipt(
            entry, project, eligibility,
            receipt_type="成果接收回执", receipt_status="已接收",
            receive_month=today.strftime("%Y-%m"),
            note="交付窗口内正式接收",
        )
        entry["status"] = "已登记"
        entry["pending"] = True
        entry["abnormal"] = False
        entry["交付状态"] = "已接收"
        entry["接收年月"] = receipt["接收年月"]
        entry["接收回执"] = receipt["回执编号"]
        return entry, f"成果接收资格校验通过，已出具成果接收回执 {receipt['回执编号']}"

    # ------------------------------------------------------------------ 辅助
    def _find_project(self, project_name: str) -> dict[str, Any] | None:
        for row in store.rows("cooperation_project"):
            if str(row.get("项目名称", "")).strip() == project_name.strip():
                return row
        return None

    def _find_eligibility(self, eligibility_no: str) -> dict[str, Any] | None:
        for row in store.rows("output_eligibility"):
            if str(row.get("资格编号", "")).strip() == eligibility_no.strip():
                return row
        return None

    def _find_duplicate(self, project_name: str, title: str) -> dict[str, Any] | None:
        for row in store.rows(self.MODULE):
            if (
                str(row.get("归属项目", "")).strip() == project_name.strip()
                and str(row.get("成果标题", "")).strip() == title.strip()
            ):
                return row
        return None

    def _eligibility_problem(
        self,
        eligibility: dict[str, Any] | None,
        project: dict[str, Any],
        org_name: str,
    ) -> str | None:
        """资格归属核对：项目、机构必须一致且资格在期，任一不符即返回拒收原因。"""
        if eligibility is None:
            return None  # 未提供资格由调用方区分提示
        if str(eligibility.get("资格状态", "")) != "在期":
            return f"资格「{eligibility.get('资格编号')}」状态为{eligibility.get('资格状态')}，不在期不可使用"
        if str(eligibility.get("归属项目", "")).strip() != str(project.get("项目名称", "")).strip():
            return (
                f"资格「{eligibility.get('资格编号')}」归属项目为「{eligibility.get('归属项目')}」，"
                f"与成果归属项目「{project.get('项目名称')}」不一致：同名机构不得借用另一项目的开放日期"
            )
        if str(eligibility.get("合作机构", "")).strip() != org_name.strip():
            return (
                f"资格「{eligibility.get('资格编号')}」登记机构为「{eligibility.get('合作机构')}」，"
                f"与提交机构「{org_name}」不一致"
            )
        return None

    def _issue_receipt(
        self,
        entry: dict[str, Any],
        project: dict[str, Any],
        eligibility: dict[str, Any],
        *,
        receipt_type: str,
        receipt_status: str,
        receive_month: str,
        note: str,
    ) -> dict[str, Any]:
        rows = store.rows("output_receipt")
        next_seq = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        receipt_no = f"JS-{date.today().year}-{next_seq:04d}"
        receipt = {
            "id": next_seq,
            "回执编号": receipt_no,
            "回执类型": receipt_type,
            "成果标题": entry.get("成果标题", ""),
            "归属项目": project.get("项目名称", ""),
            "合作机构": entry.get("合作机构", ""),
            "接收年月": receive_month,
            "关联资格": eligibility.get("资格编号", ""),
            "关联成果": entry.get("成果标题", ""),
            "关联成果ID": entry.get("id"),
            "处理状态": receipt_status,
            "项目负责人": project.get("负责人", ""),
            # 冻结接收时适用的合作条件：事后续约、改窗口都不能改变本回执
            "冻结项目周期": project.get("项目周期", ""),
            "冻结窗口开放": eligibility.get("窗口开放日期", ""),
            "冻结窗口截止": eligibility.get("窗口截止日期", ""),
            "备注说明": note,
            "status": receipt_status,
            "pending": receipt_status != "已接收",
            "abnormal": receipt_type == "结题补件回执",
        }
        rows.append(receipt)
        return receipt
