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
--   last_state, open_alarms  laatste stand in de database, om na een herstart verder te gaan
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
            WHERE d.device_class = 'tool' AND d.removed_at IS NULL),
        'last_state', (
            SELECT json_build_object('state', state, 'product', product, 'time', time)
            FROM machine_state ORDER BY time DESC LIMIT 1),
        'open_alarms', (SELECT coalesce(json_agg(DISTINCT code), '[]') FROM alarm WHERE end_time IS NULL)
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
