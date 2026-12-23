# Local development

Start the dependencies with `docker compose up kafka redis postgres`. Seed test parcels with `make seed`.

## Common problems

If port 5432 is taken, a local Postgres is already running. Stop it or set `PG_PORT`.

On Apple silicon the Kafka image needs `platform: linux/amd64`.
