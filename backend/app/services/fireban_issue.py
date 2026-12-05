"""禁火令发布领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

签发禁火令必须以可签入结论的火险评估为前提：
关联评估处于「待补证」（气象凭据无效）时不得签发。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.fire_risk import PENDING_EVIDENCE_STATUS
from app.store import store


class FirebanIssueService(BaseModuleService):
    MODULE = "fireban_issue"
    ENTITY = "禁火令"
    OPERATION_TERM = "草拟文稿"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "令号", "发布区域", "关联火险评估", "禁止行为", "生效时间", "截止时间",
        "发布机关", "签发人", "备注说明",
    ]
    REQUIRED_FIELDS = ["令号", "发布区域", "禁止行为"]
    STATUS_ORDER = ["草拟中", "已签发", "已发布", "已解除", "已延期"]
    ACTION_RULES = {"草拟文稿": "已签发", "签发下令": "已发布", "发布执行": "已解除", "解除命令": "已延期"}
    NEGATIVE_ACTIONS = []

    @staticmethod
    def parse_risk_ids(raw: object) -> list[int]:
        ids: list[int] = []
        for part in str(raw or "").replace("，", ",").replace("、", ",").replace(";", ",").split(","):
            digits = "".join(ch for ch in part.strip() if ch.isdigit())
            if digits:
                ids.append(int(digits))
        seen: set[int] = set()
        return [value for value in ids if not (value in seen or seen.add(value))]

    def _run_action(
        self,
        entry_id: int,
        action: str,
        values: dict | None = None,
    ) -> tuple[dict | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action in ("草拟文稿", "签发下令"):
            risk_ids = self.parse_risk_ids(entry.get("关联火险评估"))
            if not risk_ids:
                return None, "缺少关联火险评估，无法核验气象凭据，禁止签发禁火令"
            blocked: list[str] = []
            for risk_id in risk_ids:
                risk_entry = store.find("fire_risk", risk_id)
                if risk_entry is None:
                    blocked.append(f"评估{risk_id}不存在")
                elif risk_entry.get("status") == PENDING_EVIDENCE_STATUS:
                    blocked.append(f"评估{risk_id}气象凭据无效（待补证）")
            if blocked:
                return None, (
                    "禁火令签发被拦截：" + "、".join(blocked)
                    + "。待核实的火险结论不能拿去签禁火令，请先补证重核。"
                )

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"
