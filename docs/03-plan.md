# 03. 구현 계획

예산 2시간 (반나절 기준). 마일스톤 8개.

## 기술 구조
- **스택**: React + TypeScript (Vite) / Node + Express / **Supabase (Postgres), 서버에서 `pg`로 직접 접속** / 테스트 Vitest
- **사전 준비 (사용자)**: Supabase 프로젝트 생성, 연결 문자열(`DATABASE_URL`)을 `server/.env`에 넣기. `.env`는 gitignore, `.env.example`만 커밋.
- **Supabase 사용 방침**: 브라우저는 Express API만 호출하고 DB 자격 증명은 서버에만 둔다. 모든 테이블에 RLS를 켜고 정책은 만들지 않아(서버 접속 계정만 접근) 공개 키로 읽기·쓰기를 막는다. supabase-js와 Auth는 쓰지 않는다.
- **폴더 (디렉터리 수준)**
```
food-recomend/
├─ docs/          기획 문서
├─ server/        Express API, Postgres 접근(pg), 적용 엔진, 내보내기, .env
├─ db/            마이그레이션 SQL(스키마·RLS), 시드 SQL, 시드 실행 스크립트
├─ shared/        판정·적용 계획(judge, resolve) 등 서버·화면 공용 타입과 순수 함수
└─ web/           React 앱 (components, pages, api)
```

## 스키마 (Postgres DDL, 이름은 MySQL과 동일). 현재 DB가 비어 있어 `db/` 마이그레이션이 모두 생성한다
- 테이블·컬럼 이름은 큰따옴표로 대소문자를 보존한다 (예: `"Conditions"`, `"Condition_Key"`). 그래야 MySQL 내보내기가 이름 변환 없이 맞다. 서버 코드는 식별자를 반드시 따옴표로 감싸는 헬퍼를 거친다.
- 타입은 MySQL로 옮기기 쉬운 것만 쓴다: 정수 `INTEGER`, 문자열 `VARCHAR`/`TEXT`, 수치 `NUMERIC`, 시각 `TIMESTAMPTZ`(내보낼 때 `DATETIME`). 내부 행 id는 `GENERATED ALWAYS AS IDENTITY` (내보내기 제외).
- 모든 테이블에 `ALTER TABLE ... ENABLE ROW LEVEL SECURITY`를 적용하고 정책은 만들지 않는다.
| 테이블 | 키·제약 |
|---|---|
| Conditions | PK Condition_Key, Describe |
| Chem_Condition, SubChem_Condition | PK (Condition_Key, Spec_Id), Spec_Value_Id NOT NULL |
| Chem_Spec, SubChem_Spec | PK Spec_Id, Name |
| Chem_Spec_Value, SubChem_Spec_Value | PK Spec_Value_Id, Spec_Id, Name |
| TankInfo_EDIT, MixDB_EDIT | 내부 행 id(내보내기 제외), Condition_Key, Edit_Table, Edit_Column, Edit_No, Edit_Value |
| Condition_Select | PK (Chemical_Id, Condition_Key), Priority INT NULL (작을수록 우선) |
| Apply_Log | 앱 전용: id, 적용 시각, Chemical_Id, 대상 테이블·컬럼·행, 이전값, 새값 |
| Tank_Info, Mix_Info | 적용 대상 예시. Tank_Info(Tank_No PK, Temp_Set, Level_Limit, Valve_State), Mix_Info(Mix_No PK, Speed, Ratio, Time) |

- **대상 테이블 설정**: `{Tank_Info: Tank_No, Mix_Info: Mix_No}`처럼 테이블명→PK 컬럼명을 설정으로 둔다. 적용 시 Edit_Table·Edit_Column은 이 설정과 실제 컬럼 목록에 있는 것만 허용 (SQL 주입 방지, 값은 바인딩).

