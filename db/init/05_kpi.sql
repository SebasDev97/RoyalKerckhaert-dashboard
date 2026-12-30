-- =====================================================================
-- KPI-laag: productie (OEE, stuks/uur, uitval, stilstand) en onderhoud
-- (slagen, draaiuren, levensduur gereedschap). Zie KPI_SCHEMA.md.
--
-- Uitgangspunten:
--   * De PLC houdt cumulatieve, persistente tellers en timers bij (GVL_KPI).
--     Ze staan als 'counter'-signalen op apparaat PLC in measurement_1m (last = stand).
--   * KPI's rekenen altijd met de TOENAME van een teller over een periode
--     (fn_kpi_increase / fn_kpi_series). Daalt een teller (reset, nieuwe PLC,
--     overloop), dan telt de nieuwe stand als toename vanaf 0.
--   * Er zijn geen orders: een "run" is een aaneengesloten periode met hetzelfde
--     product. Een nieuwe run begint bij een productwissel of bij opstart na UIT.
--   * Grenzen en instellingen staan in kpi_setting (niet in Grafana).
-- =====================================================================

-- ---------------------------------------------------------------------
-- Instellingen (drempels voor alerts en ideale cyclustijd)
-- ---------------------------------------------------------------------
CREATE TABLE kpi_setting (
    key          text PRIMARY KEY,
    value        double precision NOT NULL,
    unit         text,
    description  text NOT NULL
);

INSERT INTO kpi_setting VALUES
    ('oee_alarm_pct',               60, '%',   'Alert als de OEE over het venster lager is dan deze waarde'),
    ('oee_venster_min',             60, 'min', 'Venster waarover de OEE-alert rekent'),
    ('oee_min_gepland_min',         30, 'min', 'OEE-alert alleen beoordelen als er minstens zoveel geplande tijd in het venster zit'),
    ('stilstand_alarm_min',         15, 'min', 'Alert bij ongeplande stilstand (storing/stilstand) langer dan dit, tijdens geplande productie'),
    ('gereedschap_alarm_pct',       10, '%',   'Alert als de resterende levensduur van een gereedschap lager is'),
    ('verbinding_weg_min',           2, 'min', 'Zo lang geen gegevens uit de PLC = status GEEN VERBINDING (minimaal 2: er komt één keer per minuut iets binnen)'),
    ('geen_data_alarm_min',          5, 'min', 'Alert als er zo lang geen gegevens uit de PLC zijn');

-- ---------------------------------------------------------------------
-- Indeling van machinestatussen (geplande tegenover ongeplande stilstand)
-- Moet overeenkomen met de categorie-ingang van FB_KPI in de PLC.
-- ---------------------------------------------------------------------
CREATE TABLE machine_state_category (
    state     text PRIMARY KEY,
    category  text NOT NULL CHECK (category IN ('productie', 'gepland', 'ongepland', 'uit', 'onbekend'))
);

INSERT INTO machine_state_category VALUES
    ('PRODUCTIE',  'productie'),
    ('OMSTELLEN',  'gepland'),
    ('KALIBRATIE', 'gepland'),     -- kalibratie telt als stilstand, niet als draaitijd
    ('STORING',    'ongepland'),
    ('STILSTAND',  'ongepland'),
    ('UIT',        'uit'),
    ('GEEN VERBINDING', 'onbekend');   -- telt nergens mee: de machine kan gewoon gedraaid hebben

-- ---------------------------------------------------------------------
-- Toename van een teller per meetpunt binnen [t0, t1)
--   Hele uren komen uit measurement_1h, de randen uit measurement_1m. Zo blijft
--   een query over maanden licht en is een query over minuten exact.
--   Reset binnen een heel uur (min van het uur < vorige stand): dan rekent de hele
--   query met minuutdata, zodat er niets verloren gaat. Resets zijn zeldzaam.
--   Eerste meetpunt ooit (geen eerdere stand): toename binnen dat meetpunt (last - min).
--   Zonder eerdere stand is een reset in het eerste uur niet te zien aan de uurwaarde;
--   dat uur wordt daarom altijd met minuutdata gerekend.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_kpi_deltas(p_key text, t0 timestamptz, t1 timestamptz, p_tag text DEFAULT 'PLC',
                                         p_use_hourly boolean DEFAULT true)
