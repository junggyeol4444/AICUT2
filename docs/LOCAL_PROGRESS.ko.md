# 로컬 작업 기록 — 2026-09-10

## 추가 진행: 환경 설정과 FFmpeg 설치

- 실행 환경 화면: FFmpeg/ffprobe·외부 Python·WhisperX 패키지·NVIDIA GPU 상태 확인.
- 사용자 설정의 원자 저장, 모델/언어/CPU·CUDA/배치/청크 옵션의 STT 파이프라인 연결.
- FFmpeg 9.0.1 Windows 빌드 다운로드, SHA-256 확인, 실행 검증, 진행률·취소·재시도. 실제 111,253,802바이트 다운로드 및 설치 완료 검증.
- WhisperX의 입력 basename JSON을 정상 수집하도록 수정. 실패 실행에서 오래된 JSON을 재사용하지 않음.
- STT용 오디오 전용 전처리, 사용자 FFmpeg 경로를 외부 STT 프로세스에 전달.
- 실행 중 도구 설정 변경 차단, 프로젝트 진행 자동 갱신과 재개 버튼.
- 실제 FFmpeg로 한글 경로의 2초 영상을 생성해 PROBE/PREPROCESS/SCAN_PLAN/AUDIO_ANALYSIS/VISION_ANALYSIS 완료, 관찰 6개 저장 확인.
- Node 11개 통과. Python 185개 중 184개 통과, Git 검사 1개 skip. 개발·배포판 환경 API와 설정 화면 렌더도 확인.

WhisperX 자체 설치·실제 음성 모델 추론·GPU 추론은 아직 검증하지 않았다. `model_cache_only`는 완전한 네트워크 차단 기능이 아니며 정렬/VAD 모델 다운로드는 별도다. 기본 사건 이해 AI는 아직 없다.

## 완료한 범위

- Electron 셸, sandbox/context isolation, 제한된 preload IPC, 단일 인스턴스.
- Python sidecar의 자동 포트 선택, 메인 프로세스에만 보관하는 API key, stdin 종료 요청, 비정상 종료 후 제한된 재시작.
- Windows 파일 선택과 읽기 가능 여부 검사, 사용자별 DB·출력·분석 파일·백업·로그 경로.
- Python을 포함하는 Windows 배포 폴더 생성 스크립트와 실제 실행 파일.
- 레퍼런스 API 연결, 지식·캘리브레이션 실제 데이터 표시, 데모 통계 제거.
- 후보와 연결된 에피소드 선택, 실제 렌더 상태와 검수 확인, 공개 범위 반영, JSON 다운로드.
- Windows Python 실행 스크립트, UTF-8 테스트 실행, SQLite 백업 연결 닫기 수정.

## 검증

- Node 테스트 10개 통과.
- Python 테스트 177개 중 176개 통과, Git 이력이 필요한 PR 검사 1개 명시적 skip.
- Vite build 통과.
- 개발 Electron 및 패키징된 AICUT.exe의 숨겨진 창 smoke test 통과: UI, 인증 API, 파일 선택 IPC/버튼, Node 접근 차단, 정상 종료.
- Python sidecar 통합 테스트: 한글 사용자 경로, 동적 포트, 미인증 요청 거부, 인증 요청 성공, 부모의 종료 요청 처리.

## 실행 결과

`release/AICUT-win32-x64/AICUT.exe` (배포 폴더 전체 필요).
실행·개발·빌드 방법은 `docs/DESKTOP.ko.md` 참고.

## 아직 남은 작업

- 기본 모델/FFmpeg 설치 관리 및 실제 분석 실행기. 현재 미설정 시 이해 단계에서 대기.
- Windows installer·코드 서명·업데이트, OS credential store 및 ACL 검증.
- 실제 파일 선택 대화상자 조작, 외장/네트워크/긴 경로 및 앱 재시작 스트레스 테스트.
- 장시간 작업 자동 갱신·재개 UI, 복수 에피소드 선택 UI, 미구현 검색/필터/프리뷰 버튼 정리.
- 스마트 페이싱 TRIM의 실제 구간 변경, 레퍼런스 지식의 Planning 연결.
- 사건 발견 사람 평가, 검색 인덱스, 자동 alignment, 실제 렌더·YouTube·편집기 E2E.

기존 클라우드 브랜치·커밋 복구는 작업 대상이 아니다. 현재 폴더에 Git 이력이 없어 커밋/PR은 만들지 않았다. 기능 전체가 완료된 상태는 아니다.
