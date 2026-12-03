import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_current_caregiver
from app.database import get_db
from app.deps import get_owned_or_404, get_the_elder
from app.models import Caregiver, Elder, FamilyMemberProfile, FamilySocialPost
from app.schemas import (
    FamilyProfileCreate,
    FamilyProfileOut,
    FamilyProfileUpdate,
    FamilySocialPostOut,
    FamilySyncResult,
)
from app.services import apify_service

router = APIRouter(prefix="/api/family-social", tags=["family-social"])


@router.get("/profiles", response_model=list[FamilyProfileOut])
def list_profiles(
    db: Session = Depends(get_db),
    elder: Elder = Depends(get_the_elder),
    caregiver: Caregiver = Depends(get_current_caregiver),
) -> list[FamilyMemberProfile]:
    return (
        db.execute(
            select(FamilyMemberProfile)
            .where(FamilyMemberProfile.elder_id == elder.id)
            .order_by(FamilyMemberProfile.created_at.desc())
        )
        .scalars()
        .all()
    )


@router.post("/profiles", response_model=FamilyProfileOut)
def create_profile(
    body: FamilyProfileCreate,
    db: Session = Depends(get_db),
    elder: Elder = Depends(get_the_elder),
    caregiver: Caregiver = Depends(get_current_caregiver),
) -> FamilyMemberProfile:
    existing = (
        db.execute(
            select(FamilyMemberProfile).where(
                FamilyMemberProfile.elder_id == elder.id,
                FamilyMemberProfile.instagram_handle == body.instagram_handle,
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="This Instagram handle is already added")

    profile = FamilyMemberProfile(
        elder_id=elder.id,
        name=body.name.strip(),
        relationship_label=body.relationship_label.strip(),
        instagram_handle=body.instagram_handle,
        enabled=body.enabled,
    )
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return profile


@router.patch("/profiles/{profile_id}", response_model=FamilyProfileOut)
def update_profile(
    profile_id: int,
    body: FamilyProfileUpdate,
    db: Session = Depends(get_db),
    elder: Elder = Depends(get_the_elder),
    caregiver: Caregiver = Depends(get_current_caregiver),
) -> FamilyMemberProfile:
    profile = get_owned_or_404(db, FamilyMemberProfile, profile_id, elder.id, "Profile not found")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(profile, field, value)
    db.commit()
    db.refresh(profile)
    return profile


@router.delete("/profiles/{profile_id}")
def delete_profile(
    profile_id: int,
    db: Session = Depends(get_db),
    elder: Elder = Depends(get_the_elder),
    caregiver: Caregiver = Depends(get_current_caregiver),
) -> dict:
    profile = get_owned_or_404(db, FamilyMemberProfile, profile_id, elder.id, "Profile not found")
    db.delete(profile)
    db.commit()
    return {"ok": True}


@router.post("/sync", response_model=FamilySyncResult)
async def sync_profiles(
    profile_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    elder: Elder = Depends(get_the_elder),
    caregiver: Caregiver = Depends(get_current_caregiver),
) -> FamilySyncResult:
    if profile_id is not None:
        get_owned_or_404(db, FamilyMemberProfile, profile_id, elder.id, "Profile not found")
    try:
        res = await run_in_threadpool(
            apify_service.sync_family_profiles, db, elder_id=elder.id, profile_id=profile_id
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (httpx.HTTPError, TimeoutError) as exc:
        # Apify down, slow, or rejecting the token: a readable message instead of a bare 500.
        raise HTTPException(status_code=502, detail=f"Instagram sync failed: {exc}") from exc
    return FamilySyncResult(**res)


@router.get("/posts", response_model=list[FamilySocialPostOut])
def list_posts(
    profile_id: int | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    elder: Elder = Depends(get_the_elder),
    caregiver: Caregiver = Depends(get_current_caregiver),
) -> list[FamilySocialPost]:
    stmt = (
        select(FamilySocialPost)
        .where(FamilySocialPost.elder_id == elder.id)
        .order_by(FamilySocialPost.posted_at.desc().nullslast(), FamilySocialPost.id.desc())
        .limit(limit)
    )
    if profile_id is not None:
        stmt = stmt.where(FamilySocialPost.profile_id == profile_id)
    return db.execute(stmt).scalars().all()
