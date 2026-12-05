"""火险等级领域服务：评定前校验气象凭据的有效范围与有效时段。

校验规则：
1. 测报必须由「评估区域」覆盖范围内的气象站出具（站点覆盖区域需与评估区域匹配）；
2. 测报监测时间若落在该站点已确认的传感器故障窗口内，则该测报无效；
3. 落进故障时段的观测不能作为新签火险评估的唯一气象依据，必须另补有效测报；
4. 每次评定都会把当时使用的测报时段与数值快照留痕，已签发评估可按原依据追查。
未通过校验的评估转为「待补证」，其结论不得用于签发禁火令。
"""
from __future__ import annotations

import json
from typing import Any

from app.services.base import BaseModuleService
from app.services.weather_station import WeatherStationService, parse_time
from app.store import store

# 这些动作会形成可对外签发的火险等级结论，必须先通过气象凭据校验。
SIGN_ACTIONS = ("评定等级", "升级等级", "降级预警")
PENDING_EVIDENCE_STATUS = "待补证"


class FireRiskService(BaseModuleService):
    MODULE = "fire_risk"
    ENTITY = "等级评估"
    OPERATION_TERM = "开始评估"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "评估区域", "评估时段", "气象凭据", "气象因素", "植被干燥度", "人为活动",
        "火险指数", "评估人", "评估日期", "凭据核验", "备注说明",
    ]
    REQUIRED_FIELDS = ["评估区域", "气象因素", "植被干燥度"]
    STATUS_ORDER = ["待评估", "已评估", PENDING_EVIDENCE_STATUS, "低风险", "中风险", "高风险"]
    ACTION_RULES = {
        "开始评估": "已评估",
        "评定等级": "低风险",
        "升级等级": "中风险",
        "降级预警": "高风险",
        "补证重核": "已评估",
    }
    NEGATIVE_ACTIONS = []

    # ---- 凭据解析与校验 -------------------------------------------------

    @staticmethod
    def parse_evidence_ids(raw: object) -> list[int]:
        """把「气象凭据」字段（逗号/顿号/空格分隔的测报 ID）解析为整数列表。"""
        if isinstance(raw, (int, float)):
            return [int(raw)]
        ids: list[int] = []
        for part in str(raw or "").replace("，", ",").replace("、", ",").replace(";", ",").split(","):
            text = part.strip()
            if not text:
                continue
            digits = "".join(ch for ch in text if ch.isdigit())
            if digits:
                ids.append(int(digits))
        # 去重并保持顺序。
        seen: set[int] = set()
        return [value for value in ids if not (value in seen or seen.add(value))]

    @staticmethod
    def area_covers(station_area: object, assessment_area: object) -> bool:
        """站点覆盖区域与评估区域互为包含即视为覆盖（如「北坡林区」覆盖「北坡」评估区）。"""
        station_text = str(station_area or "").strip()
        assessment_text = str(assessment_area or "").strip()
        if not station_text or not assessment_text:
            return False
        return station_text in assessment_text or assessment_text in station_text

    def evaluate_evidence(self, entry: dict[str, Any]) -> dict[str, Any]:
        """对评估记录引用的气象凭据逐条核验，返回核验结果与留痕快照。"""
        assessment_area = str(entry.get("评估区域") or "").strip()
        evidence_ids = self.parse_evidence_ids(entry.get("气象凭据"))
        weather_rows = {int(row["id"]): row for row in store.rows("weather_station")}

        snapshots: list[dict[str, Any]] = []
        valid_count = 0
        for evidence_id in evidence_ids:
            observation = weather_rows.get(evidence_id)
            if observation is None:
                snapshots.append({
                    "测报ID": evidence_id,
                    "有效": False,
                    "原因": "测报不存在或已归档",
                })
                continue

            observed_at = parse_time(observation.get("监测时间"))
            site_name = observation.get("监测站点", "")
            station_area = observation.get("覆盖区域", "")
            reasons: list[str] = []

            if not self.area_covers(station_area, assessment_area):
                reasons.append(f"站点覆盖区域「{station_area}」不覆盖评估区域「{assessment_area}」")

            fault_window = WeatherStationService.in_fault_window(site_name, observed_at)
            if fault_window is not None:
                reasons.append(
                    "监测时间 %s 落在 %s 传感器故障窗口（%s 至 %s）内"
                    % (
                        observation.get("监测时间", ""),
                        site_name,
                        fault_window["故障开始"].strftime("%Y-%m-%d %H:%M"),
                        fault_window["故障结束"].strftime("%Y-%m-%d %H:%M"),
                    )
                )

            is_valid = not reasons
            valid_count += int(is_valid)
            snapshots.append({
                "测报ID": evidence_id,
                "监测站点": site_name,
                "覆盖区域": station_area,
                "监测时间": observation.get("监测时间", ""),
                "气温": observation.get("气温", ""),
                "风速": observation.get("风速", ""),
                "风向": observation.get("风向", ""),
                "相对湿度": observation.get("相对湿度", ""),
                "降水量": observation.get("降水量", ""),
                "测报状态": observation.get("status", ""),
                "有效": is_valid,
                "无效原因": "；".join(reasons),
            })

        if not evidence_ids:
            summary = "未登记气象凭据，无法签入火险结论"
        elif valid_count == 0:
            summary = "全部气象凭据无效，结论待补证，不得据此签发禁火令"
        elif valid_count < len(snapshots):
            summary = f"{valid_count}份凭据有效、{len(snapshots) - valid_count}份无效，已剔除无效测报"
        else:
            summary = f"{valid_count}份气象凭据均在覆盖范围内且不在故障时段，可作为评定依据"

        return {
            "evidence_ids": evidence_ids,
            "snapshots": snapshots,
            "valid_count": valid_count,
            "total_count": len(snapshots),
            "passed": bool(evidence_ids) and valid_count > 0,
            "summary": summary,
        }

    # ---- 动作流转 -------------------------------------------------------

    def _run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        values = values or {}

        if action == "补证重核":
            # 从原评估继续办理：允许改挂气象凭据与评估时段，随后立即重新核验。
            new_evidence = str(values.get("气象凭据") or "").strip()
            if not new_evidence:
                return None, "补证重核必须登记新的气象凭据（测报ID）"
            entry["气象凭据"] = new_evidence
            if str(values.get("评估时段") or "").strip():
                entry["评估时段"] = str(values["评估时段"]).strip()
            result = self.evaluate_evidence(entry)
            entry["气象依据快照"] = json.dumps(result["snapshots"], ensure_ascii=False)
            entry["凭据核验"] = result["summary"]
            if not result["passed"]:
                entry["status"] = PENDING_EVIDENCE_STATUS
                entry["pending"] = True
                entry["abnormal"] = True
                return None, (
                    f"补证后校验仍未通过：{result['summary']}。"
                    "评估维持待补证，请继续补充覆盖评估区域且不在故障时段的有效测报。"
                )
            entry["status"] = "已评估"
            entry["pending"] = True
            entry["abnormal"] = False
            return entry, f"补证重核通过，{result['summary']}，可重新评定等级并签发"

        if action not in SIGN_ACTIONS:
            entry["status"] = target
            entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
            entry["abnormal"] = action in self.NEGATIVE_ACTIONS
            return entry, f"{self.ENTITY}已{action}"

        result = self.evaluate_evidence(entry)
        # 留痕：每次签令尝试都保存当时引用的测报时段与数值，已签发评估可按原依据追查。
        entry["气象依据快照"] = json.dumps(result["snapshots"], ensure_ascii=False)
        entry["凭据核验"] = result["summary"]

        if not result["passed"]:
            entry["status"] = PENDING_EVIDENCE_STATUS
            entry["pending"] = True
            entry["abnormal"] = True
            return None, (
                f"气象凭据校验未通过：{result['summary']}。"
                "该评估转为待补证，不能据此签发禁火令，请补充覆盖评估区域且不在故障时段的有效测报。"
            )

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = False
        return entry, f"{self.ENTITY}已{action}，{result['summary']}"
