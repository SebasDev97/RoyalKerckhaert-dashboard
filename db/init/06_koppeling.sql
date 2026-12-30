-- =====================================================================
-- Koppeling PLC -> database (Node-RED, zie nodered/ en KOPPELING.md)
--
-- Node-RED leest de PLC via OPC UA en schrijft in dezelfde tabellen als de simulator.
-- Alles wat de koppeling moet weten staat hier in de database, niet in de flows:
--   * meetwaarden (measurement_1m): signal.source = 'opcua', NodeId in signal.address
--   * procesvariabelen (status, product, alarmen, cycli): tabel plc_node
--   * vertaling PLC-codes: plc_status_code (status) en alarm_def.plc_index (alarmbits)
-- Een signaal of alarm toevoegen = een rij toevoegen; Node-RED leest de configuratie
-- bij de start en daarna elke 10 minuten opnieuw in (fn_koppeling_config).
-- =====================================================================

-- ---------------------------------------------------------------------
-- Machinestatus: GVL_Dashboard.iStatus -> machine_state.state
-- ---------------------------------------------------------------------
CREATE TABLE plc_status_code (
    code   integer PRIMARY KEY,
    state  text NOT NULL UNIQUE CHECK (state IN ('PRODUCTIE', 'STORING', 'STILSTAND', 'OMSTELLEN', 'KALIBRATIE', 'UIT'))
);

INSERT INTO plc_status_code VALUES
    (0, 'UIT'),
    (1, 'PRODUCTIE'),
    (2, 'STORING'),
    (3, 'STILSTAND'),
    (4, 'OMSTELLEN'),
    (5, 'KALIBRATIE');

-- ---------------------------------------------------------------------
-- Alarmen: GVL_Dashboard.axAlarm[1..64]; bit i = alarm_def met plc_index i
-- Een bit zonder alarm_def wordt genegeerd (Node-RED geeft een waarschuwing).
-- ---------------------------------------------------------------------
ALTER TABLE alarm_def ADD COLUMN plc_index integer UNIQUE CHECK (plc_index BETWEEN 1 AND 64);

UPDATE alarm_def a SET plc_index = v.i
FROM (VALUES ('A101', 1), ('A102', 2), ('A120', 3), ('A205', 4), ('A206', 5),
             ('A310', 6), ('A320', 7), ('A400', 8), ('A410', 9)) AS v(code, i)
WHERE a.code = v.code;

-- ---------------------------------------------------------------------
-- OPC UA-adressen van de procesvariabelen (GVL_Dashboard, zie plc/)
-- PLACEHOLDERS: de echte NodeIds volgen uit de Symbol Configuration van het PLC-project.
-- ---------------------------------------------------------------------
CREATE TABLE plc_node (
    key          text PRIMARY KEY,
    address      text NOT NULL,
    description  text NOT NULL
);

INSERT INTO plc_node (key, address, description)
SELECT k, 'ns=4;s=|var|HX.Application.GVL_Dashboard.' || var, d
FROM (VALUES
    ('status',           'iStatus',       'Machinestatus, code volgens plc_status_code'),
    ('product',          'sProduct',      'Productcode zoals in tabel product'),
    ('alarm',            'axAlarm',       'ARRAY[1..64] OF BOOL, actieve alarmen; index volgens alarm_def.plc_index'),
    ('nu_ms',            'udNuMs',        'TIME() van de PLC in ms, om de tijdstippen van de cycli te bepalen'),
    ('cyclus_nr',        'udCyclusNr',    'Volgnummer van de laatst gelogde cyclus'),
    ('cyclus_buf_nr',    'audCyclusNr',   'Ringbuffer: volgnummer per plek'),
    ('cyclus_buf_ms',    'audCyclusMs',   'Ringbuffer: TIME() in ms van de slag'),
    ('cyclus_buf_tijd',  'arCyclustijd',  'Ringbuffer: cyclustijd in s (0 = eerste slag na stilstand)'),
    ('cyclus_buf_goed',  'axCyclusGoed',  'Ringbuffer: TRUE = goed stuk'),
    ('cyclus_buf_blank', 'axCyclusBlank', 'Ringbuffer: TRUE = blank aanwezig bij de slag')
) AS v(k, var, d);

