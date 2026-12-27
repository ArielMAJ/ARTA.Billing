"""Which project is asking. One can't see or change what is of another."""

import secrets
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from src.config.env import Config
from src.database.engine import session
from src.database.models import Owner, Project, ProjectKey
from src.exceptions.errors import ApiError, Conflict, NotFound
from src.schemas.billing import KeyOut, NewKeyOut, ProjectOut
from src.utils.rate_limits import address_of, consume

ApiKey = Annotated[str, Header(alias="API-KEY", max_length=200)]


def hash_key(key: str) -> str:
    """Enough for keys that are long and random, as the ones that are made here"""
    return sha256(key.encode()).hexdigest()


def _in_settings() -> dict[str, str]:
    pairs = (one.strip().split(":") for one in Config.PROJECTS.split(",") if one)
    return {slug: hashed for slug, hashed in pairs}


def _is_admin(hashed: str) -> bool:
    # Always all of them, so the time it takes says nothing
    return any(
        [secrets.compare_digest(hashed, one) for one in Config.ADMIN_KEYS_SHA256]
    )


async def _refuse(request: Request) -> ApiError:
    await consume("wrong-key", address_of(request))
    return ApiError("This key is not valid.", code="WRONG_KEY", status=401)


async def admin(request: Request, key: ApiKey = "") -> None:
    if not key or not _is_admin(hash_key(key)):
        raise await _refuse(request)


async def exists(slug: str) -> bool:
    if slug in _in_settings():
        return True
    async with session() as db:
        found = await db.scalar(select(Project.id).where(Project.slug == slug))
    return bool(found)


async def current(
    request: Request,
    key: ApiKey = "",
    chosen: Annotated[str, Header(alias="X-PROJECT", max_length=40)] = "",
) -> str:
    if not key:
        raise await _refuse(request)
    hashed = hash_key(key)
    if _is_admin(hashed):
        if not await exists(chosen):
            raise NotFound()
        return chosen
    slug = next(
        (
            slug
            for slug, one in _in_settings().items()
            if secrets.compare_digest(hashed, one)
        ),
        None,
    )
    if not slug:
        async with session() as db:
            slug = await db.scalar(
                select(ProjectKey.project).where(
                    ProjectKey.key_sha256 == hashed, ProjectKey.revoked_at.is_(None)
                )
            )
    if not slug:
        raise await _refuse(request)
    await consume("project", slug)
    return slug


async def chosen_by_admin(
    slug: Annotated[str, Depends(current)], _: Annotated[None, Depends(admin)]
) -> str:
    """What is sold is only changed by who takes care of all the projects"""
    return slug


async def every() -> list[ProjectOut]:
    known = _in_settings()
    async with session() as db:
        added = await db.scalars(select(Project.slug))
        slugs = sorted({*known, *added})
        keys = list(
            await db.scalars(
                select(ProjectKey)
                .where(ProjectKey.revoked_at.is_(None))
                .order_by(ProjectKey.created_at)
            )
        )
        rows = await db.execute(
            select(Owner.project, func.count()).group_by(Owner.project)
        )
        owners = {project: count for project, count in rows}
    return [
        ProjectOut(
            id=slug,
            in_settings=slug in known,
            keys=[KeyOut.model_validate(key) for key in keys if key.project == slug],
            owners=owners.get(slug, 0),
        )
        for slug in slugs
    ]


async def add(slug: str, by: str) -> NewKeyOut:
    if slug in _in_settings():
        raise Conflict()
    try:
        async with session() as db:
            db.add(Project(slug=slug, created_by=by))
    except IntegrityError:
        raise Conflict() from None
    return await add_key(slug, by)


async def add_key(slug: str, by: str) -> NewKeyOut:
    if not await exists(slug):
        raise NotFound()
    key = f"billing_{secrets.token_urlsafe(32)}"
    async with session() as db:
        line = ProjectKey(project=slug, key_sha256=hash_key(key), created_by=by)
        db.add(line)
        await db.flush()
        await db.refresh(line)
        known = KeyOut.model_validate(line)
    return NewKeyOut(**known.model_dump(), key=key)


async def revoke_key(slug: str, id: UUID, by: str) -> None:
    async with session() as db:
        key = await db.get(ProjectKey, id)
        if not key or key.project != slug or key.revoked_at:
            raise NotFound()
        key.revoked_at, key.revoked_by = datetime.now(UTC), by


CurrentProject = Annotated[str, Depends(current)]
ManagedProject = Annotated[str, Depends(chosen_by_admin)]
