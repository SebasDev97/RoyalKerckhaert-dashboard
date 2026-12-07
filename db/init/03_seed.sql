-- =====================================================================
-- Stam- en registratiegegevens (VOORBEELDWAARDEN – aanpassen aan de echte lijn)
--   * serienummers, firmwareversies en installatiedata zijn fictief
--   * adressen (ISDU index/subindex) EB80 volgens de EB80 IO-Link-handleiding
--   * OPC UA NodeIds zijn voorbeelden; de echte namen volgen uit het PLC-project
-- =====================================================================

-- ---------------------------------------------------------------------
-- Apparaten
-- ---------------------------------------------------------------------
INSERT INTO device (tag, name, device_class, vendor, model, serial_number, firmware_version,
                    hardware_version, iodd_version, iol_vendor_id, iol_device_id, rated_life_cycles, installed_at) VALUES
    ('IOL-MASTER', 'IO-Link master',          'iolink_master', 'ifm electronic', 'AL1306',        'SN-AL1306-0001', '2.1.10', 'AA', NULL,   NULL, NULL, NULL,     '2026-01-12 08:00+01'),
    ('PLC',        'Besturing lijn',          'plc',           'Hitachi',        'HX-CP1S08',     'SN-HX-0001',     '1.4.0',  NULL, NULL,   NULL, NULL, NULL,     '2026-01-12 08:00+01'),
    ('OGD550',     'Blankdetectie toevoer',   'iolink_device', 'ifm electronic', 'OGD550',        'SN-OGD-0001',    '1.3.2',  'AB', '1.1',  310,  NULL, NULL,     '2026-01-12 08:00+01'),
    ('EB80',       'Ventieleiland',           'iolink_device', 'Metal Work',     'EB 80 IO-Link', 'SN-EB80-0001',   '2.05',   NULL, '1.1',  1046, 64,   NULL,     '2026-01-12 08:00+01'),
    ('VFD1',       'Aandrijving pers',        'drive',         NULL,             NULL,            'SN-VFD1-0001',   NULL,     NULL, NULL,   NULL, NULL, NULL,     '2026-01-12 08:00+01'),
    ('VFD2',       'Aandrijving toevoer',     'drive',         NULL,             NULL,            'SN-VFD2-0001',   NULL,     NULL, NULL,   NULL, NULL, NULL,     '2026-01-12 08:00+01');

INSERT INTO device (parent_id, tag, name, device_class, vendor, model, serial_number, rated_life_cycles, installed_at)
SELECT d.id, v.tag, v.name, 'valve', 'Metal Work', 'EB 80 ventiel', v.serial, 50000000, '2026-01-12 08:00+01'
FROM device d,
     (VALUES ('EB80-V1', 'Ventiel V1 – klem blank', 'SN-V1-0001'),
             ('EB80-V2', 'Ventiel V2 – uitwerper',  'SN-V2-0001')) AS v(tag, name, serial)
WHERE d.tag = 'EB80';

-- ---------------------------------------------------------------------
-- Signalen
-- ---------------------------------------------------------------------
-- kolommen: tag, key, name, unit, kind, source, address, read_ms, warn_low, warn_high, alarm_low, alarm_high, notify_on_increase, description
INSERT INTO signal (device_id, key, name, unit, kind, source, address, read_interval_ms,
                    warn_low, warn_high, alarm_low, alarm_high, notify_on_increase, description)
SELECT d.id, s.key, s.name, s.unit, s.kind, s.source, s.address, s.read_ms,
       s.warn_low, s.warn_high, s.alarm_low, s.alarm_high, s.notify, s.descr
