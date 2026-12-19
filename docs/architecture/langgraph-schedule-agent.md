# LangGraph 일정 및 복약 등록 파일럿

기본 일정 그래프와 [선택형 복약 등록 흐름](#매일-복약-일정-등록)을 함께 관리한다.

말이나 글로 일정 하나를 요청하고, 부족한 정보를 채우고, 등록 전 내용을 수정·취소·재확인하는 흐름에 LangGraph를 적용한다. **수정과 취소는 등록 전 초안에 적용된다. 이미 저장된 일정의 변경·삭제는 이번 범위에 포함하지 않는다.**

## 사용 흐름

| 사용자 | CareMate 동작 |
| --- | --- |
| 내일 병원 일정 등록해줘 | 시간이 없으면 “몇 시로 잡을까요?” |
| 오후 3시 | 서울 시간 기준의 확정된 날짜와 15:00을 읽고 확인 요청 |
| 네, 오후 4시로 바꿔줘 | 등록하지 않고 16:00으로 초안을 수정한 뒤 다시 확인 |
| 네 | 방금 확인한 초안의 ID와 버전이 맞을 때 한 번 등록 |
| 네, 취소해줘 | 등록 전 요청을 종료하고 일정은 저장하지 않음 |

확인 문구에 “네”가 들어 있다고 무조건 실행하지 않는다. 정확한 승인 표현만 인정하며, 수정과 취소를 먼저 구분한다. 다른 질문으로 넘어가려면 현재 등록 요청을 먼저 취소하도록 안내한다. 날짜·시간 수정은 기존의 한국어 날짜/숫자 시간 파서를 사용하고, 제목 변경은 “제목을 검진으로 바꿔줘”처럼 명시한다. 해석할 수 없는 표현은 다시 확인한다.

## 구성

```mermaid
flowchart TD
    A[음성 전사 또는 텍스트] --> B[기존 의도 분류]
    B -->|일정 등록| C[정보 정리와 검증]
    B -->|다른 기능| L[기존 처리]
    C --> D[질문과 초안 저장]
    D --> E[사용자 답변 대기]
    E --> F{답변 해석}
    F -->|정보 추가 또는 수정| C
    F -->|불명확하거나 오래된 승인| D
    F -->|취소 또는 만료| X[종료]
    F -->|현재 초안 승인| G[일정과 실행 기록을 함께 저장]
    G --> H[완료 응답]
    G --> I[알림 발송 대기열]
    I --> J[푸시 발송과 재시도]
```

- `backend/app/services/schedule_graph.py`: 상태, 단계, 분기, `interrupt()`와 재개. 대기 노드에는 외부 부작용이 없다.
- `backend/app/services/schedule_graph_service.py`: Postgres 체크포인트, 요청 결과 복구, 세션 소유 정보 검사, 중복 실행 방지.
- `backend/app/services/schedule_service.py`: 기존 일정 저장 기능을 재사용한다. 확정된 초안은 다시 LLM으로 해석하지 않는다.
- `backend/app/services/schedule_outbox_service.py`: 일정 저장과 분리된 푸시 처리.
- `mobile/services/chatConversation.ts`: 대상자·역할·보호자 연결·API 주소별 대화 저장, 동일 요청 재시도, 미완료 녹음 보관.

LLM은 초기 의도와 정보를 추출한다. LangGraph는 어떤 정보를 더 물을지, 언제 멈출지, 어떤 초안을 실행할지 관리한다. LangChain 전체 체계로 앱을 전환하거나 여러 에이전트를 생성하지 않는다. LangGraph의 의존성으로 `langchain-core`가 설치된다.

## 상태와 저장 보장

상태에는 초안의 날짜·시간·제목, 질문, 부족한 항목, 초안 ID/버전, 만료 시각, 최근 요청 ID, 실행 결과만 저장한다. DB 연결이나 요청 객체는 체크포인트에 넣지 않는다. `내일` 같은 상대 날짜는 최초 정리 시 `Asia/Seoul` 기준 절대 날짜로 고정한다. 수정하면 버전과 확인 유효 시간을 갱신한다. 기본 유효 시간은 15분이다.

| 저장소 | 역할 |
| --- | --- |
| LangGraph 공식 checkpoint 테이블 | 서버 재시작 후 중단 지점 재개 |
| `schedule_graph_sessions` | 세션의 대상자·역할·연결 정보와 실행 thread 연결 |
| `schedule_graph_threads` | 세션에 속한 현재 및 이전 checkpoint thread 식별자 |
| `schedule_graph_requests` | 요청 ID, 입력 해시, 원문/전사, 재개 입력, 처리 결과 |
| `schedule_graph_executions` | `초안 ID:버전`별 저장 결과 |
| `schedule_graph_outbox` | 저장 완료 후 보내야 할 알림과 재시도 상태 |

한 대화의 동시 요청은 PostgreSQL advisory lock으로 직렬화한다. 다른 요청이 처리 중이면 HTTP 409를 반환한다. 서버가 처리 도중 끊긴 요청은 동일한 `client_message_id`로 복구해야 한다. 미완료 요청을 두고 다른 요청을 시작하지 않는다.

일정, 앱 내 알림, 실행 기록, 푸시 대기열은 같은 DB 트랜잭션으로 저장한다. 저장 전 실패하면 함께 롤백한다. 저장 후 체크포인트나 응답 기록 전에 실패하면 실행 기록을 찾아 기존 결과를 반환한다. **동일 초안 실행의 일정 DB 쓰기를 한 번으로 제한하는 보장**이며, 새 요청으로 독립적으로 만든 같은 내용의 일정까지 합치는 중복 검사는 아니다.

음성 재전송은 녹음 바이트의 해시를 확인하고 처음 저장한 전사를 재사용한다. 같은 요청 ID에 다른 녹음이나 다른 확인 버전을 보내면 거절한다. 일반 대화 로그는 기존 저장 방식을 사용하므로 재시도 시 로그가 반복될 수 있다.

## API와 앱

기존 `POST /api/v1/chat/message`, `POST /api/v1/chat/speech`를 유지한다. 두 API 모두 `proposal_id`, `proposal_version`을 응답하고 다음 요청에서 받는다. 음성 API에서는 multipart 폼 필드로 전달한다.

```json
{
  "text": "네",
  "mode": "basic",
  "context_source": "text",
  "session_id": "같은 대화를 식별하는 ID",
  "client_message_id": "이번 발화를 식별하는 ID",
  "proposal_id": "직전 응답의 초안 ID",
  "proposal_version": 2
}
```

새 발화는 새 요청 ID를 사용한다. 통신 실패에 대한 재시도는 저장해 둔 **동일한 요청 전체**를 보낸다. 앱이 요청을 전송하기 전에 이를 파일에 저장한다. 성공 응답에서는 재개에 필요한 세션과 확인 정보만 저장한다. 녹음은 결과 확인 전까지 앱 문서 디렉터리에 보관하고 확인 후 삭제한다. 재실행 시 확인 상태를 복원하고, 미완료 요청이 있으면 “이전 요청 다시 확인” 버튼을 제공한다. 문서 디렉터리가 없는 환경은 메모리 저장만 지원한다.

두 요청 모두 `Authorization: Bearer <access_token>`이 필요하다. 서버는 인증된 세션에서 대상자, 역할, 보호자 연결을 결정한다. 이 값이 바뀌면 기존 그래프를 재개할 수 없다. 승인 직전 받은 초안 ID와 버전을 사용한다. HTTP 409가 발생하면 기존 발화 ID와 내용을 유지해 재시도한다.

## 실행 준비

Python 3.11 환경에서 백엔드 디렉터리를 기준으로 실행한다. `DATABASE_URL`은 적용하려는 DB로 설정한다. 일반 마이그레이션과 LangGraph 공식 체크포인트 초기화를 모두 완료한 뒤 기능을 켠다.

```bash
source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
python -m scripts.setup_schedule_graph
```

백엔드 `.env` 또는 배포 환경에 설정한다.

```dotenv
LANGGRAPH_SCHEDULE_ENABLED=true
LANGGRAPH_SCHEDULE_ACCEPT_NEW=true
AGENT_SESSION_TTL_MINUTES=15
```

서버를 재시작하고 새 앱 코드로 테스트한다. 버전은 `langgraph==1.2.16`, `langgraph-checkpoint-postgres==3.2.0`으로 고정했다. 기본값 `LANGGRAPH_SCHEDULE_ENABLED=false`는 준비되지 않은 기존 DB에서 그래프가 실행되는 것을 막는다. 체크포인트 DDL을 채팅마다 실행하지 않는다. 일반 에이전트의 세션 키도 계정과 역할별로 분리한다. 이전 버전에서 소유자를 확인할 수 없는 미완료 요청은 새 대화에서 다시 시작한다.

성공한 채팅 요청 후에는 백그라운드 작업이 발송 대기열을 처리한다. 새 채팅이 없어도 실패한 푸시를 재시도하려면 아래 작업을 운영 스케줄러에서 주기적으로 실행해야 한다. 이 브랜치는 운영 스케줄러를 자동 등록하지 않는다.

```bash
python -m scripts.deliver_schedule_notifications
```

푸시는 Expo 접수 결과를 확인하며 실패 시 최소 1분 후 다시 시도한다. 이미 Expo가 접수한 직후 서버가 종료되면 같은 푸시가 다시 갈 수 있다. 안정적인 `eventId`를 실어 보내지만 현재 앱이 이 값으로 수신 중복을 제거하지는 않는다. Expo 접수 성공은 최종 기기 전달 성공을 뜻하지 않는다. 일정 DB 중복 방지와 푸시 전달 보장을 구분한다.

신규 그래프 진입을 중단하려면 `LANGGRAPH_SCHEDULE_ACCEPT_NEW=false`로 바꾸고 `ENABLED=true`를 유지한다. 기존 그래프와 재시도는 이어지고 새 요청은 기존 처리로 들어간다. 대기 요청을 종료·복구한 뒤에만 전체 기능을 끈다. 응답을 잃은 클라이언트의 재시도 기간이 끝나기 전에 그래프 테이블이나 실행 기록을 삭제하지 않는다. [보존 기간과 정리 작업](privacy.md)에 따라 요청·실행 이력과 등록된 체크포인트를 정리한다. 정기 작업이 활성화되면 푸시 재시도도 함께 처리한다.

## 검증

[개발 및 자동 테스트](../test-scenarios/development-and-ci.md)에 따라 전용 PostgreSQL 16을 띄우고 전체 테스트를 실행합니다.

```bash
# backend 디렉터리, Python 3.11 가상환경
python -m pip install -r requirements-test.txt
python -m scripts.verify_backend
```

이 명령은 테스트 DB를 만들고 마이그레이션과 체크포인트 초기화를 수행한 뒤 테스트 종료 시 DB를 정리합니다. 일반 `pytest`는 `CAREMATE_TEST_DATABASE_URL`이 없으면 PostgreSQL 테스트를 건너뜁니다. 수동으로 테스트할 경우에는 이름이 `_test`로 끝나는 별도 DB만 사용하세요. 테스트가 생성한 사용자는 수동 실행 후 DB에 남습니다.

검증 범위: 누락 정보 질문, 수정 후 재확인, 취소, 오래된 승인 거절, 만료, 그래프 재구성 후 재개, DB 커밋 전·후 장애 복구, 응답 기록 유실, 동시 승인, 푸시 실패 재시도, 텍스트/음성 API, 녹음 재전송, 앱 저장소 복원과 중복 탭 방지.

실제 마이크·STT 제공자·실기기 TTS·푸시 수신은 별도 실기기 검증이 필요하다. 기존 `stt_confidence` 값은 휴리스틱이므로 실제 음성 인식 정확도의 보장으로 사용하지 않는다. 보호자 메시지와 이미 저장된 일정 수정·삭제에는 이 그래프의 중복 실행 방지가 적용되지 않는다.

## 공식 참고 문서

- [LangGraph 개요](https://docs.langchain.com/oss/python/langgraph/overview)
- [중단과 재개](https://docs.langchain.com/oss/python/langgraph/interrupts)
- [영속 저장](https://docs.langchain.com/oss/python/langgraph/persistence)
- [Durable execution](https://docs.langchain.com/oss/python/langgraph/durable-execution)


## 매일 복약 일정 등록

복약 일정 등록은 시범 기능이다. 위의 마이그레이션과 체크포인트 초기화를 마친 테스트 환경에서 아래 값을 설정하고 API를 재시작한다.

```dotenv
LANGGRAPH_SCHEDULE_ENABLED=true
LANGGRAPH_SCHEDULE_ACCEPT_NEW=true
LANGGRAPH_MEDICATION_ENABLED=true
```

기본값은 `LANGGRAPH_MEDICATION_ENABLED=false`다. 이때 새 복약 요청은 기존 처리 방식을 사용한다. 시범 기능을 끌 때는 복약 설정만 먼저 끄고 진행 중인 초안과 재시도가 끝날 때까지 일정 그래프를 유지한다. 새 DB 마이그레이션은 필요 없다.

### 대화 예시

| 사용자 발화 | 처리 |
| --- | --- |
| 혈압약 매일 아침에 먹는 거 등록해 줘 | 구체적인 시각을 묻는다. |
| 여덟 시 반 | 매일 08시 30분으로 표시하고 확인을 요청한다. |
| 네, 저녁 7시로 바꿔줘 | 초안을 19시로 수정하고 버전을 올린다. |
| 네 | 최신 초안 ID와 버전이 일치하면 저장한다. |

- 앱은 텍스트와 음성 모두 후속 발화마다 직전 응답의 `proposal_id`와 `proposal_version`을 보낸다. 수정 전 승인은 저장하지 않는다. 전송 실패 시 원래 발화와 요청 ID를 재사용한다.
- 서버는 약 이름 한 개와 하루 한 시각을 확인한다. 시간대만 말하면 시각을 묻고, ‘8시’처럼 오전·오후가 불분명하면 구분을 요청한다. 날짜 지정, 격일, 여러 시각 등 지원하지 않는 패턴을 감지하면 등록하지 않는다. 인식하지 못한 약 이름은 따로 말해 달라고 요청할 수 있다.
- 기존 그래프의 체크포인트와 실행 이력을 재사용한다. 같은 대상자·약 이름·시각의 등록은 PostgreSQL 트랜잭션 잠금으로 직렬화한다. 기존 기록의 메모와 활성 상태를 보존한다. 약의 별칭이나 철자가 다른 이름까지 동일한 약으로 판단하지 않는다.
- 저장 대상은 `medications`다. 일반 일정이나 복용 완료 이력은 생성하지 않는다. ‘취소’는 저장 전 초안을 닫는다. 이미 저장된 복약 일정의 변경·삭제, 복용량 결정, 기기 알림 수신 검증은 이번 범위에서 제외한다.

[단위 테스트](../../backend/tests/test_medication_graph.py)와 [PostgreSQL API 테스트](../../backend/tests/test_schedule_graph_postgres.py)에서 재확인, 동시 등록, 음성 재전송과 커밋 후 장애 복구를 확인한다. 음성 테스트는 전사 결과를 고정한다.
