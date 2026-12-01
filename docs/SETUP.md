# 계약서 RAG 리포트

근로·주택임대차·금전차용 계약서를 넣으면 위험 조항·근거 조문·수정 문구를 보여 주는 **로컬 RAG** 서비스입니다. 원문은 디스크에 평문으로 두지 않습니다.

## 폴더 구조

```text
app_rag/
  server.py          # FastAPI (8091)
  start_exaone.py    # EXAONE llama-server (8083)
  start_ax.py        # A.X (8082, 선택)
  rag/               # 분할·검색·판정·리포트
  static/            # 웹 UI
  criteria/          # 기준표 카드
  config/            # min_wage.yaml, verify.yaml
  prompts/           # judge 프롬프트
  corpus/            # records.json, 임베딩 캐시
  samples/           # /api/samples 예시
  tests/             # pytest
  eval/              # 발표 숫자 재현 스크립트
  out/               # 실행·평가 결과
  docs/              # 과제·정리 문서
  archive/           # CLEANUP으로 옮긴 구버전·옛 결과
  data_local/        # DB·모델·비밀번호 (git 제외)
```

## 실행

1. 모델 서버(판정용) 먼저:
   ```text
   python start_exaone.py
   ```
   → `http://127.0.0.1:8083` (EXAONE 4.0 32B Q4_K_M)
2. 웹 서버:
   ```text
   python server.py
   ```
   → `http://127.0.0.1:8091` (host는 127.0.0.1만)
3. 브라우저: `/` 랜딩, `/static/review.html` 검토, `/admin` 관리자

A.X가 필요하면 `python start_ax.py` (8082). 기본 분석 모델은 EXAONE입니다.

### 환경변수 (이름만)

| 이름 | 역할 |
|---|---|
| `ANALYZE_MODEL` | `exaone` \| `ax` \| `gpt` (기본 `exaone`) |
| `CARDS_VERSION` | `none` \| `neutral` \| `tuned` (기본 `tuned`) |
| `JWT_SECRET` | 세션 토큰 |
| `ADMIN_PASSWORD` | 관리자 비밀번호(또는 `data_local/ADMIN_PASSWORD.txt`) |
| `FILE_TTL_MINUTES` | 업로드 보관 분 (기본 1440) |
| `ENABLE_GPT` | `1`이면 GPT 경로 허용 |
| `OPENAI_API_KEY` | GPT 사용 시 |
| `GPT_MODEL` | GPT 모델명 |
| `LAW_OC` | 법령 API OC (lawwatch) |

값은 채팅·로그에 출력하지 마세요. `.env` 내용도 출력하지 않습니다.

## 테스트

```text
python -m pytest -q
```

## 모델·검색 설정 (코드 그대로)

| 항목 | 값 | 위치 |
|---|---|---|
| 기본 판정 모델 | EXAONE-4.0-32B (`ANALYZE_MODEL=exaone`) | `rag/settings.py` |
| GGUF | EXAONE 4.0 32B Q4_K_M | `start_exaone.py` / `data_local/models/` |
| 검색 | BM25(문자 bigram) + bge-m3 코사인 | `rag/retrieve.py` |
| 융합 | RRF `k=60` | `rag/paths.py` `RRF_K` |
| 상위 k | 3 | `rag/paths.py` `RETRIEVE_K` |
| 점수 하한 | 0.016 | `rag/paths.py` `RETRIEVE_FLOOR` |
| 기준표 | `criteria/{LAB,LEASE,LOAN}_cards.yaml` (+ neutral) | `rag/criteria.py` |

## 관련 문서

- 발표·실험 타임라인: `docs/EXPERIMENTS.md`
- 프론트 인수인계: `docs/frontend/FRONTEND_HANDOFF.md`
