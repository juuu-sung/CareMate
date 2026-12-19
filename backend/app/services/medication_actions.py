"""Resolve an existing dose before confirmation. Only execute a locked snapshot."""
from __future__ import annotations

import re

from sqlalchemy import text

from app.services.agent_slot_service import DATE_PATTERN
from app.services.medication_graph import _CLOCK, _NAME, _PERIOD, _UNSUPPORTED, medication_slots
from app.services.medication_service import latest_dose_log, record_medication_status

UPDATE = "update_medication"
DELETE = "delete_medication"
STATUS = {"mark_medication_taken": "taken", "mark_medication_missed": "missed"}
ACTIONS = {UPDATE, DELETE, *STATUS}
LABELS = {"taken": "복용 완료", "missed": "미복약"}
LIMIT = "등록한 약 한 가지의 시간 변경이나 삭제, 오늘의 복용 완료 또는 미복약 기록만 할 수 있어요."
STALE = "일정이나 오늘의 기록이 변경되어 처리하지 않았어요. 다시 확인해 주세요."
_CHANGE = re.compile(r"변경|수정|바꿔|바꾸|옮겨|옮기")
_REMOVE = re.compile(r"삭제|지워|지우|없애|취소|빼줘")
_MISSED = re.compile(r"미복[용약]|복[용약](?:누락|못함|안함|못했|안했)|(?:안|못)(?:먹|복용|복약|드셨)|"
                     r"(?:먹|복용하|복약하)지(?:는)?(?:않|못)|건너뛰|건너뛴|깜빡했")
_TAKEN = re.compile(r"먹었|먹음|복[용약](?:완료|했|함)|챙겨먹었|다먹었")
_UNCERTAIN = re.compile(r"[?？]|먹었나|먹었니|먹었는|먹었지|했나|했는지|했지|했니|했을|먹을|"
                        r"기억|모르|몰라|헷갈|같아|같은데|아닌|아니|맞아|했어도|하면|된다|되나|되니|될까|"
                        r"확인해|알려|조회|보여|언제|어제|그제|지난|다음|전부|모두|한꺼번|"
                        r"보내|연락|전해|용량|복용량|기록삭제|기록변경|기록수정|말아|하지않|하지말")
_PERIOD_HOURS = {"아침": (5, 12), "오전": (0, 12), "새벽": (0, 6), "점심": (11, 15),
                 "낮": (11, 17), "오후": (12, 24), "저녁": (17, 24), "밤": (18, 24)}


def detect_action(value: str, conn=None, owner=None):
    compact = re.sub(r"\s+", "", value)
    missed = _MISSED.search(compact)
    taken = _TAKEN.search(_MISSED.sub("", compact))
    actions = [key for key, found in ((DELETE, _REMOVE.search(compact)), (UPDATE, _CHANGE.search(compact)),
               ("mark_medication_missed", missed), ("mark_medication_taken", taken)) if found]
    if not actions:
        return None
    if not re.search(r"(?<![예계공서])약(?!속|국)|복용|비타민|영양제|진통제|소화제|항생제|타이레놀|아스피린|인슐린", compact):
        # A custom name (e.g. from an imported prescription) must exist for this owner.
        if not owner or not conn or not conn.execute("""
            SELECT 1 FROM medications WHERE senior_user_id = %s AND active
              AND (position(nullif(lower(replace(name,' ','')), '') IN %s) > 0
                OR position(nullif(lower(replace(easy_name,' ','')), '') IN %s) > 0)
            LIMIT 1
        """, (owner, compact.lower(), compact.lower())).fetchone():
            return None
    if len(actions) == 1 and actions[0] in STATUS and re.search(
            r"[?？]|먹었나|먹었니|먹었는지|먹었지|했나|했니|했지|했는지|조회|보여", compact):
        return "lookup_medication"
    if (len(actions) != 1 or _UNCERTAIN.search(compact) or _UNSUPPORTED.search(compact)
            or DATE_PATTERN.search(compact.replace("오늘", "") if actions[0] in STATUS else compact)
            or (actions[0] in STATUS and re.search(r"매일|안먹을|안먹어도|못먹을|먹었을|먹었으면|안먹고|안먹겠|복용할|복용해도|안먹으|먹으면", compact))
            or (actions[0] in {UPDATE, DELETE} and "기록" in compact)):
        return "unsupported"
    return actions[0]


