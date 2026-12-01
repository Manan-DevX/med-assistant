"""Offline tests (and optional --live smoke test) for the Apify Instagram family updates feature.

Run offline tests from backend/:
  .venv/Scripts/python tests/test_family_social.py

Run a real Apify API smoke test (requires APIFY_API_TOKEN in backend/.env):
  .venv/Scripts/python tests/test_family_social.py --live bombayailabs
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

TMP = Path(tempfile.mkdtemp(prefix="family_social_test_"))
os.environ["DATABASE_URL"] = f"sqlite:///{(TMP / 'test.db').as_posix()}"
os.environ["ROBOT_DISABLE_SERIAL"] = "1"
os.environ["ROBOT_DISABLED"] = "1"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Elder, FamilyMemberProfile, FamilySocialPost  # noqa: E402
from app.robot import live  # noqa: E402
from app.seed import run_seed  # noqa: E402
from app.services import apify_service  # noqa: E402
from app.services.gemini_service import FamilySocialInfo, _grounding_block  # noqa: E402

SAMPLE_APIFY_RESPONSE = [
    {
        "inputUrl": "https://www.instagram.com/bombayailabs/",
        "id": "33303866440",
        "username": "bombayailabs",
        "url": "https://www.instagram.com/bombayailabs",
        "fullName": "Bombay AI Labs",
        "biography": "AI systems for SMBs\nCRMs, AI Agents, Voice AI & Workflow Automation",
        "private": False,
        "latestPosts": [
            {
                "id": "4041844512393098669",
                "type": "Sidecar",
                "shortCode": "DgXhCtejXWt",
                "caption": (
                    "Stock Claude Code is a genius coder with 4 embarrassing blind spots.\n\n"
                    "#claudecode #claudeskills #aitools #bombayailabs"
                ),
                "url": "https://www.instagram.com/p/DgXhCtejXWt/",
                "commentsCount": 1,
                "likesCount": 4,
                "timestamp": "2026-11-30T13:30:02.000Z",
                "ownerUsername": "bombayailabs",
            },
            {
                "id": "4036768670267304271",
                "type": "Video",
                "shortCode": "DgFe7fHtWlP",
                "caption": (
                    "We built an AI quotation system for one of India's leading fencing machine manufacturers.\n"
                    "#bombayailabs #aiautomation"
                ),
                "url": "https://www.instagram.com/p/DgFe7fHtWlP/",
                "commentsCount": 0,
                "likesCount": 10,
                "timestamp": "2026-11-23T13:27:29.000Z",
                "ownerUsername": "bombayailabs",
            },
        ],
    }
]


def _reset_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        run_seed(db)
        elder = db.query(Elder).first()
        return elder.id
    finally:
        db.close()


def _mock_apify_client() -> httpx.Client:
    poll_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/runs"):
            return httpx.Response(
                201,
                json={
                    "data": {
                        "id": "run_test_123",
                        "status": "RUNNING",
                        "defaultDatasetId": "ds_test_456",
                    }
                },
            )
        if request.method == "GET" and path.endswith("/actor-runs/run_test_123"):
            poll_count["n"] += 1
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "run_test_123",
                        "status": "SUCCEEDED",
                        "defaultDatasetId": "ds_test_456",
                    }
                },
            )
        if request.method == "GET" and path.endswith("/datasets/ds_test_456/items"):
            return httpx.Response(200, json=SAMPLE_APIFY_RESPONSE)
        return httpx.Response(404, json={"error": f"unhandled {request.method} {path}"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_sync_ingest_and_dedup():
    elder_id = _reset_db()
    old_token = settings.apify_api_token
    settings.apify_api_token = "test-token"
    try:
        db = SessionLocal()
        try:
            profile = FamilyMemberProfile(
                elder_id=elder_id,
                name="Manan",
                relationship_label="grandson",
                instagram_handle="bombayailabs",
            )
            db.add(profile)
            db.commit()

            with _mock_apify_client() as mock_http:
                res1 = apify_service.sync_family_profiles(db, elder_id=elder_id, client=mock_http)
                assert res1["synced_profiles"] == 1
                assert res1["new_posts"] == 2
                assert res1["updated_posts"] == 0

                # Second sync must deduplicate instead of inserting duplicates.
                res2 = apify_service.sync_family_profiles(db, elder_id=elder_id, client=mock_http)
                assert res2["new_posts"] == 0
                assert res2["updated_posts"] == 2

            db.refresh(profile)
            assert profile.full_name == "Bombay AI Labs"
            assert profile.last_synced_at is not None

            updates = apify_service.get_recent_family_updates(db, elder_id)
            assert len(updates) == 2
            assert updates[0].member_name == "Manan"
            assert updates[0].relationship_label == "grandson"
            assert "#claudecode" not in updates[0].summary
            assert "Stock Claude Code" in updates[0].summary

            nxt = apify_service.get_next_unshared_update(db, elder_id)
            assert nxt is not None
            apify_service.mark_update_shared(db, nxt.post_id)
            nxt2 = apify_service.get_next_unshared_update(db, elder_id)
            assert nxt2 is not None and nxt2.post_id != nxt.post_id
        finally:
            db.close()
    finally:
        settings.apify_api_token = old_token


def test_gemini_grounding_and_live_instruction():
    updates = [
        FamilySocialInfo(
            member_name="Manan",
            relationship_label="grandson",
            summary="Built an AI quotation system for a manufacturer.",
            posted_date="Nov 23",
        )
    ]
    block = _grounding_block("Grandma Rose", [], robot_name="Sunny", family_updates=updates)
    assert "Recent family updates" in block
    assert "Manan (grandson) on Nov 23: Built an AI quotation system" in block

    instr = live.build_instruction(
        "Sunny", "Grandma Rose", [], "Grandma Rose", None, [], family_updates=updates
    )
    assert "Manan (grandson)" in instr
    tools = live._tools(with_confirm=False, with_family_updates=True)
    tool_names = [fd.name for fd in tools[0].function_declarations]
    assert "get_family_updates" in tool_names


def test_rest_api_crud_and_sync():
    _reset_db()
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={
                "email": settings.demo_caregiver_email,
                "password": settings.demo_caregiver_password,
            },
        )
        assert login.status_code == 200, login.text
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        created = client.post(
            "/api/family-social/profiles",
            headers=headers,
            json={
                "name": "Manan",
                "relationship_label": "grandson",
                "instagram_handle": "@test_manan_handle",
            },
        )
        assert created.status_code == 200, created.text
        pid = created.json()["id"]
        assert created.json()["instagram_handle"] == "test_manan_handle"

        listed = client.get("/api/family-social/profiles", headers=headers)
        assert listed.status_code == 200
        assert any(p["id"] == pid for p in listed.json())

        # Ingest sample posts directly to verify /posts endpoint
        db = SessionLocal()
        try:
            elder = db.query(Elder).first()
            # Ensure bombayailabs profile exists in case .env had a different default handle
            if (
                db.query(FamilyMemberProfile)
                .filter(FamilyMemberProfile.instagram_handle == "bombayailabs")
                .first()
                is None
            ):
                db.add(
                    FamilyMemberProfile(
                        elder_id=elder.id,
                        name="Bombay AI Labs",
                        relationship_label="family",
                        instagram_handle="bombayailabs",
                    )
                )
                db.commit()
            apify_service.ingest_apify_items(db, elder.id, SAMPLE_APIFY_RESPONSE)
        finally:
            db.close()

        posts = client.get("/api/family-social/posts", headers=headers)
        assert posts.status_code == 200
        assert len(posts.json()) == 2

        deleted = client.delete(f"/api/family-social/profiles/{pid}", headers=headers)
        assert deleted.status_code == 200


def run_live_smoke(handle: str) -> None:
    clean = apify_service.normalize_instagram_handle(handle)
    print(f"Running live Apify scrape for @{clean} ...")
    items = apify_service.fetch_instagram_profiles([clean], results_limit=3)
    print(f"Received {len(items)} profile item(s).")
    elder_id = _reset_db()
    db = SessionLocal()
    try:
        profile = db.query(FamilyMemberProfile).filter(
            FamilyMemberProfile.elder_id == elder_id,
            FamilyMemberProfile.instagram_handle == clean,
        ).first()
        if profile is None:
            profile = FamilyMemberProfile(
                elder_id=elder_id,
                name=clean,
                relationship_label="family",
                instagram_handle=clean,
            )
            db.add(profile)
            db.commit()
        synced, new_posts, updated_posts = apify_service.ingest_apify_items(db, elder_id, items)
        print(f"Ingested: profiles={synced}, new_posts={new_posts}, updated_posts={updated_posts}")
        for upd in apify_service.get_recent_family_updates(db, elder_id, limit=5):
            print(f"  - [{upd.posted_at}] {upd.member_name} ({upd.relationship_label}): {upd.summary}")
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", metavar="HANDLE", help="Run a live Apify scrape against a public handle")
    args = parser.parse_args()

    if args.live:
        run_live_smoke(args.live)
    else:
        for name, fn in [
            ("test_sync_ingest_and_dedup", test_sync_ingest_and_dedup),
            ("test_gemini_grounding_and_live_instruction", test_gemini_grounding_and_live_instruction),
            ("test_rest_api_crud_and_sync", test_rest_api_crud_and_sync),
        ]:
            fn()
            print(f"PASS  {name}")
        print("All family social offline tests passed.")
