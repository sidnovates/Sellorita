import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api, type Campaign, type CampaignFormat, IN_FLIGHT, type Shop } from "../api";
import { DraftComposer } from "./DraftComposer";
import { ProofCard } from "./ProofCard";

type Tab = "review" | "working" | "done" | "attention";

const TABS: { id: Tab; label: string; matches: (c: Campaign) => boolean }[] = [
  { id: "review", label: "To review", matches: (c) => c.status === "PENDING_REVIEW" },
  { id: "working", label: "In the works", matches: (c) => IN_FLIGHT.includes(c.status) },
  {
    id: "done",
    label: "Approved",
    matches: (c) => c.status === "APPROVED" || c.status === "PUBLISHED",
  },
  {
    id: "attention",
    label: "Failed & rejected",
    matches: (c) => c.status === "FAILED" || c.status === "REJECTED",
  },
];

const FORMATS: { value: CampaignFormat; label: string }[] = [
  { value: "REEL", label: "Reel" },
  { value: "STATIC_POST", label: "Post" },
  { value: "TWEET", label: "Tweet" },
];

// Poll fast while something is being generated, slowly otherwise (scheduled drafts
// created by Celery Beat appear without anyone clicking).
const FAST_POLL_MS = 3000;
// A proof that was just stamped stays in its tab this long, so the stamp is seen landing
// before the card moves to Approved / Failed & rejected.
const LINGER_MS = 2200;
const SLOW_POLL_MS = 20000;
// The API signs a fresh presigned URL on every list call (valid 1 h). Swapping a playing
// <video>'s src restarts it, so keep the first URL per output object and only take a new
// one well before the old one expires.
const MEDIA_URL_REUSE_MS = 50 * 60 * 1000;

type MediaCache = Map<string, { key: string; url: string; at: number }>;

function keepMediaUrls(list: Campaign[], cache: MediaCache): Campaign[] {
  const now = Date.now();
  return list.map((c) => {
    if (!c.minio_output_key || !c.media_url) return c;
    const hit = cache.get(c.id);
    if (hit && hit.key === c.minio_output_key && now - hit.at < MEDIA_URL_REUSE_MS) {
      return hit.url === c.media_url ? c : { ...c, media_url: hit.url };
    }
    cache.set(c.id, { key: c.minio_output_key, url: c.media_url, at: now });
    return c;
  });
}

interface Props {
  shop: Shop;
  onError: (message: string) => void;
  onInfo: (message: string) => void;
}

export function ProofsView({ shop, onError, onInfo }: Props) {
  const [campaigns, setCampaigns] = useState<Campaign[] | null>(null);
  const [tab, setTab] = useState<Tab>("review");
  const [generating, setGenerating] = useState<CampaignFormat | null>(null);
  const [lingering, setLingering] = useState<Set<string>>(new Set());
  const timers = useRef<number[]>([]);
  const mediaUrls = useRef<MediaCache>(new Map());

  useEffect(() => () => timers.current.forEach(window.clearTimeout), []);

  const refresh = useCallback(async () => {
    try {
      setCampaigns(keepMediaUrls(await api.listCampaigns(shop.id), mediaUrls.current));
    } catch (e) {
      onError((e as Error).message);
    }
  }, [shop.id, onError]);

  const inFlight = campaigns?.some((c) => IN_FLIGHT.includes(c.status)) ?? false;

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    const id = window.setInterval(refresh, inFlight ? FAST_POLL_MS : SLOW_POLL_MS);
    return () => window.clearInterval(id);
  }, [refresh, inFlight]);

  const counts = useMemo(
    () =>
      Object.fromEntries(
        TABS.map((t) => [t.id, campaigns?.filter(t.matches).length ?? 0]),
      ) as Record<Tab, number>,
    [campaigns],
  );
  const matches = TABS.find((t) => t.id === tab)!.matches;
  const visible = campaigns?.filter((c) => matches(c) || lingering.has(c.id)) ?? [];

  const [composing, setComposing] = useState<CampaignFormat | null>(null);

  async function generate(format: CampaignFormat,
    opts: { productId?: string | null; note?: string | null } = {}) {
    setGenerating(format);
    try {
      await api.generate(shop.id, format, opts);
      setComposing(null);
      setTab("working");
      onInfo("Drafting… it appears under To review when ready");
      await refresh();
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setGenerating(null);
    }
  }

  function replace(updated: Campaign) {
    setLingering((ids) => new Set(ids).add(updated.id));
    timers.current.push(
      window.setTimeout(() => {
        setLingering((ids) => {
          const next = new Set(ids);
          next.delete(updated.id);
          return next;
        });
      }, LINGER_MS),
    );
    const [stable] = keepMediaUrls([updated], mediaUrls.current);
    setCampaigns((list) => list?.map((c) => (c.id === updated.id ? stable : c)) ?? null);
  }

  return (
    <>
      <section className="shop-header">
        <div>
          <h1 className="shop-title">{shop.name}</h1>
          <div className="shop-meta">
            <span className="swatches" aria-hidden>
              <span className="swatch" style={{ background: shop.brand_primary_color }} />
              <span className="swatch" style={{ background: shop.brand_secondary_color }} />
            </span>
            <span>
              {shop.category} · {shop.city}
            </span>
          </div>
        </div>
        <div className="new-draft">
          <span className="new-draft-label">New draft</span>
          {FORMATS.map((f) => (
            <button key={f.value} className="btn btn-quiet" disabled={generating !== null}
              onClick={() => setComposing(f.value)}>
              <span className={`format-glyph ${f.value}`} aria-hidden />
              {generating === f.value ? "Queuing…" : f.label}
            </button>
          ))}
        </div>
      </section>

      <DraftComposer format={composing} products={shop.products} busy={generating !== null}
        onClose={() => setComposing(null)}
        onSubmit={({ productId, note }) => composing && generate(composing, { productId, note })} />

      <div className="tabs" role="tablist">
        {TABS.map((t) => (
          <button key={t.id} role="tab" className="tab" aria-selected={tab === t.id}
            onClick={() => {
              setTab(t.id);
              setLingering(new Set());
            }}>
            {t.label}
            <span className={`count ${t.id === "review" && counts.review ? "attention" : ""}`}>
              {counts[t.id]}
            </span>
          </button>
        ))}
      </div>

      {campaigns === null ? (
        <div className="empty">Loading proofs…</div>
      ) : visible.length === 0 ? (
        <EmptyState tab={tab} hasProducts={shop.products.length > 0} />
      ) : (
        <div className="proofs">
          {visible.map((c) => (
            <ProofCard key={c.id} campaign={c} shop={shop} onChange={replace}
              onRetry={() => generate(c.format, { productId: c.product_id, note: c.owner_note })}
              onError={onError} />
          ))}
        </div>
      )}
    </>
  );
}

function EmptyState({ tab, hasProducts }: { tab: Tab; hasProducts: boolean }) {
  const copy: Record<Tab, [string, string]> = {
    review: ["Nothing waiting for you", "New drafts show up here for a final look before they go out."],
    working: ["Nothing in the works", "Start a reel, post or tweet with the buttons above."],
    done: ["No approved posts yet", "Approved drafts are kept here."],
    attention: ["All clear", "Drafts that failed or that you rejected end up here."],
  };
  const [title, body] = copy[tab];
  return (
    <div className="empty">
      <strong>{title}</strong>
      <p>{body}</p>
      {!hasProducts && tab === "review" && (
        <p className="hint">Tip: add product photos under Shop so posts can feature them.</p>
      )}
    </div>
  );
}