def _filter_targets(rows: list[dict], value: str) -> list[dict]:
    clocks = list(_CLOCK.finditer(value))
    periods = _PERIOD.findall(value)
    if len(clocks) > 1 or len(periods) > 1:
        return []
    if clocks:
        clock = medication_slots((periods[0] if periods else "") + clocks[0][0]) or {}
        if clock.get("pending_clock"):
            hour, minute = map(int, clock["pending_clock"].split(":"))
            rows = [r for r in rows if int(r["old_time"][:2]) % 12 == hour % 12
                    and int(r["old_time"][3:]) == minute]
        else:
            rows = [r for r in rows if r["old_time"] == clock.get("time")]
    elif periods:
        start, end = _PERIOD_HOURS[periods[0]]
        rows = [r for r in rows if start <= int(r["old_time"][:2]) < end]

    compact = re.sub(r"\s+", "", value).lower()
    aliases = {alias.replace(" ", "").lower() for row in rows
               for alias in (row["medication_name"], row["easy_name"]) if alias and alias.strip() != "약"}
    name = max((alias for alias in aliases if alias in compact), key=len, default=None)
    if name:
        rows = [row for row in rows if name in [str(a or "").replace(" ", "").lower()
                for a in (row["medication_name"], row["easy_name"])]]
        compact = compact.replace(name, " ", 1)
    # Do not silently substitute the only registered drug for a different drug.
    rest = _PERIOD.sub(" ", _CLOCK.sub(" ", compact))
    rest = re.sub(r"오늘|매일|지금|등록된|등록한|미복약|복약|투약|내가|내약|방금", " ", rest)
    if _NAME.search(rest) or re.sub(
            r"(?:\s|약|알림|일정|시간|을|를|에서|에|로|으로|은|는|이|가|좀|아까|아직|이미|있는|"
            r"삭제|지워|지우|없애|취소|빼|변경|수정|바꿔|옮겨|줘봐|줘|해|주세요|미복용|"
            r"복용|완료|누락|기록|안|못|먹|었|았|어|요|함|음|했|다|습니다|지|않|하|고|체크|챙겨|"
            r"건너뛰|건너뛴|깜빡|다시|부탁|드려|할게|[,.!~])",
            "", rest):
        return []
    return rows


def _split_update(value: str):
    clocks = list(_CLOCK.finditer(value))
    if not clocks:
        return value, {}
    last = clocks[-1]
    if len(clocks) == 1 and re.match(r"(?:을|를|에서|에등록|에있는)", value[last.end():].strip()):
        return value, {}
    before = value[:last.start()]
    period = re.search(r"(아침|오전|오후|저녁|새벽|밤|점심|낮)\s*$", before)
    start = period.start() if period else last.start()
    return value[:start] + " " + value[last.end():], medication_slots(value[start:last.end()]) or {}


def start_action(conn, owner: str, action: str, value: str):
    rows = conn.execute("""
        SELECT m.id::text AS medication_id, m.name AS medication_name, m.easy_name,
               to_char(m.scheduled_time, 'HH24:MI') AS old_time, m.xmin::text AS revision,
               (now() AT TIME ZONE 'Asia/Seoul')::date::text AS date,
               l.id::text AS log_id, l.status AS old_status
        FROM medications m LEFT JOIN LATERAL (
            SELECT id, status FROM medication_logs WHERE medication_id = m.id
              AND (recorded_at AT TIME ZONE 'Asia/Seoul')::date = (now() AT TIME ZONE 'Asia/Seoul')::date
            ORDER BY recorded_at DESC, id DESC LIMIT 1
        ) l ON TRUE WHERE m.senior_user_id = %s AND m.active AND m.repeat_daily
        ORDER BY m.scheduled_time, m.name
    """, (owner,)).fetchall()
    target, slots = _split_update(value) if action == UPDATE else (value, {})
    matches = _filter_targets(rows, target)
    if not matches:
        return None
    if len(matches) == 1:
        return {**slots, **matches[0]}
    return {**slots, "choices": matches}


