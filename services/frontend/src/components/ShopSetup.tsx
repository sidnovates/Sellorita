import { type FormEvent, type ReactNode, useEffect, useState } from "react";

import {
  api, type Asset, type BrandPalette, type BrandPresets, type FontPairing, type ScheduleFrequency,
  type Shop, type ShopInput,
} from "../api";
import { bodyStyle, contrast, headlineStyle, readableOn } from "../brandFonts";

/* The Shop page is a brand kit, laid out like a proofing desk: numbered steps on the
   left, and on the right a proof of a post that follows every choice, pinned in view
   while the owner scrolls. The owner never needs a font name or a hex code: every
   choice is a card, a swatch or a chip, and the proof shows what it means. */

const FORM_ID = "shop-form";

const FREQUENCIES: { value: ScheduleFrequency; label: string; hint: string }[] = [
  { value: "DAILY", label: "Every day", hint: "7 drafts a week" },
  { value: "THRICE_WEEKLY", label: "3× a week", hint: "Mon, Wed, Fri" },
  { value: "TWICE_WEEKLY", label: "2× a week", hint: "Tue, Fri" },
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
  const words = category.trim().toLowerCase();
  const fits = (p: BrandPalette) =>
    !!words && p.suits.some((s) => words.includes(s) || s.includes(words));
  return [...palettes.filter(fits).map((p) => ({ ...p, suggested: true })),
    ...palettes.filter((p) => !fits(p)).map((p) => ({ ...p, suggested: false }))]; // prettier-ignore
}

/** The fonts a post will use, as the worker picks them (fonts.py pick_fonts). */
function resolveFonts(form: ShopInput, presets: BrandPresets | null): FontPairing {
  const preset = presets?.font_pairings.find((p) => p.id === form.font_pairing);
  if (preset) return preset;
  return { id: "custom", label: "Your own", display: form.brand_font || "Poppins",
    body: "Nunito", accent: null, description: "" }; // prettier-ignore
}

interface Props {
  shop: Shop | null; // null: create a new shop
  onSaved: (shop: Shop, created: boolean) => void;
  onError: (message: string) => void;
  onMediaChange: () => void; // a logo/photo upload saved straight away: refresh the app's copy
}

