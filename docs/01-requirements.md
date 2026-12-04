# 01. 요구사항 — Condition 관리 앱

> 예산: 2시간 (반나절 기준 상한 적용). `(가정)` 표시는 사용자가 마지막으로 뒤집을 수 있는 항목.

## 한 줄 정의
Condition_Key 하나를 기준으로 판정 조건(Chem/SubChem)과 실행 대상(TankInfo_EDIT/MixDB_EDIT)을 한 화면에서 관리하고, Chemical_Id별로 연결된 Condition의 실행 행을 우선순위에 따라 대상 테이블에 실제로 적용하는 DB 관리 도구.

## 핵심 문제
Condition 개념의 데이터가 10개 안팎의 테이블에 흩어져 있어, 한 Key에 무엇이 걸려 있고 어떤 값에서 실행되는지 보려면 테이블마다 조회해야 한다. 한 Chemical_Id에 여러 Key가 엮여 같은 수정 행을 건드릴 때 어느 값이 이기는지도 불분명하다. 고아 데이터(Conditions에 없는 Key)도 찾기 어렵다.

## 주 사용자와 사용 상황
- 직업·역할: 설정 데이터를 직접 관리하는 개발자/운영 담당 1인 (사용자 본인).
- 사용 빈도: 조건 추가·수정 시마다 (수시).
- 사용 시점: 실제 MySQL에 반영하기 전에 조건을 편집·검증하고 적용 결과를 확인할 때.

## 환경 (확정 + 가정)
- 목적: 개인·팀 내부 업무 도구 (가정)
- 디바이스: 데스크톱 브라우저 (가정)
- 스택: React + TypeScript(Vite) + Node(Express) 서버 (가정). 서버가 Supabase Postgres에 직접 접속한다.
- 저장: **Supabase (Postgres)**. 실제 운영은 MySQL이므로 Supabase는 개발·검증용 DB다. 테이블·컬럼 이름은 MySQL과 똑같이(대소문자 포함) 만들고, MySQL용 SQL 내보내기를 제공한다.
- 접속 정보(`DATABASE_URL`)는 서버의 `.env`에만 두고 화면(브라우저)에는 노출하지 않는다. Supabase 테이블은 RLS를 켜고 정책을 두지 않아 공개 anon 키로는 접근할 수 없게 한다. 이 앱은 로그인이 없다.
- **현재 DB에 테이블과 데이터가 전혀 없다.** 마이그레이션 SQL로 스키마를 만들고 예시 시드(Condition 10개)를 넣는다 (상세는 `03-plan.md`). 시드는 테이블이 이미 비어 있지 않으면 실행을 거부한다.

## 데이터 구조
| 구분 | 테이블 | 컬럼 |
|---|---|---|
| 최상단 | Conditions | Condition_Key, Describe |
| 판정 조건 | Chem_Condition / SubChem_Condition | Condition_Key, Spec_Id, Spec_Value_Id |
| Spec 사전 | Chem_Spec / SubChem_Spec | Spec_Id, Name |
| Spec 값 사전 | Chem_Spec_Value / SubChem_Spec_Value | Spec_Value_Id, Spec_Id, Name |
| 실행 대상 | TankInfo_EDIT / MixDB_EDIT | Condition_Key, Edit_Table, Edit_Column, Edit_No, Edit_Value |
| Chemical 연결 | Condition_Select | Chemical_Id, Condition_Key, **Priority** (앱에서 추가하는 컬럼) |
| 적용 대상 | Edit_Table이 가리키는 테이블 (예시: Tank_Info, Mix_Info) | 실제 운영 DB에 존재. 앱은 예시를 생성 |
| 적용 로그 | Apply_Log | 앱 전용. 적용 시각, Chemical_Id, 대상, 이전값, 새값 |

## 판정·적용 규칙
Condition_Key A에 대해 Chem과 SubChem을 각각 판정한다.
1. 해당 테이블에 A 행이 없으면 Pass.
2. A 행이 있으면, 그 행들 **모두**에서 입력된 값(Spec_Id별 선택값)이 Spec_Value_Id와 일치할 때 Pass (AND).
3. Chem과 SubChem이 모두 Pass이면 TankInfo_EDIT과 MixDB_EDIT에서 A에 엮인 행을 수행 대상으로 본다.
4. **Chemical_Id 단위 적용**: Condition_Select에서 그 Chemical_Id에 연결된 모든 Key를 판정하고, Pass한 Key의 수행 행을 모은다. 서로 다른 Key가 같은 수정 행(Edit_Table + Edit_Column + Edit_No가 동일)을 건드리면 **Priority 숫자가 가장 작은 Key의 행만** 남긴다.
5. 남은 행을 `UPDATE <Edit_Table> SET <Edit_Column> = <Edit_Value> WHERE <PK> = <Edit_No>`로 적용한다. Edit_No는 대상 테이블의 행 번호(PK 값)다.

