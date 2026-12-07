    -- =====================================================================
    -- Kerckhaert hoefijzerlijn – datamodel (prototype)
    -- Database: PostgreSQL 16 + TimescaleDB (zie 02_timescale.sql)
    --
    -- Opbouw (hybride model):
    --   A. Sensorregistratie   device, signal                     -> welke apparaten en meetwaarden er zijn
    --   B. Meetwaarden         measurement_1m (+ measurement_1h)  -> min/gem/max/laatste per signaal per minuut
    --   C. Apparaatdiagnose    event_code, device_event,          -> IO-Link-events en parameterwijzigingen
    --                          parameter_change
    --   D. Procesgebeurtenissen product, machine_state, cycle,    -> per gebeurtenis, niet per minuut
    --                          alarm_def, alarm, calibration*,
    --                          maintenance_log
    --   E. Views en functies   v_signal, v_signal_latest, fn_replace_device, fn_shift_start, fn_state_intervals
    --
    -- Afspraken:
    --   * Alle tijden zijn timestamptz (UTC opgeslagen). Dienstberekeningen gebruiken Europe/Amsterdam.
    --   * Meetwaarden zijn al omgerekend naar technische eenheden (IODD-schaal toegepast in de koppeling).
    --   * Meetwaarden horen bij het fysieke apparaat. Bij vervanging komt er een nieuw device
    --     (met nieuwe signalen); de oude reeks blijft bewaard. Gebruik fn_replace_device().
    -- =====================================================================

    -- ---------------------------------------------------------------------
    -- A. Sensorregistratie
    -- ---------------------------------------------------------------------
    CREATE TABLE device (
        id                 serial PRIMARY KEY,
        parent_id          integer REFERENCES device(id),   -- bijv. ventiel -> EB80-ventieleiland
        tag                text NOT NULL,                   -- functionele naam, bijv. 'EB80-V2'
        name               text NOT NULL,                   -- omschrijving voor dashboards
        device_class       text NOT NULL CHECK (device_class IN ('iolink_master', 'iolink_device', 'valve', 'drive', 'plc', 'tool')),
        vendor             text,
        model              text,                            -- artikel/typenummer
        serial_number      text,
        firmware_version   text,
        hardware_version   text,
        iodd_version       text,                            -- alleen IO-Link-apparaten
        iol_vendor_id      integer,                         -- IO-Link Vendor ID
        iol_device_id      integer,                         -- IO-Link Device ID
        rated_life_cycles  bigint,                          -- opgegeven levensduur (ventielen: schakelcycli, gereedschap: persslagen)
        installed_at       timestamptz NOT NULL,
        removed_at         timestamptz,                     -- NULL = nu geïnstalleerd
        removal_reason     text,
        CHECK (removed_at IS NULL OR removed_at >= installed_at)
    );
    -- per functionele naam maximaal één apparaat tegelijk geïnstalleerd
    CREATE UNIQUE INDEX device_one_active_per_tag ON device (tag) WHERE removed_at IS NULL;

    CREATE TABLE signal (
        id                  serial PRIMARY KEY,
        device_id           integer NOT NULL REFERENCES device(id),
        key                 text NOT NULL,          -- machinenaam, bijv. 'motor_temp_c'
        name                text NOT NULL,          -- weergavenaam, bijv. 'Motortemperatuur'
        unit                text,
        kind                text NOT NULL CHECK (kind IN ('analog', 'counter', 'binary', 'state')),
        source              text NOT NULL CHECK (source IN ('iolink_pd', 'iolink_isdu', 'opcua')),
        address             text,                   -- PD-positie, ISDU index/subindex of OPC UA NodeId
        raw_gradient        double precision,       -- documentatie IODD-omrekening: waarde = ruw * gradient + offset
        raw_offset          double precision,
        read_interval_ms    integer,                -- hoe vaak de koppeling uitleest vóór de minuutaggregatie
        warn_low            double precision,
        warn_high           double precision,
        alarm_low           double precision,
        alarm_high          double precision,
        notify_on_increase  boolean NOT NULL DEFAULT false,  -- tellers: melden als de teller stijgt (bijv. kortsluitingen)
        description         text,
        UNIQUE (device_id, key)
    );

    -- ---------------------------------------------------------------------
    -- B. Meetwaarden: één rij per signaal per minuut (wordt hypertable)
    --    analog : min/avg/max over de minuut, last = laatste meting
    --    counter: last = tellerstand; max - min = toename binnen de minuut
    --    binary : avg = aandeel van de minuut dat het signaal 1 was
    --    state  : last = laatste status, max = ergste status in de minuut
    -- ---------------------------------------------------------------------
    CREATE TABLE measurement_1m (
        time       timestamptz NOT NULL,     -- begin van de minuut
        signal_id  integer NOT NULL REFERENCES signal(id),
        min        double precision,
        avg        double precision,
        max        double precision,
        last       double precision,
        samples    integer NOT NULL,         -- aantal metingen in de minuut (kwaliteit/volledigheid)
        PRIMARY KEY (signal_id, time)
    );

    -- ---------------------------------------------------------------------
    -- C. Apparaatdiagnose
    -- ---------------------------------------------------------------------
    -- IO-Link EventCodes (IO-Link Interface Spec, bijlage D) + leverancierscodes
    CREATE TABLE event_code (
        code         integer PRIMARY KEY,
        code_hex     text GENERATED ALWAYS AS ('0x' || upper(lpad(to_hex(code), 4, '0'))) STORED,
        description  text NOT NULL,
        action       text
    );

    -- Eén rij per event: appears -> start_time, disappears -> end_time. Single-shot: end_time = start_time.
    CREATE TABLE device_event (
        id          bigserial PRIMARY KEY,
        device_id   integer NOT NULL REFERENCES device(id),
        code        integer NOT NULL,           -- geen FK: onbekende leverancierscodes moeten ook opgeslagen kunnen worden
        event_type  text NOT NULL CHECK (event_type IN ('notification', 'warning', 'error')),
        start_time  timestamptz NOT NULL,
        end_time    timestamptz,                -- NULL = nog actief
        details     text
    );
    CREATE INDEX ON device_event (start_time DESC);
    CREATE INDEX ON device_event (device_id) WHERE end_time IS NULL;

    -- Automatisch gedetecteerde parameterwijzigingen (koppeling leest parameters periodiek uit)
    CREATE TABLE parameter_change (
        id            bigserial PRIMARY KEY,
        time          timestamptz NOT NULL,
        device_id     integer NOT NULL REFERENCES device(id),
        parameter     text NOT NULL,
        iol_index     integer,
        iol_subindex  integer,
        old_value     text,
        new_value     text NOT NULL,
        source        text NOT NULL DEFAULT 'auto' CHECK (source IN ('auto', 'manual'))
    );
    CREATE INDEX ON parameter_change (time DESC);
    CREATE INDEX ON parameter_change (device_id, parameter, time DESC);

    -- ---------------------------------------------------------------------
    -- D. Procesgebeurtenissen (per gebeurtenis opgeslagen)
    -- ---------------------------------------------------------------------
    CREATE TABLE product (
        code                text PRIMARY KEY,
        description         text NOT NULL,
        nominal_cycle_s     real NOT NULL,
        target_per_hour     integer NOT NULL,
        blank_thickness_mm  real NOT NULL
    );

    CREATE TABLE machine_state (
        time     timestamptz NOT NULL,
        state    text NOT NULL CHECK (state IN ('PRODUCTIE', 'STORING', 'STILSTAND', 'OMSTELLEN', 'KALIBRATIE', 'UIT')),
        product  text REFERENCES product(code)
    );
    CREATE INDEX ON machine_state (time DESC);

    -- Eén rij per cyclus (per stuk) – wordt hypertable
    CREATE TABLE cycle (
        time          timestamptz NOT NULL,
        product       text,
        cycle_time_s  real,
        good          boolean,      -- false = afkeur
        blank_ok      boolean       -- false = lege cyclus (geen blank)
    );

    CREATE TABLE alarm_def (
        code      text PRIMARY KEY,
        source    text NOT NULL,       -- PLC of tag van het apparaat
        message   text NOT NULL,       -- tekst voor de operator
        action    text NOT NULL,       -- "wat te doen"
        category  text NOT NULL
    );

    CREATE TABLE alarm (
        id          bigserial PRIMARY KEY,
        code        text NOT NULL REFERENCES alarm_def(code),
        start_time  timestamptz NOT NULL,
        end_time    timestamptz
    );
    CREATE INDEX ON alarm (start_time DESC);
    CREATE INDEX ON alarm (end_time) WHERE end_time IS NULL;

    CREATE TABLE calibration_param (
        param       text PRIMARY KEY,
        name        text NOT NULL,
        unit        text NOT NULL,
        sort_order  integer NOT NULL
    );

    CREATE TABLE calibration_reference (
        product    text REFERENCES product(code),
        param      text REFERENCES calibration_param(param),
        value      real NOT NULL,
        tolerance  real NOT NULL,
        updated    timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (product, param)
    );

    CREATE TABLE calibration (
        id                bigserial PRIMARY KEY,
        product           text REFERENCES product(code),
        start_time        timestamptz NOT NULL,
        end_time          timestamptz,
        reason            text,        -- Opstart, Productwissel, Na storing
        attempts          integer,
        first_time_right  boolean,
        scrap             integer
    );
    CREATE INDEX ON calibration (start_time DESC);

    CREATE TABLE calibration_attempt (
        id              bigserial PRIMARY KEY,
        calibration_id  bigint REFERENCES calibration(id),
        attempt_nr      integer NOT NULL,
        time            timestamptz NOT NULL,
        product         text REFERENCES product(code),
        result          text NOT NULL CHECK (result IN ('OK', 'NOK')),
        scrap           integer
    );
    CREATE INDEX ON calibration_attempt (time DESC);
    CREATE INDEX ON calibration_attempt (product, time DESC);

    CREATE TABLE calibration_value (
        attempt_id  bigint REFERENCES calibration_attempt(id),
        param       text REFERENCES calibration_param(param),
        value       real NOT NULL,
        PRIMARY KEY (attempt_id, param)
    );

    CREATE TABLE maintenance_log (
        time       timestamptz NOT NULL,
        device_id  integer REFERENCES device(id),   -- leeg als het geen geregistreerd apparaat betreft
        asset      text NOT NULL,
        action     text NOT NULL
    );
    CREATE INDEX ON maintenance_log (time DESC);

    -- ---------------------------------------------------------------------
    -- E. Views en functies
    -- ---------------------------------------------------------------------
    -- Signaal + apparaat in één view (basis voor vrijwel alle dashboardqueries)
    CREATE VIEW v_signal AS
    SELECT s.id AS signal_id, s.key, s.name AS signal_name, s.unit, s.kind,
           s.warn_low, s.warn_high, s.alarm_low, s.alarm_high, s.notify_on_increase,
           d.id AS device_id, d.tag, d.name AS device_name, d.device_class, d.serial_number,
           d.rated_life_cycles, d.installed_at, d.removed_at,
           (d.removed_at IS NULL) AS is_current,
           d.tag || CASE WHEN d.serial_number IS NOT NULL THEN ' (' || d.serial_number || ')' ELSE '' END AS device_label
    FROM signal s
    JOIN device d ON d.id = s.device_id;

    -- Laatste minuutwaarde per signaal
    CREATE VIEW v_signal_latest AS
    SELECT v.*, m.time, m.min, m.avg, m.max, m.last, m.samples
    FROM v_signal v
    CROSS JOIN LATERAL (
        SELECT * FROM measurement_1m m WHERE m.signal_id = v.signal_id ORDER BY m.time DESC LIMIT 1
    ) m;

    -- Apparaat vervangen: oud apparaat afmelden, nieuw apparaat aanmaken en de signalen
    -- (incl. grenswaarden) kopiëren. Onderliggende apparaten verhuizen mee.
    CREATE FUNCTION fn_replace_device(
        p_old_id integer, p_serial text, p_firmware text DEFAULT NULL,
        p_at timestamptz DEFAULT now(), p_reason text DEFAULT NULL)
    RETURNS integer LANGUAGE plpgsql AS $$
    DECLARE
        v_new_id integer;
    BEGIN
        UPDATE device SET removed_at = p_at, removal_reason = p_reason
        WHERE id = p_old_id AND removed_at IS NULL;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Apparaat % bestaat niet of is al verwijderd', p_old_id;
        END IF;

        INSERT INTO device (parent_id, tag, name, device_class, vendor, model, serial_number,
                            firmware_version, hardware_version, iodd_version, iol_vendor_id,
                            iol_device_id, rated_life_cycles, installed_at)
        SELECT parent_id, tag, name, device_class, vendor, model, p_serial,
               coalesce(p_firmware, firmware_version), hardware_version, iodd_version, iol_vendor_id,
               iol_device_id, rated_life_cycles, p_at
        FROM device WHERE id = p_old_id
        RETURNING id INTO v_new_id;

        INSERT INTO signal (device_id, key, name, unit, kind, source, address, raw_gradient, raw_offset,
                            read_interval_ms, warn_low, warn_high, alarm_low, alarm_high,
                            notify_on_increase, description)
        SELECT v_new_id, key, name, unit, kind, source, address, raw_gradient, raw_offset,
               read_interval_ms, warn_low, warn_high, alarm_low, alarm_high,
               notify_on_increase, description
        FROM signal WHERE device_id = p_old_id;

        UPDATE device SET parent_id = v_new_id WHERE parent_id = p_old_id AND removed_at IS NULL;

        INSERT INTO maintenance_log (time, device_id, asset, action)
        SELECT p_at, v_new_id, tag, 'Apparaat vervangen' || coalesce(': ' || p_reason, '')
        FROM device WHERE id = v_new_id;

        RETURN v_new_id;
    END;
    $$;

    -- Begin van de huidige 8-uursdienst (06-14, 14-22, 22-06, Europe/Amsterdam)
    CREATE FUNCTION fn_shift_start(ts timestamptz DEFAULT now())
    RETURNS timestamptz LANGUAGE sql STABLE AS $$
        SELECT (date_trunc('day', (ts AT TIME ZONE 'Europe/Amsterdam') - interval '6 hours')
                + interval '6 hours'
                + floor(extract(epoch FROM ((ts AT TIME ZONE 'Europe/Amsterdam') - interval '6 hours')
                        - date_trunc('day', (ts AT TIME ZONE 'Europe/Amsterdam') - interval '6 hours'))
                        / (8 * 3600)) * interval '8 hours'
               ) AT TIME ZONE 'Europe/Amsterdam';
    $$;

    -- Statusintervallen binnen [t0, t1), afgekapt op de grenzen
    CREATE FUNCTION fn_state_intervals(t0 timestamptz, t1 timestamptz)
    RETURNS TABLE (state text, product text, start_time timestamptz, end_time timestamptz, dur interval)
    LANGUAGE sql STABLE AS $$
        WITH s AS (
            SELECT ms.time, ms.state, ms.product,
                   lead(ms.time) OVER (ORDER BY ms.time) AS next_time
            FROM machine_state ms
            WHERE ms.time < t1
              AND ms.time >= coalesce((SELECT max(time) FROM machine_state WHERE time <= t0), '-infinity')
        )
        SELECT s.state, s.product,
               greatest(s.time, t0),
               least(coalesce(s.next_time, now()), t1),
               least(coalesce(s.next_time, now()), t1) - greatest(s.time, t0)
        FROM s
        WHERE least(coalesce(s.next_time, now()), t1) > greatest(s.time, t0);
   $$;
