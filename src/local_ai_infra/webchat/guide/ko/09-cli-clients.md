<!-- if tokens -->
# CLI 클라이언트 설치 및 연결 {#install-and-connect-cli-clients}

`local-ai` 도구를 사용하면 몇 개의 명령만으로 본인의 컴퓨터에 명령줄 AI 클라이언트(OpenCode, Codex CLI, Aider, Qwen Code,
Goose, Crush, Kilo Code, Cline, Continue, 그리고 실험적으로 Claude Code)를 설정할 수 있습니다.
관리자 권한은 필요하지 않습니다. 모든 것이 홈 디렉터리에 설치됩니다.

**1. 개인 API 토큰을 만듭니다.** [내 계정](/_auth/account)에서 컴퓨터마다 토큰을 하나씩,
짧은 유효 기간으로 만드십시오. 토큰은 한 번만 표시되므로 바로 복사하십시오.

**2. 도구를 설치합니다**(Linux 또는 macOS, Windows에서는 WSL2 사용). 도구가 공개되어 있지 않다면
어떤 패키지 소스를 사용해야 하는지 관리자가 안내합니다.

```sh
uv tool install local-ai-infra        # or: pipx install local-ai-infra
```

**3. 터미널에서 로그인**하고, 요청이 나타나면 토큰을 붙여 넣습니다(입력 내용은 표시되지 않습니다). 그러면 도구가
계정에서 사용할 수 있는 모델 목록을 보여 줍니다.

```sh
local-ai clients login --server https://<server>
```

서버가 사설 인증 기관을 사용한다면 `--fetch-ca`를 추가하십시오. 도구가 인증 기관의 SHA-256 지문을 표시합니다.
관리자에게 받은 지문(또는 브라우저가 이미 이 사이트를 신뢰하는 경우 내 계정에 표시된 지문)과 일치할 때만 `yes`를 입력하십시오.

**4. 클라이언트를 설치합니다.** 각 공급업체의 공식 방법으로 본인 사용자 계정에만 설치됩니다. 누락된
도구(Node.js, uv, curl 등)는 공식 다운로드 페이지와 함께 표시됩니다. 공급업체의 설치 스크립트는
사용자가 확인한 후에만 실행됩니다.

```sh
local-ai clients install --all --dry-run    # preview
local-ai clients install --all             # or: local-ai clients install opencode aider
```

**5. 허용된 모델로 클라이언트를 설정**한 다음 **테스트**하십시오.

```sh
local-ai clients configure opencode --model <model>
local-ai clients test opencode
```

**6. 래퍼를 통해 실행**합니다. 래퍼는 시작할 때 토큰을 읽어 들입니다: `opencode-local`,
`codex-local`, `aider-local`, `qwen-local`, `goose-local` 등.

3~5단계를 안내형 명령 하나로 실행할 수 있습니다: `local-ai clients setup --server https://<server>`.

**권장 사항.** 토큰을 채팅, 티켓, 저장소에 붙여 넣지 말고, 명령줄에 직접 입력하지도 마십시오.
토큰이 만료되면 새 토큰을 만들고 `local-ai clients login`을 다시 실행하십시오.
컴퓨터를 분실했다면 내 계정에서 해당 토큰을 **폐기**하십시오. `local-ai clients logout`은
로컬 사본만 삭제합니다.

**자주 발생하는 오류.** *401*: 토큰이 만료되었거나 폐기되었습니다(새 토큰을 만드십시오). *403*:
계정에 해당 모델이 허용되지 않았거나 계정이 비활성화되었습니다. *429*: 요청이 너무 많습니다.
잠시 기다리십시오. *인증서(TLS) 오류*: `local-ai clients login --fetch-ca`를 실행하십시오.

전체 가이드(local-ai 문서의 `docs/users/cli-quickstart.md`)는 관리자가 가지고 있습니다. 모든 클라이언트,
문제 해결, 스크립트, CI에 대한 내용이 담겨 있습니다.
<!-- endif -->