-- ---------------------------------------------------------------------
-- Alles wat Node-RED nodig heeft in één JSON-document
--   signals      meetwaarden die via OPC UA gelezen worden (alleen geïnstalleerde apparaten)
--   nodes        plc_node als key -> NodeId
--   status_codes / alarms   vertaling PLC-codes
--   products     geldige productcodes (machine_state.product heeft een foreign key)
--   tools        huidig gereedschap met de laatst opgeslagen wissel_count (basis voor wisseldetectie)
-- ---------------------------------------------------------------------
CREATE FUNCTION fn_koppeling_config()
RETURNS json LANGUAGE sql STABLE AS $$
    SELECT json_build_object(
        'signals', (
            SELECT coalesce(json_agg(json_build_object(
                       'id', s.id, 'tag', d.tag, 'key', s.key, 'kind', s.kind,
                       'address', s.address, 'interval_ms', coalesce(s.read_interval_ms, 1000))
                       ORDER BY s.id), '[]')
            FROM signal s JOIN device d ON d.id = s.device_id
            WHERE d.removed_at IS NULL AND s.source = 'opcua' AND s.address IS NOT NULL),
        'nodes',        (SELECT coalesce(json_object_agg(key, address), '{}') FROM plc_node),
        'status_codes', (SELECT coalesce(json_object_agg(code, state), '{}') FROM plc_status_code),
        'alarms',       (SELECT coalesce(json_object_agg(plc_index, code), '{}') FROM alarm_def WHERE plc_index IS NOT NULL),
        'products',     (SELECT coalesce(json_agg(code), '[]') FROM product),
        'tools', (
            SELECT coalesce(json_agg(json_build_object('device_id', d.id, 'tag', d.tag, 'wissel_count', l.last)), '[]')
            FROM device d
            LEFT JOIN LATERAL (
                SELECT m.last FROM signal s JOIN measurement_1m m ON m.signal_id = s.id
                WHERE s.device_id = d.id AND s.key = 'wissel_count'
                ORDER BY m.time DESC LIMIT 1) l ON true
            WHERE d.device_class = 'tool' AND d.removed_at IS NULL)
    );
$$;

-- ---------------------------------------------------------------------
-- Minuutwaarden wegschrijven: één aanroep per minuut, parameters zijn arrays met één
-- element per signaal. Een minuut wordt maar één keer geschreven; komt dezelfde batch
-- nog eens binnen (opnieuw geprobeerd na een time-out), dan verandert er niets.
-- ---------------------------------------------------------------------
CREATE FUNCTION fn_koppeling_write_minute(
    p_time timestamptz, p_signal integer[], p_min float8[], p_avg float8[],
    p_max float8[], p_last float8[], p_samples integer[])
RETURNS integer LANGUAGE sql AS $$
    WITH ins AS (
        INSERT INTO measurement_1m (time, signal_id, min, avg, max, last, samples)
        SELECT p_time, u.sid, u.mn, u.av, u.mx, u.la, u.n
        FROM unnest(p_signal, p_min, p_avg, p_max, p_last, p_samples) AS u(sid, mn, av, mx, la, n)
        ON CONFLICT (signal_id, time) DO NOTHING
        RETURNING 1)
    SELECT count(*)::integer FROM ins;
$$;

-- ---------------------------------------------------------------------
-- Verbinding bewaken
--   Komen er geen gegevens meer binnen (PLC, netwerk of Node-RED weg), dan is de laatste
--   status niet meer waar. De database zet dan zelf GEEN VERBINDING in machine_state, vanaf het
--   laatste contact, en sluit de open alarmen op dat moment. Die tijd telt niet als productie en
--   niet als storing. Zodra er weer verbinding is, schrijft de koppeling de echte status.
-- ---------------------------------------------------------------------
-- Tot wanneer er gegevens uit de PLC zijn (NULL = nog nooit)
CREATE FUNCTION fn_last_contact()
RETURNS timestamptz LANGUAGE sql STABLE AS $$
    SELECT greatest(
        (SELECT m.time + interval '1 minute' FROM measurement_1m m
         WHERE m.signal_id IN (SELECT id FROM signal WHERE source = 'opcua')
         ORDER BY m.time DESC LIMIT 1),
        (SELECT ms.time FROM machine_state ms
         WHERE ms.state <> 'GEEN VERBINDING' ORDER BY ms.time DESC LIMIT 1));