FROM (VALUES
    -- ifm OGD550 – cyclische procesdata (PDin)
    ('OGD550', 'distance_mm',      'Afstand blank',                 'mm', 'analog',  'iolink_pd',   'PDin: process value 1 (16 bit)',  1000, NULL::float8, NULL::float8, NULL::float8, NULL::float8, false, 'Alleen metingen waarbij een blank aanwezig is'),
    ('OGD550', 'reflectivity_pct', 'Reflectiviteit blank',          '%',  'analog',  'iolink_pd',   'PDin: process value 2 (16 bit)',  1000, 60,   NULL, 50,   NULL, false, 'Daalt bij een vervuilde lens; alleen metingen met blank aanwezig'),
    ('OGD550', 'blank_present',    'Blank aanwezig',                NULL, 'binary',  'iolink_pd',   'PDin: schakelinformatie OUT1',    1000, NULL, NULL, NULL, NULL, false, 'avg = aandeel van de minuut met blank'),
    ('OGD550', 'device_status',    'Apparaatstatus (NE 107)',       NULL, 'state',   'iolink_pd',   'PDin: device status (4 bit)',     1000, NULL, NULL, NULL, NULL, false, '0 OK, 1 onderhoud nodig, 2 buiten specificatie, 3 functiecontrole, 4 storing'),
    ('OGD550', 'operating_hours',  'Bedrijfsuren',                  'h',  'counter', 'iolink_isdu', 'ISDU: operating hours counter (zie IODD)', 60000, NULL, NULL, NULL, NULL, false, NULL),
    -- Metal Work EB80 – systeemdata (ISDU index 197)
    ('EB80',   'switch_on_count',        'Aantal inschakelingen',          NULL, 'counter', 'iolink_isdu', 'ISDU 197/1', 60000, NULL, NULL, NULL, NULL, false, NULL),
    ('EB80',   'aux_supply_alarm_count', 'Hulpvoeding buiten bereik',      NULL, 'counter', 'iolink_isdu', 'ISDU 197/2', 60000, NULL, NULL, NULL, NULL, true,  'Teller: aantal keer hulpvoeding buiten bereik'),
    ('EB80',   'iol_supply_alarm_count', 'IO-Link-voeding buiten bereik',  NULL, 'counter', 'iolink_isdu', 'ISDU 197/3', 60000, NULL, NULL, NULL, NULL, true,  'Teller: aantal keer IO-Link-voeding buiten bereik'),
    -- Frequentieregelaars (via PLC, OPC UA) – NodeIds zijn voorbeelden
    ('VFD1',   'frequency_hz',  'Frequentie',       'Hz', 'analog', 'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD1.rFrequency', 1000, NULL, NULL, NULL, NULL, false, NULL),
    ('VFD1',   'current_a',     'Motorstroom',      'A',  'analog', 'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD1.rCurrent',   1000, NULL, 19,   NULL, 22,   false, NULL),
    ('VFD1',   'torque_pct',    'Koppel',           '%',  'analog', 'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD1.rTorque',    1000, NULL, NULL, NULL, NULL, false, NULL),
    ('VFD1',   'power_kw',      'Vermogen',         'kW', 'analog', 'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD1.rPower',     1000, NULL, NULL, NULL, NULL, false, NULL),
    ('VFD1',   'motor_temp_c',  'Motortemperatuur', '°C', 'analog', 'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD1.rMotorTemp', 1000, NULL, 70,   NULL, 80,   false, NULL),
    ('VFD1',   'fault_code',    'Foutcode',         NULL, 'state',  'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD1.iFault',     1000, NULL, NULL, NULL, 1,    false, '0 = geen fout'),
    ('VFD2',   'frequency_hz',  'Frequentie',       'Hz', 'analog', 'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD2.rFrequency', 1000, NULL, NULL, NULL, NULL, false, NULL),
    ('VFD2',   'current_a',     'Motorstroom',      'A',  'analog', 'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD2.rCurrent',   1000, NULL, 5,    NULL, 6,    false, NULL),
    ('VFD2',   'torque_pct',    'Koppel',           '%',  'analog', 'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD2.rTorque',    1000, NULL, NULL, NULL, NULL, false, NULL),
    ('VFD2',   'power_kw',      'Vermogen',         'kW', 'analog', 'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD2.rPower',     1000, NULL, NULL, NULL, NULL, false, NULL),
    ('VFD2',   'motor_temp_c',  'Motortemperatuur', '°C', 'analog', 'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD2.rMotorTemp', 1000, NULL, 70,   NULL, 80,   false, NULL),
    ('VFD2',   'fault_code',    'Foutcode',         NULL, 'state',  'opcua', 'ns=4;s=|var|HX.Application.GVL_VFD2.iFault',     1000, NULL, NULL, NULL, 1,    false, '0 = geen fout')
) AS s(tag, key, name, unit, kind, source, address, read_ms, warn_low, warn_high, alarm_low, alarm_high, notify, descr)
JOIN device d ON d.tag = s.tag AND d.removed_at IS NULL;

