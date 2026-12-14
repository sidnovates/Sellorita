import { type FormEvent, useEffect, useState } from "react";

import {
  api, type Asset, type BrandPalette, type BrandPresets, type FontPairing, type ScheduleFrequency,
  type Shop, type ShopInput,
} from "../api";
import { bodyStyle, contrast, headlineStyle, readableOn } from "../brandFonts";

const FREQUENCIES: { value: ScheduleFrequency; label: string }[] = [
  { value: "DAILY", label: "Daily" },
  { value: "TWICE_WEEKLY", label: "2× a week" },
  { value: "THRICE_WEEKLY", label: "3× a week" },
];

const BLANK: ShopInput = {
  name: "",
  category: "",
  city: "",
  brand_primary_color: "#7B3F00",
  brand_secondary_color: "#F5DEB3",
  brand_font: "Poppins",
  tone: "friendly",
  font_pairing: "friendly",
  schedule_frequency: "DAILY",
};

function pick(shop: Shop): ShopInput {
  const { name, category, city, brand_primary_color, brand_secondary_color, brand_font, tone,
    font_pairing, schedule_frequency } = shop; // prettier-ignore
  return { name, category, city, brand_primary_color, brand_secondary_color, brand_font, tone,
    font_pairing, schedule_frequency }; // prettier-ignore
}

/** Palettes recommended for this kind of shop first, then the rest. */
function rankPalettes(palettes: BrandPalette[], category: string) {
  const words = category.toLowerCase();
  const fits = (p: BrandPalette) => !!words && p.suits.some((s) => words.includes(s) || s.includes(words));
  return [...palettes.filter(fits).map((p) => ({ ...p, suggested: true })),
    ...palettes.filter((p) => !fits(p)).map((p) => ({ ...p, suggested: false }))]; // prettier-ignore
}

/** The fonts a post will use, as the worker picks them (fonts.py pick_fonts). */
function resolveFonts(form: ShopInput, presets: BrandPresets | null): FontPairing {
  const preset = presets?.font_pairings.find((p) => p.id === form.font_pairing);
  if (preset) return preset;
  return { id: "custom", label: "Custom", display: form.brand_font || "Poppins", body: "Nunito",
    accent: null, description: "" }; // prettier-ignore
}

interface Props {
  shop: Shop | null; // null: create a new shop
  onSaved: (shop: Shop, created: boolean) => void;
  onError: (message: string) => void;
}

