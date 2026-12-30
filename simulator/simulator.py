"""
Simulator voor de Kerckhaert hoefijzerlijn (prototype dashboard).

Speelt de rol van de latere koppeling (Node-RED) en schrijft in
precies dezelfde tabellen:

  * sensorwaarden   -> measurement_1m: per signaal per minuut min/gem/max/laatste,
                       op basis van metingen elke seconde (live) of elke 5 s (historie)
  * IO-Link events  -> device_event   (bijv. 0x8C40 "reinigen", 0x7710 "kortsluiting")
  * parameters      -> parameter_change (schakelpunt OGD550 wijzigt bij kalibratie)
  * proces          -> machine_state, cycle, alarm, calibration*, maintenance_log
  * KPI-tellers PLC -> measurement_1m: cumulatieve tellers/timers uit GVL_KPI (zie KPI_SCHEMA.md)
  * apparaatbeheer  -> ventiel EB80-V1 wordt in de historie vervangen (fn_replace_device),
                       gereedschap wordt gewisseld bij einde levensduur of beschadiging

Bestanden:
  simulator.py  start, historie, herstart en live-lus
  line.py       het model van de lijn (status, productie, kalibratie, uitlezen)
  storage.py    schrijven naar de database en minuutaggregatie
  records.py    alarmen, kalibraties, events, ventielen en gereedschap
  config.py     omgevingsvariabelen en lijnparameters

Werking:
  1. Lege database: eerst HISTORY_DAYS historie aanmaken.
  2. Daarna live meedraaien.

Ingebouwde verbanden (SIMULATIE-aannames, geen echte lijngegevens):
  * vuile lens OGD550 (lage reflectiviteit)  -> vaker A101 "geen blank" + IO-Link event 0x8C40
  * motor pers wordt langzaam warmer          -> vaker A205 "overbelast"
  * kalibratie "op het randje" van tolerantie -> meer afkeur daarna
  * ventiel V2: kortsluitingen in de laatste dagen (kabelprobleem)
  * KPI-tellers volgen dezelfde cycli: lege cyclus = lege persslag, kalibratiestuks = uitval,
    klemcilinder (V1) beweegt alleen met blank, DO_Ventiel = uitwerper (V2) bij elke slag
"""

import random
import sys
import time
from datetime import UTC, datetime, timedelta

import psycopg

import config as cfg
from line import Line
from storage import Buffer, Registry

# tabellen waarvan de simulator zelf de id's uitdeelt
ID_TABLES = ("alarm", "calibration", "calibration_attempt", "device_event")
FLUSH_INTERVAL = timedelta(hours=6)  # tijdens het aanmaken van de historie
STATE_INTERVAL = timedelta(minutes=1)  # live: status opnieuw doorgeven


def log(text):
    print(text, flush=True)


def connect():
    for _ in range(60):
        try:
            return psycopg.connect(cfg.DB_URL)
        except psycopg.OperationalError as e:
            log(f"Wachten op database... ({e.__class__.__name__})")
            time.sleep(2)
    sys.exit("Database niet bereikbaar")


# --------------------------------------------------------------------------
# Beginsituatie uit de database
# --------------------------------------------------------------------------
def create_line(conn, history_end):
    with conn.cursor() as cur:
        cur.execute("SELECT product, param, value, tolerance FROM calibration_reference")
        cal_refs = {(product, param): (value, tolerance) for product, param, value, tolerance in cur.fetchall()}
        last_ids = {}
        for table in ID_TABLES:
            cur.execute(f"SELECT coalesce(max(id), 0) FROM {table}")
            last_ids[table] = cur.fetchone()[0]
    return Line(conn, Buffer(), Registry(conn), cal_refs, last_ids, history_end)