## MVP 기능
1. 테이블 CRUD (Conditions, 판정 2, 실행 2, Spec 사전 4, Condition_Select)
2. **Condition 단위 통합 화면**: Key 선택 시 Chem/SubChem 조건과 TankInfo_EDIT/MixDB_EDIT 행을 한곳에 표시·편집
3. Spec_Id, Spec_Value_Id는 사전 Name 기준 드롭다운으로 선택 (DB에는 숫자로 저장)
4. **판정 시뮬레이터**: Spec 값을 입력하면 Chem/SubChem Pass 여부와 수행될 행을 표시
5. **Chemical 연결·우선순위 관리**: Chemical_Id별 Condition_Key 목록, Priority 편집, 같은 수정 행 충돌 표시
6. **적용 엔진**: 적용 미리보기(현재값→새값, 우선순위로 제외된 행 표시) → 확인 후 트랜잭션 UPDATE → 적용 로그
7. **데이터 점검**: 고아 행, Chemical별 충돌·Priority 중복·미지정, 대상 테이블·컬럼·행 존재 여부
8. MySQL용 SQL 내보내기 (스키마·데이터)

## 차별점 (한 줄)
Condition 단위 통합 편집과 판정 시뮬레이터로, 저장 전에 "이 값이면 어떤 행이 실행되는가"를 바로 확인한다.

## (가정) 목록 — 확인 필요
- (확정) 같은 Condition_Key 안에서 Spec_Id는 중복될 수 없다. 즉 (Condition_Key, Spec_Id)가 유일하다.
- (확정) Spec_Id와 Spec_Value_Id는 항상 쌍으로 존재한다 (둘 다 NOT NULL).
- (확정) 한 Key의 여러 판정 행은 **모두 AND로 만족해야 Pass**. Chem과 SubChem도 각각 AND 판정 후 둘 다 Pass여야 실행.
- (확정) Spec 값 사전은 Spec_Id를 가진다 (`Chem_Spec_Value(Spec_Value_Id, Spec_Id, Name)`). 값 드롭다운은 선택한 Spec_Id의 값만 보여준다.
- (확정) 실제 적용은 대상 테이블 UPDATE이고 Edit_No는 대상 행 번호. 충돌 우선순위는 Condition_Select의 Priority(작을수록 우선).
- 적용 시 입력값은 화면에서 Spec별로 하나씩 선택한다 (사용자가 말한 "어떤 테이블에 저장한 값"의 저장 위치는 아직 불명. 시뮬레이터와 같은 입력 폼 사용).
- Supabase에 만든 예시 대상 테이블(Tank_Info, Mix_Info)에만 적용한다. 실제 MySQL에는 SQL 내보내기로 반영한다.
- Supabase 프로젝트는 이미 있고 `DATABASE_URL`(Supabase의 Postgres 연결 문자열)을 `.env`에 넣어주신다고 가정한다. 테이블은 `public` 스키마에 만든다.
- 앱은 Supabase에 직접 붙지 않고 Express 서버를 거친다 (적용 트랜잭션, 키 보호). supabase-js·Supabase Auth는 쓰지 않는다.
- Edit_Value는 문자열로 저장하고, 적용 시 대상 컬럼의 실제 타입으로 변환한다.
- 대상 테이블의 PK 컬럼명은 테이블별 설정으로 둔다 (예: Tank_Info → Tank_No). 실제 DB 구조에 맞게 바꿀 수 있어야 한다.
- 같은 Chemical에서 충돌 행의 Priority가 같으면 점검 에러로 보고 적용을 거부한다. Priority가 비어 있고 충돌이 있으면 경고.
- 시뮬레이터 입력은 Spec_Id별로 값 하나씩 선택하는 방식이다.
- 한글 Name 사용 가능, Condition_Key는 문자열 키.

## 범위 제외
- 실제 MySQL 직접 연결과 동기화 (이후 버전)
- 사용자 로그인과 권한, 상세 변경 이력과 되돌리기 (적용 로그만 제공)
- 모바일 화면
- CSV/Excel 가져오기 (이후 버전. 우선 예시 시드와 화면 입력 사용)
