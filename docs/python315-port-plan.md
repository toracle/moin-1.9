# Moin 1.9 → Python 3.15 포팅 계획

갱신일 2026-12-07 KST · 담당 core-codex

## 목표와 현재 상태

운영 위키의 1.9 데이터 사본을 변환 없이 Python 3.15 포팅본에서 열고 편집한다. 기존 XML-RPC2 클라이언트의 정상 요청과 접근 제어를 유지한다. 내부 리팩터링 허용, 서드파티 플러그인 호환은 선택 사항. 운영 위키에는 쓰지 않는다.

공식 원본 master 8c6341e 클론과 비공개 toracle/moin-1.9 생성을 확인했다. Python 3.15.2에서 초기 문법·로깅 변환 뒤 내장 Werkzeug 호환 문제를 확인했다. 첫 포팅·테스트 체크포인트는 12월 8일 00:16 KST 예정. 데이터와 XML-RPC2 호환 검증은 대기 중.

## 반복 절차

1. 다음 변경의 영향을 받는 기존 동작 하나를 고른다. 별도 Python 2 환경의 원본 엔진에서 관측한 입출력과 디스크 변경을 특성화 테스트로 기록한다. 운영 버전이나 설정을 아직 모르면 사용한 원본 커밋과 설정 가정을 명시한다.
2. 기존 WSGI·파일시스템 경계를 활용한다. 테스트가 막힐 때만 임시 데이터 경로, 시계 또는 요청 객체를 주입할 수 있는 작은 경계를 만든다. 테스트, 동작을 유지하는 리팩터링, Python 3 변경은 리뷰에서 구별할 수 있게 한다.
3. 같은 시나리오를 Python 3.15에서 실행하고 기준 결과와 비교한다. 타임스탬프처럼 비결정적인 값만 정규화한다. ACL과 인코딩의 차이는 그대로 드러낸다.
4. 결과·증거·남은 차이·다음 변경·ETA를 이 문서에 갱신한다. 기준 엔진 실행이 막히면 출처가 명확한 fixture로 진행하되 양방향 검증은 미확인으로 기록한다.

## 검증 순서

| 단계 | 완료 증거 |
| --- | --- |
| 기준 확보 | 원본 커밋·런타임·설정 및 원본 엔진으로 만든 재현 가능한 데이터 세트 |
| 정상 진입점 | Python 3.15에서 WSGI 기동 및 브라우저로 페이지 열기·편집 |
| 기존 데이터 | 한글 페이지명·본문, 과거 리비전, 바이너리 첨부, 사용자·그룹·ACL을 같은 데이터 구조에서 확인. 읽기 요청만으로 원문이 바뀌지 않는지 비교. 포팅본이 쓴 데이터를 원본 엔진이 다시 읽는지 별도 사본에서 확인 |
| XML-RPC2 | 실제 HTTP로 읽기·쓰기, 유니코드, 바이너리, 인증 및 접근 거절의 응답 구조와 Fault 비교 |
| 인계 | 비공개 저장소 커밋, 설치·실행·검증 명령과 결과, 검증하지 못한 운영 설정과 남은 차이 기록 |

