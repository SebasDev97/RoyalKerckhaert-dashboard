#!/bin/bash
# Leesgebruiker voor Grafana: dashboards kunnen nooit data wijzigen
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    CREATE ROLE grafana_reader LOGIN PASSWORD '${GRAFANA_DB_PASSWORD}';
    GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO grafana_reader;
    GRANT USAGE ON SCHEMA public TO grafana_reader;
    GRANT SELECT ON ALL TABLES IN SCHEMA public TO grafana_reader;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO grafana_reader;
    -- een zware query (iedereen met toegang tot Grafana kan eigen SQL sturen) mag de database niet
    -- ophouden. Beschermt tegen vergissingen, niet tegen opzet: met SET is de timeout uit te zetten.
    -- Grafana gebruikt hooguit 10 + 5 verbindingen (maxOpenConns per datasource).
    ALTER ROLE grafana_reader SET statement_timeout = '30s';
    ALTER ROLE grafana_reader CONNECTION LIMIT 20;
EOSQL
