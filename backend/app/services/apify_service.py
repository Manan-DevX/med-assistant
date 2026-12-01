"""Apify Instagram scraper client and SQLite sync service for family social updates.

Runs asynchronously in the background (via APScheduler or manual caregiver sync) and caches
recent posts in SQLite so voice turns never block on external scraping latency.
"""

from __future__ import annotations

import datetime
import logging
import re
import time
from dataclasses import dataclass

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Elder, FamilyMemberProfile, FamilySocialPost, now_local

log = logging.getLogger("app.services.apify")

APIFY_BASE_URL = "https://api.apify.com/v2"
RUN_POLL_INTERVAL_S = 2.0
RUN_TIMEOUT_S = 90.0
MAX_CAPTION_CHARS = 320


@dataclass
class FamilyUpdateInfo:
    post_id: int
    member_name: str
    relationship_label: str
    instagram_handle: str
    summary: str
    posted_at: datetime.datetime | None
    shared_already: bool


def _clean_caption(raw: str, max_chars: int = MAX_CAPTION_CHARS) -> str:
    """Strip hashtag/mention clutter and collapse whitespace so Gemini reads natural prose."""
    text = (raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"#\w+", "", text)
    text = re.sub(r"\[[^\]]{15,}\]", "", text)  # trailing keyword blocks like [ai, ...]
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def _parse_iso_dt(raw: str | None) -> datetime.datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt
    except ValueError:
        return None


def normalize_instagram_handle(raw: str) -> str:
    """Accept '@handle', 'handle', or a full instagram.com URL and return the lowercase username."""
    val = (raw or "").strip()
    if "instagram.com/" in val.lower():
        val = val.split("instagram.com/", 1)[1].split("?", 1)[0].strip("/")
        val = val.split("/", 1)[0]
    return val.lstrip("@").strip("/").lower()


def _extract_handle_from_item(item: dict) -> str:
    handle = normalize_instagram_handle(item.get("username") or item.get("ownerUsername") or "")
    if handle:
        return handle
    return normalize_instagram_handle(item.get("inputUrl") or item.get("url") or "")


