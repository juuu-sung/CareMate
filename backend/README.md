# Backend

FastAPI 기반 서버 골격입니다.

- `api/routers`: 엔드포인트 정의
- `services`: 외부 연동과 비즈니스 로직 연결
- `rules`: 안전 판단용 규칙 로직
- `schemas`: 요청 및 응답 스키마
- `core`: 설정과 데이터베이스 연결

## LangGraph 일정 등록 파일럿

일정 초안 작성·수정·취소·재확인에 LangGraph를 선택적으로 사용할 수 있습니다.
기본값은 비활성화이며, DB 마이그레이션과 checkpoint 초기화 후 활성화합니다.
[구성, 실행 준비, API 계약, 장애 복구와 테스트](../docs/architecture/langgraph-schedule-agent.md)를 참고하세요.

## 개인정보 설정과 정리 작업

[동의 항목, 보존 기간, 회원 탈퇴와 정리 작업](../docs/architecture/privacy.md)을 확인하세요.
`python -m scripts.maintenance`는 삭제 대상 건수를 확인한 뒤 롤백합니다. 실제 삭제는 `--apply`를 지정한 경우에만 커밋합니다.

## 테스트

Python 3.11 가상환경에서 `python -m pip install -r requirements-test.txt` 후 `python -m scripts.verify_backend`를 실행하세요. Docker에서 PostgreSQL 16을 일시적으로 실행하며 개발 DB 주소는 필요하지 않습니다. [전체 검증 기준과 빠른 테스트](../docs/test-scenarios/development-and-ci.md)를 참고하세요.

## Verified Install Versions

팀원이 같은 백엔드 환경으로 받으려면 아래 기준으로 설치합니다.

- Python `3.11.9`
- 기준 파일: `requirements.txt`

현재 확인한 설치 버전:

- `fastapi` `0.115.0`
- `uvicorn[standard]` `0.30.6`
- `pydantic-settings` `2.5.2`
- `sqlalchemy` `2.0.36`
- `alembic` `1.14.0`
- `psycopg[binary]` `3.2.3`
- `python-multipart` `0.0.24`

## Local Run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
DATABASE_URL=postgresql+psycopg://caremate:caremate@localhost:5433/caremate alembic upgrade head
DATABASE_URL=postgresql+psycopg://caremate:caremate@localhost:5433/caremate python -m uvicorn app.main:app --host 0.0.0.0 --port 8001
```

## Docker

루트 디렉터리에서 실행:

```bash
docker compose up -d db
docker compose up backend
```

로컬에서 직접 접속할 때는 Docker Postgres가 `localhost:5433`에 열립니다.

## Alembic

새 브랜치를 받거나 DB를 다시 만들었으면 반드시 최신 마이그레이션까지 올립니다.

```bash
source .venv/bin/activate
DATABASE_URL=postgresql+psycopg://caremate:caremate@localhost:5433/caremate alembic upgrade head
```

주의:

- 현재 코드에는 `elder_profiles.agent_name`, `elder_profiles.agent_voice`를 포함한 최신 스키마가 필요합니다.
- `alembic upgrade head`를 하지 않으면 보호자 로그인 등에서 500 에러가 날 수 있습니다.