-- Ventielen EB80: per ventiel ISDU-index 69 (V1), 70 (V2), ... subindex 1-5 (eerste stuurventiel)
INSERT INTO signal (device_id, key, name, unit, kind, source, address, read_interval_ms,
                    warn_high, alarm_high, notify_on_increase, description)
SELECT d.id, s.key, s.name, s.unit, s.kind, 'iolink_isdu',
       'ISDU ' || (68 + right(d.tag, 1)::int) || '/' || s.sub, 60000,
       s.warn_high, s.alarm_high, s.notify, s.descr
FROM device d
CROSS JOIN (VALUES
    ('cycle_count',         'Schakelcycli',                 NULL, 'counter', 4, 40000000::float8, 47500000::float8, false, 'Waarschuwing bij 80%, alarm bij 95% van de opgegeven levensduur'),
    ('activation_time_s',   'Activeringstijd',              's',  'counter', 5, NULL, NULL, false, NULL),
    ('short_circuit_count', 'Kortsluitingen',               NULL, 'counter', 2, NULL, NULL, true,  'Stijging wijst op kabel-, connector- of spoelprobleem'),
    ('open_circuit_count',  'Open circuit',                 NULL, 'counter', 3, NULL, NULL, true,  'Stijging wijst op kabelbreuk of losse connector'),
    ('life60_flag',         '60% levensduur overschreden',  NULL, 'binary',  1, NULL, NULL, false, 'Vlag van het EB80 zelf')
) AS s(key, name, unit, kind, sub, warn_high, alarm_high, notify, descr)
WHERE d.device_class = 'valve' AND d.removed_at IS NULL;

