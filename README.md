# Monitor de Stock 24/7 — LG Aire Acondicionado Portátil Inverter (LP1419IVSM)

Vigila automáticamente la tienda de **LG Perú** para el modelo **LP1419IVSM** (`LP1419IVSM.SSR0.ESPR.PE`) cada 5 minutos desde **GitHub Actions** y te envía una alerta push urgente a tu celular vía **ntfy** en cuanto esté disponible para comprar.

## Cómo activarlo en 3 minutos (100% gratis 24/7)

### 1. Configura la app **ntfy** en tu celular
1. Instala **ntfy** gratis en [Android (Google Play)](https://play.google.com/store/apps/details?id=io.heckel.ntfy) o [iOS (App Store)](https://apps.apple.com/app/ntfy/id1625396347).
2. Abre la app, toca **`+`** (Suscribirse a un tema / *Subscribe to topic*) e inventa un nombre privado y difícil de adivinar, por ejemplo:
   `lg-aire-pe-94k7m2x8`
3. Activa las notificaciones (y en Android desactiva el ahorro de batería para ntfy para que suene al segundo).

### 2. Súbelo a GitHub (repositorio **Público**)
> **Importante:** Crea el repositorio como **Public** para que GitHub Actions sea **100% gratis e ilimitado** (en repositorios privados el plan gratuito se limita a 2,000 min/mes). Tu canal de ntfy **nunca** se verá en el código porque va guardado en **Secrets**.

1. Crea un repositorio nuevo y público en [github.com/new](https://github.com/new) (por ejemplo `lg-aire-monitor`).
2. Sube los archivos de esta carpeta (`monitor.py`, `.gitignore`, `README.md` y `.github/workflows/monitor.yml`).
   Desde PowerShell en esta carpeta:
   ```powershell
   git init
   git branch -M main
   git add .
   git commit -m "Monitor de stock LG LP1419IVSM"
   git remote add origin https://github.com/TU_USUARIO/lg-aire-monitor.git
   git push -u origin main
   ```

### 3. Guarda tu canal privado en GitHub Secrets
1. En tu repositorio de GitHub entra a **Settings** → **Secrets and variables** → **Actions**.
2. Haz clic en **New repository secret**:
   - **Name:** `NTFY_TOPIC`
   - **Secret:** el nombre de tema que creaste en el paso 1 (por ejemplo `lg-aire-pe-94k7m2x8`)
3. Guarda con **Add secret**.

### 4. Prueba tu alerta al celular
1. Ve a la pestaña **Actions** de tu repositorio → **Monitor LG LP1419IVSM**.
2. Haz clic en **Run workflow**, marca la casilla **"Enviar alerta de prueba inmediata al celular"** y presiona **Run workflow**.
3. En unos segundos sonará la notificación de prueba en tu celular.

---

## Pruebas locales opcionales (en tu PC)

```powershell
# Ver el estado actual sin enviar notificación
python monitor.py --dry-run

# Simular detección con un producto real en stock de LG Perú
python monitor.py --dry-run --simulate-sku DF10BVC2S6.ABLGLGP.ESPR.PE

# Enviar una notificación de prueba directa a tu celular
python monitor.py --test --topic TU_CANAL_NTFY
```

## Qué revisa exactamente
- **API GraphQL de LG Perú (`/api/graphql`, `Store: pe`)**: consulta en tiempo real los SKUs del `LP1419IVSM` (y sus combos oficiales) y busca `stock_status: "IN_STOCK"` junto con el precio en soles (`S/`).
- **Página del producto (`.../lp1419ivsm/`)**: verifica si aparece `offers` con `InStock` en JSON-LD o si se habilita `data-shoppingctaurl`.
- **Anti-spam inteligente**: avisa al instante cuando pasa a disponible, si cambia el precio, o como recordatorio cada 4 horas mientras siga en stock.
