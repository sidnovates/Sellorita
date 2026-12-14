import { useCallback, useEffect, useState } from "react";

import { api, type Shop } from "./api";
import { ProofsView } from "./components/ProofsView";
import { ShopSetup } from "./components/ShopSetup";
import { Toast, useToast } from "./components/Toast";

type View = "proofs" | "shop";

// The selected shop and view live in the URL hash (#/proofs/<shop-id>), so a reload or
// a shared link opens the same place. No router library needed for two views.
function readHash(): { view: View; shopId: string | null } {
  const [, view, shopId] = window.location.hash.split("/");
  return { view: view === "shop" ? "shop" : "proofs", shopId: shopId || null };
}

export function App() {
  const [{ view, shopId }, setLocation] = useState(readHash);
  const [shops, setShops] = useState<Shop[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const toast = useToast();

  const go = useCallback((next: View, id: string | null) => {
    window.location.hash = `/${next}${id ? `/${id}` : ""}`;
  }, []);

  useEffect(() => {
    const onHash = () => setLocation(readHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const refreshShops = useCallback(async () => {
    try {
      setShops(await api.listShops());
      setLoadError(null);
    } catch (e) {
      setLoadError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void refreshShops();
  }, [refreshShops]);

  const shop = shops?.find((s) => s.id === shopId) ?? shops?.[0] ?? null;

  // No shop yet: the only useful thing to do is set one up.
  const effectiveView: View = shops && shops.length === 0 ? "shop" : view;

  return (
    <>
      <header className="masthead">
        <div className="masthead-inner">
          <span className="wordmark">Sellorita</span>
          <nav className="nav" aria-label="Views">
            <button
              aria-current={effectiveView === "proofs" ? "page" : undefined}
              disabled={!shop}
              onClick={() => go("proofs", shop?.id ?? null)}
            >
              Proofs
            </button>
            <button
              aria-current={effectiveView === "shop" ? "page" : undefined}
              onClick={() => go("shop", shop?.id ?? null)}
            >
              Shop
            </button>
          </nav>
          {shops && shops.length > 0 && (
            <label className="shop-switcher">
              Shop
              <select
                className="select select-sm"
                value={shop?.id ?? ""}
                onChange={(e) => go(effectiveView, e.target.value)}
              >
                {shops.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>
              <button className="btn btn-quiet" onClick={() => go("shop", "new")}>
                New shop
              </button>
            </label>
          )}
        </div>
      </header>

      <main className="page">
        {loadError && (
          <div className="empty">
            <strong>Can't reach the API</strong>
            <p>{loadError}. Is the API gateway running on port 8000?</p>
            <button className="btn btn-quiet" onClick={refreshShops}>
              Try again
            </button>
          </div>
        )}
        {!loadError && shops === null && <div className="empty">Loading…</div>}
        {shops !== null && effectiveView === "shop" && (
          <ShopSetup
            key={shopId === "new" || !shop ? "new" : shop.id}
            shop={shopId === "new" ? null : shop}
            onSaved={async (saved, created) => {
              await refreshShops();
              toast.show(created ? `${saved.name} is set up` : "Saved");
              if (created) go("shop", saved.id);
            }}
            onError={toast.show}
            onMediaChange={refreshShops}
          />
        )}
        {shop && effectiveView === "proofs" && (
          <ProofsView key={shop.id} shop={shop} onError={toast.show} onInfo={toast.show} />
        )}
      </main>
      <Toast message={toast.message} />
    </>
  );
}
