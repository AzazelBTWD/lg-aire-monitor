/**
 * Cloudflare Worker — Monitor de Stock 1-minuto para LG LP1419IVSM (LG Perú)
 *
 * - Cron Trigger: * * * * * (cada 1 minuto exacto, 100% gratis)
 * - Consulta GraphQL de LG Perú (Store: pe) + HTML de la PDP (JSON-LD y CTA)
 * - Anti-spam sin base de datos: usa STATE_KV si existe o consulta caché de ntfy (4h)
 * - Secreto requerido en Cloudflare: NTFY_TOPIC
 */

const PRODUCT_NAME = "Aire Acondicionado LG Portátil Inverter 14,000 BTU/h (LP1419IVSM)";
const PDP_URL =
  "https://www.lg.com/pe/aire-acondicionado-residencial/aire-acondicionado-portatil-inverter/lp1419ivsm/";
const BUY_URL = PDP_URL + "buy/";
const GRAPHQL_URL = "https://www.lg.com/api/graphql";

const PRIMARY_SKUS = [
  "LP1419IVSM.SSR0.ESPR.PE",
  "LP1419IVSM.SSR0.ESPR.PE.C",
  "LP1419IVSM",
];

const BUNDLE_SKUS = [
  "LP1419ROCKN.ESPR.ESPR.PE",
  "LP1419ROCK.ESPR.ESPR.PE",
  "LP1419CJ44.ESPR.ESPR.PE",
  "LP1419RNC5.ESPR.ESPR.PE",
  "LP1419S40TR.ESPR.ESPR.PE",
  "LP1419XG2T.ESPR.ESPR.PE",
];

const BASE_HEADERS = {
  "User-Agent":
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
  Accept: "application/json, text/html;q=0.9, */*;q=0.8",
  "Accept-Language": "es-PE,es;q=0.9",
  Referer: PDP_URL,
};

function nowLimaIso() {
  const lima = new Date(Date.now() - 5 * 60 * 60 * 1000);
  return lima.toISOString().replace(/\.\d{3}Z$/, "-05:00");
}

function formatPrice(item) {
  try {
    const mp = item.price_range.minimum_price;
    const finalP = Number(mp.final_price.value);
    const currency = mp.final_price.currency || "PEN";
    const regP = mp.regular_price ? Number(mp.regular_price.value) : null;
    const sym = currency === "PEN" ? "S/" : currency;
    const fmt = (n) =>
      n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (regP && regP > finalP) {
      return `${sym} ${fmt(finalP)} (antes ${sym} ${fmt(regP)})`;
    }
    return `${sym} ${fmt(finalP)}`;
  } catch {
    return null;
  }
}

async function queryGraphqlSkus(skus) {
  const query =
    "query getProductsBySku($skuList: [String]) { " +
    "products(filter: { sku: { in: $skuList } }) { " +
    "items { sku name stock_status " +
    "price_range { minimum_price { " +
    "final_price { value currency } " +
    "regular_price { value currency } " +
    "} } } } }";

  const params = new URLSearchParams({
    query,
    variables: JSON.stringify({ skuList: skus }),
  });

  const resp = await fetch(`${GRAPHQL_URL}?${params.toString()}`, {
    headers: { ...BASE_HEADERS, Store: "pe" },
  });

  if (resp.status === 503 && resp.headers.get("X-Magento-Maintenance") === "true") {
    throw new Error("Mantenimiento temporal de LG Perú (HTTP 503)");
  }
  if (!resp.ok) {
    throw new Error(`GraphQL HTTP ${resp.status}`);
  }
  const data = await resp.json();
  if (data.errors && !data.data) {
    throw new Error(`GraphQL error: ${JSON.stringify(data.errors)}`);
  }
  return data?.data?.products?.items || [];
}

async function queryGraphqlSearch(term = "LP1419") {
  const query =
    "query searchLP($s: String!) { " +
    "products(search: $s, pageSize: 15) { " +
    "items { sku name stock_status " +
    "price_range { minimum_price { " +
    "final_price { value currency } " +
    "regular_price { value currency } " +
    "} } } } }";

  const params = new URLSearchParams({
    query,
    variables: JSON.stringify({ s: term }),
  });

  const resp = await fetch(`${GRAPHQL_URL}?${params.toString()}`, {
    headers: { ...BASE_HEADERS, Store: "pe" },
  });
  if (!resp.ok) return [];
  const data = await resp.json();
  const items = data?.data?.products?.items || [];
  return items.filter(
    (it) =>
      String(it.sku || "").toUpperCase().includes("LP1419") ||
      String(it.name || "").toUpperCase().includes("LP1419")
  );
}

