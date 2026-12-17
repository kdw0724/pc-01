# SPEC (프로젝트 지도) — pc-02 (pc-template v2.2 기반, kdw0724/pc-01 저장소의 pc-02/ 폴더) (순수 PC 데스크톱 전용)
완료 단계: [v2.2 완료] 상단바 새로고침(🔄) 버튼에 GitHub 자가 업데이트 연결

## 파일 역할
- main.pyw: 전체 앱. 상단바(버전+새로고침, ⚙ 설정, ✕ 종료) + 빈 본문 프레임 + 설정 창
  (customtkinter 다크 UI, 미설치 시 tkinter 다크 폴백)
- requirements.txt: customtkinter (선택, 없으면 자동 폴백)
- SPEC.md: 이 파일

## 설정 창 구조 (webview-template의 #settings 모달과 동일한 3섹션)
1. 비공개 저장소 동기화: 저장소 주소(기본 kdw0724/my-secrets) + PAT 입력 →
   저장소가 비공개인지 확인 후 secrets.json을 읽어 로컬 암호키에 합친다(GithubSync.sync_secrets)
2. 암호키: 이름/값 쌍 추가·목록·삭제 (config.json의 secrets에 저장)
3. 백업: 설정 전체(repo/token/secrets)를 JSON으로 클립보드 복사(내보내기)/붙여넣기(복구)

## 동기화 로직 (GithubSync, storage.js와 동일한 경로 규칙)
- get_token(): 공용 토큰 파일(~/.kdw_global_config.json) → 환경변수 GITHUB_TOKEN/GH_TOKEN →
  이 앱 config.json 저장값 → `gh auth token` 순서로 찾는다.
  공용 파일에 없던 토큰을 다른 경로로 찾으면 바로 공용 파일에 저장해, 이 템플릿으로 만든
  다른 모든 PC 앱이 다음 실행 때부터 같은 토큰을 자동으로 쓴다(설정 창에서 직접 입력한
  경우는 즉시 반영).
- ~/.kdw_global_config.json: 이 PC의 사용자 홈 디렉터리에만 있고, 어떤 저장소에도 커밋되지
  않는다. pc-template 계열 앱끼리만 공유하며, 그 바깥(웹 템플릿·다른 PC·원격)으로는 나가지 않는다.
- sync_secrets(): 설정창의 저장소가 비공개인지 확인 후 secrets.json을 읽어 병합
- read_data()/write_data()/sync_data(): kdw0724/my-secrets의 data/<REPO_SLUG>/data.json과
  로컬 우선 병합 동기화 (REPO_SLUG = 실행 폴더명, 앱마다 자동 격리)
- send_telegram(): 동기화 성공 시 TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID 환경변수가 있으면 알림
- config.json: `%APPDATA%/pc-template-apps/<REPO_SLUG>/config.json`에 저장(저장소에 커밋되지 않음)

## webview-template과의 차이(의도적)
- 웹 버전의 `kdw_global_pat`는 localStorage 전체를 정규식으로 뒤져 토큰처럼 생긴 아무 문자열이나
  자동으로 집어 공개 Pages 오리진 전체(누구나 접속 가능)에서 공유한다. 이 PC 버전은 범위를
  분명한 한 경로(~/.kdw_global_config.json)로 한정하고, "이 PC에서 사용자가 로그인한 GitHub 토큰을
  이 템플릿의 PC 앱들끼리 공유" 용도로만 쓴다. 외부로 전송하거나 PC 전체를 스캔하지 않는다.

## 자가 업데이트 (상단바 🔄)
- `_refresh()` → `_refresh_worker()`: ①`sync.sync_data({})`로 데이터 동기화 → ②
  `kdw0724/<REPO_SLUG>` 저장소의 최신 `main.pyw`를 `GithubSync.fetch_text()`로 받아
  현재 실행 파일에 그대로 덮어씀 → ③ `subprocess.Popen([sys.executable, 이 파일])` 후
  `os._exit(0)`로 재시작. 상단바 버전·UI가 즉시 최신 커밋 기준으로 바뀐다.
- 시작 시 자동 실행되는 `_auto_sync()`는 데이터 동기화만 하고 자가 업데이트는 하지 않는다
  (의도치 않은 재시작 방지). 자가 업데이트는 사용자가 🔄를 눌렀을 때만 실행된다.

## 새 앱 복제 규칙
1. 폴더명을 그대로 저장소명(REPO_SLUG)으로 쓸 것 — data/<저장소명>/ 자동 격리
2. 토큰은 코드에 적지 말 것. `gh auth login` 상태거나 환경변수, 또는 설정 창에서 1회 입력
   (이후 ~/.kdw_global_config.json을 통해 이 템플릿의 다른 PC 앱에도 자동 공유됨)

## pc-02 특이사항
- 데이터 경로: kdw0724/my-secrets의 data/pc-02/data.json (REPO_SLUG = 폴더명 pc-02)
- 🔄: kdw0724/pc-01의 가장 최근 커밋 브랜치(실패 시 main)에서 pc-02/main.pyw를 raw로 받아 덮어쓰고 재시작
- 공통 지침: 기능 수정·추가 후에는 사용자가 PC 앱에서 🔄 버튼만 눌러도 즉시 반영되도록 수정 내용을 반드시 `main` 브랜치에 반영하거나 최신 커밋 상태로 푸시할 것