-- ---------------------------------------------------------------------
-- IO-Link EventCodes (selectie uit IO-Link Interface Spec, bijlage D – controleren met de IODD's)
-- ---------------------------------------------------------------------
INSERT INTO event_code (code, description, action) VALUES
    (x'4000'::int, 'Temperatuurfout – overbelasting',              'Belasting en koeling controleren'),
    (x'4210'::int, 'Apparaattemperatuur te hoog',                  'Omgevingstemperatuur en koeling controleren'),
    (x'4220'::int, 'Apparaattemperatuur te laag',                  'Omgevingstemperatuur controleren'),
    (x'5000'::int, 'Hardwarefout apparaat',                        'Apparaat vervangen'),
    (x'5100'::int, 'Algemene voedingsfout',                        'Voeding controleren'),
    (x'5110'::int, 'Primaire voedingsspanning te hoog',            'Voeding controleren'),
    (x'5111'::int, 'Primaire voedingsspanning te laag',            'Voeding en bekabeling controleren'),
    (x'6320'::int, 'Parameterfout',                                'Parameters controleren'),
    (x'7710'::int, 'Kortsluiting',                                 'Bekabeling en aangesloten spoel/actuator controleren'),
    (x'8C10'::int, 'Procesvariabele boven meetbereik',             'Montage en meetbereik controleren'),
    (x'8C30'::int, 'Procesvariabele onder meetbereik',             'Montage en meetbereik controleren'),
    (x'8C40'::int, 'Onderhoud nodig – reinigen',                   'Lens/sensor reinigen'),
    (x'8C42'::int, 'Onderhoud nodig – slijtdelen vervangen',       'Slijtdelen vervangen');

-- ---------------------------------------------------------------------
-- Producten, alarmteksten en kalibratie
-- ---------------------------------------------------------------------
INSERT INTO product VALUES
    ('VOOR-0',   'Voorijzer maat 0',   2.40, 1275,  8.0),
    ('VOOR-2',   'Voorijzer maat 2',   2.50, 1224,  8.0),
    ('ACHTER-0', 'Achterijzer maat 0', 2.45, 1250, 10.0),
    ('ACHTER-2', 'Achterijzer maat 2', 2.60, 1175, 10.0);

INSERT INTO alarm_def VALUES
    ('A101', 'OGD550', 'Geen blank gedetecteerd bij toevoer',        'Controleer toevoer en blankpositie. Komt het vaker terug: lens van de sensor reinigen.', 'Toevoer'),
    ('A102', 'PLC',    'Blank verkeerd gepositioneerd',              'Verwijder de blank en controleer de geleiding van de toevoer.',                        'Toevoer'),
    ('A120', 'PLC',    'Uitlijning matrijs buiten tolerantie',       'Machine opnieuw kalibreren volgens het kalibratiescherm.',                             'Kalibratie'),
    ('A205', 'VFD1',   'Pers-aandrijving overbelast',                'Motor laten afkoelen. Controleer smering en koeling. Meld bij de TD.',                 'Aandrijving'),
    ('A206', 'VFD2',   'Fout aandrijving toevoer',                   'Fout resetten. Bij herhaling de TD bellen.',                                           'Aandrijving'),
    ('A310', 'EB80',   'Ventiel V2 (uitwerper): kortsluiting spoel', 'Controleer kabel en connector van ventiel V2. Meld bij de TD.',                       'Pneumatiek'),
    ('A320', 'EB80',   'Hulpvoeding ventieleiland buiten bereik',    'Controleer de 24V-voeding van het ventieleiland.',                                    'Elektrisch'),
    ('A400', 'PLC',    'Noodstop ingedrukt',                         'Controleer de situatie, ontgrendel de noodstop en reset de machine.',                  'Veiligheid'),
    ('A410', 'PLC',    'Persluchtdruk te laag',                      'Controleer de persluchtvoorziening en de hoofdkraan.',                                 'Pneumatiek');

INSERT INTO calibration_param VALUES
    ('toevoer_pos',     'Toevoerpositie',                      'mm', 1),
    ('odp',             'Pers onderste dode punt',             'mm', 2),
    ('uitlijning_x',    'Uitlijning matrijs X',                'mm', 3),
    ('uitlijning_y',    'Uitlijning matrijs Y',                'mm', 4),
    ('ogd_schakelpunt', 'Schakelpunt blankdetectie (OGD550)',  'mm', 5);

INSERT INTO calibration_reference (product, param, value, tolerance) VALUES
    ('VOOR-0',   'toevoer_pos', 412.0, 0.50), ('VOOR-0',   'odp', 12.40, 0.10), ('VOOR-0',   'uitlijning_x', 0.00, 0.15), ('VOOR-0',   'uitlijning_y', 0.00, 0.15), ('VOOR-0',   'ogd_schakelpunt', 121.0, 1.5),
    ('VOOR-2',   'toevoer_pos', 436.0, 0.50), ('VOOR-2',   'odp', 12.40, 0.10), ('VOOR-2',   'uitlijning_x', 0.00, 0.15), ('VOOR-2',   'uitlijning_y', 0.00, 0.15), ('VOOR-2',   'ogd_schakelpunt', 121.0, 1.5),
    ('ACHTER-0', 'toevoer_pos', 418.0, 0.50), ('ACHTER-0', 'odp', 10.40, 0.10), ('ACHTER-0', 'uitlijning_x', 0.00, 0.15), ('ACHTER-0', 'uitlijning_y', 0.00, 0.15), ('ACHTER-0', 'ogd_schakelpunt', 120.0, 1.5),
    ('ACHTER-2', 'toevoer_pos', 442.0, 0.50), ('ACHTER-2', 'odp', 10.40, 0.10), ('ACHTER-2', 'uitlijning_x', 0.00, 0.15), ('ACHTER-2', 'uitlijning_y', 0.00, 0.15), ('ACHTER-2', 'ogd_schakelpunt', 120.0, 1.5);

-- ---------------------------------------------------------------------
-- KPI's: tellers en timers uit de PLC (GVL_KPI, zie plc/ en KPI_SCHEMA.md)
--   Alle tellers zijn cumulatief en persistent in de PLC; de dashboards rekenen
--   met de toename (fn_kpi_increase), zodat resets en herstarts geen data kosten.
--   NodeIds zijn PLACEHOLDERS: de echte namen volgen uit de Symbol Configuration.
-- ---------------------------------------------------------------------
INSERT INTO signal (device_id, key, name, unit, kind, source, address, read_interval_ms, description)
SELECT d.id, s.key, s.name, s.unit, s.kind, 'opcua',
       'ns=4;s=|var|HX.Application.GVL_KPI.' || s.var, 1000, s.descr
FROM device d
CROSS JOIN (VALUES
    ('kpi_goed_count',                'Goede stuks',                  NULL, 'counter', 'udGoed',                'Productsensor uitvoer (alleen goede stuks), R_TRIG'),
    ('kpi_uitval_count',              'Uitval',                       NULL, 'counter', 'udUitval',              'Afkeursensor uitvalgoot of HMI-knop, R_TRIG'),
    ('kpi_slag_automaat_count',       'Automaatslagen pers',          NULL, 'counter', 'udSlagAutomaat',        'Persslag met materiaal in de matrijs (bemonsterd op de flank van Pers_Slag)'),
    ('kpi_slag_leeg_count',           'Lege slagen pers',             NULL, 'counter', 'udSlagLeeg',            'Persslag zonder materiaal in de matrijs'),
    ('kpi_cilinder_slagen_count',     'Cilinderslagen',               NULL, 'counter', 'udCilinderSlagen',      'Volledige cyclus uit -> in (eindstandsensoren)'),
    ('kpi_ventiel_schakelingen_count','Ventielbewegingen',            NULL, 'counter', 'udVentielSchakelingen', 'R_TRIG op de uitgang DO_Ventiel'),
    ('kpi_gepland_s',                 'Geplande productietijd',       's',  'counter', 'udGeplandS',            'Seconden met Gepland_Productie = TRUE'),
    ('kpi_draai_s',                   'Draaitijd',                    's',  'counter', 'udDraaiS',              'Seconden gepland én in productie (kalibratie telt niet mee)'),
    ('kpi_stil_gepland_s',            'Geplande stilstand',           's',  'counter', 'udStilGeplandS',        'Seconden gepland en stil door omstellen, kalibratie of onderhoud'),
    ('kpi_stil_ongepland_s',          'Ongeplande stilstand',         's',  'counter', 'udStilOngeplandS',      'Seconden gepland en stil door storing of stilstand'),
    ('kpi_actief_s',                  'Draaitijd hoofdmotor',         's',  'counter', 'udActiefS',             'Seconden met Machine_Active = TRUE (hoofdmotor/hydrauliek aan)'),
    ('kpi_gepland',                   'Geplande productie',           NULL, 'binary',  'xGeplandProductie',     'avg = aandeel van de minuut met Gepland_Productie')
) AS s(key, name, unit, kind, var, descr)
WHERE d.tag = 'PLC' AND d.removed_at IS NULL;

-- Gereedschap. rated_life_cycles = max. toegestane persslagen: VOORBEELDWAARDEN, nog niet bekend.
-- NULL = onbekend (dashboard toont dan geen levensduur en er gaat geen alert af).
-- Een wissel registreer je met fn_replace_device(); de koppeling doet dat zodra wissel_count stijgt.
INSERT INTO device (tag, name, device_class, serial_number, rated_life_cycles, installed_at) VALUES
    ('MATRIJS-BOVEN', 'Bovenmatrijs pers', 'tool', 'SN-MB-0001', 750000, '2026-01-12 08:00+01'),
    ('MATRIJS-ONDER', 'Ondermatrijs pers', 'tool', 'SN-MO-0001', 750000, '2026-01-12 08:00+01'),
    ('STEMPEL',       'Ponsstempel',       'tool', 'SN-ST-0001', 320000, '2026-01-12 08:00+01');

INSERT INTO signal (device_id, key, name, unit, kind, source, address, read_interval_ms, description)
SELECT d.id, 'wissel_count', 'Gereedschapswissels', NULL, 'counter', 'opcua',
       'ns=4;s=|var|HX.Application.GVL_KPI.audGereedschapWissel[' || g.slot || ']', 1000,
       'Telt de HMI-melding "gereedschap gewisseld" (slot ' || g.slot || ')'
FROM device d
JOIN (VALUES ('MATRIJS-BOVEN', 1), ('MATRIJS-ONDER', 2), ('STEMPEL', 3)) AS g(tag, slot) ON g.tag = d.tag
WHERE d.removed_at IS NULL;
