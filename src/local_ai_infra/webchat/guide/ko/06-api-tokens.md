<!-- if tokens -->
# CLI 클라이언트에서 계정 사용하기 {#use-your-account-from-a-cli-client}

**개인 API 토큰**을 사용하면 명령줄 또는 IDE 클라이언트(OpenCode, Aider, Codex, Continue,
Zed 등)가 서버의 OpenAI 호환 API를 통해 계정에 허용된 모델을 사용할 수 있습니다.

1. [내 계정](/_auth/account)의 **개인 API 토큰** 섹션을 엽니다.
2. 토큰에 레이블(예: `laptop opencode`)과 유효 기간(필요한 만큼의 가장 짧은
   기간)을 지정하고, 비밀번호로 확인한 다음 토큰을 만듭니다.
3. **지금 토큰을 복사하십시오**. 토큰은 한 번만 표시됩니다. 페이지에는 API 엔드포인트
   (`https://<server>:8443/v1`)와 바로 사용할 수 있는 설정도 표시됩니다.

```sh
mkdir -p ~/.config/local-ai
install -m 0600 /dev/null ~/.config/local-ai/token   # then paste the token in this file
export LOCAL_AI_API_KEY="$(cat ~/.config/local-ai/token)"
local-ai clients check-backend --url https://<server>:8443
local-ai clients configure opencode --model <model>
```

토큰은 **본인으로서** 동작합니다. 비밀로 유지하고 절대 커밋하지 마십시오. 더 이상
사용하지 않거나 유출되었을 수 있다면 **폐기**하십시오("내 토큰 모두 폐기"로 한 번에 가능). 토큰은
자동으로 만료되며, 계정이 비활성화되면 즉시 사용할 수 없게 됩니다.

서버가 사설 인증 기관을 사용한다면 관리자에게 루트 인증서를 요청하여
시스템 신뢰 저장소에 추가하십시오(또는 `--ca-file`을 지정하십시오).
<!-- endif -->
