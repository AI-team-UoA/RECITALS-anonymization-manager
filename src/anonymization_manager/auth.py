"""
Token validation for the REST API.

The API is an OAuth 2.0 resource server for the RECITALS Keycloak.

Settings (environment variables):
    ANONYMIZATION_MANAGER_AUTH_DISABLED             default: false
                                                    true: requests are accepted without a token,
                                                    only for testbeds with synthetic data
    ANONYMIZATION_MANAGER_OIDC_ISSUER               required unless auth is disabled, e.g. http://localhost:8080/realms/recitals
    ANONYMIZATION_MANAGER_OIDC_JWKS_URL             default: <issuer>/protocol/openid-connect/certs
    ANONYMIZATION_MANAGER_OIDC_AUDIENCE             default: recitals-anonymization-manager
    ANONYMIZATION_MANAGER_REQUIRED_PERMISSION       default: anon.execute

Tokens are never logged.
"""

import os
from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

AUTH_DISABLED_ENV = "ANONYMIZATION_MANAGER_AUTH_DISABLED"
ISSUER_ENV = "ANONYMIZATION_MANAGER_OIDC_ISSUER"
JWKS_URL_ENV = "ANONYMIZATION_MANAGER_OIDC_JWKS_URL"
AUDIENCE_ENV = "ANONYMIZATION_MANAGER_OIDC_AUDIENCE"
PERMISSION_ENV = "ANONYMIZATION_MANAGER_REQUIRED_PERMISSION"
DEFAULT_AUDIENCE = "recitals-anonymization-manager"
DEFAULT_PERMISSION = "anon.execute"

# The caller of every request when authentication is disabled.
ANONYMOUS_SUBJECT = "anonymous"

_bearer = HTTPBearer(auto_error=False)

class AuthError(Exception):
    """
    An authentication request was rejected.

    401: Missing or invalid token.
    403: Valid token without permission.
    503: Keycloak could not be reached.
    """

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message

class AuthConfigurationError(RuntimeError):
    """
    The authentication settings are missing or invalid.

    Raised when the API starts, so a misconfigured deployment fails immediately
    instead of answering every request with 500.
    """

@dataclass(frozen=True)
class Caller:
    """The authenticated user or service behind a request."""

    subject: str # who the token belongs to
    client: str | None # "azp": which Keycloak client obtained it
    permissions: frozenset[str]

@dataclass(frozen=True)
class Settings:
    auth_disabled: bool
    issuer: str | None # None when authentication is disabled
    jwks_url: str | None
    audience: str
    permission: str

@lru_cache
def get_settings() -> Settings:
    """Reads the settings from the environment, once."""

    value = os.getenv(AUTH_DISABLED_ENV, "false").strip().lower()
    if value not in ("true", "false"):
        raise AuthConfigurationError(
            f"{AUTH_DISABLED_ENV} is `{value}`, it must be `true` or `false`"
        )
    auth_disabled = value == "true"

    audience = os.getenv(AUDIENCE_ENV, DEFAULT_AUDIENCE)
    permission = os.getenv(PERMISSION_ENV, DEFAULT_PERMISSION)

    if auth_disabled:
        return Settings(
            auth_disabled=True,
            issuer=None,
            jwks_url=None,
            audience=audience,
            permission=permission,
        )

    issuer = os.getenv(ISSUER_ENV)
    if not issuer:
        raise AuthConfigurationError(
            f"{ISSUER_ENV} is not set. Set it to the Keycloak realm URL, "
            "e.g. http://localhost:8080/realms/recitals"
        )
    
    issuer = issuer.rstrip("/")
    return Settings(
        auth_disabled=False,
        issuer=issuer,
        jwks_url=os.getenv(JWKS_URL_ENV, f"{issuer}/protocol/openid-connect/certs"),
        audience=audience,
        permission=permission,
    )

@lru_cache
def _jwks_client() -> jwt.PyJWKClient:
    # Keys are cached, a token signed with an unknown key makes the client fetch the key again.
    return jwt.PyJWKClient(get_settings().jwks_url, cache_keys=True, lifespan=300)

def _signing_key(token: str):
    """Grabs and returns Keycloak's public key that signed the token."""
    return _jwks_client().get_signing_key_from_jwt(token).key

def authenticate(
        credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> Caller:
    """Validates the bearer token and returns the caller."""
    if credentials is None:
        raise AuthError(401, "Missing bearer token.")

    settings = get_settings()
    token = credentials.credentials
    try:
        claims = jwt.decode(
            token,
            _signing_key(token),
            algorithms=["RS256"],
            audience=settings.audience,
            issuer=settings.issuer,
            options={"require": ["exp", "iss", "aud", "sub"]},
            leeway=30,
        )
    except jwt.PyJWKClientConnectionError as ex:
        raise AuthError(503, "Identity provider is unavailable.") from ex
    except jwt.PyJWTError as ex:
        raise AuthError(401, f"Invalid token: {ex}") from ex

    # The permission can come as a scope or as a role.
    scopes = set(claims.get("scope", "").split())
    roles = set(
        claims.get("resource_access", {}).get(settings.audience, {}).get("roles", [])
    )

    return Caller(
        subject=claims["sub"],
        client=claims.get("azp"),
        permissions=frozenset(scopes | roles)
    )

def require_permission(
        credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> Caller:
    """
    Allows only callers with permission.

    When authentication is disabled, every request is allowed as the anonymous
    caller and any token sent is ignored.
    """

    settings = get_settings()
    permission = settings.permission
    if settings.auth_disabled:
        return Caller(
            subject=ANONYMOUS_SUBJECT, client=None, permissions=frozenset({permission})
        )

    caller = authenticate(credentials)
    if permission not in caller.permissions:
        raise AuthError(403, f"Missing required permission `{permission}`.")

    return caller
