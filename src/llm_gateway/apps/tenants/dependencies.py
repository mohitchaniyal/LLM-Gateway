from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import (
    APIKeyHeader,
    HTTPAuthorizationCredentials,
    HTTPBearer,
)
from opentelemetry import trace

from llm_gateway.apps.tenants.services import (
    AuthContext,
    VirtualKeyService,
    is_expired,
)
from llm_gateway.core.dependencies import AsyncSessionDep
from llm_gateway.core.security import VIRTUAL_KEY_PREFIX, verify_admin_key

# A security scheme, not a plain header parameter: Swagger UI never sends a
# header parameter named Authorization, but it does send security schemes
# (the "Authorize" button).
virtual_key_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="VirtualKey",
    description="Tenant virtual key: paste the `vk-...` key without `Bearer`",
)
admin_key_scheme = APIKeyHeader(
    name="X-Admin-Key", auto_error=False, scheme_name="AdminKey"
)


async def require_admin(
    x_admin_key: Annotated[str | None, Depends(admin_key_scheme)] = None,
) -> None:
    if not x_admin_key or not verify_admin_key(x_admin_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin key",
        )


async def authenticate(
    session: AsyncSessionDep,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(virtual_key_scheme)
    ] = None,
) -> AuthContext:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing virtual key",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise unauthorized
    raw_key = credentials.credentials.strip()
    if not raw_key.startswith(VIRTUAL_KEY_PREFIX):
        raise unauthorized

    ctx = await VirtualKeyService.resolve(raw_key=raw_key, session=session)
    if ctx is None:
        raise unauthorized
    if is_expired(ctx):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Virtual key has expired",
        )

    span = trace.get_current_span()
    span.set_attribute("tenant.id", ctx.tenant_id)
    span.set_attribute("tenant.name", ctx.tenant_name)
    span.set_attribute("virtual_key.id", ctx.key_id)
    return ctx


AuthDep = Annotated[AuthContext, Depends(authenticate)]
AdminDep = Depends(require_admin)
