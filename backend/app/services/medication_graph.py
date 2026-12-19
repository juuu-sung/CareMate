"""Daily medication registration nodes for the resumable chat graph.

Only extract a name and one clock time from the user's words. Never infer a
dose, record intake, or silently convert a one-off request to a daily one.
"""
from __future__ import annotations

import re

from app.services.agent_slot_service import DATE_PATTERN, KOREAN_HOUR_MAP, KOREAN_HOUR_WORDS

_PERIOD = re.compile(r"아침|오전|오후|저녁|새벽|밤|점심|낮")
_CLOCK = re.compile(
    rf"(?<!\d)(?P<hour>\d{{1,2}}|{'|'.join(KOREAN_HOUR_WORDS)})\s*"
    r"(?:시(?!간)(?:\s*(?P<minute>반|\d+\s*분))?|:(?P<digital>\d{2})(?![\d:]))"
)
_NAME = re.compile(r"[가-힣a-zA-Z0-9]+약|타이레놀|아스피린|인슐린|비타민[A-Za-z]?|영양제|진통제|소화제|항생제")
_UNSUPPORTED = re.compile(
    r"격일|매주|주말|평일|매월|이번만|이후|이전|하지\s*말|간격|마다|한\s*번만|하루만|필요할|"
    r"(?:주|월)\s*\d+\s*(?:회|번)|\d+\s*(?:일|주|개월)\s*(?:동안|간)|[월화수목금토일]{3,}|"
    r"하루\s*(?:[2-9]|두|세|네)\s*(?:번|회)|\d+\s*(?:정|알|mg|ml|캡슐)|"
    r"식전|식후|식사\s*(?:전|후)|(?:한|두|세)\s*(?:알|정)|말고|하지\s*마", re.I
)
LIMIT = "지금은 한 가지 약을 매일 같은 시각에 등록할 수 있어요. 약 이름과 시각을 하나씩 말씀해 주세요."


def _clock_time(match, period: str | None) -> str | None:
    raw = match["hour"]
    hour = int(KOREAN_HOUR_MAP.get(raw, raw))
    minutes = match["digital"] or match["minute"] or "0"
    digits = minutes.rstrip("분").strip()
    if len(digits) > 2:
        return None
    minute = 30 if minutes == "반" else int(digits)
    if minute > 59 or hour > 23:
        return None
    if period:
        if not 1 <= hour <= 12:
            return None
        afternoon = period in {"저녁", "오후", "점심", "낮", "밤"}
        hour = hour % 12 + (12 if afternoon and not (period == "밤" and hour == 12) else 0)
    return f"{hour:02d}:{minute:02d}"


def medication_slots(value: str, previous: dict | None = None) -> dict | None:
    """Return None for unsupported requests so the graph closes without a write."""
    value = value.strip()
    if DATE_PATTERN.search(value) or _UNSUPPORTED.search(value):
        return None
    clocks = list(_CLOCK.finditer(value))
    periods = _PERIOD.findall(value)
    without_time = _PERIOD.sub(" ", _CLOCK.sub(" ", value)).replace("매일", " ")
    names = [name for name in _NAME.findall(without_time) if name not in {"복약", "예약", "투약"}]
    if any(len(name) > 120 for name in names):
        return None
    if len(clocks) > 1 or len(periods) > 1 or len(names) > 1:
        return None
    slots = dict(previous or {})
    if names:
        slots["medication_name"] = names[0]
    elif previous is not None and not previous.get("medication_name"):
        # Accept a direct answer to the name question, not instructions or a time.
        if (not clocks and not periods and re.fullmatch(r"[가-힣A-Za-z][가-힣A-Za-z0-9-]{1,39}", value)
                and not re.search(r"복약|등록|취소|몰라|됐어|아니|시간|언제|매일|그만|바꿔|변경", value)):
            slots["medication_name"] = value
    if periods:
        slots["time_scope"] = periods[0]
    if clocks:
        slots.pop("pending_clock", None)
        # A 24-hour clock is self-contained, including during a correction.
        period = periods[0] if periods else slots.get("time_scope")
        hour = clocks[0]["hour"]
        if not periods and (clocks[0]["digital"] or (hour.isdigit() and int(hour) > 12)):
            period = None
            slots.pop("time_scope", None)
        clock = _clock_time(clocks[0], period)
        if clock and not period and not clocks[0]["digital"] and 1 <= int(clock[:2]) <= 12:
            slots["pending_clock"] = clock
            clock = None
        slots["time"] = clock
    elif periods and slots.get("pending_clock"):
        pending = _CLOCK.fullmatch(slots.pop("pending_clock"))
        slots["time"] = _clock_time(pending, periods[0])
    elif periods or re.search(r"\d+\s*(?:시|:|분)|시간", value):
        slots.pop("pending_clock", None)
        slots["time"] = None
    return slots


def prepare_medication(slots: dict, version: int, expiry: str) -> dict:
    missing = [key for key in ("medication_name", "time") if not slots.get(key)]
    proposal = {}
    if "medication_name" in missing:
        question = "등록할 약 이름을 하나만 말씀해 주세요."
    elif "time" in missing and slots.get("pending_clock"):
        question = f"{slots['pending_clock']}은 오전인가요, 오후인가요?"
    elif "time" in missing:
        question = "매일 몇 시에 등록할까요? 오전이나 오후를 함께 말씀해 주세요."
    else:
        proposal = {"action": "create_medication", "medication_name": slots["medication_name"],
                    "time": slots["time"]}
        question = f"매일 {slots['time']}에 {slots['medication_name']} 복약 일정을 등록할까요?"
    return {"phase": "clarifying" if missing else "confirming", "question": question,
            "missing_slots": missing, "proposal": proposal, "proposal_version": version,
            "expires_at": expiry}


def medication_result(proposal: dict, result: dict) -> dict:
    label = f"매일 {proposal['time']}에 {proposal['medication_name']}"
    if result.get("existing") and not result["daily"]:
        return {"phase": "duplicate", "question": "이 약과 시각에 기존 기록이 있어요. 설정을 바꾸지 않았어요."}
    if result.get("existing"):
        return {"phase": "duplicate", "question": f"{label} 복약 일정이 이미 있어요. 기존 기록을 유지했어요."}
    return {"phase": "completed", "question": f"{label} 복약 일정을 등록했어요."}