export function ShopSetup({ shop, onSaved, onError }: Props) {
  const [form, setForm] = useState<ShopInput>(shop ? pick(shop) : BLANK);
  const [saving, setSaving] = useState(false);
  const [presets, setPresets] = useState<BrandPresets | null>(null);
  const set = <K extends keyof ShopInput>(key: K, value: ShopInput[K]) =>
    setForm((f) => ({ ...f, [key]: value }));

  useEffect(() => {
    api.brandPresets().then(setPresets).catch(() => setPresets(null)); // the form still works
  }, []);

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

  const fonts = resolveFonts(form, presets);
  const palettes = presets ? rankPalettes(presets.palettes, form.category) : [];
  const closeColours = contrast(form.brand_primary_color, form.brand_secondary_color) < 3;
  const toneHint = presets?.tones.find((t) => form.tone.toLowerCase().includes(t.id));

  return (
    <div className="setup">
      <form className="panel" onSubmit={submit}>
        <h1 className="panel-title">{shop ? "Shop profile" : "Set up your shop"}</h1>

        <div className="section">
          <span className="section-title">The shop</span>
          <label className="field">
            <span className="label">Name</span>
            <input className="input" required maxLength={120} value={form.name}
              onChange={(e) => set("name", e.target.value)} placeholder="e.g. Chai Corner" />
            <span className="hint">Exactly as customers know it: it appears on every post.</span>
          </label>
          <div className="row">
            <label className="field">
              <span className="label">What you sell</span>
              <input className="input" required maxLength={60} value={form.category}
                onChange={(e) => set("category", e.target.value)} placeholder="e.g. cafe" />
            </label>
            <label className="field">
              <span className="label">City</span>
              <input className="input" required maxLength={80} value={form.city}
                onChange={(e) => set("city", e.target.value)} placeholder="e.g. Bengaluru" />
              <span className="hint">For local weather and news in your posts.</span>
            </label>
          </div>
          {presets && (
            <Chips label="Pick one or type your own" options={presets.categories}
              selected={form.category} onPick={(c) => set("category", c)} />
          )}
        </div>

        <div className="section">
          <span className="section-title">Colours</span>
          {palettes.length > 0 && (
            <div className="field">
              <span className="label">Recommended palettes</span>
              <span className="hint">
                {form.category ? `Suggested ones for a ${form.category} come first. ` : ""}
                Tap one, or set your own colours below.
              </span>
              <div className="palettes" role="radiogroup" aria-label="Colour palettes">
                {palettes.map((p) => {
                  const chosen = p.primary === form.brand_primary_color &&
                    p.secondary === form.brand_secondary_color; // prettier-ignore
                  return (
                    <button key={p.name} type="button" role="radio" aria-checked={chosen}
                      className={`palette${chosen ? " chosen" : ""}`}
                      onClick={() => setForm((f) => ({ ...f, brand_primary_color: p.primary,
                        brand_secondary_color: p.secondary }))}>
                      <span className="swatch" style={{ background: p.primary }}>
                        <span style={{ background: p.secondary }} />
                      </span>
                      <span className="palette-name">{p.name}</span>
                      {p.suggested && <span className="palette-tag">Suggested</span>}
                    </button>
                  );
                })}
              </div>
            </div>
          )}
          <div className="row">
            <ColorField label="Main colour" value={form.brand_primary_color}
              onChange={(v) => set("brand_primary_color", v)} />
            <ColorField label="Accent colour" value={form.brand_secondary_color}
              onChange={(v) => set("brand_secondary_color", v)} />
          </div>
          <span className={`hint${closeColours ? " hint-warn" : ""}`}>
            {closeColours
              ? "These two colours are too close: badges and buttons would be hard to read. "
                + "We'll lighten or darken the accent for you, or pick a palette above."
              : "Main colour fills the background; the accent is for offers, buttons and "
                + "highlighted words."}
          </span>
        </div>

        <div className="section">
          <span className="section-title">Fonts</span>
          {presets ? (
            <>
              <span className="hint">Each style pairs a headline font with an easy-to-read
                body font. Pick the one that sounds like your shop.
                {form.font_pairing ? "" : " (None picked yet: fonts follow your tone of voice.)"}
              </span>
              <div className="pairings" role="radiogroup" aria-label="Font style">
                {[...presets.font_pairings, null].map((p) => {
                  const id = p?.id ?? "custom";
                  const chosen = (form.font_pairing ?? "") === id;
                  const display = p?.display ?? form.brand_font;
                  return (
                    <button key={id} type="button" role="radio" aria-checked={chosen}
                      aria-label={`${p?.label ?? "Choose my own"} font style`}
                      className={`pairing${chosen ? " chosen" : ""}`}
                      onClick={() => setForm((f) => ({ ...f, font_pairing: id,
                        brand_font: p?.display ?? f.brand_font }))}>
                      <span className="pairing-sample" style={headlineStyle(display)}>
                        Fresh today
                      </span>
                      <span className="pairing-body" style={bodyStyle(p?.body ?? "Nunito")}>
                        Hot chai and samosas, all evening.
                      </span>
                      <span className="pairing-label">{p?.label ?? "Choose my own"}</span>
                      <span className="pairing-desc">
                        {p?.description ?? "Pick the headline font yourself."}
                      </span>
                    </button>
                  );
                })}
              </div>
              {form.font_pairing === "custom" && (
                <div className="field">
                  <span className="label">Headline font</span>
                  <div className="font-list" role="radiogroup" aria-label="Headline font">
                    {presets.headline_fonts.map((f) => (
                      <button key={f} type="button" role="radio" aria-checked={form.brand_font === f}
                        className={`font-option${form.brand_font === f ? " chosen" : ""}`}
                        style={headlineStyle(f)} onClick={() => set("brand_font", f)}>
                        {f}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </>
          ) : (
            <label className="field">
              <span className="label">Headline font</span>
              <input className="input" maxLength={60} value={form.brand_font}
                onChange={(e) => set("brand_font", e.target.value)} placeholder="e.g. Poppins" />
            </label>
          )}
        </div>

        <div className="section">
          <span className="section-title">Voice</span>
          <label className="field">
            <span className="label">Tone of voice</span>
            <input className="input" maxLength={60} value={form.tone}
              onChange={(e) => set("tone", e.target.value)} placeholder="e.g. friendly, witty" />
            <span className="hint">
              {toneHint ? `${toneHint.description}. ` : ""}How your captions should sound, in a
              few words.
            </span>
          </label>
          {presets && (
            <Chips label="Quick picks" options={presets.tones.map((t) => t.id)}
              selected={form.tone} onPick={(t) => set("tone", t)} />
          )}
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
          <PostPreview form={form} fonts={fonts} />
          <span className="hint">A rough sketch of a post in your colours and fonts. Real
            posts use your product photos and vary the layout.</span>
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

function Chips({ label, options, selected, onPick }: {
  label: string; options: string[]; selected: string; onPick: (value: string) => void;
}) {
  return (
    <div className="chips" aria-label={label}>
      <span className="chips-label">{label}:</span>
      {options.map((o) => (
        <button key={o} type="button" aria-pressed={selected.toLowerCase() === o}
          className={`chip${selected.toLowerCase() === o ? " chosen" : ""}`}
          onClick={() => onPick(o)}>
          {o}
        </button>
      ))}
    </div>
  );
}

function PostPreview({ form, fonts }: { form: ShopInput; fonts: FontPairing }) {
  const bg = form.brand_primary_color;
  const accent = contrast(form.brand_secondary_color, bg) >= 3
    ? form.brand_secondary_color : readableOn(bg); // what palette.py does, roughly
  const ink = readableOn(bg);
  return (
    <div className="post-preview" style={{ background: bg, color: ink }}>
      <span className="post-preview-shop" style={bodyStyle(fonts.body)}>
        {form.name || "Your shop"}
      </span>
      <strong style={headlineStyle(fonts.display)}>
        Fresh <span style={{ color: accent }}>{form.category || "treats"}</span> today
      </strong>
      <span style={bodyStyle(fonts.body)}>{form.city ? `Come by in ${form.city}.` : "Come by."}</span>
      <span className="post-preview-cta"
        style={{ ...bodyStyle(fonts.body), background: accent, color: readableOn(accent) }}>
        Visit today
      </span>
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