## 판정·적용 로직
- `judge(key, input) → { chem, sub, rows }`: 해당 테이블에 Key 행이 없으면 Pass, 있으면 모든 행에서 `input[Spec_Id] == Spec_Value_Id`여야 Pass. 둘 다 Pass면 TankInfo_EDIT+MixDB_EDIT 행 반환.
- `resolve(chemicalId, input) → applyPlan[]`: Condition_Select의 연결 Key를 모두 judge, Pass한 행을 모아 `(Edit_Table, Edit_Column, Edit_No)`별로 그룹화, 그룹에서 Priority 최솟값 Key의 행만 채택(나머지는 "제외(우선: KEY)"로 표시).
- 충돌 그룹에서 최솟값 Priority가 둘 이상(중복)이면 에러, 적용 거부. 모두 NULL이면 경고(Key명순으로 임시 처리하지 않고 적용 거부).
- 적용: 서버가 `pg` 클라이언트 하나로 `BEGIN` ~ `COMMIT` 트랜잭션을 열고 `UPDATE "<Edit_Table>" SET "<Edit_Column>" = $1::<컬럼타입> WHERE "<PK>" = $2`를 실행, 이전값과 함께 Apply_Log에 기록. 대상 행이 없으면(영향 행 0) 전체 `ROLLBACK`. 컬럼 타입은 `information_schema.columns`에서 읽은 값만 사용한다. 연결은 트랜잭션이 되도록 Supabase의 Session pooler 또는 직접 연결 문자열을 쓴다 (Transaction pooler는 쓰지 않음).

## 마일스톤
| M | 목표 | 끝나면 보이는 것 | 시간 |
|---|---|---|---|
| M1 | Supabase 연결·스키마·시드 + 사이드바 목록·검색 | `npm run dev`로 앱이 뜨고, Supabase에 테이블·시드가 만들어지며, 좌측에 Condition 목록·검색·⚠고아 표시·추가·삭제 | 22분 |
| M2 | 판정 조건 편집 | 선택한 Key의 Chem/SubChem 조건을 Name 드롭다운으로 추가·수정·삭제 | 14분 |
| M3 | 실행 행 그리드 | TankInfo_EDIT/MixDB_EDIT 필터, 셀 편집, 행 추가·복제·삭제 | 15분 |
| M4 | 판정 시뮬레이터 (차별점) | 우측 패널에 값 입력 시 Chem/Sub Pass·Fail과 실행 행 수 실시간 표시 | 10분 |
| M5 | Chemical 연결·우선순위 | Chemical 목록, 연결 Key 추가·삭제, Priority 편집, 충돌 표 | 14분 |
| M6 | 적용 엔진 | 적용 미리보기(현재→새값, 제외 행 표시), 확인 후 UPDATE, 적용 로그 | 18분 |
| M7 | Spec 사전 관리·데이터 점검·SQL 내보내기 | 사전 4개 편집, 점검 화면, MySQL용 `.sql` 다운로드 | 17분 |
| M8 | 최종 QA·마감 | 시나리오 S1·S2 재현, 자동 검증 통과, README | 10분 |

## 각 M 상세 (할 일 / 검증)

**M1** — 할 일: Vite+Express 골격, Supabase 연결(`pg`, `.env`/`.env.example`), 마이그레이션 SQL(스키마·제약·RLS), 시드 스크립트(아래 예시 데이터, 비어 있지 않으면 거부), 사이드바 목록·검색·추가·삭제, 고아 Key 계산. 검증: `/api/health`가 DB 연결을 확인, 시드 후 테이블별 행 수 확인(자동 스크립트), 공개 anon 키로 REST 조회 시 데이터가 보이지 않음 확인, 중복 Key 거부 테스트, 브라우저에서 검색 필터 확인. DB가 필요한 테스트는 트랜잭션 안에서 실행하고 롤백한다.

**M2** — 할 일: Chem/SubChem 조건 API와 UI. Spec 드롭다운, 선택 Spec의 값만 표시, 같은 Key 내 Spec_Id 중복 차단, Spec·값 쌍 필수. 검증: 중복·누락 입력 거부 테스트, 수동으로 S1 2단계.

**M3** — 할 일: TankInfo_EDIT/MixDB_EDIT 통합 그리드, 테이블 필터, 셀 직접 편집·자동 저장, 행 추가·복제·삭제. **완료 조건**: 한 화면에서 Key의 조건과 실행 행을 함께 편집할 수 있다(차별점). 검증: 30행에서 스크롤·편집, 새로고침 후 유지.

**M4** — 할 일: `shared/judge` 구현과 단위 테스트, 우측 패널(조건 Spec 기반 입력 폼, 결과 배지, 실행 행 수), 서랍 접힘. **완료 조건**: 값을 바꾸면 저장 전에 어떤 행이 실행되는지 즉시 보인다(차별점). 검증: Vitest(Key 없음 Pass, 전체 일치 Pass, 하나 불일치 Fail, Chem Fail 시 실행 0행), 수동으로 S1 4단계.

