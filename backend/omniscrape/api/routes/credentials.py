from __future__ import annotations

import ipaddress
import re
import uuid
from urllib.parse import urlsplit

import tldextract
from fastapi import APIRouter, Request
from sqlalchemy import select

from omniscrape.api.deps import (
    CurrentUser,
    PagingDep,
    SessionDep,
    clean_name,
    commit_unique,
    get_owned,
    invalid,
    paged,
)
from omniscrape.db.models import Credential
from omniscrape.schemas import CredentialIn, CredentialOut, Page
from omniscrape.security.audit import record_audit
from omniscrape.security.crypto import encrypt

router = APIRouter(prefix="/credentials", tags=["credentials"])

_HOST = re.compile(r"(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*")
# Headers that change how the request itself is read rather than who is asking.
_UNSAFE_HEADERS = {
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "upgrade",
    "te",
    "trailer",
    "expect",
    "proxy-authorization",
}
_suffixes = tldextract.TLDExtract(
    suffix_list_urls=(), cache_dir=None
)  # the list that ships with the package; no download


def _domain(value: str) -> str:
    """Accept a host name or a pasted address. A bare suffix such as "com" would send the secret to everyone."""
    text = value.strip().lower()
    try:
        host = (urlsplit(text if "://" in text else f"//{text}").hostname or "").rstrip(".")
        host = host if host.isascii() else host.encode("idna").decode()
    except ValueError:  # includes UnicodeError
        host = ""
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if not _HOST.fullmatch(host):
        raise invalid("Enter a domain such as api.example.com.", "body", "domain")
    if host != "localhost" and not _suffixes(host, include_psl_private_domains=True).domain:
        raise invalid(
            f"{host} covers many unrelated sites. Enter the full domain, such as api.example.com.",
            "body",
            "domain",
        )
    return host


def _check_secret(payload: CredentialIn) -> str:
    secret = payload.secret.get_secret_value()
    # It ends up in a request header. Line breaks there would let it add headers of its own.
    if not secret.isprintable() or not (secret.isascii() or payload.scheme == "basic"):
        raise invalid(
            "The secret has a line break or a character that can't be sent. Copy it again as one line.",
            "body",
            "secret",
        )
    if payload.scheme == "basic" and ":" not in secret:
        raise invalid("Write it as username:password.", "body", "secret")
    return secret


@router.get("")
async def list_credentials(user: CurrentUser, session: SessionDep, paging: PagingDep) -> Page[CredentialOut]:
    rows, total = await paged(
        session,
        select(Credential).where(Credential.owner_id == user.id).order_by(Credential.name, Credential.id),
        paging,
    )
    return Page(items=[CredentialOut.model_validate(row[0]) for row in rows], total=total)


@router.post("", status_code=201)
async def create_credential(
    payload: CredentialIn, request: Request, user: CurrentUser, session: SessionDep
) -> CredentialOut:
    if payload.scheme == "query" and payload.header_name == "Authorization":
        raise invalid("Enter the URL parameter that carries the key, such as api_key.", "body", "header_name")
    if payload.scheme == "header" and payload.header_name.lower() in _UNSAFE_HEADERS:
        raise invalid(f"{payload.header_name} can't be used for a credential.", "body", "header_name")
    credential = Credential(
        id=uuid.uuid4(),
        owner_id=user.id,
        name=clean_name(payload.name),
        domain=_domain(payload.domain),
        scheme=payload.scheme,
        header_name=payload.header_name if payload.scheme in ("header", "query") else "Authorization",
        secret_encrypted=encrypt(_check_secret(payload)),
    )
    session.add(credential)
    record_audit(
        session,
        user,
        "credential.created",
        "credential",
        credential.id,
        {"name": credential.name, "domain": credential.domain, "scheme": credential.scheme},
        request,
    )
    await commit_unique(session, "You already have a credential with this name. Choose another one.")
    return CredentialOut.model_validate(credential)


@router.delete("/{credential_id}", status_code=204)
async def delete_credential(
    credential_id: uuid.UUID, request: Request, user: CurrentUser, session: SessionDep
) -> None:
    """Always possible, so a leaked secret can be withdrawn at once. Bots that start later go on without it."""
    credential = await get_owned(session, Credential, credential_id, user)
    await session.delete(credential)
    record_audit(
        session,
        user,
        "credential.deleted",
        "credential",
        credential.id,
        {"name": credential.name, "domain": credential.domain},
        request,
    )
    await session.commit()