async function checkPdpHtml() {
  const resp = await fetch(PDP_URL, { headers: BASE_HEADERS });
  if (!resp.ok) {
    throw new Error(`PDP HTTP ${resp.status}`);
  }
  const html = await resp.text();
  const result = {
    has_offers: false,
    availability: null,
    price: null,
    currency: null,
    shopping_cta_url: "",
    in_stock: false,
  };

  const ldRegex = /<script[^>]+type="application\/ld\+json"[^>]*>([\s\S]*?)<\/script>/gi;
  let match;
  while ((match = ldRegex.exec(html)) !== null) {
    try {
      const obj = JSON.parse(match[1]);
      if (obj && obj["@type"] === "Product") {
        let offers = obj.offers;
        if (Array.isArray(offers)) offers = offers[0];
        if (offers && typeof offers === "object") {
          result.has_offers = true;
          result.availability = offers.availability || null;
          result.price = offers.price || null;
          result.currency = offers.priceCurrency || null;
          const avail = String(offers.availability || "").toLowerCase();
          if (avail.includes("instock") && !avail.includes("outofstock")) {
            result.in_stock = true;
          }
        }
        break;
      }
    } catch {
      // ignore invalid JSON-LD blocks
    }
  }

  const ctaMatch = html.match(/data-shoppingctaurl="([^"]*)"/i);
  if (ctaMatch) {
    result.shopping_cta_url = ctaMatch[1].trim();
  }

  return result;
}

export async function evaluateAvailability(simulateSku = null) {
  const errors = [];
  const inStockPrimary = [];
  const inStockBundles = [];
  const outOfStockItems = [];

  const targetSkus = simulateSku ? [simulateSku] : [...PRIMARY_SKUS, ...BUNDLE_SKUS];
  const bundleSet = new Set(BUNDLE_SKUS.map((s) => s.toUpperCase()));
  const seen = new Set();

  try {
    const items = await queryGraphqlSkus(targetSkus);
    if (!simulateSku) {
      const extra = await queryGraphqlSearch("LP1419");
      for (const it of extra) {
        if (!items.some((x) => x.sku === it.sku)) items.push(it);
      }
    }

    for (const item of items) {
      const sku = String(item.sku || "").trim();
      if (!sku || seen.has(sku)) continue;
      seen.add(sku);
      const entry = {
        sku,
        name: item.name || PRODUCT_NAME,
        stock_status: item.stock_status,
        price: formatPrice(item),
      };
      if (item.stock_status === "IN_STOCK") {
        if (bundleSet.has(sku.toUpperCase())) inStockBundles.push(entry);
        else inStockPrimary.push(entry);
      } else {
        outOfStockItems.push(entry);
      }
    }
  } catch (err) {
    errors.push(`GraphQL: ${err.message || String(err)}`);
  }

  let pdp = {};
  if (!simulateSku) {
    try {
      pdp = await checkPdpHtml();
    } catch (err) {
      errors.push(`PDP HTML: ${err.message || String(err)}`);
    }
  }

  const pdpInStock = Boolean(pdp.in_stock);
  const pdpOos =
    String(pdp.availability || "").toLowerCase().includes("outofstock") ||
    outOfStockItems.some(
      (it) =>
        it.sku.toUpperCase().startsWith("LP1419IVSM") &&
        it.stock_status === "OUT_OF_STOCK"
    );
  const pdpCtaActive = Boolean(pdp.shopping_cta_url) && !pdpOos;

  const available = Boolean(
    inStockPrimary.length || inStockBundles.length || pdpInStock || pdpCtaActive
  );

  const reasons = [];
  if (inStockPrimary.length) reasons.push("Stock confirmado en tienda LG Perú (GraphQL IN_STOCK)");
  if (inStockBundles.length) reasons.push("Disponible en Combo oficial LG Perú (GraphQL IN_STOCK)");
  if (pdpInStock) reasons.push("Página de producto indica InStock");
  if (pdpCtaActive) reasons.push(`Enlace de compra activo (${pdp.shopping_cta_url})`);

  let bestPrice = null;
  if (inStockPrimary[0]?.price) bestPrice = inStockPrimary[0].price;
  else if (inStockBundles[0]?.price) bestPrice = inStockBundles[0].price;
  else if (pdp.price) {
    const sym = (pdp.currency || "PEN") === "PEN" ? "S/" : pdp.currency;
    bestPrice = `${sym} ${pdp.price}`;
  }

  return {
    checked_at: nowLimaIso(),
    available,
    is_bundle_only: Boolean(inStockBundles.length && !inStockPrimary.length && !pdpInStock),
    best_price: bestPrice,
    reasons,
    in_stock_primary: inStockPrimary,
    in_stock_bundles: inStockBundles,
    out_of_stock_items: outOfStockItems,
    pdp,
    errors,
  };
}

async function alreadyNotifiedRecently(topic, bestPrice, remindHours = 4) {
  try {
    const since = `${Math.max(1, Math.round(remindHours))}h`;
    const url = `https://ntfy.sh/${encodeURIComponent(topic)}/json?poll=1&since=${since}`;
    const resp = await fetch(url);
    if (!resp.ok) return false;
    const text = await resp.text();
    const lines = text.trim().split("\n").filter(Boolean);
    for (let i = lines.length - 1; i >= 0; i--) {
      const msg = JSON.parse(lines[i]);
      if (msg.event !== "message") continue;
      const title = String(msg.title || "");
      const body = String(msg.message || "");
      if (title.includes("DISPONIBLE")) {
        // Si cambió el precio, sí volvemos a avisar de inmediato
        if (bestPrice && !body.includes(bestPrice)) return false;
        return true;
      }
    }
  } catch {
    // Si falla el check de ntfy, preferimos notificar antes que perder el stock
  }
  return false;
}