**M5** — 할 일: Condition_Select CRUD, Chemical 화면(연결 Key 목록, Priority 입력), Chemical별 충돌 그룹 표시(같은 수정 행을 건드리는 Key 묶음). 검증: 시드 Chemical 201의 충돌(Speed)이 표시되는지, Priority 중복 시 빨강 표시.

**M6** — 할 일: `shared/resolve` 구현과 Vitest, 적용 미리보기 API·UI, 트랜잭션 적용 API, Apply_Log 기록과 화면 표시, 화이트리스트 검증. **완료 조건**: 미리보기 없이는 적용 불가, 에러(Priority 중복·대상 행 없음)면 [적용] 비활성화·롤백. 검증: Vitest(우선순위 승자, 중복 에러, 미지정 거부, 롤백, 허용되지 않은 테이블명 거부), 적용 전후 Tank_Info/Mix_Info 값 확인.

**M7** — 할 일: Spec/Spec_Value 4개 테이블 CRUD(사용 중인 항목 삭제 방지), 점검 화면, MySQL용 SQL 내보내기(CREATE TABLE + INSERT, 내부 id 제외). 검증: 점검 결과가 아래 의도적 오류 시드와 일치, 사용 중 삭제 거부 테스트, 내보낸 SQL 문법 수동 확인.

**점검 항목**: ① 고아 행(Conditions에 없는 Key를 쓰는 판정·실행·Condition_Select 행) ② 사전에 없는 Spec_Id·Spec_Value_Id, Spec_Value가 해당 Spec 소속이 아님 ③ 같은 Chemical에서 충돌 행의 Priority 중복(에러), 미지정(경고) ④ Edit_Table·Edit_Column이 설정에 없거나 Edit_No 행이 대상 테이블에 없음.

**M8** — 할 일: QA 체크리스트 수행, README(Supabase 준비·시드 방법 포함), `.env.example`, `.gitignore`(`.env`, node_modules). 검증: ① `npm test`, build, lint 통과 ② S1·S2 재현 ③ 창 폭을 좁혀 서랍 동작 ④ 서버 재시작 후 데이터 유지, 한글 Name·IME 입력, 빈 입력, 긴 Edit_Value.

## 시드 예시 데이터 (Condition 10개)
데이터가 전혀 없으므로 앱이 최초 실행 시 아래를 넣는다. 의도적으로 충돌·오류 케이스를 포함한다.

**Chem_Spec** (Spec_Id, Name): 1 온도 / 2 농도 / 3 점도
**Chem_Spec_Value** (Value_Id, Spec_Id, Name): 1·1 상온 / 2·1 고온 / 3·1 저온 / 4·2 5% / 5·2 10% / 6·3 낮음 / 7·3 높음
**SubChem_Spec**: 1 용기재질 / 2 세정모드
**SubChem_Spec_Value**: 1·1 PE / 2·1 SUS / 3·2 일반 / 4·2 강력

**Conditions** (Key — Describe): TANK_HIGH_TEMP 고온 탱크 / TANK_LOW_TEMP 저온 탱크 / TANK_ACID 산성 약품 탱크 / TANK_CLEAN 세정 탱크 / TANK_SAFE 안전 기본(조건 없음) / MIX_STD 표준 혼합 / MIX_FAST 고속 혼합 / MIX_ACID 산성 혼합 / MIX_DILUTE 희석 혼합 / MIX_IDLE 대기 혼합(조건 없음)

**Chem_Condition** (Key: Spec_Id=Value_Id): TANK_HIGH_TEMP 1=2 / TANK_LOW_TEMP 1=3 / TANK_ACID 1=1, 2=5 / MIX_STD 2=4 / MIX_FAST 1=1, 3=7 / MIX_ACID 2=5 / MIX_DILUTE 2=4, 3=6
**SubChem_Condition**: TANK_ACID 1=2 / TANK_CLEAN 2=4 / MIX_ACID 1=1

**Condition_Select** (Chemical_Id, Key, Priority): 101 TANK_HIGH_TEMP 1, 101 TANK_ACID 2 (충돌, 정상 해결) / 102 TANK_LOW_TEMP 1, 102 TANK_CLEAN 2 (충돌, 정상 해결) / 103 TANK_SAFE 1 / 201 MIX_STD 1, 201 MIX_FAST 2 (충돌, 정상 해결) / 202 MIX_ACID 1, 202 MIX_DILUTE 1 (**Priority 중복 → 점검 에러**) / 203 MIX_IDLE NULL (**미지정 경고**)

