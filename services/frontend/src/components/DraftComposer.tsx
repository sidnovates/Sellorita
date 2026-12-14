import { useEffect, useRef, useState } from "react";

import type { Asset, CampaignFormat } from "../api";

/* "New draft" opens this sheet: which product to feature (the next one in rotation
   unless the owner picks another) and, optionally, anything specific they want said.
   Both are one tap away from the default, so drafting stays a two-click job. */

export const NOTE_LIMIT = 300; // common/schemas.py OWNER_NOTE_LIMIT

const FORMAT_NAME: Record<CampaignFormat, string> = {
  REEL: "Reel", STATIC_POST: "post", TWEET: "tweet",
};

const IDEAS = [
  "Mention we're open late this weekend",
  "Make it about Christmas",
  "Announce it as new on the menu",
  "Keep it short and funny",
];

/** The product the pipeline features when nobody picks one (intelligence.py rotation). */
export function nextInLine(products: Asset[]): Asset | null {
  const active = products.filter((p) => p.is_active);
  active.sort((a, b) => {
    if (a.last_featured_at === b.last_featured_at) return a.title.localeCompare(b.title);
    if (!a.last_featured_at) return -1; // never featured goes first
    if (!b.last_featured_at) return 1;
    return a.last_featured_at.localeCompare(b.last_featured_at);
  });
  return active[0] ?? null;
}

interface Props {
  format: CampaignFormat | null; // null: closed
  products: Asset[];
  busy: boolean;
  onSubmit: (choice: { productId: string | null; note: string }) => void;
  onClose: () => void;
}

export function DraftComposer({ format, products, busy, onSubmit, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [productId, setProductId] = useState<string | null>(null); // null = next in line
  const [note, setNote] = useState("");
  const next = nextInLine(products);
  const active = products.filter((p) => p.is_active);

  useEffect(() => {
    if (format) {
      setProductId(null);
      setNote("");
      dialog.current?.showModal();
    } else {
      dialog.current?.close();
    }
  }, [format]);

  const name = format ? FORMAT_NAME[format] : "";

  return (
    <dialog ref={dialog} className="composer" aria-label={`New ${name}`} onClose={onClose}>
      <form className="dialog-body" method="dialog"
        onSubmit={(e) => { e.preventDefault(); onSubmit({ productId, note: note.trim() }); }}>
        <strong className="panel-title">New {name}</strong>

        <fieldset className="composer-group">
          <legend className="label">Which product should it feature?</legend>
          {active.length === 0 ? (
            <p className="hint">No products yet: it will be about the shop in general. Add
              product photos on the Shop page.</p>
          ) : (
            <div className="product-picks" role="radiogroup" aria-label="Product">
              <ProductPick checked={productId === null} onPick={() => setProductId(null)}
                image={next?.image_url ?? null} title="Next in line"
                detail={next ? next.title : "Taking turns"} />
              {active.map((p) => (
                <ProductPick key={p.id} checked={productId === p.id}
                  onPick={() => setProductId(p.id)} image={p.image_url} title={p.title}
                  detail={p.discount_text ?? "No offer"} />
              ))}
            </div>
          )}
        </fieldset>

        <label className="field">
          <span className="label">Anything specific? <span className="optional">Optional</span></span>
          <textarea className="textarea" value={note} maxLength={NOTE_LIMIT} rows={3}
            onChange={(e) => setNote(e.target.value)}
            placeholder="e.g. Mention we're open till midnight on Friday" />
          <span className="composer-meta">
            <span className="hint">Leave empty and we'll pick an angle from the date, weather
              and local news.</span>
            <span className="counter">{note.length}/{NOTE_LIMIT}</span>
          </span>
        </label>
        <div className="chips" role="group" aria-label="Ideas">
          <span className="chips-label">Ideas</span>
          {IDEAS.map((idea) => (
            <button key={idea} type="button" className="chip" onClick={() => setNote(idea)}>
              {idea}
            </button>
          ))}
        </div>

        <div className="actions">
          <button type="submit" className="btn btn-ink" disabled={busy}>
            {busy ? "Queuing…" : `Draft ${name}`}
          </button>
          <button type="button" className="btn btn-quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </dialog>
  );
}

function ProductPick({ checked, onPick, image, title, detail }: {
  checked: boolean; onPick: () => void; image: string | null; title: string; detail: string;
}) {
  return (
    <button type="button" role="radio" aria-checked={checked}
      className={`product-pick${checked ? " chosen" : ""}`} onClick={onPick}>
      <span className="product-pick-img">{image && <img src={image} alt="" />}</span>
      <span className="product-pick-text">
        <span className="product-pick-title">{title}</span>
        <span className="product-pick-detail">{detail}</span>
      </span>
    </button>
  );
}
