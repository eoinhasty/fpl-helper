import base64
import hashlib
import hmac
import logging
import re
import secrets
import uuid

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.deps import get_real_ip, limiter, verify_api_key
from app.services.service import USER_AGENT as _UA

router = APIRouter(prefix="/api/auth", dependencies=[Depends(verify_api_key)])

logger = logging.getLogger("uvicorn.error")

# Auth events are logged for incident investigation, never with the email,
# password, tokens or IP (the privacy policy promises no personal data is kept
# server-side). `client` is a keyed hash of the IP whose key lives only in this
# process, so it links one client's events until the next restart and can't be
# traced back to an address.
_CLIENT_KEY = secrets.token_bytes(32)


def _client_tag(request: Request) -> str:
    ip = get_real_ip(request).encode()
    return hmac.new(_CLIENT_KEY, ip, hashlib.sha256).hexdigest()[:10]


def _log_auth(request: Request, event: str, outcome: str, reason: str = "") -> None:
    logger.info(
        "auth event=%s outcome=%s client=%s%s",
        event,
        outcome,
        _client_tag(request),
        f" reason={reason}" if reason else "",
    )


def _failure_reason(exc: Exception) -> str:
    """A loggable cause: the HTTP status we answered with, or just the error
    type — never the message, which could echo something sensitive."""
    if isinstance(exc, HTTPException):
        return str(exc.status_code)
    return type(exc).__name__


_COOKIE_NAME = "fpl_refresh_token"
_COOKIE_MAX_AGE = 60 * 60 * 24 * 30  # 30 days


def _set_refresh_cookie(response: Response, refresh_token: str) -> None:
    response.set_cookie(
        key=_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=True,
        # The app and API are the same site (*.eoinhasty.dev), so Lax costs
        # nothing and stops other sites from driving refresh/logout — that
        # used to rest on the public X-Api-Key forcing a CORS preflight.
        samesite="lax",
        max_age=_COOKIE_MAX_AGE,
        path="/api/auth",
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        key=_COOKIE_NAME,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/api/auth",
    )


_CLIENT_ID = "bfcbaf69-aade-4c1b-8f00-c1cb8a193030"
_REDIRECT_URI = "https://fantasy.premierleague.com/"
_STANDARD_CONNECTION_ID = "867ed4363b2bc21c860085ad2baa817d"

_URLS = {
    "auth": "https://account.premierleague.com/as/authorize",
    "start": "https://account.premierleague.com/davinci/policy/262ce4b01d19dd9d385d26bddb4297b6/start",
    "login": "https://account.premierleague.com/davinci/connections/{}/capabilities/customHTMLTemplate",
    "resume": "https://account.premierleague.com/as/resume",
    "token": "https://account.premierleague.com/as/token",
    # RFC 7009, from /as/.well-known/openid-configuration; FPL's client is
    # public, so client_id alone authenticates (without it: 401 invalid_client)
    "revoke": "https://account.premierleague.com/as/revoke",
}


def _code_verifier() -> str:
    return secrets.token_urlsafe(64)[:128]


def _code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


async def _pkce_login(email: str, password: str) -> tuple[str, str]:
    verifier = _code_verifier()
    challenge = _code_challenge(verifier)
    state = uuid.uuid4().hex

    async with httpx.AsyncClient(
        follow_redirects=False, timeout=20.0, headers={"User-Agent": _UA}
    ) as client:
        # Step 1: authorisation page — get accessToken + form state
        r = await client.get(
            _URLS["auth"],
            params={
                "client_id": _CLIENT_ID,
                "redirect_uri": _REDIRECT_URI,
                "response_type": "code",
                "scope": "openid profile email offline_access",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        html = r.text
        m_token = re.search(r'"accessToken":"([^"]+)"', html)
        m_state = re.search(r'<input[^>]+name="state"[^>]+value="([^"]+)"', html)
        if not m_token or not m_state:
            raise HTTPException(502, detail="Unexpected response from FPL auth page")
        access_token = m_token.group(1)
        form_state = m_state.group(1)

        bearer = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }

        # Step 2: start interaction
        r = await client.post(_URLS["start"], headers=bearer)
        body = r.json()
        interaction_id = body["interactionId"]

        # Step 3a: polling continue
        r = await client.post(
            _URLS["login"].format(_STANDARD_CONNECTION_ID),
            headers={"interactionId": interaction_id},
            json={
                "id": body["id"],
                "eventName": "continue",
                "parameters": {"eventType": "polling"},
                "pollProps": {
                    "status": "continue",
                    "delayInMs": 10,
                    "retriesAllowed": 1,
                    "pollChallengeStatus": False,
                },
            },
        )

        # Step 3b: submit credentials
        r = await client.post(
            _URLS["login"].format(_STANDARD_CONNECTION_ID),
            headers={"interactionId": interaction_id},
            json={
                "id": r.json()["id"],
                "nextEvent": {
                    "constructType": "skEvent",
                    "eventName": "continue",
                    "params": [],
                    "eventType": "post",
                    "postProcess": {},
                },
                "parameters": {
                    "buttonType": "form-submit",
                    "buttonValue": "SIGNON",
                    "username": email,
                    "password": password,
                },
                "eventName": "continue",
            },
        )
        cred_body = r.json()

        if cred_body.get("status") == "FAILED" or "connectionId" not in cred_body:
            raise HTTPException(401, detail="Invalid FPL credentials")

        # Step 3c: finalise with new connectionId
        r = await client.post(
            _URLS["login"].format(cred_body["connectionId"]),
            headers=bearer,
            json={
                "id": cred_body["id"],
                "nextEvent": {
                    "constructType": "skEvent",
                    "eventName": "continue",
                    "params": [],
                    "eventType": "post",
                    "postProcess": {},
                },
                "parameters": {"buttonType": "form-submit", "buttonValue": "SIGNON"},
                "eventName": "continue",
            },
        )
        dv_response = r.json().get("dvResponse")
        if not dv_response:
            raise HTTPException(401, detail="Invalid FPL credentials")

        # Step 4: resume OAuth flow
        r = await client.post(
            _URLS["resume"],
            data={"dvResponse": dv_response, "state": form_state},
        )
        location = r.headers.get("location", "")
        m_code = re.search(r"[?&]code=([^&]+)", location)
        if not m_code:
            raise HTTPException(502, detail="FPL auth redirect did not contain a code")
        auth_code = m_code.group(1)

        # Step 5: exchange code for tokens
        r = await client.post(
            _URLS["token"],
            data={
                "grant_type": "authorization_code",
                "redirect_uri": _REDIRECT_URI,
                "code": auth_code,
                "code_verifier": verifier,
                "client_id": _CLIENT_ID,
            },
        )
        tokens = r.json()
        if "access_token" not in tokens:
            raise HTTPException(502, detail="FPL token exchange failed")

        return tokens["access_token"], tokens["refresh_token"]


async def _pkce_refresh(refresh_token: str) -> tuple[str, str]:
    async with httpx.AsyncClient(timeout=20.0, headers={"User-Agent": _UA}) as client:
        r = await client.post(
            _URLS["token"],
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": _CLIENT_ID,
                "scope": "openid profile email offline_access",
            },
        )
        tokens = r.json()
        if "access_token" not in tokens:
            raise HTTPException(401, detail="refresh_expired")
        return tokens["access_token"], tokens["refresh_token"]


