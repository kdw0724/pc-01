# SPEC (프로젝트 지도) — pc-01 (pc-template v1.0, 순수 PC 데스크톱 전용)
완료 단계: [v1.0 완료] 단일 파일 GUI 뼈대 + my-secrets 동기화 모듈

## 파일 역할
- main.pyw: 전체 앱. GUI(customtkinter, 미설치 시 tkinter 다크 폴백) + GithubSync 모듈 + 설정 팝업
- requirements.txt: customtkinter (선택, 없으면 자동 폴백)
- SPEC.md: 이 파일

## 구조(main.pyw 내부)
- get_token(): 환경변수 GITHUB_TOKEN/GH_TOKEN → config.json 저장값 → `gh auth token`(gh CLI) 순서로 토큰을 찾는다
- GithubSync: REPO_SLUG(실행 폴더명) 기준으로 kdw0724/my-secrets의
  - secrets.json(공용 키) read_secrets()/write_secrets()
  - data/pc-01/data.json(앱 전용) read_data()/write_data()/sync_data() (로컬 우선 병합)
  모두 백그라운드 스레드에서 실행해 GUI를 막지 않는다
- config.json: 사용자 PC의 `%APPDATA%/pc-template-apps/<REPO_SLUG>/config.json`에 토큰/저장소 override 저장(저장소에는 커밋되지 않음)
- SettingsDialog: 토큰/연동 저장소 주소 입력 팝업(설정 메뉴 또는 ⚙ 버튼)
- 메인 윈도우: 상태 라벨 + 동기화 버튼 + 빈 본문 프레임(앱마다 자유롭게 채움)

## 새 앱 복제 규칙
1. 폴더명을 그대로 저장소명(REPO_SLUG)으로 쓸 것 — data/<저장소명>/ 자동 격리
2. 토큰은 코드에 적지 말 것. `gh auth login` 상태거나 환경변수, 또는 설정 팝업에서 1회 입력(로컬에만 저장)
