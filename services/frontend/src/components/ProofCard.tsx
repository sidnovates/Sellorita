import { useRef, useState } from "react";

import { api, type Campaign, type Shop, TWEET_LIMIT, tweetLength } from "../api";

const FORMAT_LABEL = { REEL: "Reel", STATIC_POST: "Post", TWEET: "Tweet" } as const;
const STAMPED = new Set(["APPROVED", "PUBLISHED", "REJECTED", "FAILED"]);

function timeAgo(iso: string): string {
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

interface Props {
  campaign: Campaign;
  shop: Shop;
  onChange: (campaign: Campaign) => void;
  onRetry: () => void;
  onError: (message: string) => void;
}

export function ProofCard({ campaign: c, shop, onChange, onRetry, onError }: Props) {
  const [editing, setEditing] = useState(false);
  const [caption, setCaption] = useState(c.caption ?? "");
  const [tags, setTags] = useState(c.hashtags.join(" "));
  const [busy, setBusy] = useState(false);
  const rejectDialog = useRef<HTMLDialogElement>(null);
  const [rejectNote, setRejectNote] = useState("");

  const reviewable = c.status === "PENDING_REVIEW";
  const featured = shop.products.find((p) => p.id === c.product_id);
  // What the preview shows is exactly what gets saved: letters, digits and _ only (the
  // API's ^#\w+$ rule), so "#7am!" becomes "#7am" instead of a 422 after clicking Save.
  const parsedTags = tags
    .split(/\s+/)
    .map((t) => t.replace(/[^\p{L}\p{N}_]/gu, ""))
    .filter(Boolean)
    .map((t) => `#${t}`);
  const length = c.format === "TWEET" ? tweetLength(caption, parsedTags) : caption.length;
  const limit = c.format === "TWEET" ? TWEET_LIMIT : 2200;

  function startEditing() {
    setCaption(c.caption ?? "");
    setTags(c.hashtags.join(" "));
    setEditing(true);
  }

  async function run(action: () => Promise<Campaign>) {
    setBusy(true);
    try {
      onChange(await action());
      return true;
    } catch (e) {
      onError((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (await run(() => api.editCampaign(c.id, { caption, hashtags: parsedTags }))) {
      setEditing(false);
    }
  }

  async function approveAndPublish() {
    // Two steps on purpose: APPROVED is recorded even if publishing were to fail.
    await run(async () => {
      if (editing) await api.editCampaign(c.id, { caption, hashtags: parsedTags });
      await api.approve(c.id);
      return api.publish(c.id);
    });
    setEditing(false);
  }

  async function reject() {
    if (await run(() => api.reject(c.id, rejectNote || undefined))) {
      rejectDialog.current?.close();
    }
  }

  return (
    <article className="proof" aria-label={`${FORMAT_LABEL[c.format]} draft`}>
      <div className={`plate ${c.format}`}>
        {/* While editing, the proof previews the draft text; otherwise it shows the server's. */}
        <Plate campaign={c} shop={shop} caption={editing ? caption : (c.caption ?? "")}
          hashtags={editing ? parsedTags : c.hashtags} />
        {STAMPED.has(c.status) && <span className={`stamp ${c.status}`}>{c.status}</span>}
      </div>
      {reviewable && c.variant_keys.length > 1 && (
        <div className="variants" role="radiogroup" aria-label="Layout options">
          {c.variant_keys.map((key, i) => (
            <button key={key} type="button" role="radio" disabled={busy}
              aria-checked={key === c.minio_output_key} aria-label={`Layout ${i + 1}`}
              className={`variant${key === c.minio_output_key ? " chosen" : ""}`}
              onClick={() => key !== c.minio_output_key &&
                run(() => api.selectVariant(c.id, key))}>
              <img src={c.variant_urls[i]} alt="" loading="lazy" />
            </button>
          ))}
        </div>
      )}

      <div className="proof-body">
        <div className="slug">
          <span>{FORMAT_LABEL[c.format]}</span>
          <span className="dot" />
          <span className={`status-ink ${c.status}`}>{c.status.replace("_", " ")}</span>
          {c.trigger === "SCHEDULED" && (
            <>
              <span className="dot" />
              <span>scheduled</span>
            </>
          )}
          <span className="dot" />
          <time dateTime={c.created_at}>{timeAgo(c.created_at)}</time>
        </div>
        {(featured || c.owner_note) && (
          <div className="brief-line">
            {featured && <span>Featuring <strong>{featured.title}</strong></span>}
            {c.owner_note && <span className="asked">You asked: “{c.owner_note}”</span>}
          </div>
        )}

        {c.format !== "TWEET" && c.caption !== null && !editing && (
          reviewable ? (
            <button className="caption caption-editable" onClick={startEditing}
              title="Click to edit">
              {c.caption}
            </button>
          ) : (
            <p className="caption">{c.caption}</p>
          )
        )}

        {editing && (
          <div className="editor">
            <textarea className="textarea" value={caption} aria-label="Caption"
              onChange={(e) => setCaption(e.target.value)} autoFocus />
            <input className="input" value={tags} aria-label="Hashtags"
              onChange={(e) => setTags(e.target.value)} placeholder="#Diwali #ChaiTime" />
            <span className={`counter ${length > limit ? "over" : ""}`}>
              {length} / {limit}
            </span>
            <div className="actions">
              <button className="btn btn-ink" onClick={save} disabled={busy || length > limit}>
                Save edits
              </button>
              <button className="btn btn-quiet" disabled={busy} onClick={() => setEditing(false)}>
                Cancel
              </button>
            </div>
          </div>
        )}

        {!editing && c.hashtags.length > 0 && c.format !== "TWEET" && (
          <div className="hashtags">
            {c.hashtags.map((h) => <span key={h} className="hashtag">{h}</span>)}
          </div>
        )}

        {c.review_note && <p className="note">{c.review_note}</p>}

        {c.retry_count > 0 && c.qa_feedback && c.status !== "FAILED" && (
          <details className="qa-trail">
            <summary>Revised {c.retry_count}× by quality check</summary>
            <p>{c.qa_feedback}</p>
          </details>
        )}

        {reviewable && !editing && (
          <div className="actions">
            <button className="btn btn-ink grow" disabled={busy} onClick={approveAndPublish}>
              {busy ? "Stamping…" : "Approve & publish"}
            </button>
            {c.format === "TWEET" && (
              <button className="btn btn-quiet" disabled={busy} onClick={startEditing}>
                Edit
              </button>
            )}
            <button className="btn btn-danger" disabled={busy}
              onClick={() => rejectDialog.current?.showModal()}>
              Reject
            </button>
          </div>
        )}
        {c.status === "APPROVED" && (
          <div className="actions">
            <button className="btn btn-ink grow" disabled={busy}
              onClick={() => run(() => api.publish(c.id))}>
              Publish
            </button>
          </div>
        )}
        {(c.status === "FAILED" || c.status === "REJECTED") && (
          <div className="actions">
            <button className="btn btn-quiet" onClick={onRetry}>
              Draft another {FORMAT_LABEL[c.format].toLowerCase()}
            </button>
          </div>
        )}
      </div>

      <dialog ref={rejectDialog} aria-label="Reject draft">
        <div className="dialog-body">
          <strong className="panel-title">Reject this draft?</strong>
          <label className="field">
            <span className="label">What was wrong? (optional)</span>
            <textarea className="textarea" value={rejectNote} maxLength={500}
              onChange={(e) => setRejectNote(e.target.value)}
              placeholder="Wrong offer, off-brand colours…" />
          </label>
          <div className="actions">
            <button className="btn btn-danger" style={{ boxShadow: "inset 0 0 0 1px currentColor" }}
              disabled={busy} onClick={reject}>
              Reject draft
            </button>
            <button className="btn btn-quiet" onClick={() => rejectDialog.current?.close()}>
              Keep it
            </button>
          </div>
        </div>
      </dialog>
    </article>
  );
}

function Plate({ campaign: c, shop, caption, hashtags }: {
  campaign: Campaign; shop: Shop; caption: string; hashtags: string[];
}) {
  if (c.status === "QUEUED" || c.status === "PROCESSING") {
    return (
      <div className="developing">
        {c.status === "QUEUED" ? "Queued" : "Drafting"}
        {c.format === "REEL" ? "\nreels take about a minute" : ""}
        {c.retry_count > 0 ? `\nrevision ${c.retry_count}` : ""}
      </div>
    );
  }
  if (c.status === "FAILED" && !c.media_url && c.format !== "TWEET") {
    return <div className="failed-plate">{c.error_message ?? "Generation failed"}</div>;
  }
  if (c.format === "TWEET") {
    return (
      <div className="tweet-card">
        <div className="tweet-head">
          <span className="tweet-avatar" style={{ background: shop.brand_primary_color }} />
          <span>
            <div className="tweet-name">{shop.name}</div>
            <div className="tweet-handle">@{shop.name.toLowerCase().replace(/\W+/g, "")}</div>
          </span>
        </div>
        <p className="tweet-text">
          {caption || c.error_message}{" "}
          <span className="tweet-tags">{hashtags.join(" ")}</span>
        </p>
      </div>
    );
  }
  if (!c.media_url) return <div className="failed-plate">No media</div>;
  return c.format === "REEL" ? (
    // #t=1.5: the paused preview shows a frame after the intro animation, not a blank
    // first frame. The fragment never leaves the browser, so the signature still holds.
    <video src={`${c.media_url}#t=1.5`} controls playsInline loop preload="metadata" />
  ) : (
    <img src={c.media_url} alt={c.caption ?? "Post"} loading="lazy" />
  );
}
