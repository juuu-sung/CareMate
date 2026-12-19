# CareMate 개발 및 자동 테스트

프로젝트 루트에서 시작합니다. 저장소에 포함되지 않는 모델 가중치, 실제 사용자 데이터, 외부 API 키 없이 테스트할 수 있습니다.

## 작업 브랜치 만들기

기존 작업 폴더에서 `git status --short`로 수정 중인 파일을 확인하세요. 변경사항을 유지하며 새 작업을 시작하려면 별도 작업 폴더를 만들 수 있습니다.

```bash
git fetch origin main
git worktree add -b feature/my-change ../CareMate-my-change origin/main
cd ../CareMate-my-change
```

브랜치와 폴더 이름을 작업에 맞게 바꾸세요. PR을 만들기 전에 `git diff --stat origin/main...HEAD`로 커밋 범위를 확인합니다. 미커밋 파일은 `git status --short`로 별도 확인합니다. 환경 설정, 서명 키, 음성 파일, 백업은 커밋에서 제외합니다.

## 백엔드 전체 검증

Python 3.11과 Docker Compose v2의 `up --wait`를 지원하는 Docker 환경이 필요합니다. macOS에서는 Docker Desktop을 먼저 시작하세요.

```bash
cd backend
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-test.txt
python -m pip check
python -m scripts.verify_backend
```

처음 실행할 때 PostgreSQL 16 이미지를 받습니다. 실행할 때마다 [전용 Compose 설정](../../compose.test.yml)으로 새 프로젝트를 만들고 임시 비밀번호와 로컬 임의 포트를 지정합니다. 테스트는 아래 세 DB에서 실행됩니다. 개발용 `caremate` DB, 5433 포트, 기존 볼륨을 사용하지 않습니다. 기존 `DATABASE_URL`과 `CAREMATE_TEST_DATABASE_URL`은 테스트 프로세스 안에서 덮어씁니다.

| 테스트 DB | 시작 상태 | 확인 사항 |
| --- | --- | --- |
| `auth_test` | `0015_elder_sessions` | 기존 계정의 테스트용 비밀번호 해시 보존 |
| `graph_test` | `0013_schedule_graph` | 기존 일정 세션의 스레드가 소유권 테이블로 이관되는지 확인 |
| `caremate_test` | 빈 DB | 전체 마이그레이션, LangGraph 체크포인트 초기화, pytest 전체 실행 |

세 DB가 각각 Alembic의 단일 최신 리비전까지 올라가고 필수 테이블이 만들어져야 합니다. 현재 두 이력은 `0016_merge_schedule_auth`에서 합쳐지며 최신 리비전은 `0018_medication_doses`입니다. 기존 DB 두 개에서는 과거 복약 기록 중 회차를 특정할 수 있는 건만 연결하는지도 검사합니다. 테스트는 임시 메모리 파일시스템에 데이터를 쓰고 성공하거나 오류로 종료될 때 해당 프로젝트를 정리합니다. 강제 종료로 컨테이너가 남으면 `docker compose ls`와 실행 로그의 `caremate-ci-…` 이름을 대조하세요.

**전체 통과 기준**은 백엔드 129개 이상 통과, 그중 PostgreSQL 일정·복약 테스트 20개 이상 통과, 실패·오류·건너뜀 0개입니다. 테스트 명칭이나 분류를 변경할 때는 [검증 스크립트](../../backend/scripts/verify_backend.py)의 결과 검사도 확인하세요.

### Docker 없이 빠르게 확인하기

같은 백엔드 가상환경에서 실행합니다.

```bash
python -m pytest -q -m 'not postgres'
python -m alembic heads
python -m alembic upgrade head --sql
```

첫 명령은 일반 테스트 109개만 실행합니다. 나머지 명령은 리비전과 SQL 생성을 점검합니다. 실제 PostgreSQL에서의 제약조건, 동시 승인, 장애 후 복구와 푸시 재시도는 전체 검증에서 확인하세요. 일반 `pytest` 실행 시 전용 DB 주소가 없으면 PostgreSQL 테스트는 건너뜁니다.

음성 모델을 포함한 개발 서버에는 `python -m pip install -r requirements.txt`도 필요합니다. [개발 DB와 서버 실행 방법](../../backend/README.md)을 따르세요. 테스트용 설정은 개발 서버의 LangGraph 기능을 활성화하지 않습니다.

## 모바일 검증

Node.js 22.13 이상인 22.x 환경에서 프로젝트 루트부터 실행합니다. 현재 잠금 파일의 Expo·React Native 의존성 조합에 맞춰 CI와 같은 설치 옵션을 사용합니다. `npm ci`는 해당 폴더의 기존 `node_modules`를 다시 설치합니다.

```bash
cd mobile
npm ci --legacy-peer-deps --no-audit --no-fund
node --test tests/*.test.cjs
./node_modules/.bin/tsc --noEmit
```

설치 중 `patch-package`가 네이티브 패치 4개를 적용합니다. 모바일 테스트 14개는 대화 재개, 동일 요청 재시도, 녹음 복구, 연속 탭 방지, 계정별 정리와 복약 알림 예약을 검증합니다. [알림 테스트](../../mobile/tests/medicationReminders.test.cjs)는 시계와 Expo 알림을 모의 구현해 한국 시각, 재알림 취소, 권한 거절과 계정 전환을 확인합니다. 실제 기기에서의 마이크·음성인식·음성 출력과 푸시 수신은 [음성 시나리오](voice-agent-e2e.md)를 따라 별도로 확인합니다.

## GitHub Actions

[CareMate CI](../../.github/workflows/ci.yml)는 main 대상 PR과 main 및 CI 구축 브랜치의 push에서 실행됩니다. 워크플로가 기본 브랜치에 반영된 후에는 Actions 화면에서 수동 실행할 수도 있습니다. 백엔드와 모바일은 독립적으로 실행됩니다. 실패하면 해당 작업에서 처음 실패한 단계와 pytest 요약을 확인합니다.

- Docker 연결 오류가 나면 `docker info`와 `docker compose version`을 확인합니다.
- DB 초기화 오류가 나면 로그에서 실패한 시작 리비전과 SQL을 확인합니다. 개발 DB에서 테스트를 재현하지 마세요.
- npm 설치가 실패하면 Node 버전과 설치 옵션을 확인하고 잠금 파일과 패치 대상 버전을 대조합니다.
