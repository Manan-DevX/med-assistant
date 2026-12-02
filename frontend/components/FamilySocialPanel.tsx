"use client";

import { useEffect, useState } from "react";
import { ExternalLink, Plus, RefreshCw, Trash2, Users } from "lucide-react";
import { apiFetch } from "@/lib/api";
import { FamilyMemberProfile, FamilySocialPost, FamilySyncResult } from "@/lib/types";

export function FamilySocialPanel() {
  const [profiles, setProfiles] = useState<FamilyMemberProfile[]>([]);
  const [posts, setPosts] = useState<FamilySocialPost[]>([]);
  const [name, setName] = useState("");
  const [relationship, setRelationship] = useState("granddaughter");
  const [handle, setHandle] = useState("");
  const [adding, setAdding] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    try {
      const [profData, postData] = await Promise.all([
        apiFetch<FamilyMemberProfile[]>("/api/family-social/profiles"),
        apiFetch<FamilySocialPost[]>("/api/family-social/posts?limit=10"),
      ]);
      setProfiles(profData);
      setPosts(postData);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load Instagram profiles");
    }
  }

  useEffect(() => {
    load();
  }, []);

  async function addProfile(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim() || !handle.trim()) return;
    setAdding(true);
    setError(null);
    setNotice(null);
    try {
      await apiFetch<FamilyMemberProfile>("/api/family-social/profiles", {
        method: "POST",
        body: {
          name: name.trim(),
          relationship_label: relationship.trim() || "family",
          instagram_handle: handle.trim(),
        },
      });
      setName("");
      setHandle("");
      setNotice("Profile added. Click Sync Now to fetch their latest public posts.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to add Instagram profile");
    } finally {
      setAdding(false);
    }
  }

  async function removeProfile(id: number) {
    setError(null);
    setNotice(null);
    try {
      await apiFetch(`/api/family-social/profiles/${id}`, { method: "DELETE" });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to remove profile");
    }
  }

  async function syncNow(profileId?: number) {
    setSyncing(true);
    setError(null);
    setNotice(null);
    try {
      const qs = profileId !== undefined ? `?profile_id=${profileId}` : "";
      const res = await apiFetch<FamilySyncResult>(`/api/family-social/sync${qs}`, {
        method: "POST",
      });
      setNotice(
        `Synced ${res.synced_profiles} profile(s): ${res.new_posts} new post(s), ${res.updated_posts} updated.`
      );
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to sync Instagram updates");
    } finally {
      setSyncing(false);
    }
  }

  const profileById = new Map(profiles.map((p) => [p.id, p]));

  return (
    <section className="flex flex-col gap-4 rounded-3xl border border-line bg-surface p-5 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="flex items-center gap-2 text-base font-semibold text-ink">
            <Users className="h-4 w-4 text-accent" />
            Family Instagram Updates
          </h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            Add public family Instagram profiles so Sunny can share updates and spark conversations.
          </p>
        </div>
        <button
          type="button"
          onClick={() => syncNow()}
          disabled={syncing || profiles.length === 0}
          className="flex items-center gap-1.5 rounded-xl border border-line bg-cream px-3 py-1.5 text-xs font-medium text-ink hover:border-accent disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} />
          {syncing ? "Syncing…" : "Sync Now"}
        </button>
      </div>

      <form onSubmit={addProfile} className="grid gap-2.5 sm:grid-cols-4">
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Name (e.g. Ananya)"
          className="rounded-xl border border-line bg-cream px-3 py-2 text-sm text-ink outline-none focus:border-accent"
        />
        <input
          value={relationship}
          onChange={(e) => setRelationship(e.target.value)}
          placeholder="Relationship (e.g. granddaughter)"
          className="rounded-xl border border-line bg-cream px-3 py-2 text-sm text-ink outline-none focus:border-accent"
        />
        <input
          value={handle}
          onChange={(e) => setHandle(e.target.value)}
          placeholder="@handle or Instagram URL"
          className="rounded-xl border border-line bg-cream px-3 py-2 text-sm text-ink outline-none focus:border-accent"
        />
        <button
          type="submit"
          disabled={adding || !name.trim() || !handle.trim()}
          className="flex items-center justify-center gap-1.5 rounded-xl bg-accent px-4 py-2 text-sm font-semibold text-white hover:bg-accent-hover disabled:opacity-50"
        >
          <Plus className="h-4 w-4" />
          {adding ? "Adding…" : "Add Profile"}
        </button>
      </form>

      {error && <p className="text-sm text-red-700">{error}</p>}
      {notice && <p className="text-sm text-ink-muted">{notice}</p>}

      {profiles.length > 0 && (
        <div className="flex flex-col gap-2">
          <p className="text-xs font-medium uppercase tracking-wide text-ink-faint">
            Tracked Profiles
          </p>
          <div className="grid gap-2 sm:grid-cols-2">
            {profiles.map((p) => (
              <div
                key={p.id}
                className="flex items-center justify-between gap-3 rounded-2xl border border-line bg-cream/60 px-3.5 py-2.5"
              >
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium text-ink">
                    {p.name}{" "}
                    <span className="text-xs font-normal text-ink-muted">
                      ({p.relationship_label})
                    </span>
                  </p>
                  <p className="truncate text-xs text-ink-faint">
                    @{p.instagram_handle}
                    {p.last_synced_at
                      ? ` · Synced ${new Date(p.last_synced_at).toLocaleString()}`
                      : " · Not synced yet"}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => removeProfile(p.id)}
                  title="Remove profile"
                  className="rounded-lg p-1.5 text-ink-faint hover:bg-surface hover:text-red-700"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {posts.length > 0 && (
        <div className="flex flex-col gap-2">
          <p className="text-xs font-medium uppercase tracking-wide text-ink-faint">
            Cached Updates Sunny Can Share
          </p>
          <div className="flex flex-col gap-2">
            {posts.map((post) => {
              const owner = profileById.get(post.profile_id);
              return (
                <div
                  key={post.id}
                  className="rounded-2xl border border-line bg-cream/40 p-3 text-xs"
                >
                  <div className="flex items-center justify-between gap-2 text-ink-faint">
                    <span className="font-medium text-ink-muted">
                      {owner ? `${owner.name} (@${owner.instagram_handle})` : "Family"}
                    </span>
                    <div className="flex items-center gap-2">
                      <span>
                        {post.posted_at ? new Date(post.posted_at).toLocaleDateString() : ""}
                      </span>
                      {post.post_url && (
                        <a
                          href={post.post_url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-0.5 text-accent hover:underline"
                        >
                          View <ExternalLink className="h-3 w-3" />
                        </a>
                      )}
                    </div>
                  </div>
                  <p className="mt-1 line-clamp-3 text-sm text-ink">{post.caption}</p>
                  <p className="mt-1 text-[11px] text-ink-faint">
                    {post.shared_with_elder_at
                      ? `Mentioned ${new Date(post.shared_with_elder_at).toLocaleString()}`
                      : "Ready to share with elder"}
                  </p>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}