RETURNS TABLE (t timestamptz, delta double precision)
LANGUAGE plpgsql STABLE AS $$
-- PL/pgSQL met EXECUTE: elke aanroep wordt gepland met de echte tijden, zodat TimescaleDB
-- chunks en de uurwaarden kan afbakenen (een SQL-functie krijgt een generiek plan en is ~100x trager).
DECLARE
    v_ids     integer[];
    v_h0      timestamptz;
    v_h1      timestamptz;
    v_first   timestamptz;
    v_minutes integer;
    v_base    double precision;
    v_reset   boolean;
BEGIN
    IF t1 <= t0 THEN
        RETURN;
    END IF;
    SELECT array_agg(signal_id) INTO v_ids FROM v_signal WHERE tag = p_tag AND key = p_key;
    IF v_ids IS NULL THEN
        RETURN;
    END IF;

    v_h0 := CASE WHEN NOT p_use_hourly THEN t1
                 WHEN date_trunc('hour', t0) = t0 THEN t0
                 ELSE least(date_trunc('hour', t0) + interval '1 hour', t1) END;
    v_h1 := greatest(date_trunc('hour', t1), v_h0);

    IF v_h1 > v_h0 THEN
        -- eerste uur met data, alleen als er geen eerdere stand is en de minuutdata nog bestaat
        EXECUTE '
            SELECT h.time FROM measurement_1h h
            WHERE h.signal_id = ANY($1) AND h.time >= $2 AND h.time < $3
              AND NOT EXISTS (SELECT 1 FROM measurement_1m m
                              WHERE m.signal_id = ANY($1) AND m.time < $2 AND m.time >= $2 - interval ''31 days'')
            ORDER BY h.time LIMIT 1'
        INTO v_first USING v_ids, v_h0, v_h1;
        IF v_first IS NOT NULL THEN
            EXECUTE 'SELECT 1 FROM measurement_1m m
                     WHERE m.signal_id = ANY($1) AND m.time >= $2 AND m.time < $2 + interval ''1 hour'' LIMIT 1'
            INTO v_minutes USING v_ids, v_first;
            IF v_minutes IS NOT NULL THEN
                v_h0 := v_first + interval '1 hour';
            END IF;
        END IF;
    END IF;

    IF v_h1 > v_h0 THEN
        EXECUTE '
            SELECT coalesce(bool_or(x.mn < x.prev), false)
            FROM (SELECT h.min AS mn,
                         coalesce(lag(h.last) OVER (ORDER BY h.time),
                                  (SELECT m.last FROM measurement_1m m
                                   WHERE m.signal_id = ANY($1) AND m.time < $2 AND m.time >= $2 - interval ''31 days''
                                   ORDER BY m.time DESC LIMIT 1)) AS prev
                  FROM measurement_1h h
                  WHERE h.signal_id = ANY($1) AND h.time >= $2 AND h.time < $3) x'
        INTO v_reset USING v_ids, v_h0, v_h1;
        IF v_reset THEN
            v_h0 := t1;
            v_h1 := t1;
        END IF;
    END IF;

    EXECUTE 'SELECT m.last FROM measurement_1m m
             WHERE m.signal_id = ANY($1) AND m.time < $2 AND m.time >= $2 - interval ''31 days''
             ORDER BY m.time DESC LIMIT 1'
    INTO v_base USING v_ids, t0;

    RETURN QUERY EXECUTE '
        WITH pts AS (
            SELECT m.time, m.min, m.last FROM measurement_1m m
            WHERE m.signal_id = ANY($1) AND m.time >= $2 AND m.time < $4
            UNION ALL
            SELECT h.time, h.min, h.last FROM measurement_1h h
            WHERE h.signal_id = ANY($1) AND h.time >= $4 AND h.time < $5
            UNION ALL
            SELECT m.time, m.min, m.last FROM measurement_1m m
            WHERE m.signal_id = ANY($1) AND m.time >= $5 AND m.time < $3
        )
        SELECT x.time,
               CASE WHEN x.prev IS NULL THEN greatest(x.last - x.min, 0)
                    WHEN x.last >= x.prev THEN x.last - x.prev
                    ELSE x.last END
        FROM (SELECT p.time, p.min, p.last, coalesce(lag(p.last) OVER (ORDER BY p.time), $6) AS prev
              FROM pts p) x'
    USING v_ids, t0, t1, v_h0, v_h1, v_base;
END;
$$;

-- Totale toename van een teller binnen [t0, t1) (0 als er geen data is)
CREATE FUNCTION fn_kpi_increase(p_key text, t0 timestamptz, t1 timestamptz, p_tag text DEFAULT 'PLC')
RETURNS double precision LANGUAGE sql STABLE AS $$
    SELECT coalesce(sum(delta), 0) FROM fn_kpi_deltas(p_key, t0, t1, p_tag);