async function sendNtfy(topic, title, message, priority = 5, tags = ["rotating_light", "snowflake", "shopping_cart"], clickUrl = BUY_URL) {
  const resp = await fetch("https://ntfy.sh/", {
    method: "POST",
    headers: { "Content-Type": "application/json; charset=utf-8" },
    body: JSON.stringify({
      topic: topic.trim(),
      title,
      message,
      priority,
      tags,
      click: clickUrl,
      actions: [
        { action: "view", label: "Comprar ahora", url: BUY_URL, clear: false },
        { action: "view", label: "Ver producto", url: PDP_URL, clear: false },
      ],
    }),
  });
  if (!resp.ok) {
    throw new Error(`ntfy HTTP ${resp.status}: ${await resp.text()}`);
  }
}

function buildAlertPayload(result) {
  const title = result.is_bundle_only
    ? "¡COMBO DISPONIBLE! LG Aire Portátil LP1419IVSM"
    : "¡DISPONIBLE PARA COMPRAR! LG LP1419IVSM";

  const lines = [`Producto: ${PRODUCT_NAME}`];
  if (result.best_price) lines.push(`Precio: ${result.best_price}`);
  for (const item of result.in_stock_primary) {
    lines.push(`• ${item.sku} — ${item.price || "Stock disponible"}`);
  }
  for (const item of result.in_stock_bundles) {
    lines.push(`• Combo ${item.sku} — ${item.price || "Stock disponible"}`);
  }
  if (result.reasons.length) lines.push(`Motivo: ${result.reasons.join(" | ")}`);
  lines.push(`Hora Perú: ${result.checked_at}`);
  lines.push(`Link directo de compra: ${BUY_URL}`);
  return { title, body: lines.join("\n") };
}

async function runMonitor(env, { dryRun = false, simulateSku = null } = {}) {
  const result = await evaluateAvailability(simulateSku);
  const topic = (env.NTFY_TOPIC || "").trim();
  const remindHours = Number(env.REMIND_HOURS || "4");

  let notified = false;
  let notifyReason = "Producto aún no disponible.";

  if (result.available) {
    if (!topic) {
      notifyReason = "DISPONIBLE, pero falta configurar el secreto NTFY_TOPIC.";
    } else if (dryRun) {
      notifyReason = "Dry-run: se enviaría alerta urgente.";
    } else {
      const recent = await alreadyNotifiedRecently(topic, result.best_price, remindHours);
      if (recent) {
        notifyReason = `Ya se envió alerta en las últimas ${remindHours}h con el mismo precio.`;
      } else {
        const { title, body } = buildAlertPayload(result);
        await sendNtfy(topic, title, body, 5);
        notified = true;
        notifyReason = "¡Alerta urgente enviada vía ntfy!";
      }
    }
  }

  return { ...result, notified, notify_reason: notifyReason };
}

export default {
  // Cron Trigger: se ejecuta automáticamente cada 1 minuto exacto (* * * * *)
  async scheduled(event, env, ctx) {
    ctx.waitUntil(
      runMonitor(env).then((res) => {
        console.log(
          JSON.stringify({
            trigger: event.cron,
            available: res.available,
            notified: res.notified,
            reason: res.notify_reason,
            errors: res.errors,
          })
        );
      })
    );
  },

  // Endpoint HTTP útil para revisar el estado o lanzar prueba manual
  async fetch(request, env) {
    const url = new URL(request.url);
    const action = url.searchParams.get("action") || "status";

    if (action === "test") {
      const topic = (env.NTFY_TOPIC || "").trim();
      const key = (url.searchParams.get("key") || "").trim();
      if (!topic) {
        return Response.json({ ok: false, error: "Falta secreto NTFY_TOPIC" }, { status: 500 });
      }
      if (key !== topic) {
        return Response.json({ ok: false, error: "Parámetro ?key= inválido" }, { status: 403 });
      }
      await sendNtfy(
        topic,
        "Prueba exitosa (1 min) — Cloudflare Worker LG LP1419IVSM",
        `¡Alerta de prueba recibida desde Cloudflare Workers!\nVigilando cada 1 minuto exacto: ${PRODUCT_NAME}\nHora Perú: ${nowLimaIso()}`,
        4,
        ["white_check_mark", "zap", "snowflake"],
        PDP_URL
      );
      return Response.json({ ok: true, message: "Notificación de prueba enviada." });
    }

    if (action === "check") {
      const simulateSku = url.searchParams.get("simulate_sku") || null;
      const res = await runMonitor(env, { dryRun: true, simulateSku });
      return Response.json(res);
    }

    return Response.json({
      service: "Monitor 1-minuto LG LP1419IVSM (Cloudflare Workers)",
      cron: "* * * * * (cada 1 minuto)",
      endpoints: {
        check: "?action=check",
        test: "?action=test&key=<NTFY_TOPIC>",
      },
    });
  },
};
