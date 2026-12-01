> 결과 파일(out/, archive/)은 용량·데이터 보호 때문에 저장소에 포함하지 않았습니다. 아래 경로는 원래 작업 폴더 기준입니다.
> `eval/pairs.jsonl`은 팀이 만든 **합성 평가 데이터**입니다(인명·식별값은 `{{}}` 빈칸). 실제 계약서 원문이 아닙니다.

# 실험 타임라인

발표 숫자는 `docs/cleanup/INVENTORY.md` 1-2 표를 기준으로 적는다. archive로 옮긴 결과는 `archive/` 아래 새 경로를 쓴다.

## 발표 숫자 (1-2)

| 발표 숫자 | 상태 | 결과·근거 |
|---|---|---|
| 데이터 180건 · 2,390조항, dev 60/799 · test 120/1,591 | 부분확인 | `WORK/datasets/splits/dev_test_split.json`, seed 42 (`docs/PROGRESS.md`) |
| 오탐 A.X 12.9% / EXAONE 0.3% / GPT 0.8%, 정상 0/5·4/5·3/5 | 확인 | `out/FINAL_TEST_REPORT.md` LAB·tuned L58/L46/L34 |
| 기준표 효과 47.9%→9.3%, 재현율 97.0/94.0 · 36.2/45.7 | 확인 | `out/FINAL_TEST_REPORT.md` EXAONE none→tuned ALL |
| 독소 89중 81 경고, 정상 20중 17 안전 | 확인 | 같은 파일 L49 깨끗통과·점수79 |
| 서식 PDF 15장 독소 18중 16 경고 | 확인 | `out/split_meta/REPORT.md` L90 |
| 근거 일치율 차용≈84 · 근로≈80 · 임대≈61 | 확인 | `out/legal_level/REPORT.md` L132–134 |
| 법령 104(법률+시행령 98·판례 4·고시 2), 기준표 44 | 부분확인 | `corpus/records.json`, `criteria/*_cards.yaml` |

## 시간 순 실험

| 시기·작업 | 무엇을 했나 | 결과 숫자 | 결론 | 결과 경로 |
|---|---|---|---|---|
| LAB 카드 연결 | 근로 기준표를 판정에 연결·반복 튜닝 | toxic 탐지↑, safe 오탐 목표 미달 | 부분 채택 후 공정 재실행으로 이관 | `archive/out/LAB_CARDS_CONNECT_REPORT.md` 등 |
| QUANT / FIX 라운드 | 도메인 합계 지표·검증 규칙 정리 | 경고포착·오탐·과잉경고 표 | 설정 freeze 재료 | `archive/out/QUANT_*`, `archive/out/FIX_*` |
| NEUTRAL_CARDS | 카드 없는/중립/튜닝 비교 | 과잉경고·깨끗통과 변화 | tuned 채택 방향 | `out/NEUTRAL_CARDS_REPORT.md` (남김) / 일부 archive |
| FAIR_RERUN | 가리기 버그 수정 후 공정 재측정 | mask changed 266→0, 모델×카드 표 | 공정 비교 채택 | `out/FAIR_RERUN_REPORT.md`, `out/quant_fair/` |
| FINAL_TEST | test 세트 EXAONE·AX·luna × none/neutral/tuned | 위 발표 오탐·기준표 효과·81/89·17/20 | 서비스 기본=EXAONE+tuned | `out/FINAL_TEST_REPORT.md`, `out/quant_test/`, `eval/final_test_*.py` |
| LEGAL_LEVEL | 실제 서식·독소 유형 수준 평가 | 독소 조항 경고 등 | 서비스 체감 근거 | `out/legal_level/` |
| SPLIT_META | 서식 꼬리·동의·※를 meta 분리 | toxic 경고 **16/18** | 채택 | `out/split_meta/REPORT.md`, `rag/split.py` |
| LAW_WATCH | 법령 개정→카드 버전 | 799/799 프롬프트 같음 | 채택(관리자 탭) | `out/lawwatch/`(일부), `rag/lawwatch/` |
| CLEANUP | 보관 파일 archive 이동·문서화 | 보관 3504(+pii_v1 원위치), pytest 70 | 정리 완료(문서 단계) | `docs/cleanup/`, `archive/` |

## 참고

- FINAL_TEST 두 번째 표(L63~): 고정 설정이 아니라 **dev 최적 설정** 재집계.
- 1-2 스크립트가 문자열로 가리키는 경로 존재 여부: `docs/cleanup/EXPERIMENT_PATHS.md` (실행 없이 정적 조사, 없는 파일은 원위치 후보만).
