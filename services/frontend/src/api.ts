// Typed client for the API gateway. Mirrors libs/common/common/schemas.py.
// Every call uses the relative /api/v1 path (Vite proxy in dev, nginx in the container).

export type CampaignFormat = "REEL" | "STATIC_POST" | "TWEET";
export type CampaignStatus =
  | "QUEUED"
  | "PROCESSING"
  | "PENDING_REVIEW"
  | "APPROVED"
  | "REJECTED"
  | "PUBLISHED"
  | "FAILED";
export type ScheduleFrequency = "DAILY" | "TWICE_WEEKLY" | "THRICE_WEEKLY";

export interface Asset {
  id: string;
  shop_id: string;
  title: string;
  discount_text: string | null;
  minio_image_key: string;
  is_active: boolean;
  last_featured_at: string | null; // rotation: least recently featured goes next
  image_url: string | null;
}

export interface Shop {
  id: string;
  name: string;
  category: string;
  city: string;
  brand_primary_color: string;
  brand_secondary_color: string;
  brand_font: string;
  tone: string;
  font_pairing: string | null; // a BrandPresets font pairing id, or "custom"
  logo_minio_key: string | null;
  logo_url: string | null;
  schedule_frequency: ScheduleFrequency;
  created_at: string;
  products: Asset[];
}

export type ShopInput = Omit<
  Shop, "id" | "created_at" | "products" | "logo_minio_key" | "logo_url"
>;

export interface FontPairing {
  id: string;
  label: string;
  display: string;
  body: string;
  accent: string | null;
  description: string;
}

export interface BrandPalette {
  name: string;
  primary: string;
  secondary: string;
  suits: string[]; // category keywords it is recommended for
}

export interface BrandPresets {
  font_pairings: FontPairing[];
  headline_fonts: string[];
  palettes: BrandPalette[];
  tones: { id: string; description: string }[];
  categories: string[];
}

export interface Campaign {
  id: string;
  shop_id: string;
  format: CampaignFormat;
  status: CampaignStatus;
  trigger: "MANUAL" | "SCHEDULED";
  caption: string | null;
  hashtags: string[];
  minio_output_key: string | null;
  media_url: string | null;
  product_id: string | null; // the featured product
  owner_note: string | null; // what the owner asked for in this draft
  variant_keys: string[]; // every rendered layout; minio_output_key is the chosen one
  variant_urls: string[];
  qa_feedback: string | null;
  retry_count: number;
  error_message: string | null;
  scheduled_for: string | null;
  review_note: string | null;
  reviewed_at: string | null;
  published_at: string | null;
  created_at: string;
  updated_at: string | null;
}

export const IN_FLIGHT: CampaignStatus[] = ["QUEUED", "PROCESSING"];
export const TWEET_LIMIT = 280;

export function tweetLength(caption: string, hashtags: string[]): number {
  return caption.length + (hashtags.length ? 1 + hashtags.join(" ").length : 0);
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api/v1${path}`, {
    ...init,
    headers:
      init.body && !(init.body instanceof FormData)
        ? { "Content-Type": "application/json", ...init.headers }
        : init.headers,
  });
  if (!response.ok) {
    throw new ApiError(response.status, await errorMessage(response));
  }
  if (response.status === 204) return undefined as T; // No Content: nothing to parse
  return (await response.json()) as T;
}

async function errorMessage(response: Response): Promise<string> {
  try {
    const body = await response.json();
    // FastAPI: {"detail": "text"} or {"detail": [{"loc": [...], "msg": "..."}]}
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) {
      return body.detail
        .map((e: { loc: string[]; msg: string }) => `${e.loc.at(-1)}: ${e.msg}`)
        .join("; ");
    }
  } catch {
    /* not JSON */
  }
  return `Request failed (${response.status})`;
}

const json = (body: unknown) => JSON.stringify(body);

export const api = {
  brandPresets: () => request<BrandPresets>("/brand-presets"),
  listShops: () => request<Shop[]>("/shops"),
  getShop: (id: string) => request<Shop>(`/shops/${id}`),
  createShop: (body: ShopInput) => request<Shop>("/shops", { method: "POST", body: json(body) }),
  updateShop: (id: string, body: Partial<ShopInput>) =>
    request<Shop>(`/shops/${id}`, { method: "PATCH", body: json(body) }),
  uploadAsset: (shopId: string, file: File, title: string, discount: string) => {
    const form = new FormData();
    form.append("file", file);
    form.append("title", title);
    if (discount) form.append("discount", discount);
    return request<Asset>(`/shops/${shopId}/assets`, { method: "POST", body: form });
  },
  uploadLogo: (shopId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<Shop>(`/shops/${shopId}/logo`, { method: "PUT", body: form });
  },
  deleteLogo: (shopId: string) => request<void>(`/shops/${shopId}/logo`, { method: "DELETE" }),

  listCampaigns: (shopId: string) => request<Campaign[]>(`/shops/${shopId}/campaigns?limit=100`),
  generate: (shopId: string, format: CampaignFormat,
    opts: { productId?: string | null; note?: string | null } = {}) =>
    request<{ campaign_id: string; status: CampaignStatus }>("/campaigns/generate", {
      method: "POST",
      body: json({ shop_id: shopId, format, product_id: opts.productId ?? null,
        note: opts.note || null }),
    }),
  editCampaign: (id: string, body: { caption?: string; hashtags?: string[] }) =>
    request<Campaign>(`/campaigns/${id}`, { method: "PATCH", body: json(body) }),
  approve: (id: string, note?: string) =>
    request<Campaign>(`/campaigns/${id}/approve`, { method: "POST", body: json({ note }) }),
  reject: (id: string, note?: string) =>
    request<Campaign>(`/campaigns/${id}/reject`, { method: "POST", body: json({ note }) }),
  publish: (id: string) => request<Campaign>(`/campaigns/${id}/publish`, { method: "POST" }),
  selectVariant: (id: string, key: string) =>
    request<Campaign>(`/campaigns/${id}/variant`, { method: "POST", body: json({ key }) }),
};
