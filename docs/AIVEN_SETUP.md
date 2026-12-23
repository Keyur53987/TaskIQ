# Aiven free PostgreSQL recovery for TaskIQ

This runbook replaces the expired Render PostgreSQL dependency with a fresh Aiven Free service. The application stays on the existing Render web service `ai-project-manager` (`srv-d96d8e4vikkc73bmn0t0`). A new database starts empty; old Render data is not recovered by schema migrations.

## Database and access

Create one Aiven for PostgreSQL service on the **Free** plan in the owner's connected organization. Confirm free-plan availability and the service's actual cloud/region; the free plan may not allow region selection. Do not select a paid plan to obtain a specific region. Use the provider's service URI and CA certificate, obtained through authenticated access, without placing credentials in chat, source files or logs.

The free plan currently has a 20-connection limit. TaskIQ now defaults to a pool of two persistent connections plus one overflow connection **per process**. Two Render web processes can therefore use at most six app connections. A future single background worker can use three more. Budget admin, migration, cleanup and additional replicas separately; do not confuse a per-process limit with a database-wide limit.

## Render configuration

Preserve the service's existing OAuth, application-origin and AI settings. Update only these database-related values:

| Variable | Value |
|---|---|
| `DATABASE_URL` | Aiven's complete PostgreSQL service URI |
| `DATABASE_SSL_CA` | Aiven's PEM CA certificate, with actual newlines |
| `DB_POOL_SIZE` | `2` |
| `DB_MAX_OVERFLOW` | `1` |

When `DATABASE_SSL_CA` is supplied, startup validates the PEM, writes it to a private temporary file and explicitly requires libpq's `sslmode=verify-full` with that CA. Both the certificate chain and hostname are checked. Invalid CA configuration fails rather than falling back. Temporary CA files are removed at normal process exit; they contain a public CA certificate, not database passwords.

The existing start command remains:

```sh
python -m alembic upgrade head && python scripts/render_start.py
```

The health-check path remains `/health/ready`. The free Render web service is a single instance; separate migration-release orchestration is needed before adding replicas.

## Recovery sequence

1. Verify authenticated Aiven access, organization ownership and the Free plan before creating the service.
2. Wait for the new database to be running. Verify a TLS connection with `SELECT 1` and confirm `pg_stat_ssl` reports TLS for that session.
3. Configure the service URI, CA and pool settings on the target Render service. Keep other environment variables unchanged.
4. Deploy the matching application commit. Confirm migrations finish and `/health/ready` returns HTTP 200.
5. Verify Google sign-in, workspace/project creation and a task operation on the fresh database.
6. If a Phase 4 worker is later deployed, configure the same database/CA and bounded pool there. Phase 4 remains a separate feature branch until merged.

The small pool/CA change is based on the current deployed `master` (Phase 3). It does not merge or deploy the separate Phase 4 feature work.

References: [Aiven Free tier](https://aiven.io/docs/products/postgresql/concepts/pg-free-tier), [Aiven TLS connections](https://aiven.io/docs/products/postgresql/howto/list-code-samples).
