#!/bin/bash
# Schrijfgebruiker voor de koppeling (Node-RED): mag alleen de tabellen vullen die de
# koppeling nodig heeft, en niets verwijderen. Wachtwoord: KOPPELING_DB_PASSWORD.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    CREATE ROLE koppeling LOGIN PASSWORD '${KOPPELING_DB_PASSWORD}';
    GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO koppeling;
    GRANT USAGE ON SCHEMA public TO koppeling;
    GRANT SELECT ON ALL TABLES IN SCHEMA public TO koppeling;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO koppeling;
    -- een query die blijft hangen wordt afgebroken (en teruggedraaid) ruim voordat de
    -- schrijfwachtrij van Node-RED hem na 60 s opnieuw probeert: zo nooit dubbele rijen
    ALTER ROLE koppeling SET statement_timeout = '30s';

    -- meetwaarden
    GRANT INSERT ON measurement_1m TO koppeling;
    -- procesgebeurtenissen
    GRANT INSERT ON machine_state, cycle, maintenance_log TO koppeling;
    GRANT INSERT, UPDATE ON alarm TO koppeling;
    -- gereedschapswissel via fn_replace_device(): oud apparaat afmelden, nieuw aanmaken
    GRANT INSERT, UPDATE ON device TO koppeling;
    GRANT INSERT ON signal TO koppeling;
    GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO koppeling;
EOSQL