export function ShopSetup({ shop, onSaved, onError, onMediaChange }: Props) {
  const [saved, setSaved] = useState<ShopInput>(shop ? pick(shop) : BLANK);
  const [form, setForm] = useState<ShopInput>(saved);
  const [saving, setSaving] = useState(false);
  const [presets, setPresets] = useState<BrandPresets | null>(null);
  const [logoUrl, setLogoUrl] = useState<string | null>(shop?.logo_url ?? null);
  const [products, setProducts] = useState<Asset[]>(shop?.products ?? []);
  const set = <K extends keyof ShopInput>(key: K, value: ShopInput[K]) =>
    setForm((f) => ({ ...f, [key]: value }));

  useEffect(() => {
    api.brandPresets().then(setPresets).catch(() => setPresets(null)); // the form still works
  }, []);

  // Always show the server's current logo and photos (with fresh presigned URLs, which
  // expire after an hour), not whatever copy of the shop the app loaded earlier.
  const shopId = shop?.id;
  useEffect(() => {
    if (!shopId) return;
    api.getShop(shopId).then((fresh) => {
      setLogoUrl(fresh.logo_url);
      setProducts(fresh.products);
    }).catch(() => undefined); // keep what we have
  }, [shopId]);

  const dirty = JSON.stringify(form) !== JSON.stringify(saved);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    try {
      const result = shop ? await api.updateShop(shop.id, form) : await api.createShop(form);
      setSaved(form);
      onSaved(result, !shop);
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const fonts = resolveFonts(form, presets);
  const palettes = presets ? rankPalettes(presets.palettes, form.category) : [];
  const palette = palettes.find((p) => p.primary === form.brand_primary_color &&
    p.secondary === form.brand_secondary_color); // prettier-ignore
  const closeColours = contrast(form.brand_primary_color, form.brand_secondary_color) < 3;
  const toneHint = presets?.tones.find((t) => form.tone.toLowerCase().includes(t.id));
  const presetTone = presets?.tones.some((t) => t.id === form.tone.toLowerCase());

  return (
    <div className="kit">
      <div className="kit-steps">
        <header className="kit-head">
          <h1 className="kit-title">{shop ? "Your brand kit" : "Set up your shop"}</h1>
          <p className="kit-lead">
            Six quick steps. Every post, Reel and tweet is made from these choices, and the
            proof alongside shows how they look as you go.
          </p>
        </header>

        <form id={FORM_ID} className="kit-form" onSubmit={submit}>
          <Step n={1} id="step-shop" title="Your shop" lead="The basics customers know you by.">
            <label className="field">
              <span className="label">Shop name</span>
              <input className="input" required maxLength={120} value={form.name}
                onChange={(e) => set("name", e.target.value)} placeholder="e.g. Chai Corner" />
              <span className="hint">Exactly as on your signboard: it appears on every post.</span>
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
              </label>
            </div>
            {presets && (
              <Chips label="Popular" options={presets.categories} selected={form.category}
                onPick={(c) => set("category", c)} />
            )}
            <span className="hint">Your city lets posts mention local weather and news.</span>
          </Step>

          <Step n={2} id="step-colours" title="Colours"
            lead="Tap a palette. The ones that suit your shop come first."
            readout={palette ? palette.name : "Your own colours"}>
            {palettes.length > 0 && (
              <div className="palettes" role="radiogroup" aria-label="Colour palettes">
                {palettes.map((p) => {
                  const chosen = palette?.name === p.name;
                  return (
                    <button key={p.name} type="button" role="radio" aria-checked={chosen}
                      className={`palette${chosen ? " chosen" : ""}`}
                      onClick={() => setForm((f) => ({ ...f, brand_primary_color: p.primary,
                        brand_secondary_color: p.secondary }))}>
                      <span className="swatch" style={{ background: p.primary }}>
                        <span style={{ background: p.secondary }} />
                      </span>
                      <span className="palette-name">{p.name}</span>
                      {p.suggested && <span className="palette-tag">For you</span>}
                    </button>
                  );
                })}
              </div>
            )}
            <details className="disclosure" open={!palette && !!shop}>
              <summary>Use my own colours</summary>
              <div className="row">
                <ColorField label="Main colour (background)" value={form.brand_primary_color}
                  onChange={(v) => set("brand_primary_color", v)} />
                <ColorField label="Accent (offers and buttons)" value={form.brand_secondary_color}
                  onChange={(v) => set("brand_secondary_color", v)} />
              </div>
            </details>
            {closeColours && (
              <p className="notice" role="status">
                These two colours are too close to read against each other. We'll adjust the
                accent for you, or pick one of the palettes above.
              </p>
            )}
          </Step>

          <Step n={3} id="step-fonts" title="Font style"
            lead="Each style pairs a headline font with an easy-to-read text font."
            readout={presets ? <FontReadout fonts={fonts} /> : undefined}>
            {presets ? (
              <>
                <div className="styles" role="radiogroup" aria-label="Font style">
                  {presets.font_pairings.map((p) => {
                    const chosen = form.font_pairing === p.id;
                    return (
                      <button key={p.id} type="button" role="radio" aria-checked={chosen}
                        aria-label={`${p.label} font style`}
                        className={`style-card${chosen ? " chosen" : ""}`}
                        onClick={() => setForm((f) => ({ ...f, font_pairing: p.id,
                          brand_font: p.display }))}>
                        <span className="style-sample" style={headlineStyle(p.display)}>
                          Fresh today
                        </span>
                        <span className="style-body" style={bodyStyle(p.body)}>
                          Hot chai and samosas, all evening.
                        </span>
                        <span className="style-name">{p.label}</span>
                        <span className="style-desc">{p.description}</span>
                      </button>
                    );
                  })}
                </div>
                <details className="disclosure" open={form.font_pairing === "custom"}>
                  <summary>Pick the headline font myself</summary>
                  <div className="font-list" role="radiogroup" aria-label="Headline font">
                    {presets.headline_fonts.map((f) => {
                      const chosen = form.font_pairing === "custom" && form.brand_font === f;
                      return (
                        <button key={f} type="button" role="radio" aria-checked={chosen}
                          className={`font-option${chosen ? " chosen" : ""}`}
                          style={headlineStyle(f)}
                          onClick={() => setForm((x) => ({ ...x, font_pairing: "custom",
                            brand_font: f }))}>
                          {f}
                        </button>
                      );
                    })}
                  </div>
                  <span className="hint">Picking one here replaces the style above; the text
                    font then follows your tone of voice.</span>
                </details>
              </>
            ) : (
              <label className="field">
                <span className="label">Headline font</span>
                <input className="input" maxLength={60} value={form.brand_font}
                  onChange={(e) => set("brand_font", e.target.value)} placeholder="e.g. Poppins" />
              </label>
            )}
          </Step>

          <Step n={4} id="step-voice" title="Tone of voice" lead="How your captions should sound."
            readout={form.tone ? <span className="cap">{form.tone}</span> : undefined}>
            {presets && (
              <div className="tones" role="radiogroup" aria-label="Tone">
                {presets.tones.map((t) => {
                  const chosen = form.tone.toLowerCase() === t.id;
                  return (
                    <button key={t.id} type="button" role="radio" aria-checked={chosen}
                      className={`tone${chosen ? " chosen" : ""}`} onClick={() => set("tone", t.id)}>
                      <span className="tone-name">{t.id}</span>
                      <span className="tone-desc">{t.description}</span>
                    </button>
                  );
                })}
              </div>
            )}
            <label className="field">
              <span className="label">Or describe it in your own words</span>
              <input className="input" maxLength={60} value={form.tone}
                onChange={(e) => set("tone", e.target.value)} placeholder="e.g. friendly, witty" />
              {toneHint && !presetTone && (
                <span className="hint">Reads as: {toneHint.description.toLowerCase()}.</span>
              )}
            </label>
          </Step>

          <Step n={5} id="step-schedule" title="Schedule"
            lead="How often we draft new posts for you. Nothing goes out without your approval.">
            <div className="cadence" role="radiogroup" aria-label="Schedule">
              {FREQUENCIES.map((f) => (
                <label key={f.value} className="cadence-option">
                  <input type="radio" name="frequency" value={f.value}
                    checked={form.schedule_frequency === f.value}
                    onChange={() => set("schedule_frequency", f.value)} />
                  <span className="cadence-label">{f.label}</span>
                  <span className="cadence-hint">{f.hint}</span>
                </label>
              ))}
            </div>
          </Step>
        </form>

        <Step n={6} id="step-media" title="Logo and products"
          lead="Your logo sits next to your name; each post features one product, taking turns.">
          {shop ? (
            <>
              <LogoField shop={shop} url={logoUrl} onError={onError}
                onChange={(url) => { setLogoUrl(url); onMediaChange(); }} />
              <Products shop={shop} products={products} onError={onError}
                onAdded={(asset) => { setProducts((p) => [...p, asset]); onMediaChange(); }} />
            </>
          ) : (
            <p className="locked">Create your shop first (button below), then add your logo
              and product photos here.</p>
          )}
        </Step>

        <div className="savebar">
          <span className={`savebar-status${dirty ? " dirty" : ""}`}>
            {saving ? "Saving…" : dirty ? "Unsaved changes"
              : shop ? "All changes saved" : "Fill in the steps, then create your shop"}
          </span>
          <button className="btn btn-ink" form={FORM_ID} disabled={saving || (!!shop && !dirty)}>
            {shop ? "Save changes" : "Create shop"}
          </button>
        </div>
      </div>

      <aside className="kit-proof" aria-label="Live preview">
        <span className="proof-label">Live proof</span>
        <PostPreview form={form} fonts={fonts} logoUrl={logoUrl} />
        <dl className="kit-summary">
          <div>
            <dt>Colours</dt>
            <dd>
              <span className="mini-swatch" style={{ background: form.brand_primary_color }} />
              <span className="mini-swatch" style={{ background: form.brand_secondary_color }} />
              {palette?.name ?? "Your own"}
            </dd>
          </div>
          <div>
            <dt>Fonts</dt>
            <dd><FontReadout fonts={fonts} /></dd>
          </div>
          <div>
            <dt>Tone</dt>
            <dd className="cap">{form.tone || "Not set"}</dd>
          </div>
        </dl>
        <p className="hint">A sketch: real posts use your product photos and vary the layout.</p>
      </aside>
    </div>
  );
}

function Step({ n, id, title, lead, readout, children }: {
  n: number; id: string; title: string; lead: string; readout?: ReactNode; children: ReactNode;
}) {
  return (
    <section className="step" id={id} aria-labelledby={`${id}-title`}>
      <header className="step-head">
        <span className="step-n" aria-hidden>{n}</span>
        <div className="step-titles">
          <h2 className="step-title" id={`${id}-title`}>{title}</h2>
          <p className="step-lead">{lead}</p>
        </div>
        {readout && <span className="step-readout">{readout}</span>}
      </header>
      <div className="step-body">{children}</div>
    </section>
  );
}

function FontReadout({ fonts }: { fonts: FontPairing }) {
  return (
    <span className="font-readout">
      <span style={headlineStyle(fonts.display)}>{fonts.display}</span>
      <span className="plus">+</span>
      <span style={bodyStyle(fonts.body)}>{fonts.body}</span>
    </span>
  );
}

function Chips({ label, options, selected, onPick }: {
  label: string; options: string[]; selected: string; onPick: (value: string) => void;
}) {
  return (
    <div className="chips" role="group" aria-label={label}>
      <span className="chips-label">{label}</span>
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

function PostPreview({ form, fonts, logoUrl }: {
  form: ShopInput; fonts: FontPairing; logoUrl: string | null;
}) {
  const bg = form.brand_primary_color;
  const accent = contrast(form.brand_secondary_color, bg) >= 3
    ? form.brand_secondary_color : readableOn(bg); // what palette.py does, roughly
  const ink = readableOn(bg);
  return (
    <div className="post-preview" style={{ background: bg, color: ink }}>
      <span className="post-preview-shop" style={bodyStyle(fonts.body)}>
        {logoUrl && <img src={logoUrl} alt="" />}
        {form.name || "Your shop"}
      </span>
      <strong style={headlineStyle(fonts.display)}>
        Fresh <span style={{ color: accent }}>{form.category || "treats"}</span> today
      </strong>
      <span className="post-preview-sub" style={bodyStyle(fonts.body)}>
        {form.city ? `Made fresh every morning in ${form.city}.` : "Made fresh every morning."}
      </span>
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
  useEffect(() => setText(value), [value]); // a palette tap updates the hex box too
  return (
    <label className="field">
      <span className="label">{label}</span>
      <span className="color-field">
        <input type="color" value={value} aria-label={`${label} picker`}
          onChange={(e) => onChange(e.target.value.toUpperCase())} />
        <input className="input" value={text} maxLength={7} pattern="#[0-9A-Fa-f]{6}"
          onChange={(e) => {
            setText(e.target.value);
            if (/^#[0-9A-Fa-f]{6}$/.test(e.target.value)) onChange(e.target.value.toUpperCase());
          }} />
      </span>
    </label>
  );
}

function LogoField({ shop, url, onChange, onError }: {
  shop: Shop; url: string | null; onChange: (url: string | null) => void;
  onError: (m: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [inputKey, setInputKey] = useState(0);

  async function upload(file: File | undefined) {
    if (!file) return;
    setBusy(true);
    try {
      onChange((await api.uploadLogo(shop.id, file)).logo_url);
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
      onChange(null);
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="media-row">
      <div className="logo-well">
        {url ? <img src={url} alt={`${shop.name} logo`} /> : <span>No logo</span>}
      </div>
      <div className="media-actions">
        <span className="label">Logo</span>
        <span className="hint">A PNG with a transparent background looks best. Uploads save
          straight away.</span>
        <div className="media-buttons">
          <label className={`btn btn-quiet file-btn${busy ? " busy" : ""}`}>
            {busy ? "Uploading…" : url ? "Replace logo" : "Upload logo"}
            <input key={inputKey} type="file" accept="image/jpeg,image/png,image/webp"
              disabled={busy} onChange={(e) => upload(e.target.files?.[0])} />
          </label>
          {url && (
            <button type="button" className="btn btn-quiet" disabled={busy} onClick={remove}>
              Remove
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function Products({ shop, products, onAdded, onError }: {
  shop: Shop; products: Asset[]; onAdded: (asset: Asset) => void; onError: (m: string) => void;
}) {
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
      onAdded(asset);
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
    <div className="products">
      <span className="label">Products · {products.length}</span>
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
        <p className="hint">No products yet. Add your best seller first.</p>
      )}
      <form className="dropzone" onSubmit={upload}>
        <span className="dropzone-title">Add a product</span>
        <input key={inputKey} type="file" accept="image/jpeg,image/png,image/webp" required
          aria-label="Product photo" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        <div className="row">
          <input className="input" placeholder="Name, e.g. Masala chai" required maxLength={160}
            aria-label="Product name" value={title} onChange={(e) => setTitle(e.target.value)} />
          <input className="input" placeholder="Offer, e.g. 20% off (optional)" maxLength={160}
            aria-label="Offer" value={discount} onChange={(e) => setDiscount(e.target.value)} />
        </div>
        <button className="btn btn-quiet" disabled={!file || uploading}>
          {uploading ? "Uploading…" : "Add product"}
        </button>
      </form>
    </div>
  );
}