$$;

-- Toename per tijdvak (voor tijdreeksen), in Europe/Amsterdam. Vakken korter dan een uur
-- gebruiken alleen minuutdata, anders zou een uurwaarde in één vak terechtkomen.
CREATE FUNCTION fn_kpi_series(p_key text, t0 timestamptz, t1 timestamptz, p_bucket interval, p_tag text DEFAULT 'PLC')
RETURNS TABLE (bucket timestamptz, value double precision)
LANGUAGE sql STABLE AS $$
    SELECT time_bucket(greatest(p_bucket, interval '1 minute'), d.t, 'Europe/Amsterdam') AS bucket,
           sum(d.delta)
    FROM fn_kpi_deltas(p_key, t0, t1, p_tag, p_bucket >= interval '1 hour') d
    GROUP BY 1
    ORDER BY 1;
$$;

-- ---------------------------------------------------------------------
-- Productieruns (vervangen het begrip "order")
-- ---------------------------------------------------------------------
CREATE VIEW v_run AS
WITH s AS (
    SELECT ms.time, ms.state, ms.product,
           lag(ms.state)   OVER w AS prev_state,
           lag(ms.product) OVER w AS prev_product,
           lead(ms.time)   OVER w AS next_time
    FROM machine_state ms
    WHERE ms.state <> 'GEEN VERBINDING'     -- een onderbreking van de verbinding splitst een run niet
    WINDOW w AS (ORDER BY ms.time)
),
g AS (
    SELECT s.*,
           sum(CASE WHEN s.state <> 'UIT'
                     AND (s.prev_state IS NULL OR s.prev_state = 'UIT'
                          OR s.product IS DISTINCT FROM s.prev_product)
                    THEN 1 ELSE 0 END) OVER (ORDER BY s.time) AS run_nr
    FROM s
)
SELECT run_nr                                   AS run_id,
       (array_agg(product ORDER BY time))[1]    AS product,
       min(time)                                AS start_time,
       CASE WHEN bool_or(next_time IS NULL) THEN NULL ELSE max(next_time) END AS end_time   -- NULL = loopt nog
FROM g
WHERE state <> 'UIT' AND run_nr > 0
GROUP BY run_nr;

-- Eén run kiezen voor het dashboard: p_start = epoch van de runstart, 0 = huidige (laatste) run
CREATE FUNCTION fn_run(p_start bigint DEFAULT 0)
RETURNS TABLE (run_id bigint, product text, start_time timestamptz, end_time timestamptz, is_running boolean)
LANGUAGE sql STABLE AS $$
    SELECT r.run_id, r.product, r.start_time, coalesce(r.end_time, now()), r.end_time IS NULL
    FROM v_run r
    WHERE p_start = 0 OR r.start_time = to_timestamp(p_start)
    ORDER BY r.start_time DESC
    LIMIT 1;
$$;

-- ---------------------------------------------------------------------
-- OEE over [t0, t1)
--   Beschikbaarheid = draaitijd / geplande productietijd
--   Prestatie       = ideale tijd / draaitijd, ideale tijd = Σ (goed + uitval) × nominal_cycle_s
--                     (per run met het product van die run); begrensd op 100 %,
--                     prestatie_ruw laat een overschrijding zien (cyclustijd of telling klopt niet)
--   Kwaliteit       = goed / (goed + uitval)
--   OEE             = B × P × K. Controle (één product): OEE ≈ goed × nominal_cycle_s / gepland
--   Deling door nul -> NULL ("geen data" in Grafana)
-- ---------------------------------------------------------------------
CREATE FUNCTION fn_kpi_oee(t0 timestamptz, t1 timestamptz)
RETURNS TABLE (
    gepland_s double precision, draai_s double precision,
    stil_gepland_s double precision, stil_ongepland_s double precision,
    goed double precision, uitval double precision,
    ideaal_s double precision, ideaal_goed_s double precision,
    beschikbaarheid double precision, prestatie_ruw double precision, prestatie double precision,
    kwaliteit double precision, oee double precision, oee_controle double precision)