def prepare_action(action, slots, version, expiry):
    missing = []
    if slots.get("choices"):
        missing = ["medication_name"]
        choices = ", ".join(f"{r['old_time']} {r['medication_name']}" for r in slots["choices"][:5])
        question = f"어느 일정인가요? {choices} 중 약 이름과 기존 시각을 말씀해 주세요."
    else:
        label = f"{slots['old_time']} {slots['medication_name']}"
        if action == UPDATE and not slots.get("time"):
            missing = ["time"]
            question = (f"{slots['pending_clock']}은 오전인가요, 오후인가요?" if slots.get("pending_clock")
                        else f"{label} 시간을 매일 몇 시로 변경할까요? 오전이나 오후를 함께 말씀해 주세요.")
        elif action == UPDATE:
            question = f"매일 {label} 일정을 {slots['time']}로 변경할까요?"
        elif action == DELETE:
            question = f"매일 {label} 일정을 삭제할까요? 기존 복약 기록은 남습니다."
        else:
            previous = LABELS.get(slots["old_status"])
            prefix = f"기존 기록은 {previous}입니다. " if previous else ""
            question = f"{prefix}오늘 {label}을 {LABELS[STATUS[action]]}로 기록할까요?"
    return {"phase": "clarifying" if missing else "confirming", "question": question,
            "missing_slots": missing, "proposal": {} if missing else {"action": action, **slots},
            "proposal_version": version, "expires_at": expiry}


def edit_action(action, slots, value):
    if _UNCERTAIN.search(value) or _UNSUPPORTED.search(value) or DATE_PATTERN.search(value):
        return None
    if slots.get("choices"):
        rows = _filter_targets(slots["choices"], value)
        if len(rows) == 1:
            return {**{k: v for k, v in slots.items() if k != "choices"}, **rows[0]}
        return slots
    if action == UPDATE and (_CLOCK.search(value) or _PERIOD.search(value)):
        if _NAME.search(value) or _REMOVE.search(value):
            return None
        return medication_slots(value, slots)
    return None


def execute_action(db, owner, proposal):
    action, dose_id = proposal["action"], proposal["medication_id"]
    params = {"owner": owner, "id": dose_id, "name": proposal["medication_name"],
              "time": proposal.get("time")}
    if action == UPDATE:
        key = f"medication:{owner}:{params['name']}:{params['time']}:00"
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})
    row = db.execute(text("""
        SELECT xmin::text AS revision FROM medications WHERE id = CAST(:id AS uuid)
          AND senior_user_id = :owner AND active AND repeat_daily FOR UPDATE
    """), params).mappings().first()
    if not row or row["revision"] != proposal["revision"]:
        return {"blocked": STALE}
    label = f"{proposal['old_time']} {params['name']}"
    if action == DELETE:
        db.execute(text("UPDATE medications SET active=false, deleted_at=now() WHERE id=CAST(:id AS uuid)"), params)
        return {"message": f"{label} 일정을 삭제했어요. 기존 기록은 유지했어요."}
    if action == UPDATE:
        if db.scalar(text("""
            SELECT 1 FROM medications WHERE senior_user_id=:owner AND name=:name
              AND scheduled_time=CAST(:time AS time) AND active
        """), params):
            return {"blocked": "같은 약과 시각의 일정이 이미 있어 변경하지 않았어요."}
        db.execute(text("UPDATE medications SET scheduled_time=CAST(:time AS time) WHERE id=CAST(:id AS uuid)"), params)
        return {"message": f"{label} 일정을 매일 {params['time']}로 변경했어요."}

    today = db.scalar(text("SELECT (clock_timestamp() AT TIME ZONE 'Asia/Seoul')::date::text"))
    latest = latest_dose_log(db, dose_id)
    if today != proposal["date"] or (latest and latest["id"]) != proposal["log_id"]:
        return {"blocked": STALE}
    status = STATUS[action]
    if latest and latest["status"] == status:
        return {"blocked": f"오늘 {label}은 이미 {LABELS[status]}로 기록되어 있어요."}
    record_medication_status(db, elder_user_id=owner, medication_id=dose_id,
                             time_scope=proposal["old_time"], status=status, source="agent", commit=False)
    return {"message": f"오늘 {label}을 {LABELS[status]}로 기록했어요."}