async def _pkce_revoke(refresh_token: str) -> None:
    """End the session at FPL, so a refresh token copied before sign-out stops
    working instead of living out its lifetime. FPL answers 200 for unknown
    tokens too (per the RFC), so a non-2xx means the call itself failed."""
    async with httpx.AsyncClient(timeout=5.0, headers={"User-Agent": _UA}) as client:
        r = await client.post(
            _URLS["revoke"],
            data={
                "token": refresh_token,
                "token_type_hint": "refresh_token",
                "client_id": _CLIENT_ID,
            },
        )
        r.raise_for_status()


class LoginRequest(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)


# FPL answering a login step with a shape the flow doesn't expect (a missing
# key, a non-JSON page) — it means FPL changed its sign-in, not a bad password.
_UNEXPECTED_SHAPE = (KeyError, TypeError, ValueError)


def _sign_in_changed() -> HTTPException:
    return HTTPException(
        502, detail="FPL's sign-in didn't respond as expected — try again later."
    )


class TokenResponse(BaseModel):
    access_token: str


@router.post("/login", response_model=TokenResponse)
@limiter.limit("5/minute")
# Across all clients: every attempt reaches FPL from this server's IP, so a
# credential-stuffing run spread over many IPs could get it blocked for everyone.
@limiter.limit("30/minute", key_func=lambda request: "all-clients")
async def login(request: Request, response: Response, body: LoginRequest = Body(...)):
    try:
        access_token, refresh_token = await _pkce_login(body.email, body.password)
    except Exception as exc:
        _log_auth(request, "login", "failure", _failure_reason(exc))
        if isinstance(exc, _UNEXPECTED_SHAPE):
            raise _sign_in_changed() from exc
        raise
    _log_auth(request, "login", "success")
    _set_refresh_cookie(response, refresh_token)
    return TokenResponse(access_token=access_token)


@router.post("/refresh", response_model=TokenResponse)
@limiter.limit("20/minute")
async def refresh(request: Request, response: Response):
    refresh_token = request.cookies.get(_COOKIE_NAME)
    if not refresh_token:
        _log_auth(request, "refresh", "failure", "no_cookie")
        raise HTTPException(401, detail="refresh_expired")
    try:
        access_token, new_refresh_token = await _pkce_refresh(refresh_token)
    except Exception as exc:
        _log_auth(request, "refresh", "failure", _failure_reason(exc))
        if isinstance(exc, _UNEXPECTED_SHAPE):
            raise _sign_in_changed() from exc
        raise
    _log_auth(request, "refresh", "success")
    _set_refresh_cookie(response, new_refresh_token)
    return TokenResponse(access_token=access_token)


@router.post("/logout")
@limiter.limit("20/minute")
async def logout(request: Request, response: Response):
    # Signing out always succeeds here — the cookie is cleared even if FPL
    # can't be reached; only the FPL-side revoke is best-effort.
    refresh_token = request.cookies.get(_COOKIE_NAME)
    reason = ""
    if refresh_token:
        try:
            await _pkce_revoke(refresh_token)
        except httpx.HTTPStatusError as exc:
            reason = f"revoke_{exc.response.status_code}"
        except Exception as exc:
            reason = f"revoke_{_failure_reason(exc)}"
    _log_auth(request, "logout", "success", reason)
    _clear_refresh_cookie(response)
    return {"ok": True}
