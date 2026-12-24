"""Personal pages of the team (moddy.app/team) — the ``staff_profiles`` table.

The bot writes it (``/team page``); the backend only reads it and serves it
publicly. See docs/features/TEAM_PAGE.md.
"""

import json
from typing import Any, Dict, List, Optional


class StaffProfileRepository:
    """One row per staff member who filled their page."""

    async def get_staff_profile(self, user_id: int) -> Optional[Dict[str, Any]]:
        """The page without the banner bytes."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT user_id, slug, display_name, bio, links, banner_sha256 "
                "FROM staff_profiles WHERE user_id = $1", user_id)
        if row is None:
            return None
        links = row["links"]
        if isinstance(links, str):
            links = json.loads(links)
        return dict(row, links=links or [])

    async def get_staff_profile_slug_owner(self, slug: str) -> Optional[int]:
        async with self.pool.acquire() as conn:
            return await conn.fetchval("SELECT user_id FROM staff_profiles WHERE slug = $1", slug)

    async def save_staff_profile(self, user_id: int, *, slug: Optional[str],
                                 display_name: Optional[str], bio: Optional[str],
                                 links: List[Dict[str, str]], updated_by: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO staff_profiles (user_id, slug, display_name, bio, links, updated_by)
                VALUES ($1, $2, $3, $4, $5::jsonb, $6)
                ON CONFLICT (user_id) DO UPDATE SET
                    slug = EXCLUDED.slug, display_name = EXCLUDED.display_name,
                    bio = EXCLUDED.bio, links = EXCLUDED.links,
                    updated_by = EXCLUDED.updated_by, updated_at = now()
                """,
                user_id, slug, display_name, bio, json.dumps(links), updated_by)

    async def set_staff_banner(self, user_id: int, *, data: Optional[bytes],
                               sha256: Optional[str], updated_by: int) -> None:
        """Store, replace or (with ``None``) remove the banner."""
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO staff_profiles (user_id, banner, banner_sha256, updated_by)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (user_id) DO UPDATE SET
                    banner = EXCLUDED.banner, banner_sha256 = EXCLUDED.banner_sha256,
                    updated_by = EXCLUDED.updated_by, updated_at = now()
                """,
                user_id, data, sha256, updated_by)
