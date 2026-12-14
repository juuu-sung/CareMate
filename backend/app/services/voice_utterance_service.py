"""
발화 transcript 및 WAV 추론 결과를 DB에 저장한다.
"""

import logging
from datetime import datetime, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.services.privacy_service import has_consent
from app.models.user import User
from app.core.database import SessionLocal
from app.models.voice_utterance import VoiceUtterance
from app.models.voice_health_analysis import VoiceHealthAnalysis
from app.services.wav_inference_service import WavInferenceResult, WavModelResult

logger = logging.getLogger(__name__)


def save_utterance_and_analysis(
    *,
    elder_user_id: str,
    transcript: str | None,
    audio_duration_sec: float | None,
    audio_format: str | None,
    session_id: str | None,
    wav_result: WavInferenceResult,
    text_result: WavModelResult | None = None,
) -> None:
    """
    BackgroundTask 에서 호출. 자체 DB 세션을 생성하고 완료 후 닫는다.
    """
    if not elder_user_id:
        return

    db = SessionLocal()
    try:
        # Recheck after inference in case consent was withdrawn or the user left.
        if not db.query(User).filter_by(id=elder_user_id).with_for_update().first():
            return
        if not has_consent(db, elder_user_id, "voice_health"):
            return
        _do_save(
            db=db,
            elder_user_id=elder_user_id,
            transcript=transcript,
            audio_duration_sec=audio_duration_sec,
            audio_format=audio_format,
            session_id=session_id,
            wav_result=wav_result,
            text_result=text_result,
        )
    except Exception:
        logger.exception(
            "voice utterance 저장 실패 elder_user_id=%s", elder_user_id
        )
        db.rollback()
    finally:
        db.close()


def _do_save(
    *,
    db: Session,
    elder_user_id: str,
    transcript: str | None,
    audio_duration_sec: float | None,
    audio_format: str | None,
    session_id: str | None,
    wav_result: WavInferenceResult,
    text_result: WavModelResult | None = None,
) -> None:
    now = datetime.now(timezone.utc)
    utterance_id = str(uuid4())

    utterance = VoiceUtterance(
        id=utterance_id,
        elder_user_id=elder_user_id,
        transcript=transcript,
        audio_duration_sec=audio_duration_sec,
        audio_format=audio_format,
        session_id=session_id,
        recorded_at=now,
    )
    db.add(utterance)
    db.flush()

    c = wav_result.cognitive
    d = wav_result.depression
    i = wav_result.insomnia
    t = text_result

    analysis = VoiceHealthAnalysis(
        utterance_id=utterance_id,
        elder_user_id=elder_user_id,
        cognitive_wav_probability=c.probability,
        cognitive_wav_prediction=c.prediction,
        cognitive_wav_status=c.status,
        cognitive_wav_error=c.error,
        depression_wav_probability=d.probability,
        depression_wav_prediction=d.prediction,
        depression_wav_status=d.status,
        depression_wav_error=d.error,
        insomnia_wav_probability=i.probability,
        insomnia_wav_prediction=i.prediction,
        insomnia_wav_status=i.status,
        insomnia_wav_error=i.error,
        cognitive_text_probability=t.probability if t else None,
        cognitive_text_prediction=t.prediction if t else None,
        cognitive_text_status=t.status if t else "pending",
        cognitive_text_error=t.error if t else None,
        analyzed_at=now,
    )
    db.add(analysis)
    db.commit()

    logger.info("음성 분석 결과 저장 완료")

    # 일별 집계 upsert (오류 무시)
    try:
        from app.services.daily_aggregation_service import upsert_daily_analysis
        if db.query(User).filter_by(id=elder_user_id).with_for_update().first() and has_consent(db, elder_user_id, "voice_health"):
            upsert_daily_analysis(db, elder_user_id=elder_user_id, date=now.astimezone(ZoneInfo("Asia/Seoul")).date())
    except Exception:
        logger.warning("일별 집계 upsert 실패 elder_user_id=%s", elder_user_id)