**TankInfo_EDIT** (Key, Edit_Table, Edit_Column, Edit_No, Edit_Value): TANK_HIGH_TEMP Tank_Info Temp_Set 1 80 / TANK_HIGH_TEMP Tank_Info Valve_State 1 OPEN / TANK_ACID Tank_Info Temp_Set 1 40 (**HIGH_TEMP와 충돌**) / TANK_ACID Tank_Info Level_Limit 1 70 / TANK_LOW_TEMP Tank_Info Temp_Set 2 10 / TANK_CLEAN Tank_Info Temp_Set 2 25 (**LOW_TEMP와 충돌**) / TANK_CLEAN Tank_Info Valve_State 2 CLOSE / TANK_SAFE Tank_Info Level_Limit 3 50
**MixDB_EDIT**: MIX_STD Mix_Info Speed 1 100 / MIX_STD Mix_Info Ratio 1 0.35 / MIX_FAST Mix_Info Speed 1 300 (**MIX_STD와 충돌**) / MIX_ACID Mix_Info Ratio 2 0.20 / MIX_DILUTE Mix_Info Ratio 2 0.10 (**MIX_ACID와 충돌, 같은 Priority**) / MIX_DILUTE Mix_Info Time 2 60 / **ORPHAN_X** Mix_Info Time 9 30 (**고아 Key, 대상 행도 없음**)

**적용 대상 초기값**: Tank_Info 1~3행(Temp_Set 20, Level_Limit 60, Valve_State CLOSE) / Mix_Info 1~2행(Speed 50, Ratio 0.5, Time 10)

**기대 결과 예시** (QA 기준): Chemical 101에 입력 온도=고온, 농도=10%, 용기재질=SUS이면 TANK_HIGH_TEMP와 TANK_ACID가 모두 Pass. Tank_Info #1 Temp_Set은 Priority 1인 TANK_HIGH_TEMP의 80이 적용되고 TANK_ACID의 40은 제외, Level_Limit은 70, Valve_State는 OPEN이 적용된다.

## 차별점 반영 위치
`01-requirements.md`의 차별점 ("통합 편집과 판정 시뮬레이터로 저장 전에 어떤 행이 실행되는지 확인")은 **M3**(통합 편집)과 **M4**(시뮬레이터)의 완료 조건에 들어 있고, 적용 전 확인은 **M6**의 미리보기 완료 조건으로 이어진다.

## v2로 미루는 것
- CSV/Excel 가져오기
- 실제 MySQL 직접 연결·동기화 (현재는 SQL 내보내기)
- 로그인·권한, 상세 변경 이력과 되돌리기 (적용 로그만 제공)
- 모바일 화면

## (가정) 목록 요약 — 마지막 뒤집을 기회
1. 스택은 React+TS(Vite)+Express+Supabase(Postgres, 서버에서 `pg` 직접 접속)이고, 개인·팀 내부용 데스크톱 전용. 로그인 없음, RLS 켜고 정책 없음.
2. 시뮬레이터와 적용의 입력값은 화면에서 Spec별로 값 하나를 고르는 방식 (실제 "저장된 값"의 위치가 불명).
3. Supabase의 예시 대상 테이블(Tank_Info, Mix_Info)에만 적용. 실제 MySQL은 SQL 내보내기로 반영. Supabase 프로젝트와 `DATABASE_URL`은 사용자가 준비하고 `public` 스키마를 사용.
4. 대상 테이블 PK 컬럼명은 설정으로 지정 (예시 Tank_No, Mix_No).
5. TankInfo_EDIT/MixDB_EDIT에는 내부 행 id를 추가하지만 내보내기에서는 제외.
6. Condition 삭제 시 연관된 판정·실행·Condition_Select 행은 확인창 후 함께 삭제.
7. Priority 중복은 적용 거부, 미지정 충돌도 적용 거부(점검에서 경고로 표시).
8. 시드는 예시 10개이며, CSV 가져오기는 v2.
9. Condition_Key는 문자열, Spec_Id·Spec_Value_Id·Chemical_Id는 정수.