def fetch_instagram_profiles(
    handles: list[str],
    *,
    token: str | None = None,
    actor: str | None = None,
    results_limit: int | None = None,
    client: httpx.Client | None = None,
    poll_interval_s: float = RUN_POLL_INTERVAL_S,
    timeout_s: float = RUN_TIMEOUT_S,
) -> list[dict]:
    """Trigger apify~instagram-scraper for the given handles, wait for completion, and return items."""
    api_token = (token if token is not None else settings.apify_api_token).strip()
    if not api_token:
        raise RuntimeError(
            "APIFY_API_TOKEN is not set. Add it to backend/.env from your Apify console."
        )
    clean_handles = [normalize_instagram_handle(h) for h in handles if normalize_instagram_handle(h)]
    if not clean_handles:
        return []

    actor_id = (actor or settings.apify_instagram_actor).strip()
    limit = results_limit if results_limit is not None else settings.apify_results_limit
    payload = {
        "directUrls": [f"https://www.instagram.com/{h}/" for h in clean_handles],
        "resultsType": "details",
        "resultsLimit": limit,
    }

    owns_client = client is None
    http = client or httpx.Client(timeout=30.0)
    try:
        start_resp = http.post(
            f"{APIFY_BASE_URL}/actors/{actor_id}/runs",
            params={"token": api_token},
            json=payload,
        )
        start_resp.raise_for_status()
        run_data = start_resp.json().get("data") or {}
        run_id = run_data.get("id")
        if not run_id:
            raise RuntimeError("Apify run response did not include a run id")

        deadline = time.monotonic() + timeout_s
        status = run_data.get("status", "")
        dataset_id = run_data.get("defaultDatasetId")

        while status not in {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Apify run {run_id} timed out after {timeout_s:.0f}s")
            if poll_interval_s > 0:
                time.sleep(poll_interval_s)
            poll_resp = http.get(
                f"{APIFY_BASE_URL}/actor-runs/{run_id}",
                params={"token": api_token},
            )
            poll_resp.raise_for_status()
            run_data = poll_resp.json().get("data") or {}
            status = run_data.get("status", "")
            dataset_id = run_data.get("defaultDatasetId") or dataset_id

        if status != "SUCCEEDED":
            raise RuntimeError(f"Apify run {run_id} ended with status {status}")
        if not dataset_id:
            return []

        items_resp = http.get(
            f"{APIFY_BASE_URL}/datasets/{dataset_id}/items",
            params={"token": api_token},
        )
        items_resp.raise_for_status()
        data = items_resp.json()
        return data if isinstance(data, list) else []
    finally:
        if owns_client:
            http.close()


def ingest_apify_items(db: Session, elder_id: int, items: list[dict]) -> tuple[int, int, int]:
    """Upsert scraped Apify profile/post items into SQLite.

    Returns (profiles_updated, new_posts, updated_posts).
    """
    profiles = (
        db.execute(
            select(FamilyMemberProfile).where(FamilyMemberProfile.elder_id == elder_id)
        )
        .scalars()
        .all()
    )
    by_handle = {p.instagram_handle.lower(): p for p in profiles}

    synced_profiles = 0
    new_posts = 0
    updated_posts = 0
    now = now_local()

    for item in items:
        if not isinstance(item, dict):
            continue
        handle = _extract_handle_from_item(item)
        profile = by_handle.get(handle)
        if profile is None:
            continue

        # Update profile metadata when present on profile-level items.
        if "fullName" in item or "biography" in item:
            profile.full_name = (item.get("fullName") or profile.full_name or "")[:255]
            profile.biography = (item.get("biography") or profile.biography or "")[:2000]
        profile.last_synced_at = now
        synced_profiles += 1

        raw_posts = item.get("latestPosts")
        if not isinstance(raw_posts, list):
            # Support flat post-level datasets as well (resultsType="posts").
            raw_posts = [item] if item.get("id") and item.get("caption") is not None else []

        for raw in raw_posts:
            if not isinstance(raw, dict):
                continue
            ext_id = str(raw.get("id") or raw.get("shortCode") or "").strip()
            if not ext_id:
                continue
            caption = (raw.get("caption") or "").strip()
            post_type = str(raw.get("type") or "Image")[:40]
            post_url = str(raw.get("url") or "")[:500]
            posted_at = _parse_iso_dt(raw.get("timestamp"))
            likes = int(raw.get("likesCount") or 0)
            comments = int(raw.get("commentsCount") or 0)

            existing = (
                db.execute(
                    select(FamilySocialPost).where(
                        FamilySocialPost.profile_id == profile.id,
                        FamilySocialPost.external_post_id == ext_id,
                    )
                )
                .scalars()
                .first()
            )
            if existing is None:
                db.add(
                    FamilySocialPost(
                        profile_id=profile.id,
                        elder_id=elder_id,
                        external_post_id=ext_id,
                        post_type=post_type,
                        caption=caption,
                        post_url=post_url,
                        posted_at=posted_at,
                        likes_count=likes,
                        comments_count=comments,
                    )
                )
                new_posts += 1
            else:
                existing.caption = caption
                existing.post_type = post_type
                existing.post_url = post_url
                existing.posted_at = posted_at or existing.posted_at
                existing.likes_count = likes
                existing.comments_count = comments
                updated_posts += 1

    db.commit()
    return synced_profiles, new_posts, updated_posts


def sync_family_profiles(
    db: Session,
    *,
    elder_id: int | None = None,
    profile_id: int | None = None,
    client: httpx.Client | None = None,
) -> dict:
    """Fetch latest Instagram posts for enabled family profiles and store them in SQLite."""
    if elder_id is None:
        elder = db.execute(select(Elder)).scalars().first()
        if elder is None:
            return {"synced_profiles": 0, "new_posts": 0, "updated_posts": 0, "errors": []}
        elder_id = elder.id

    stmt = select(FamilyMemberProfile).where(
        FamilyMemberProfile.elder_id == elder_id,
        FamilyMemberProfile.enabled.is_(True),
    )
    if profile_id is not None:
        stmt = stmt.where(FamilyMemberProfile.id == profile_id)
    profiles = db.execute(stmt).scalars().all()
    if not profiles:
        return {"synced_profiles": 0, "new_posts": 0, "updated_posts": 0, "errors": []}

    handles = [p.instagram_handle for p in profiles]
    items = fetch_instagram_profiles(handles, client=client)
    synced, new_posts, updated_posts = ingest_apify_items(db, elder_id, items)
    return {
        "synced_profiles": synced,
        "new_posts": new_posts,
        "updated_posts": updated_posts,
        "errors": [],
    }


def get_recent_family_updates(
    db: Session,
    elder_id: int,
    *,
    person_name: str | None = None,
    limit: int = 5,
) -> list[FamilyUpdateInfo]:
    """Return recent cached family Instagram posts formatted for Gemini grounding/tools."""
    stmt = (
        select(FamilySocialPost, FamilyMemberProfile)
        .join(FamilyMemberProfile, FamilySocialPost.profile_id == FamilyMemberProfile.id)
        .where(
            FamilySocialPost.elder_id == elder_id,
            FamilyMemberProfile.enabled.is_(True),
        )
        .order_by(FamilySocialPost.posted_at.desc().nullslast(), FamilySocialPost.id.desc())
    )
    rows = db.execute(stmt).all()
    needle = (person_name or "").strip().lower()
    updates: list[FamilyUpdateInfo] = []
    for post, profile in rows:
        if needle and needle not in profile.name.lower() and needle not in profile.relationship_label.lower() and needle not in profile.instagram_handle.lower():
            continue
        summary = _clean_caption(post.caption)
        if not summary:
            continue
        updates.append(
            FamilyUpdateInfo(
                post_id=post.id,
                member_name=profile.name,
                relationship_label=profile.relationship_label,
                instagram_handle=profile.instagram_handle,
                summary=summary,
                posted_at=post.posted_at,
                shared_already=post.shared_with_elder_at is not None,
            )
        )
        if len(updates) >= limit:
            break
    return updates


def get_next_unshared_update(db: Session, elder_id: int) -> FamilyUpdateInfo | None:
    """Return the newest family post that hasn't been proactively shared with the elder yet."""
    for upd in get_recent_family_updates(db, elder_id, limit=10):
        if not upd.shared_already:
            return upd
    return None


def mark_update_shared(db: Session, post_id: int) -> None:
    post = db.get(FamilySocialPost, post_id)
    if post is not None and post.shared_with_elder_at is None:
        post.shared_with_elder_at = now_local()
        db.commit()
