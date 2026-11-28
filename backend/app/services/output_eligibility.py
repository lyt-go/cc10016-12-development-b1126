"""成果接收资格领域服务。

登记员按真实合作项目登记成果交付窗口，研究成果确认登记时必须引用一条
在期资格。资格与合作项目一一绑定：同名机构在两个项目里各自持有独立资格，
窗口不跨项目借用。
"""
from __future__ import annotations

from typing import Any

from app.store import store
from app.services.base import BaseModuleService


class OutputEligibilityService(BaseModuleService):
    MODULE = "output_eligibility"
    ENTITY = "成果接收资格"
    OPERATION_TERM = "确认发布"
    LIST_FIELDS = [
        "资格编号", "归属项目", "合作机构", "窗口开放日期", "窗口截止日期",
        "资格状态", "登记人", "备注说明",
    ]
    REQUIRED_FIELDS = ["资格编号", "归属项目", "合作机构", "窗口开放日期", "窗口截止日期"]
    STATUS_ORDER = ["待发布", "在期", "已停用"]
    ACTION_RULES = {"确认发布": "在期", "停用资格": "已停用"}
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super().create_entry(values)
        if entry is not None:
            # 业务字段「资格状态」与流转状态保持同源，列表筛选与资格校验都读它
            entry["资格状态"] = entry["status"]
        return entry, missing

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry, message = super().run_action(entry_id, action)
        if entry is not None:
            entry["资格状态"] = entry["status"]
        return entry, message
