-- =====================================================================
-- Opslagbeleid (TimescaleDB)
--
--  Gegevens                         Tabel / view       Resolutie        Bewaartermijn
--  -------------------------------  -----------------  ---------------  -------------
--  Sensorwaarden                    measurement_1m     1 min (min/gem/  2 jaar
--                                                      max/laatste)
--  Sensorwaarden lange termijn      measurement_1h     1 uur            onbeperkt
--  Cycli (per stuk)                 cycle              per cyclus       2 jaar
--  Productie lange termijn          cycle_1h           1 uur            onbeperkt
--  Gebeurtenissen en registratie    alle overige tabellen               onbeperkt
--
-- Minuutwaarden en cycli ouder dan 7 dagen worden gecomprimeerd.
-- =====================================================================
CREATE EXTENSION IF NOT EXISTS timescaledb;

SELECT create_hypertable('measurement_1m', 'time', chunk_time_interval => INTERVAL '7 days');
SELECT create_hypertable('cycle',          'time', chunk_time_interval => INTERVAL '1 day');
CREATE INDEX ON cycle (product, time DESC);

-- ---------------------------------------------------------------------
-- Compressie
-- ---------------------------------------------------------------------
ALTER TABLE measurement_1m SET (timescaledb.compress,
    timescaledb.compress_segmentby = 'signal_id', timescaledb.compress_orderby = 'time DESC');
ALTER TABLE cycle SET (timescaledb.compress,
    timescaledb.compress_segmentby = 'product', timescaledb.compress_orderby = 'time DESC');

SELECT add_compression_policy('measurement_1m', INTERVAL '7 days');
SELECT add_compression_policy('cycle',          INTERVAL '7 days');

-- ---------------------------------------------------------------------
-- Uurwaarden (continuous aggregates, automatisch bijgewerkt)
-- ---------------------------------------------------------------------
CREATE MATERIALIZED VIEW measurement_1h
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT time_bucket(INTERVAL '1 hour', time)            AS time,
       signal_id,
       min(min)                                        AS min,
       sum(avg * samples) / nullif(sum(samples), 0)    AS avg,   -- gewogen gemiddelde
       max(max)                                        AS max,
       last(last, time)                                AS last,
       sum(samples)                                    AS samples
FROM measurement_1m
GROUP BY time_bucket(INTERVAL '1 hour', time), signal_id
WITH NO DATA;

CREATE MATERIALIZED VIEW cycle_1h
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT time_bucket(INTERVAL '1 hour', time)                    AS bucket,
       product,
       count(*)                                                AS cycles,
       sum(CASE WHEN good THEN 1 ELSE 0 END)                   AS good,
       sum(CASE WHEN NOT good THEN 1 ELSE 0 END)               AS scrap,
       sum(CASE WHEN NOT blank_ok THEN 1 ELSE 0 END)           AS empty_cycles,
       avg(CASE WHEN cycle_time_s < 5 THEN cycle_time_s END)   AS avg_cycle_time_s
FROM cycle
GROUP BY bucket, product
WITH NO DATA;

SELECT add_continuous_aggregate_policy('measurement_1h', start_offset => INTERVAL '3 days', end_offset => INTERVAL '1 hour', schedule_interval => INTERVAL '15 minutes');
SELECT add_continuous_aggregate_policy('cycle_1h',       start_offset => INTERVAL '3 days', end_offset => INTERVAL '1 hour', schedule_interval => INTERVAL '15 minutes');

-- ---------------------------------------------------------------------
-- Bewaartermijnen
-- ---------------------------------------------------------------------
SELECT add_retention_policy('measurement_1m', INTERVAL '2 years');
SELECT add_retention_policy('cycle',          INTERVAL '2 years');
-- measurement_1h, cycle_1h en alle gebeurtenis-/registratietabellen: onbeperkt