LANGUAGE sql STABLE AS $$
    WITH t AS (
        SELECT fn_kpi_increase('kpi_gepland_s', t0, t1)        AS gepland_s,
               fn_kpi_increase('kpi_draai_s', t0, t1)          AS draai_s,
               fn_kpi_increase('kpi_stil_gepland_s', t0, t1)   AS stil_gepland_s,
               fn_kpi_increase('kpi_stil_ongepland_s', t0, t1) AS stil_ongepland_s,
               fn_kpi_increase('kpi_goed_count', t0, t1)       AS goed,
               fn_kpi_increase('kpi_uitval_count', t0, t1)     AS uitval
    ),
    runs AS (
        SELECT greatest(r.start_time, t0) AS a, least(coalesce(r.end_time, now()), t1) AS b,
               p.nominal_cycle_s AS ct
        FROM v_run r JOIN product p ON p.code = r.product
        WHERE r.start_time < t1 AND coalesce(r.end_time, now()) > t0
    ),
    i AS (
        SELECT sum(fn_kpi_increase('kpi_goed_count', a, b) * ct)                                   AS ideaal_goed_s,
               sum((fn_kpi_increase('kpi_goed_count', a, b) + fn_kpi_increase('kpi_uitval_count', a, b)) * ct) AS ideaal_s
        FROM runs WHERE b > a
    ),
    k AS (
        SELECT t.*, coalesce(i.ideaal_s, 0) AS ideaal_s, coalesce(i.ideaal_goed_s, 0) AS ideaal_goed_s,
               t.draai_s / nullif(t.gepland_s, 0)                 AS b,
               coalesce(i.ideaal_s, 0) / nullif(t.draai_s, 0)     AS p_ruw,
               t.goed / nullif(t.goed + t.uitval, 0)              AS q
        FROM t, i
    ),
    kp AS (   -- let op: least() negeert NULL, daarom expliciet
        SELECT k.*, CASE WHEN p_ruw IS NULL THEN NULL ELSE least(p_ruw, 1.0) END AS p FROM k
    )
    SELECT gepland_s, draai_s, stil_gepland_s, stil_ongepland_s, goed, uitval, ideaal_s, ideaal_goed_s,
           b, p_ruw, p, q, b * p * q,
           ideaal_goed_s / nullif(gepland_s, 0)
    FROM kp;
$$;

-- ---------------------------------------------------------------------
-- Levensduur gereedschap: persslagen (automaat + leeg) sinds montage
-- ---------------------------------------------------------------------
CREATE VIEW v_tool_life AS
SELECT d.id AS device_id, d.tag, d.name, d.serial_number, d.installed_at, d.rated_life_cycles,
       s.slagen,
       CASE WHEN d.rated_life_cycles > 0
            THEN 100.0 - 100.0 * s.slagen / d.rated_life_cycles END AS rest_pct
FROM device d
CROSS JOIN LATERAL (
    SELECT fn_kpi_increase('kpi_slag_automaat_count', d.installed_at, now())
         + fn_kpi_increase('kpi_slag_leeg_count', d.installed_at, now()) AS slagen
) s
WHERE d.device_class = 'tool' AND d.removed_at IS NULL;

-- Huidige ongeplande stilstand (voor alert en dashboard): duur in minuten, 0 als er niets stilstaat
CREATE FUNCTION fn_current_unplanned_stop()
RETURNS TABLE (state text, since timestamptz, minutes double precision, gepland boolean)
LANGUAGE sql STABLE AS $$
    WITH last_state AS (
        SELECT ms.time, ms.state FROM machine_state ms ORDER BY ms.time DESC LIMIT 1
    ),
    stop_start AS (   -- begin van de aaneengesloten reeks ongeplande statussen
        SELECT coalesce(
                 (SELECT min(ms.time) FROM machine_state ms
                  WHERE ms.time > coalesce((SELECT max(x.time) FROM machine_state x
                                            JOIN machine_state_category c ON c.state = x.state
                                            WHERE c.category <> 'ongepland'), '-infinity')),
                 now()) AS t
    ),
    gepland AS (
        SELECT (m.last >= 0.5) AS g FROM measurement_1m m
        WHERE m.signal_id IN (SELECT signal_id FROM v_signal WHERE tag = 'PLC' AND key = 'kpi_gepland')
          AND m.time > now() - interval '10 minutes'
        ORDER BY m.time DESC LIMIT 1
    )
    SELECT l.state, s.t,
           CASE WHEN c.category = 'ongepland' THEN extract(epoch FROM now() - s.t) / 60 ELSE 0 END,
           coalesce((SELECT g FROM gepland), false)
    FROM last_state l
    JOIN machine_state_category c ON c.state = l.state
    CROSS JOIN stop_start s;
$$;
