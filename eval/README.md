# 평가 세트 만들기

임베딩 모델·청킹·프롬프트는 모두 이 세트의 점수로 비교한다 (`docs/plans/phase3.md` 4절). 세트가 없으면 "느낌상 좋아졌다"밖에 말할 수 없다.

## 파일

| 파일 | 역할 | 커밋 |
|---|---|---|
| `eval/questions.jsonl` | 질문. 한 줄에 하나 (형식: `eval/questions.py` 설명) | O |
| `eval/questions.draft.jsonl` | `python -m eval.draft`·`eval.graph_draft`가 만든 후보. 정답을 채워 `questions.jsonl`로 옮긴다 | X (데이터에서 생성) |
| `eval/results/` | `python -m eval.run` 결과 | X |

## 빠른 길: `python -m eval.review`

JSON을 손으로 고치지 않아도 된다. 후보를 한 개씩 보여 주면서 **그 섹션의 원문(DuckDB에 파싱된 글과 표)**을 함께 띄우니, 읽고 정답을 치면 끝이다.

```bash
python -m eval.draft --seed      # 후보 만들기 (한 번)
python -m eval.review            # 한 개씩 보며 정답 입력 → questions.jsonl에 ready로 저장
python -m eval.review --type 정형표   # 유형 하나만
```

입력: 정답 글자(저장) / Enter(건너뛰기) / m(원문 더 보기) / `e <섹션 일부>`(근거 섹션 바꾸기, 답이 다른 주석에 있을 때) / d(후보 삭제) / q(종료).
"없음" 유형은 `python -m eval.locate <접수번호> "<낱말>"`로 정말 없는지 본 뒤 `y`.
숫자(지분율·배당·직원 수)는 화면의 뷰어 링크로 한 번 대조하는 것을 권한다. 정답은 사람이 읽고 치는 것이고 코드는 추측하지 않는다.

## 손으로 하는 순서 (노트북, 2~3시간)

1. **후보 만들기**
   ```bash
   python -m eval.draft --seed
   ```
   대상 회사의 최신 사업보고서(지주는 틀 전부, 자회사는 회사마다 2개)와 전 연도 보고서(시점 유형)로 후보를 만든다.
   접수번호와 근거 섹션 경로는 데이터에서 채워지고 **정답(`answer`)은 비어 있다**. `--seed`는 Phase 2 질문 4개의 접수번호도 채운다.
   새 후보의 번호는 `questions.jsonl`에 이미 있는 `d###` 다음부터 매겨져 ready 질문과 겹치지 않는다.

   **2차 틀 (2026-11-25, 종류 넓히기):** 자본적정성(BIS)·지급여력(K-ICS)·순자본비율(NCR)·자산건전성·사업 부문 비중·소송(우발부채)·제재·시장위험·유동성위험.
   업종마다 건전성 지표 이름이 달라 은행·지주는 BIS, 보험은 K-ICS, 증권은 NCR 틀만 걸린다. 2차 틀만, 틀마다 4개까지:
   ```bash
   python -m eval.draft --templates capital_adequacy solvency ncr asset_quality segment lawsuit sanction market_risk liquidity_risk --per-template 4
   python -m eval.review
   ```
   틀이 짚은 섹션에 답이 없으면(소제목 깊이가 다르거나 제목이 다름) `e <섹션>`으로 바꾸거나 `d`로 지운다. 몇 개가 0개로 걸리면 제목 정규식을 고친다.

2. **30개 고르기.** 분포 목표: 정형표 10 · 서술 10 · 시점 5 · 없음 5. 지주 4곳만 아니라 자회사(은행·카드·증권·보험)와 2022~2025년이 섞이게.
   회사 이름이 어색한 질문, 섹션이 비어 보이는 후보는 지운다.

3. **정답 확인.** 후보의 `note`에 있는 뷰어 링크(`https://dart.fss.or.kr/dsaf001/main.do?rcpNo=접수번호`)를 열어 근거 섹션을 직접 보고 `answer`를 적는다.
   - 표에 있는 값은 표에 적힌 그대로 (단위 포함: "1,234백만원", "70.0%")
   - 서술은 원문 요지 2~3문장. 원문에 없는 말을 보태지 않는다
   - 섹션 경로가 맞는지 모르겠으면 정답에 나오는 글자로 찾는다:
     ```bash
     python -m eval.locate 20260313001191 "신한금융지주회사"
     ```
     출력된 경로를 `evidence_section`에 붙인다. 경로 전체가 아니라 뒷부분 일부만 적어도 된다 (부분 일치)
   - **확인하지 못한 질문은 ready로 바꾸지 않는다.** 추측으로 적은 정답은 평가 전체를 망친다

