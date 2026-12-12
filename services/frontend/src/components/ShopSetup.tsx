import { type FormEvent, useState } from "react";

import { api, type Asset, type ScheduleFrequency, type Shop, type ShopInput } from "../api";

const FREQUENCIES: { value: ScheduleFrequency; label: string }[] = [
  { value: "DAILY", label: "Daily" },
  { value: "TWICE_WEEKLY", label: "2× a week" },
  { value: "THRICE_WEEKLY", label: "3× a week" },
];

// Fonts the worker bundles (worker/assets/fonts); any other name falls back to a
// pairing chosen by tone. Tones are suggestions: the worker matches keywords.
const BUNDLED_FONTS = [
  "Poppins", "Inter", "Montserrat", "Nunito", "Space Grotesk", "Baloo 2", "Anton",
  "Bebas Neue", "Playfair Display", "DM Serif Display", "Caveat",
];
const TONES = ["friendly", "premium", "playful", "bold", "modern", "traditional"];

const BLANK: ShopInput = {
  name: "",
  category: "",
  city: "",
  brand_primary_color: "#7B3F00",
  brand_secondary_color: "#F5DEB3",
  brand_font: "Poppins",
  tone: "friendly",
  schedule_frequency: "DAILY",
};

function pick(shop: Shop): ShopInput {
  const { name, category, city, brand_primary_color, brand_secondary_color, brand_font, tone,
    schedule_frequency } = shop; // prettier-ignore
  return { name, category, city, brand_primary_color, brand_secondary_color, brand_font, tone,
    schedule_frequency }; // prettier-ignore
}

interface Props {
  shop: Shop | null; // null: create a new shop
  onSaved: (shop: Shop, created: boolean) => void;
  onError: (message: string) => void;
}

export function ShopSetup({ shop, onSaved, onError }: Props) {
  const [form, setForm] = useState<ShopInput>(shop ? pick(shop) : BLANK);
  const [saving, setSaving] = useState(false);
  const set = <K extends keyof ShopInput>(key: K, value: ShopInput[K]) =>
    setForm((f) => ({ ...f, [key]: value }));

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    try {
      const saved = shop ? await api.updateShop(shop.id, form) : await api.createShop(form);
      onSaved(saved, !shop);
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="setup">
      <form className="panel" onSubmit={submit}>
        <h1 className="panel-title">{shop ? "Shop profile" : "Set up your shop"}</h1>

        <div className="section">
          <span className="section-title">The shop</span>
          <label className="field">
            <span className="label">Name</span>
            <input className="input" required maxLength={120} value={form.name}
              onChange={(e) => set("name", e.target.value)} placeholder="Chai Corner" />
          </label>
          <div className="row">
            <label className="field">
              <span className="label">What you sell</span>
              <input className="input" required maxLength={60} value={form.category}
                onChange={(e) => set("category", e.target.value)} placeholder="cafe" />
            </label>
            <label className="field">
              <span className="label">City</span>
              <input className="input" required maxLength={80} value={form.city}
                onChange={(e) => set("city", e.target.value)} placeholder="Bengaluru" />
            </label>
          </div>
        </div>

        <div className="section">
          <span className="section-title">Brand</span>
          <div className="row">
            <ColorField label="Main colour" value={form.brand_primary_color}
              onChange={(v) => set("brand_primary_color", v)} />
            <ColorField label="Accent colour" value={form.brand_secondary_color}
              onChange={(v) => set("brand_secondary_color", v)} />
          </div>
          <div className="row">
            <label className="field">
              <span className="label">Font</span>
              <input className="input" maxLength={60} value={form.brand_font} list="font-options"
                onChange={(e) => set("brand_font", e.target.value)} />
              <datalist id="font-options">
                {BUNDLED_FONTS.map((f) => <option key={f} value={f} />)}
              </datalist>
            </label>
            <label className="field">
              <span className="label">Tone of voice</span>
              <input className="input" maxLength={60} value={form.tone} list="tone-options"
                onChange={(e) => set("tone", e.target.value)} placeholder="friendly, witty" />
              <datalist id="tone-options">
                {TONES.map((t) => <option key={t} value={t} />)}
              </datalist>
            </label>
          </div>
        </div>

        <div className="section">
          <span className="section-title">Schedule</span>
          <div className="field">
            <span className="label">Draft new posts automatically</span>
            <div className="segmented" role="radiogroup" aria-label="Schedule">
              {FREQUENCIES.map((f) => (
                <label key={f.value}>
                  <input type="radio" name="frequency" value={f.value}
                    checked={form.schedule_frequency === f.value}
                    onChange={() => set("schedule_frequency", f.value)} />
                  {f.label}
                </label>
              ))}
            </div>
            <span className="hint">New drafts land in Proofs, waiting for your approval.</span>
          </div>
        </div>

        <div className="form-footer">
          <button className="btn btn-ink" disabled={saving}>
            {saving ? "Saving…" : shop ? "Save changes" : "Create shop"}
          </button>
        </div>
      </form>

      <aside className="panel">
        <div className="section">
          <span className="section-title">Preview</span>
          <div className="brand-preview" style={{
            background: form.brand_primary_color, color: form.brand_secondary_color,
            fontFamily: `"${form.brand_font}", var(--sans)` }}>
            <span>{form.city || "Your city"}</span>
            <strong>{form.name || "Your shop"}</strong>
          </div>
        </div>
        {shop ? (
          <>
            <Logo shop={shop} onError={onError} />
            <Products shop={shop} onError={onError} />
          </>
        ) : (
          <p className="hint">Add a logo and product photos after creating the shop.</p>
        )}
      </aside>
    </div>
  );
}

