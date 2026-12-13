"""Single-workspace OAuth resource server behind a TLS reverse proxy."""

import time
from pathlib import Path
from urllib.parse import urlsplit

import jwt
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings

from .agent import make_server


class WorkspaceVerifier:
    def __init__(self, issuer, resource, subject, public_key, scope="taset.read"):
        self.scope = scope
        self.issuer = issuer
        self.resource = resource
        self.subject = subject
        self.public_key = public_key

    async def verify_token(self, token):
        return self.validate(token)

    def validate(self, token):
        try:
            claims = jwt.decode(
                token,
                self.public_key,
                algorithms=["RS256"],
                issuer=self.issuer,
                audience=self.resource,
                options={"require": ["exp", "iat", "sub", "scope", "client_id"]},
            )
            if (
                claims["sub"] != self.subject
                or not isinstance(claims["scope"], str)
                or not isinstance(claims["client_id"], str)
                or claims["exp"] - claims["iat"] > 3600
                or claims["exp"] <= time.time()
            ):
                return None
            scopes = claims["scope"].split()
            if self.scope not in scopes:
                return None
            return AccessToken(
                token=token,
                client_id=claims["client_id"],
                subject=claims["sub"],
                scopes=scopes,
                expires_at=int(claims["exp"]),
                resource=self.resource,
            )
        except (jwt.PyJWTError, TypeError, ValueError):
            return None


def create(s, issuer, resource, subject, public_key, port, listen="127.0.0.1"):
    from .governance import require_agents, require_network

    require_network("remote_server")
    require_agents()
    origin = urlsplit(resource)
    if (
        origin.scheme != "https"
        or not origin.hostname
        or origin.path != "/mcp"
        or origin.username
        or origin.query
        or origin.fragment
        or urlsplit(issuer).scheme != "https"
    ):
        raise ValueError("configure an HTTPS issuer and public HTTPS /mcp resource")
    return make_server(
        s,
        read_only=True,
        auth=AuthSettings(
            issuer_url=issuer,
            resource_server_url=resource,
            required_scopes=["taset.read"],
            validate_token_resource=True,
        ),
        token_verifier=WorkspaceVerifier(issuer, resource, subject, public_key),
        host=listen,
        port=port,
        stateless_http=True,
        json_response=True,
        max_request_body_size=65536,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[origin.netloc],
            allowed_origins=["https://" + origin.netloc],
        ),
    )


def serve(s, a):
    create(
        s,
        a.issuer,
        a.resource,
        a.subject,
        Path(a.public_key).read_bytes(),
        a.port,
        a.listen,
    ).run(transport="streamable-http")
