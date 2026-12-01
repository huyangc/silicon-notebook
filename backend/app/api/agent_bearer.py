"""Shared HTTP bearer parsing, transport policy, and failure responses for Agent tokens."""

from starlette.responses import JSONResponse

_TOKEN_FAILURE_DETAIL = {
    "token_invalid": "invalid or expired Agent token",
    "token_revoked": "此 Agent 凭证已撤销，请在 Agent 接入页重新签发",
    "token_expired": "此 Agent 凭证已过期，请在 Agent 接入页调整有效期或重新签发",
    "profile_disabled": "此凭证所属的 Agent 已停用，请在 Agent 接入页重新启用后再连接",
    "owner_ineligible": "凭证主人的账号当前不能使用 Agent 接入，请联系管理员",
}


def is_loopback_host(host: str) -> bool:
    return host.lower().strip("[]") in {"127.0.0.1", "localhost", "::1"}


def agent_https_required_response(
    scheme: str,
    client_host: str,
    *,
    require_https: bool,
    headers: dict[str, str] | None = None,
) -> JSONResponse | None:
    if require_https and scheme.lower() != "https" and not is_loopback_host(client_host):
        return JSONResponse(
            {"detail": "remote MCP transport requires HTTPS"},
            status_code=403,
            headers=headers,
        )
    return None


def agent_bearer_token(authorization: str) -> str:
    scheme, _, token = authorization.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def agent_token_failure(
    reason: str, *, headers: dict[str, str] | None = None
) -> JSONResponse:
    # Use only failure reasons produced after hash verification. Unknown
    # reasons get the same reply as malformed, unknown, or mismatched tokens.
    code = reason if reason in _TOKEN_FAILURE_DETAIL else "token_invalid"
    return JSONResponse(
        {"detail": _TOKEN_FAILURE_DETAIL[code], "code": code},
        status_code=401,
        headers=headers,
    )
