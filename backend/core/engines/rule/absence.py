"""缺席判定（M3-06；02 §5.6 四态冻结语义、06 §13.10 登记字段）。

`trigger.absence` 类规则不由告警事件驱动，由周期任务 `absence_rule_evaluator`
按"最后样本时间"数据水位评估。四态：

| 态 | 条件 | 输出 |
|---|---|---|
| ① SAMPLES_PRESENT | 窗口（window_s + grace_s）内存在 expect_event_type 样本 | FALSE，不触发 |
| ② ABSENT | 采集水位健康（窗口开始前 `预期采样周期 × N + grace_s` 内仍有样本）且窗口内无样本 | TRUE，按时触发缺席 |
| ③ UNKNOWN | 查询失败 / 水位无法核实（采集疑似失联） | UNKNOWN，**不触发**（绝不把"查不到"当"没有"） |
| ④ LATE_SAMPLE | 缺席期已打开（ABSENT 且未关闭）后迟到样本落入窗口 | 同一缺席期历史重算，不重复触发 |

数据水位口径说明：02 §5.6 的"最后样本时间在 预期采样周期 × N + grace_s 内"
以**窗口开始时刻**为基准解释（`window_start - (period × N + grace_s)`），否则
当 window_s ≥ period × N 时"健康但窗口无样本"不可达，② 永不成立。

本模块只做纯判定（端口取数 + 状态机），持久化与幂等键在
`modules/rule_mgmt/service.py::RuleService.evaluate_absence`。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

# 四态（落 absence_state.state）
ST_SAMPLES_PRESENT = "SAMPLES_PRESENT"
ST_ABSENT = "ABSENT"
ST_UNKNOWN = "UNKNOWN"
ST_LATE_SAMPLE = "LATE_SAMPLE"
ABSENCE_STATES: tuple[str, ...] = (
    ST_SAMPLES_PRESENT, ST_ABSENT, ST_UNKNOWN, ST_LATE_SAMPLE,
)

# 采集健康基准：预期采样周期 × N + grace_s（N=3，容忍两个周期丢样）
ABSENCE_HEALTH_SAMPLES = 3
# expect_event_type 未登记采样周期时的来源默认值（秒）
ABSENCE_DEFAULT_PERIOD_S = 60
# 规则评估周期下限（与 window_s 配套，04 §6 周期任务口径）
ABSENCE_MIN_PERIOD_S = 30


@dataclass(frozen=True)
class AbsenceVerdict:
    """一次缺席判定的结果（不含持久化状态）。"""

    state: str
    verdict: str                 # TRUE / FALSE / UNKNOWN（三值）
    window_start: datetime
    window_end: datetime
    last_sample_at: datetime | None = None
    reason: str | None = None

    @property
    def triggered(self) -> bool:
        return self.state == ST_ABSENT

    def as_dict(self) -> dict:
        return {
            "state": self.state,
            "verdict": self.verdict,
            "window_start": self.window_start.isoformat(),
            "window_end": self.window_end.isoformat(),
            "last_sample_at": (self.last_sample_at.isoformat()
                               if self.last_sample_at else None),
            "reason": self.reason,
            "triggered": self.triggered,
        }


def _as_dt(value: Any) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


class AbsenceJudge:
    """四态判定（端口只依赖 get_episode；None = 查询失败）。"""

    def judge(
        self,
        port: Any,
        *,
        asset_id: int,
        absence: dict,
        now: datetime,
        expected_period_s: int = ABSENCE_DEFAULT_PERIOD_S,
        episode_open: bool = False,
    ) -> AbsenceVerdict:
        expect = str(absence["expect_event_type"])
        window_s = int(absence["window_s"])
        grace_s = int(absence.get("grace_s") or 0)
        window_end = now
        window_start = now - timedelta(seconds=window_s + grace_s)

        in_window = port.get_episode(
            alert_type=expect, asset_id=asset_id, start=window_start, end=window_end)
        if in_window is None:
            return AbsenceVerdict(
                state=ST_UNKNOWN, verdict="UNKNOWN",
                window_start=window_start, window_end=window_end,
                reason="window_query_failed")
        if int(in_window.get("count") or 0) > 0:
            last = _as_dt(in_window.get("last_triggered_at"))
            return AbsenceVerdict(
                # 缺席期已打开又见到样本 = 迟到补数进入同一缺席期（④）
                state=ST_LATE_SAMPLE if episode_open else ST_SAMPLES_PRESENT,
                verdict="FALSE",
                window_start=window_start, window_end=window_end,
                last_sample_at=last,
                reason="late_sample_in_open_episode" if episode_open else None)

        # 窗口内无样本 → 用数据水位判断"健康采集"还是"采集失联"
        health_floor = window_start - timedelta(
            seconds=max(1, int(expected_period_s)) * ABSENCE_HEALTH_SAMPLES + grace_s)
        watermark = port.get_episode(
            alert_type=expect, asset_id=asset_id, start=health_floor, end=window_end)
        if watermark is None:
            return AbsenceVerdict(
                state=ST_UNKNOWN, verdict="UNKNOWN",
                window_start=window_start, window_end=window_end,
                reason="watermark_query_failed")
        last = _as_dt(watermark.get("last_triggered_at"))
        if last is None:
            # 健康基准内完全没有样本 → 采集疑似失联，不能判缺席
            return AbsenceVerdict(
                state=ST_UNKNOWN, verdict="UNKNOWN",
                window_start=window_start, window_end=window_end,
                reason="stale_watermark")
        return AbsenceVerdict(
            state=ST_ABSENT, verdict="TRUE",
            window_start=window_start, window_end=window_end,
            last_sample_at=last)
