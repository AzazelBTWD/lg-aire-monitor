#!/usr/bin/env python3
"""Monitor de stock para LG Aire Acondicionado Portátil Inverter LP1419IVSM (LG Perú).

Combina dos fuentes oficiales de LG Perú para evitar falsos positivos:
1. API GraphQL de la tienda OBS de LG Perú (/api/graphql, Store: pe).
2. Página del producto (JSON-LD Product.offers y data-shoppingctaurl).

Envía una notificación push instantánea al celular vía ntfy.sh cuando el producto
esté disponible para comprar.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

PRODUCT_NAME = "Aire Acondicionado LG Portátil Inverter 14,000 BTU/h (LP1419IVSM)"
PDP_URL = (
    "https://www.lg.com/pe/aire-acondicionado-residencial/"
    "aire-acondicionado-portatil-inverter/lp1419ivsm/"
)
BUY_URL = PDP_URL + "buy/"
GRAPHQL_URL = "https://www.lg.com/api/graphql"

# SKUs exactos del producto principal (con y sin sufijo .C usado en AEM/OBS)
PRIMARY_SKUS = [
    "LP1419IVSM.SSR0.ESPR.PE",
    "LP1419IVSM.SSR0.ESPR.PE.C",
    "LP1419IVSM",
]

# Combos oficiales de LP1419IVSM referenciados en /buy/
BUNDLE_SKUS = [
    "LP1419ROCKN.ESPR.ESPR.PE",
    "LP1419ROCK.ESPR.ESPR.PE",
    "LP1419CJ44.ESPR.ESPR.PE",
    "LP1419RNC5.ESPR.ESPR.PE",
    "LP1419S40TR.ESPR.ESPR.PE",
    "LP1419XG2T.ESPR.ESPR.PE",
]

BASE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
    "Accept-Language": "es-PE,es;q=0.9",
    "Referer": PDP_URL,
}

LIMA_TZ = dt.timezone(dt.timedelta(hours=-5))
REMIND_HOURS = float(os.environ.get("REMIND_HOURS", "4"))
DEFAULT_STATE_FILE = Path(os.environ.get("STATE_FILE", "state.json"))


def now_lima() -> dt.datetime:
    return dt.datetime.now(LIMA_TZ)


def http_get(
    url: str,
    extra_headers: dict[str, str] | None = None,
    timeout: int = 25,
    retries: int = 2,
) -> str:
    headers = dict(BASE_HEADERS)
    if extra_headers:
        headers.update(extra_headers)

    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code == 503 and str(exc.headers.get("X-Magento-Maintenance", "")).lower() == "true":
                raise RuntimeError("Mantenimiento temporal de LG Perú (HTTP 503 X-Magento-Maintenance)") from exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    assert last_err is not None
    raise last_err


def query_graphql_skus(skus: list[str]) -> list[dict[str, Any]]:
    query = (
        "query getProductsBySku($skuList: [String]) { "
        "products(filter: { sku: { in: $skuList } }) { "
        "items { sku name stock_status "
        "price_range { minimum_price { "
        "final_price { value currency } "
        "regular_price { value currency } "
        "} } } } }"
    )
    params = urllib.parse.urlencode(
        {"query": query, "variables": json.dumps({"skuList": skus})}
    )
    raw = http_get(f"{GRAPHQL_URL}?{params}", extra_headers={"Store": "pe"})
    data = json.loads(raw)
    if "errors" in data and not data.get("data"):
        raise RuntimeError(f"GraphQL error: {data['errors']}")
    return data.get("data", {}).get("products", {}).get("items", []) or []


def query_graphql_search(term: str = "LP1419") -> list[dict[str, Any]]:
    query = (
        "query searchLP($s: String!) { "
        "products(search: $s, pageSize: 15) { "
        "items { sku name stock_status "
        "price_range { minimum_price { "
        "final_price { value currency } "
        "regular_price { value currency } "
        "} } } } }"
    )
    params = urllib.parse.urlencode(
        {"query": query, "variables": json.dumps({"s": term})}
    )
    raw = http_get(f"{GRAPHQL_URL}?{params}", extra_headers={"Store": "pe"})
    data = json.loads(raw)
    items = data.get("data", {}).get("products", {}).get("items", []) or []
    # Filtro estricto para no capturar productos no relacionados
    return [
        it
        for it in items
        if "LP1419" in (it.get("sku") or "").upper()
        or "LP1419" in (it.get("name") or "").upper()
    ]


def format_price(item: dict[str, Any]) -> str | None:
    try:
        mp = item["price_range"]["minimum_price"]
        final_p = mp["final_price"]["value"]
        currency = mp["final_price"].get("currency") or "PEN"
        reg_p = mp.get("regular_price", {}).get("value")
        symbol = "S/" if currency == "PEN" else currency
        if reg_p and float(reg_p) > float(final_p):
            return f"{symbol} {final_p:,.2f} (antes {symbol} {reg_p:,.2f})"
        return f"{symbol} {final_p:,.2f}"
    except Exception:
        return None


def check_pdp_html(url: str = PDP_URL) -> dict[str, Any]:
    html = http_get(url)
    result: dict[str, Any] = {
        "has_offers": False,
        "availability": None,
        "price": None,
        "currency": None,
        "shopping_cta_url": "",
        "in_stock": False,
    }

    # 1. Revisar JSON-LD @type=Product
    for match in re.finditer(
        r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>',
        html,
        re.S | re.I,
    ):
        try:
            obj = json.loads(match.group(1))
        except Exception:
            continue
        if isinstance(obj, dict) and obj.get("@type") == "Product":
            offers = obj.get("offers")
            if isinstance(offers, list) and offers:
                offers = offers[0]
            if isinstance(offers, dict):
                result["has_offers"] = True
                result["availability"] = offers.get("availability")
                result["price"] = offers.get("price")
                result["currency"] = offers.get("priceCurrency")
                avail = str(offers.get("availability") or "").lower()
                if "instock" in avail and "outofstock" not in avail:
                    result["in_stock"] = True
            break

    # 2. Revisar data-shoppingctaurl (actualmente vacío "")
    cta_match = re.search(r'data-shoppingctaurl="([^"]*)"', html, re.I)
    if cta_match:
        result["shopping_cta_url"] = cta_match.group(1).strip()

    return result


def evaluate_availability(
    check_bundles: bool = True,
    simulate_sku: str | None = None,
) -> dict[str, Any]:
    """Ejecuta todas las comprobaciones y devuelve un resumen estructurado."""
    errors: list[str] = []
    in_stock_primary: list[dict[str, Any]] = []
    in_stock_bundles: list[dict[str, Any]] = []
    out_of_stock_items: list[dict[str, Any]] = []

    target_skus = [simulate_sku] if simulate_sku else list(PRIMARY_SKUS)
    if check_bundles and not simulate_sku:
        target_skus.extend(BUNDLE_SKUS)

    # Fuente 1: GraphQL de LG Perú (stock en tiempo real)
    seen_skus: set[str] = set()
    try:
        items = query_graphql_skus(target_skus)
        if not simulate_sku:
            for extra in query_graphql_search("LP1419"):
                if extra.get("sku") not in {i.get("sku") for i in items}:
                    items.append(extra)

        bundle_set = {s.upper() for s in BUNDLE_SKUS}
        for item in items:
            sku = (item.get("sku") or "").strip()
            if not sku or sku in seen_skus:
                continue
            seen_skus.add(sku)
            entry = {
                "sku": sku,
                "name": item.get("name") or PRODUCT_NAME,
                "stock_status": item.get("stock_status"),
                "price": format_price(item),
            }
            if item.get("stock_status") == "IN_STOCK":
                if sku.upper() in bundle_set:
                    in_stock_bundles.append(entry)
                else:
                    in_stock_primary.append(entry)
            else:
                out_of_stock_items.append(entry)
    except Exception as exc:
        errors.append(f"GraphQL: {exc}")

    # Fuente 2: HTML de la PDP (solo cuando no se simula otro SKU)
    pdp_info: dict[str, Any] = {}
    if not simulate_sku:
        try:
            pdp_info = check_pdp_html(PDP_URL)
        except Exception as exc:
            errors.append(f"PDP HTML: {exc}")

    pdp_in_stock = bool(pdp_info.get("in_stock"))
    pdp_cta_active = bool(pdp_info.get("shopping_cta_url")) and not (
        "outofstock" in str(pdp_info.get("availability") or "").lower()
        or any(
            it["sku"].upper().startswith("LP1419IVSM")
            and it.get("stock_status") == "OUT_OF_STOCK"
            for it in out_of_stock_items
        )
    )

    available = bool(
        in_stock_primary or in_stock_bundles or pdp_in_stock or pdp_cta_active
    )

    # Construir descripción clara del motivo de alerta
    reasons: list[str] = []
    if in_stock_primary:
        reasons.append("Stock confirmado en tienda LG Perú (GraphQL IN_STOCK)")
    if in_stock_bundles:
        reasons.append("Disponible en Combo oficial LG Perú (GraphQL IN_STOCK)")
    if pdp_in_stock:
        reasons.append("Página de producto indica InStock")
    if pdp_cta_active:
        reasons.append(
            f"Apareció enlace de compra en la página ({pdp_info['shopping_cta_url']})"
        )

    best_price: str | None = None
    if in_stock_primary and in_stock_primary[0].get("price"):
        best_price = in_stock_primary[0]["price"]
    elif in_stock_bundles and in_stock_bundles[0].get("price"):
        best_price = in_stock_bundles[0]["price"]
    elif pdp_info.get("price"):
        curr = pdp_info.get("currency") or "PEN"
        sym = "S/" if curr == "PEN" else curr
        best_price = f"{sym} {pdp_info['price']}"

    return {
        "checked_at": now_lima().isoformat(timespec="seconds"),
        "available": available,
        "is_bundle_only": bool(in_stock_bundles and not in_stock_primary and not pdp_in_stock),
        "best_price": best_price,
        "reasons": reasons,
        "in_stock_primary": in_stock_primary,
        "in_stock_bundles": in_stock_bundles,
        "out_of_stock_items": out_of_stock_items,
        "pdp": pdp_info,
        "errors": errors,
    }


def send_ntfy(
    topic: str,
    title: str,
    message: str,
    priority: int = 5,
    tags: list[str] | None = None,
    click_url: str = BUY_URL,
    server: str = "https://ntfy.sh",
) -> None:
    topic_clean = topic.strip().strip("/")
    if not topic_clean:
        raise ValueError("NTFY_TOPIC está vacío.")

    endpoint = server.rstrip("/") + "/"
    payload = {
        "topic": topic_clean,
        "title": title,
        "message": message,
        "priority": priority,
        "tags": tags or ["rotating_light", "snowflake", "shopping_cart"],
        "click": click_url,
        "actions": [
            {"action": "view", "label": "Comprar ahora", "url": BUY_URL, "clear": False},
            {"action": "view", "label": "Ver producto", "url": PDP_URL, "clear": False},
        ],
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"ntfy devolvió HTTP {resp.status}")


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def should_notify(result: dict[str, Any], prev_state: dict[str, Any]) -> tuple[bool, str]:
    if not result["available"]:
        return False, "Producto aún no disponible."

    was_available = bool(prev_state.get("available"))
    if not was_available:
        return True, "Transición de no disponible -> DISPONIBLE."

    prev_price = prev_state.get("best_price")
    if result.get("best_price") and result["best_price"] != prev_price:
        return True, f"Cambio de precio detectado ({prev_price} -> {result['best_price']})."

    last_notified_raw = prev_state.get("last_notified_at")
    if last_notified_raw:
        try:
            last_dt = dt.datetime.fromisoformat(last_notified_raw)
            elapsed_hours = (now_lima() - last_dt).total_seconds() / 3600.0
            if elapsed_hours >= REMIND_HOURS:
                return True, f"Recordatorio periódico ({elapsed_hours:.1f} h desde última alerta)."
            return False, f"Ya se notificó hace {elapsed_hours:.1f} h (esperando {REMIND_HOURS} h)."
        except Exception:
            return True, "Marca de tiempo previa inválida."

    return True, "Sin notificación previa registrada."


def build_alert_payload(result: dict[str, Any]) -> tuple[str, str]:
    if result.get("is_bundle_only"):
        title = "¡COMBO DISPONIBLE! LG Aire Portátil LP1419IVSM"
    else:
        title = "¡DISPONIBLE PARA COMPRAR! LG LP1419IVSM"

    lines = [
        f"Producto: {PRODUCT_NAME}",
    ]
    if result.get("best_price"):
        lines.append(f"Precio: {result['best_price']}")

    for item in result.get("in_stock_primary", []):
        lines.append(f"• {item['sku']} — {item.get('price') or 'Stock disponible'}")
    for item in result.get("in_stock_bundles", []):
        lines.append(f"• Combo {item['sku']} — {item.get('price') or 'Stock disponible'}")

    if result.get("reasons"):
        lines.append("Motivo: " + " | ".join(result["reasons"]))

    lines.append(f"Hora Perú: {result['checked_at']}")
    lines.append(f"Link directo de compra: {BUY_URL}")
    return title, "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Monitor de stock LG LP1419IVSM (Perú)")
    parser.add_argument(
        "--topic",
        default=os.environ.get("NTFY_TOPIC", ""),
        help="Canal de ntfy (o usa variable de entorno NTFY_TOPIC)",
    )
    parser.add_argument(
        "--server",
        default=os.environ.get("NTFY_SERVER", "https://ntfy.sh"),
        help="Servidor ntfy (por defecto https://ntfy.sh)",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=DEFAULT_STATE_FILE,
        help="Archivo JSON para recordar el último estado y evitar spam",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Envía una notificación de prueba inmediata a tu celular",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Solo consulta y muestra el resultado en consola, sin enviar notificación",
    )
    parser.add_argument(
        "--simulate-sku",
        default=None,
        help="SKU de prueba en stock (ej. DF10BVC2S6.ABLGLGP.ESPR.PE) para validar el detector",
    )
    parser.add_argument(
        "--no-bundles",
        action="store_true",
        help="Ignorar combos y vigilar solo el LP1419IVSM individual",
    )
    args = parser.parse_args()

    if args.test:
        if not args.topic:
            print("ERROR: Debes indicar --topic o configurar NTFY_TOPIC.", file=sys.stderr)
            return 2
        msg = (
            f"¡Alerta de prueba recibida correctamente!\n"
            f"Vigilando: {PRODUCT_NAME}\n"
            f"Hora Perú: {now_lima().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"Cuando aparezca opción de compra en LG Perú te avisaré al instante."
        )
        send_ntfy(
            topic=args.topic,
            title="Prueba exitosa — Monitor LG LP1419IVSM",
            message=msg,
            priority=4,
            tags=["white_check_mark", "snowflake"],
            click_url=PDP_URL,
            server=args.server,
        )
        print("Notificación de prueba enviada correctamente.")
        return 0

    result = evaluate_availability(
        check_bundles=not args.no_bundles,
        simulate_sku=args.simulate_sku,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))

    if result["errors"] and not result["available"] and not result["pdp"]:
        maintenance_only = all("Mantenimiento temporal" in e for e in result["errors"])
        if maintenance_only:
            print("INFO: LG Perú está en mantenimiento temporal; se reintentará en el próximo ciclo.")
            return 0
        print("ADVERTENCIA: Fallaron las consultas a LG Perú.", file=sys.stderr)
        return 1

    prev_state = load_state(args.state_file)
    notify, reason = should_notify(result, prev_state)
    print(f"\nDecisión de alerta: notify={notify} ({reason})")

    new_state = {
        "available": result["available"],
        "best_price": result.get("best_price"),
        "last_checked_at": result["checked_at"],
        "last_notified_at": prev_state.get("last_notified_at"),
    }

    if notify and not args.dry_run:
        if not args.topic:
            print(
                "AVISO: Producto DISPONIBLE, pero NTFY_TOPIC no está configurado.",
                file=sys.stderr,
            )
            return 2
        title, body = build_alert_payload(result)
        send_ntfy(
            topic=args.topic,
            title=title,
            message=body,
            priority=5,
            tags=["rotating_light", "snowflake", "shopping_cart"],
            click_url=BUY_URL,
            server=args.server,
        )
        new_state["last_notified_at"] = result["checked_at"]
        print("¡Notificación push enviada vía ntfy!")
    elif notify and args.dry_run:
        title, body = build_alert_payload(result)
        print("\n--- DRY RUN: Alerta que se enviaría ---")
        print("TITLE:", title)
        print(body)

    if not args.dry_run and not args.simulate_sku:
        save_state(args.state_file, new_state)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
