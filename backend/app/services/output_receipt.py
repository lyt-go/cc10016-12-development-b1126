"""成果回执领域服务。

研究成果确认登记后产生业务回执，分两类：
  - 成果接收回执：资格在期、窗口有效，正式接办；
  - 结题补件回执：项目已结题又出现的新交付，转结题补件流程。

回执同时是「在途交付」的继续入口：机构在合作期末先上传材料、审核尚未结束
时项目办理结题归档，成果组凭原回执继续这次在途交付，沿用接收时冻结的合作
条件，不重新判定窗口。
"""
from __future__ import annotations

from typing import Any

from app.store import store
from app.services.base import BaseModuleService


class OutputReceiptService(BaseModuleService):
    MODULE = "output_receipt"
    ENTITY = "成果回执"
    OPERATION_TERM = "出具回执"
    LIST_FIELDS = [
        "回执编号", "回执类型", "成果标题", "归属项目", "合作机构",
        "接收年月", "关联资格", "关联成果", "处理状态", "项目负责人", "备注说明",
    ]
    REQUIRED_FIELDS = ["回执编号", "回执类型", "归属项目", "关联成果"]
    # 在途：结题前已提交、审核中遇上结题，等待成果组从回执入口继续
    STATUS_ORDER = ["在途", "已接收", "补件中", "已办结"]
    ACTION_RULES = {"继续在途交付": "已接收", "转结题补件": "补件中", "办结回执": "已办结"}
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super().create_entry(values)
        if entry is not None:
            entry["处理状态"] = entry["status"]
        return entry, missing

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        receipt = store.find(self.MODULE, entry_id)
        if receipt is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "继续在途交付":
            if receipt.get("回执类型") != "成果接收回执" or receipt.get("处理状态") != "在途":
                return None, "仅在途的成果接收回执可继续在途交付"
            # 在途交付沿用接收时冻结的合作条件（窗口、接收年月），不再重新判定窗口
            research_id = receipt.get("关联成果ID")
            research = store.find("research_output", int(research_id)) if research_id else None
            if research is None:
                return None, f"回执关联的研究成果 {research_id} 不存在，无法继续交付"
            research["status"] = "已登记"
            research["pending"] = True
            research["abnormal"] = False
            research["交付状态"] = "在途续办已接收"
            receipt["处理状态"] = target
            receipt["pending"] = False
            return receipt, (
                f"在途交付已按原合作条件继续接收，回执 {receipt['回执编号']}，"
                f"原接收年月 {receipt['接收年月']} 保持不变"
            )

        if action == "转结题补件":
            if receipt.get("处理状态") not in ("在途", "补件中"):
                return None, "仅未办结的回执可转结题补件"
            research_id = receipt.get("关联成果ID")
            research = store.find("research_output", int(research_id)) if research_id else None
            if research is not None:
                research["status"] = "待补件"
                research["pending"] = True
                research["abnormal"] = True
                research["交付状态"] = "转结题补件"
            receipt["回执类型"] = "结题补件回执"
            receipt["处理状态"] = target
            receipt["pending"] = True
            return receipt, f"回执 {receipt['回执编号']} 已转结题补件，由项目负责人按归属接办"

        receipt["处理状态"] = target
        receipt["status"] = target
        receipt["pending"] = target != "已办结"
        return receipt, f"{self.ENTITY}已{action}"