function ColorField({ label, value, onChange }: {
  label: string; value: string; onChange: (value: string) => void;
}) {
  const [text, setText] = useState(value);
  return (
    <label className="field">
      <span className="label">{label}</span>
      <span className="color-field">
        <input type="color" value={value} aria-label={`${label} picker`}
          onChange={(e) => { onChange(e.target.value.toUpperCase()); setText(e.target.value.toUpperCase()); }} />
        <input className="input" value={text} maxLength={7} pattern="#[0-9A-Fa-f]{6}"
          onChange={(e) => {
            setText(e.target.value);
            if (/^#[0-9A-Fa-f]{6}$/.test(e.target.value)) onChange(e.target.value.toUpperCase());
          }} />
      </span>
    </label>
  );
}

function Logo({ shop, onError }: { shop: Shop; onError: (m: string) => void }) {
  const [url, setUrl] = useState<string | null>(shop.logo_url);
  const [busy, setBusy] = useState(false);
  const [inputKey, setInputKey] = useState(0);

  async function change(file: File | undefined) {
    if (!file) return;
    setBusy(true);
    try {
      setUrl((await api.uploadLogo(shop.id, file)).logo_url);
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(false);
      setInputKey((k) => k + 1);
    }
  }

  async function remove() {
    setBusy(true);
    try {
      await api.deleteLogo(shop.id);
      setUrl(null);
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="section">
      <span className="section-title">Logo</span>
      {url ? (
        <div className="logo-row">
          <img className="logo-preview" src={url} alt={`${shop.name} logo`} />
          <button type="button" className="btn btn-quiet" disabled={busy} onClick={remove}>
            Remove
          </button>
        </div>
      ) : (
        <p className="hint">Shown next to the shop name on posts and Reels. A PNG with a
          transparent background looks best.</p>
      )}
      <input key={inputKey} type="file" accept="image/jpeg,image/png,image/webp"
        aria-label="Upload logo" disabled={busy}
        onChange={(e) => change(e.target.files?.[0])} />
    </div>
  );
}

function Products({ shop, onError }: { shop: Shop; onError: (m: string) => void }) {
  const [products, setProducts] = useState<Asset[]>(shop.products);
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [discount, setDiscount] = useState("");
  const [uploading, setUploading] = useState(false);
  const [inputKey, setInputKey] = useState(0);

  async function upload(event: FormEvent) {
    event.preventDefault();
    if (!file) return;
    setUploading(true);
    try {
      const asset = await api.uploadAsset(shop.id, file, title, discount);
      setProducts((p) => [...p, asset]);
      setFile(null);
      setTitle("");
      setDiscount("");
      setInputKey((k) => k + 1); // reset the file input
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setUploading(false);
    }
  }

  return (
    <div className="section">
      <span className="section-title">Products · {products.length}</span>
      {products.length > 0 ? (
        <div className="shelf">
          {products.map((p) => (
            <figure key={p.id} className="product" style={{ margin: 0 }}>
              {p.image_url && <img src={p.image_url} alt={p.title} loading="lazy" />}
              <figcaption>
                <div className="product-title">{p.title}</div>
                {p.discount_text && <div className="product-offer">{p.discount_text}</div>}
              </figcaption>
            </figure>
          ))}
        </div>
      ) : (
        <p className="hint">Posts feature one product each, taking turns.</p>
      )}
      <form className="dropzone" onSubmit={upload}>
        <input key={inputKey} type="file" accept="image/jpeg,image/png,image/webp" required
          onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        <input className="input" placeholder="Product name" required maxLength={160}
          value={title} onChange={(e) => setTitle(e.target.value)} />
        <input className="input" placeholder="Offer (optional), e.g. 20% off" maxLength={160}
          value={discount} onChange={(e) => setDiscount(e.target.value)} />
        <button className="btn btn-quiet" disabled={!file || uploading}>
          {uploading ? "Uploading…" : "Add product"}
        </button>
      </form>
    </div>
  );
}
