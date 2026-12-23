# Despliegue en Railway

Todavía no hay ningún despliegue. Revisado contra la documentación de Railway el 23/12/2026:
`railway.toml` y `railway.json` quedaron obsoletos, los servicios nuevos ya no los aceptan y dejan de
leerse el **1 de enero de 2027**. Por eso este repositorio no trae `railway.toml`: los valores están acá y
se cargan una sola vez en el panel de Railway.

## 1. Valores del servicio API (Settings del servicio)

| Ajuste en Railway | Valor | Por qué |
|---|---|---|
| Build → Builder | Dockerfile | Railway lo detecta solo al encontrar el `Dockerfile` |
| Deploy → Healthcheck path | `/health` | Responde 503 si la base no contesta en 5 segundos |
| Deploy → Healthcheck timeout | `100` s | |
| Deploy → Restart policy | **Always** | Railway sigue consultando `/health` después de desplegar y reinicia si falla. Con un máximo de reintentos, una caída larga de la base dejaría la app apagada |
| Deploy → Replicas | **1** | Los topes de intentos y de cuota viven en memoria |
| Serverless | Desactivado | |

**Una sola réplica, siempre.** Con dos, el límite de intentos de `/auth/*` (`app/core/rate_limit.py`) y el
tope de cuota por usuario (`app/core/quota.py`) se contarían por separado.

**Quién toma la foto diaria: solo GitHub Actions.** El programador interno viene apagado
(`ENABLE_SCHEDULER`), y no hay que prenderlo en Railway: se tomarían dos fotos por día. Al desplegar:

1. Migrar el histórico (punto 5).
2. Cargar en GitHub el secret `DATABASE_URL` con la URL **pública** del Postgres de Railway. Desde ahí los
   workflows escriben en esa base. **Sin ese secret siguen escribiendo en su copia cifrada, y el sitio de
   Railway queda sin fotos nuevas.**
3. Revisar la primera corrida en Actions y que la fecha aparezca en el panel.

**Después del primer despliegue**, comprobar el límite de intentos. Railway documenta que informa la IP del
visitante en `X-Real-IP`, pero no aclara si pisa uno enviado por el cliente. Con este comando, desde el
intento 11 tiene que responder 429 aunque el header cambie (los primeros dan 422, porque no mandan datos):

```powershell
1..12 | ForEach-Object { curl.exe -s -o NUL -w "%{http_code} " -X POST -H "X-Real-IP: 9.9.9.$_" https://TU-DOMINIO/api/v1/auth/login }
```

## 2. Que el merge a `main` no despliegue antes de tiempo

1. **Settings → Source → Wait for CI**: activado. Railway espera a que `.github/workflows/ci.yml`
   (ruff + pytest) termine en verde antes de construir.
2. Antes del primer merge, cargar las variables. Sin ellas, en producción la app **no arranca**
   (`production_safety_warnings` en `app/core/config.py`, llamado desde `lifespan` en `app/main.py`):
   - `ADMIN_TOKEN` y `JWT_SECRET_KEY`: `python -c "import secrets; print(secrets.token_hex(32))"`, uno por variable.
   - `YOUTUBE_API_KEY`: rotada si alguna vez se compartió fuera del repo.
   - `DATABASE_URL` = `${{Postgres.DATABASE_URL}}`.
   - `CORS_ALLOWED_ORIGINS` = el dominio público real.
   - `OPEN_REGISTRATION` y `REQUIRE_LOGIN`: no definirlas. En producción el registro queda cerrado y se pide sesión.
   - `SNAPSHOT_RETENTION_DAYS`: decidirlo antes de publicar, ver `docs/politicas_youtube.md`.
3. Si querés control total, dejá el servicio sin rama de despliegue automático hasta revisar las
   variables, y desplegá a mano la primera vez.

## 3. Alternativa: Infraestructura como Código (`.railway/railway.ts`)

Es el reemplazo oficial de `railway.toml`. Necesita la CLI de Railway y el paquete de Node `railway` (la
versión en Python está en beta), y los cambios se aplican a mano con `railway config apply`: Railway no lee ese
archivo al desplegar. Para un solo servicio, el panel es más simple. Si más adelante conviene, `railway
config pull` genera el archivo a partir de lo que esté configurado.

## 4. Respaldo externo de PostgreSQL (`pg_dump`)

La versión de `pg_dump` tiene que ser igual o mayor que la del servidor
(`SELECT version();` en la consola de Railway). Con Docker, sin instalar nada en Windows:

```powershell
$env:PG_URL = "postgresql://usuario:clave@host.proxy.rlwy.net:PUERTO/railway"   # URL pública de la base
$fecha = Get-Date -Format "yyyyMMdd-HHmm"
docker run --rm -v "${PWD}\backups:/backups" postgres:17-alpine `
  pg_dump "$env:PG_URL" --format=custom --no-owner --file "/backups/channel_analytics-$fecha.dump"
```

Restaurar en una base vacía: `pg_restore --no-owner --dbname "<url>" backups\channel_analytics-<fecha>.dump`.
Para automatizarlo, el mismo comando puede ir en un workflow de GitHub Actions con `schedule`,
con `PG_URL` como secret y el `.dump` subido como artifact o a un bucket externo.

## 5. Migrar el histórico local (SQLite) a PostgreSQL

Ver `scripts/migrar_sqlite_a_postgres.py`: ensayo por defecto, `--aplicar` copia en una sola
transacción, conserva los `id`, reubica las secuencias y verifica filas y sumas de métricas.
La base de destino tiene que estar vacía (no arrancar la app contra ella antes de migrar).