$$;

-- Legt een onderbreking vast als er op p_time te lang geen contact is geweest
CREATE FUNCTION fn_mark_connection_gap(p_time timestamptz)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    v_last     machine_state;
    v_contact  timestamptz := fn_last_contact();
BEGIN
    SELECT * INTO v_last FROM machine_state ORDER BY time DESC LIMIT 1;
    IF NOT FOUND OR v_last.state = 'GEEN VERBINDING'
       OR p_time - v_contact <= (SELECT make_interval(secs => 60 * value) FROM kpi_setting
                                 WHERE key = 'verbinding_weg_min') THEN
        RETURN;
    END IF;
    -- 1 ms later als het laatste contact de laatste statuswissel zelf was: de volgorde moet vastliggen
    INSERT INTO machine_state (time, state, product)
    VALUES (greatest(v_contact, v_last.time + interval '1 millisecond'), 'GEEN VERBINDING', v_last.product);
    UPDATE alarm SET end_time = greatest(start_time, v_contact) WHERE end_time IS NULL;
END;
$$;

-- Elke minuut, als taak van TimescaleDB: werkt dus ook als Node-RED zelf uit staat.
-- Kort na een herstart van de database nog niet: dan schrijft Node-RED eerst zijn wachtrij weg.
CREATE PROCEDURE fn_connection_job(job_id integer, config jsonb)
LANGUAGE plpgsql AS $$
BEGIN
    IF now() - pg_postmaster_start_time() > interval '5 minutes' THEN
        PERFORM fn_mark_connection_gap(now());
    END IF;
END;
$$;

SELECT add_job('fn_connection_job', INTERVAL '1 minute');

-- ---------------------------------------------------------------------
-- Status, alarmen en cycli wegschrijven
--   De koppeling geeft door wat er nu geldt, bij elke wijziging en verder elke minuut. Er komt
--   alleen een rij bij als er echt iets veranderd is. Een query die opnieuw verstuurd wordt
--   (verbinding weg net na het opslaan) levert daarom nooit dubbele rijen op.
-- ---------------------------------------------------------------------
CREATE FUNCTION fn_koppeling_write_state(p_time timestamptz, p_state text, p_product text)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    v_last  machine_state;
BEGIN
    PERFORM fn_mark_connection_gap(p_time);
    SELECT * INTO v_last FROM machine_state ORDER BY time DESC LIMIT 1;
    IF NOT FOUND OR (v_last.state, v_last.product) IS DISTINCT FROM (p_state, p_product) THEN
        INSERT INTO machine_state (time, state, product) VALUES (p_time, p_state, p_product);
    END IF;
END;
$$;

-- p_codes = alle alarmen die nu actief zijn
CREATE FUNCTION fn_koppeling_write_alarms(p_time timestamptz, p_codes text[])
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM fn_mark_connection_gap(p_time);
    UPDATE alarm SET end_time = greatest(start_time, p_time) WHERE end_time IS NULL AND code <> ALL (p_codes);
    INSERT INTO alarm (code, start_time)
    SELECT c, p_time FROM unnest(p_codes) AS c
    WHERE NOT EXISTS (SELECT 1 FROM alarm a WHERE a.code = c AND a.end_time IS NULL);
END;
$$;

-- Parameters zijn arrays met één element per cyclus. Een cyclus is herkenbaar aan zijn tijdstip.
CREATE FUNCTION fn_koppeling_write_cycles(
    p_time timestamptz[], p_product text[], p_cycle_time_s real[], p_good boolean[], p_blank_ok boolean[])
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    v_known  timestamptz[];
BEGIN
    -- EXECUTE: gepland met de echte tijden, zodat TimescaleDB alleen de laatste chunk bekijkt
    EXECUTE 'SELECT array_agg(time) FROM cycle WHERE time >= $1 AND time <= $2'
    INTO v_known USING (SELECT min(t) FROM unnest(p_time) t), (SELECT max(t) FROM unnest(p_time) t);
    INSERT INTO cycle (time, product, cycle_time_s, good, blank_ok)
    SELECT * FROM unnest(p_time, p_product, p_cycle_time_s, p_good, p_blank_ok) AS u(t, product, ct, good, blank_ok)
    WHERE u.t <> ALL (coalesce(v_known, '{}'));
END;
$$;