def has_data(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM machine_state")
        return cur.fetchone()[0] > 0


def resume(line):
    """Herstart: tellers overnemen uit de database en open zaken afsluiten."""
    now = datetime.now(UTC)
    with line.conn.cursor() as cur:
        _restore_counters(cur, line)
        _restore_process(cur, line)
        cur.execute("SELECT least(%s, fn_last_contact())", (now,))
        _close_open_records(cur, cur.fetchone()[0])
        cur.execute("SELECT fn_mark_connection_gap(%s)", (now,))
        cur.execute("INSERT INTO machine_state VALUES (%s, 'UIT', %s)", (now, line.product))
    line.conn.commit()
    line.state = "UIT"
    line.history_end = now


def _restore_counters(cur, line):
    def latest(tag, key, default):
        cur.execute("SELECT last FROM v_signal_latest WHERE tag = %s AND key = %s AND is_current", (tag, key))
        row = cur.fetchone()
        return row[0] if row and row[0] is not None else default

    for tag, valve in line.valves.items():
        valve.cycles = int(latest(tag, "cycle_count", 0))
        valve.activation_s = float(latest(tag, "activation_time_s", 0))
        valve.short_circuits = int(latest(tag, "short_circuit_count", 0))
        valve.open_circuits = int(latest(tag, "open_circuit_count", 0))
    line.switch_ons = int(latest("EB80", "switch_on_count", cfg.SWITCH_ONS_START))
    line.aux_cnt = int(latest("EB80", "aux_supply_alarm_count", 0))
    line.iol_cnt = int(latest("EB80", "iol_supply_alarm_count", 0))
    line.ogd_hours = float(latest("OGD550", "operating_hours", cfg.OGD_HOURS_START))
    line.refl = float(latest("OGD550", "reflectivity_pct", 80))
    line.vfd_drift = 20.0
    for key, start in line.kpi.items():
        line.kpi[key] = float(latest("PLC", key, start))
    cur.execute("SELECT tag, slagen FROM v_tool_life")
    strokes = dict(cur.fetchall())
    for tag, tool in line.tools.items():
        tool.changes = int(latest(tag, "wissel_count", 0))
        tool.strokes = int(strokes.get(tag) or 0)


def _restore_process(cur, line):
    cur.execute("SELECT product FROM machine_state ORDER BY time DESC LIMIT 1")
    line.product = cur.fetchone()[0] or line.product
    cur.execute(
        "SELECT new_value FROM parameter_change WHERE parameter = %s ORDER BY time DESC LIMIT 1",
        (cfg.SWITCHPOINT_PARAM,),
    )
    row = cur.fetchone()
    line.ogd_sp = float(row[0]) if row else cfg.SWITCHPOINT_START


def _close_open_records(cur, end):
    """Wat nog openstond, eindigt bij het laatste contact: daarna is er niets meer gemeten."""
    close = "UPDATE {} SET end_time = greatest(start_time, %s){} WHERE end_time IS NULL"
    cur.execute(close.format("alarm", ""), (end,))
    cur.execute(close.format("device_event", ""), (end,))
    cur.execute(close.format("calibration", ", first_time_right = false"), (end,))


# --------------------------------------------------------------------------
# Historie
# --------------------------------------------------------------------------
def generate_history(line, end):
    start = end - timedelta(days=cfg.HISTORY_DAYS)
    log(f"Historie aanmaken: {cfg.HISTORY_DAYS:g} dagen vanaf {start:%Y-%m-%d %H:%M} UTC ...")
    t, last_flush, started = start, start, time.time()
    while t < end:
        line.step(t, 1.0)
        t += timedelta(seconds=1)
        if t - last_flush >= FLUSH_INTERVAL:
            line.buf.flush(line.conn)
            last_flush = t
    line.buf.flush(line.conn)
    log(f"Historie klaar in {time.time() - started:.0f} s")
    remove_connection_gaps(line.conn)
    reset_sequences(line.conn)
    refresh_aggregates()


def remove_connection_gaps(conn):
    """Tijdens het aanmaken van historie lijkt het voor de database alsof de verbinding weg is."""
    conn.execute("DELETE FROM machine_state WHERE state = 'GEEN VERBINDING'")
    conn.commit()


def reset_sequences(conn):
    with conn.cursor() as cur:
        for table in ID_TABLES:
            cur.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), greatest((SELECT max(id) FROM {table}), 1))"
            )
    conn.commit()


def refresh_aggregates():
    """Continuous aggregates vullen na het aanmaken van historie (alleen TimescaleDB)."""
    try:
        with psycopg.connect(cfg.DB_URL, autocommit=True) as conn:
            for view in ("measurement_1h", "cycle_1h"):
                conn.execute(f"CALL refresh_continuous_aggregate('{view}', NULL, NULL)")
        log("Continuous aggregates bijgewerkt")
    except psycopg.Error as e:
        log(f"Geen continuous aggregates bijgewerkt ({e.__class__.__name__}); geen TimescaleDB?")


# --------------------------------------------------------------------------
# Live
# --------------------------------------------------------------------------
def confirm_state(line, t):
    """Status elke minuut bevestigen, zoals Node-RED: herstelt GEEN VERBINDING na bijv. slaapstand van de computer."""
    line.conn.execute("SELECT fn_koppeling_write_state(%s, %s, %s)", (t, line.state, line.product))
    line.conn.commit()


def run_live(line):
    log(f"Live simulatie gestart (DEMO_EVENT_FACTOR={cfg.DEMO_EVENT_FACTOR:g})")
    line.live = True
    last = confirmed = datetime.now(UTC)
    while True:
        time.sleep(1.0 - (time.time() % 1.0))
        t = datetime.now(UTC)
        line.step(t, (t - last).total_seconds())
        last = t
        try:
            line.buf.flush(line.conn)
            if t - confirmed >= STATE_INTERVAL:
                confirm_state(line, t)
                confirmed = t
        except psycopg.Error as e:
            # bijv. dubbele minuutwaarde na een snelle herstart: batch overslaan i.p.v. blijven hangen
            log(f"Schrijffout, batch overgeslagen: {e}")
            line.buf.clear()
            try:
                line.conn.rollback()
            except psycopg.Error:
                line.conn = connect()


def main():
    if cfg.SEED:
        random.seed(int(cfg.SEED))
    conn = connect()
    now = datetime.now(UTC).replace(microsecond=0)
    line = create_line(conn, history_end=now)

    if has_data(conn):
        log("Bestaande data gevonden: geen historie aangemaakt, verder met live data.")
        resume(line)
    else:
        generate_history(line, end=now)

    if cfg.LIVE:
        run_live(line)
    else:
        line.agg.close()
        line.buf.flush(conn)


if __name__ == "__main__":
    main()