4. **없음 유형.** `questions.jsonl`에 미리 적힌 5개는 뷰어의 본문 검색으로 정말 없는지 확인하고 ready로 바꾼다. 있으면 질문을 바꾼다.

5. `status`를 `ready`로 바꾸고 `questions.jsonl`에 붙인다. `id`는 겹치지 않게 (`q001`부터 다시 매겨도 된다).

6. **형식 검사와 기본선 실행**
   ```bash
   python -c "from eval.questions import load_questions; qs = load_questions(); print(len(qs), sum(q.is_ready for q in qs))"
   ```
   ```bash
   python -m eval.run --retrieval-only --label baseline
   ```
   키워드 기본선의 hit@5·MRR이 나온다. 이 숫자가 임베딩(6번 PR)·하이브리드(8번 PR)와 비교하는 바닥이다.

7. `questions.jsonl`을 커밋해 push한다. 결과 파일은 커밋하지 않는다.

## 그래프 질문 12개 (Phase 4, 결정 0011)

추론·계층·의미·통합 갈래마다 3개. 정답 **초안**은 DuckDB 관계 테이블(Phase 2에서 검증)에서 SQL로 만든다 — 그래프를 거치지 않은 기준 답이라, 그래프 답과 대조하면 적재·템플릿 버그가 드러난다.

```bash
python -m eval.graph_draft              # 초안 12개 → questions.draft.jsonl (g01~g12만 바꿔 씀, 이미 ready면 건너뜀)
python -m eval.graph_draft --compare    # + 그래프로도 풀어 대조 (Neo4j에 조각·관계가 있어야 함). "일치 12/12"가 목표
python -m eval.review --type 다중경로     # 초안 답과 근거 원문을 보며 뷰어로 확인 → a(초안 그대로 저장) 또는 고친 답을 쳐서 저장
```

- 초안은 `status: draft`다. 사람이 근거 접수번호로 뷰어를 열어 확인한 것만 `a`로 ready가 된다. `a`는 확인을 대신하지 않는다.
- 질문에는 `graph_kind` 칸이 붙고, `eval.run`이 갈래별 점수를 따로 낸다.
- "의미" 갈래(g07~g09)의 합병 관계는 연혁 글에만 있다. 초안은 공시 목록에 나온 이름 순서까지만 보여 주므로, 연혁으로 확인한 뒤 corp_code가 바뀐 경우는 `config/corp_lineage.csv`에 근거 접수번호와 함께 적는다(그래야 그래프가 답한다).
- 대조에서 "다름"이 나오면 먼저 SQL 답이 뷰어와 맞는지 본다. SQL이 맞으면 그래프 쪽(적재 수·템플릿) 문제다.

## 규칙

- 정답과 접수번호는 사람이 뷰어에서 확인한 것만 적는다 (계획 4절). 코드가 정답을 추측해 채우지 않는다
- 임원 생년월 같은 개인정보는 질문·정답에 넣지 않는다. 공개 저장소다
- `phase: 4` 질문(다중경로)은 RAG만으로는 못 답한다. 검색이 근거 공시를 찾는지만 잰다
- "없음" 유형은 검색 지표에서 빠지고, LLM 단계(9번 PR)에서 "모른다"고 답하는지로 채점한다

## 지표

- `hit@5 공시`: 상위 5개 조각 중 근거 접수번호의 조각이 있는 비율
- `hit@5 섹션`: 그중 경로에 `evidence_section`이 들어 있는 조각이 있는 비율 ("맞는 보고서, 엉뚱한 섹션"을 구분)
- `MRR`: 첫 정답 조각 순위의 역수 평균
- 목표(계획 2절): hit@5 공시 80% 이상

## 점수가 바뀌었을 때: 어느 질문이 바뀌었나

```bash
python -m eval.compare                          # eval/results의 가장 최근 검색 결과 두 개
python -m eval.compare 예전.json 새것.json        # 파일을 골라서
```

질문별로 떨어진 것(맞춤 → 놓침), 올라간 것, 순위만 바뀐 것을 나눈다. 떨어진 질문은 예전·새 상위 5개 경로를 찍고, 마지막 줄에 그 질문들로 돌릴 `notebooks/rank_diag.py` 명령을 준다. 검색 전용(`--retrieval-only`) 결과 파일만 비교한다.