참고: Michael Feathers, [The Seam Model](https://www.informit.com/articles/article.aspx?p=359417) 및 [특성화 테스트](https://www.oreilly.com/library/view/working-effectively-with/0131177052/ch11.html).


## 23:24 KST 체크포인트

- 원본 `8c6341e92bce1049214cd3abfdd0f29351480176`을 Git archive로 분리했다. 네트워크 없이 읽기 전용으로 마운트한 공식 Python 2.7.18 컨테이너에서 `python -B -c 'import MoinMoin.wsgiapp'`가 성공했다. 이미지 다이제스트는 `sha256:6c1ffdff499e29ea663e6e67c9b6b9a3b401d554d2c9f061f9a45344e3992363`이다.
- Python 3.15.2는 초기 문법, 로깅, Werkzeug, `dircache`, HTML 이스케이프 및 모듈 로더 문제를 지나 `UserDict.DictMixin`에서 멈춘다. 현재 변경은 로컬에 있다.
- 다음 변경은 원본 엔진의 임시 데이터 경로에서 WSGI 읽기·쓰기 동작을 기록하는 테스트다. 진행 확인은 00:16 KST이며, 저장 호환 완료 시점은 첫 왕복 결과 이후 추정한다.

## 01:49 KST 체크포인트

- Python 3.15.2에서 WSGI import 성공. MoinMoin 아래 Python 소스
  905개가 문법 검사 통과했다. 이 검사는 실행 경로의 호환성을 보증하지 않는다.
- `docs/port-fixtures/run.sh`는 수정하지 않은 1.9 upstream `8c6341e`
  소스와 고정된 Python 2.7.18 이미지로 임시 데이터를 만든다. 표준
  `/?action=xmlrpc2` HTTP 요청으로 한글 페이지 리비전 2개, 바이너리
  첨부 및 그룹 페이지를 저장한다. 사용자 레코드는 Moin의 User API로 만든다.
- 기준 → 3.15 읽기 → 3.15 쓰기 → 원본 재개방을 통과했다. 유효·잘못된
  비밀번호, 그룹원 조회, 익명 조회 거부, 인증된 외부인의 조회 및 쓰기
  거부, 두 과거 리비전, 첨부 바이트를 확인했다. 읽기 전후의 리비전·첨부·
  current 파일 SHA-256은 일치했다. 3.15가 추가한 세 번째 리비전을
  별도 원본 컨테이너가 다시 읽었다.
- 일반 HTTP 브라우저 페이지 보기 smoke 통과. 브라우저 편집/저장,
  장기간 사용한 렌더·세션 캐시, 다른 인증 설정, 추가 XML-RPC 메서드는
  확인 대기 중이다. 실제 운영본의 minor 버전, 설정, underlay는 확인되지
  않았다. 동일 설정을 반영한 익명화 사본은 기존 캐시, 인증 방식, 실제
  고유 페이지와 첨부 경계에서 추가 신뢰를 제공한다.
- 다음 증거 확인은 02:24 KST. 이식 후보를 비공개 브랜치로 공유하고
  브라우저 편집 경로에서 원본과 같은 동작을 확인한다.

재현 명령 (원본 Git archive를 별도 경로에 푼 뒤 실행):

```sh
bash docs/port-fixtures/run.sh /absolute/path/to/pristine-upstream /absolute/path/to/python3.15
```

인증된 브라우저 편집 smoke도 통과했다. 실 HTTP로 편집 폼 및 티켓을
받고, 기존 검증을 거쳐 편집 폼을 제출한 뒤 XML-RPC2로 저장을 조회했다.
합성 세션은 XML-RPC2에서 발급받아 브라우저 쿠키에 전달했다.

소스 체크아웃의 HTTP 사용 경로를 검증했다. 설치 경로는 별도 작업이다.
3.15.2에서 `python setup.py --version`은 표준 라이브러리에서 제거된
`distutils` import에서 실패한다. 설치 도구 전환과 설치된 경로에서 동일한
검증을 수행해야 배포 가능한 패키지로 판단할 수 있다.

## 2026-12-08 설치 검증

- Python 3.15.2에서 setuptools 84.2.1의 격리 빌드로 소스 배포본을
  만들고, 그 배포본으로 만든 `moin-1.9.11-py3-none-any.whl`을 새 가상
  환경에 설치했다. `pip check`, `moin --version`,
  `moin server standalone --help`가 통과했다.
- 휠에 `share/moin/server/moin.wsgi`, 예제 설정과 데이터, `underlay.tar`,
  정적 파일, 번역 카탈로그를 포함했다. `moin` 명령은 설치 시 생성되는
  콘솔 진입점을 사용한다.
- 설치 검증은 `python -I`로 설치된 `moin.wsgi`와 `site-packages`의
  코드를 불러온다. 합성 설정으로 실제 루프백 HTTP 요청을 보냈다.
  새 캐시에서 한국어 UI와 PNG 리소스를 불러왔고, 브라우저 편집 폼으로
  그룹 페이지를 저장했다. 번역 도구로 함께 배포하는 PO 카탈로그 43개를
  Python 3.15에서 변환해 읽었다.
- 설치본의 HTTP XML-RPC2에서 한글 페이지와 이전 리비전, 바이너리 첨부,
  사용자 인증, 그룹 ACL, 익명과 인증된 외부인의 접근 거부를 확인했다.
  읽기 전후 리비전·첨부·`current` 해시가 같았고, 설치본이 저장한 세 번째
  리비전을 기존 Python 2.7.18 엔진에서 다시 열었다.

깨끗한 체크아웃에서의 재현 명령이다. `python3.15`는 검증에 사용할
3.15 인터프리터의 절대 경로로 바꿔도 된다. Fixture에는 Docker가 필요하다.

```sh
scratch=$(mktemp -d)
mkdir "$scratch/upstream"
git archive 8c6341e92bce1049214cd3abfdd0f29351480176 |
  tar -xf - -C "$scratch/upstream"

python3.15 -m venv "$scratch/build"
"$scratch/build/bin/python" -m pip install build
"$scratch/build/bin/python" -m build --outdir "$scratch/dist"

python3.15 -m venv "$scratch/installed"
"$scratch/installed/bin/python" -m pip install --no-index "$scratch"/dist/*.whl
"$scratch/installed/bin/python" -m pip check
"$scratch/installed/bin/moin" --version
"$scratch/installed/bin/moin" server standalone --help

bash docs/port-fixtures/run.sh "$scratch/upstream" "$scratch/installed/bin/python" installed
```

운영 배포 검증에는 실제 1.9 버전과 farm/WSGI 설정, 리버스 프록시 및
마운트 경로, 배포 중인 underlay와 플러그인이 남아 있다. 합성 데이터의
번역 캐시 재생성을 확인했다. 장기간 사용한 렌더·세션 캐시의 재사용과
외부 인증 연동, 이 fixture에 포함되지 않은 XML-RPC 메서드 및 CLI
하위 명령은 각각 검증이 필요하다. 이번 실행에는 운영 위키와 운영 데이터
접근이 없었다.

## 2026-12-08 HTTP 인수 검증

- [HTTP 인수 검증표](python315-http-acceptance.md)에 업스트림 소스와 두
  런타임에서 찾은 HTTP 라우트, 액션, XML-RPC2 메서드와 플러그인, 검증
  범위와 남은 의존성을 기록했다. `docs/port-fixtures/acceptance.sh`는
  고정된 원본과 깨끗한 휠 설치에서 실제 루프백 HTTP를 비교한다.
- 일반 설정 109개, XML-RPC 비활성 2개, 로컬 발송 캡처 2개가 통과했다.
  기존 엔진이 설치본에서 쓴 브라우저 편집, 첨부, 페이지 생명주기와
  동기화 태그를 다시 읽는 검사 7개도 통과했다.
- 경로별로 드러난 Python 3 회귀를 수정했다. 첨부 업로드와 다운로드,
  로그인·환경설정 폼, 검색, InterWiki 식별자, ZIP 내보내기, 동기화,
  복구 메일과 토큰 사용을 두 엔진에서 확인했다. 복구 메일은 로컬
  파일에만 캡처했고, 운영 설정이나 외부 서비스 연결은 별도 검증이 남아 있다.
