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

import math
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import psycopg

TZ = ZoneInfo("Europe/Amsterdam")
DB_URL = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/lijn")
HISTORY_DAYS = float(os.environ.get("HISTORY_DAYS", "14"))
LIVE = os.environ.get("LIVE", "1") == "1"
LIVE_IGNORE_SCHEDULE = os.environ.get("LIVE_IGNORE_SCHEDULE", "1") == "1"
DEMO_EVENT_FACTOR = float(os.environ.get("DEMO_EVENT_FACTOR", "4"))
SEED = os.environ.get("SEED")
if SEED:
    random.seed(int(SEED))

# --------------------------------------------------------------------------
# Lijnparameters (aannames voor de simulatie)
# --------------------------------------------------------------------------
PRODUCTS = {
    "VOOR-0": dict(ct=2.40, thickness=8.0, p_ok=0.60),
    "VOOR-2": dict(ct=2.50, thickness=8.0, p_ok=0.50),
    "ACHTER-0": dict(ct=2.45, thickness=10.0, p_ok=0.45),
    "ACHTER-2": dict(ct=2.60, thickness=10.0, p_ok=0.35),
}
SENSOR_BASE_MM = 125.0
CAL_PARAMS = ["toevoer_pos", "odp", "uitlijning_x", "uitlijning_y", "ogd_schakelpunt"]
FAIL_WEIGHTS = {
    "VOOR": {"uitlijning_x": 0.40, "toevoer_pos": 0.25, "odp": 0.20, "uitlijning_y": 0.10, "ogd_schakelpunt": 0.05},
    "ACHTER": {"odp": 0.35, "uitlijning_x": 0.30, "toevoer_pos": 0.20, "uitlijning_y": 0.10, "ogd_schakelpunt": 0.05},
}
# alarmcode: (kans per productie-uur, mediane duur in minuten)
ALARMS = {
    "A101": (0.30, 1.5),
    "A102": (0.25, 2.5),
    "A120": (0.04, 3.0),
    "A205": (0.01, 12.0),
    "A206": (0.05, 5.0),
    "A310": (0.15, 8.0),
    "A320": (0.01, 6.0),
    "A400": (0.04, 3.0),
    "A410": (0.03, 10.0),
}
STILSTAND_RATE, STILSTAND_MED = 0.12, 8.0
CHANGEOVER_PER_PROD_HOUR = 2.0 / 24.0
EV_CLEAN, EV_SHORT, EV_UNDERVOLT = 0x8C40, 0x7710, 0x5111
# indeling zoals tabel machine_state_category (05_kpi.sql) en de categorie-ingang van FB_KPI
STATE_CATEGORY = {
    "PRODUCTIE": "productie",
    "OMSTELLEN": "gepland",
    "KALIBRATIE": "gepland",
    "STORING": "ongepland",
    "STILSTAND": "ongepland",
    "UIT": "uit",
}
ACTIVE_STATES = ("PRODUCTIE", "KALIBRATIE", "STILSTAND")  # Machine_Active: hoofdmotor/hydrauliek aan
TOOLS = ("MATRIJS-BOVEN", "MATRIJS-ONDER", "STEMPEL")
# PLC-tellers (GVL_KPI): signaal-key -> beginstand (de PLC draait al langer)
KPI_START = {
    "kpi_goed_count": 4_812_000,
    "kpi_uitval_count": 21_400,
    "kpi_slag_automaat_count": 4_835_000,
    "kpi_slag_leeg_count": 26_100,
    "kpi_cilinder_slagen_count": 4_830_000,
    "kpi_ventiel_schakelingen_count": 4_861_000,
    "kpi_gepland_s": 15_100_000,
    "kpi_draai_s": 11_700_000,
    "kpi_stil_gepland_s": 2_100_000,
    "kpi_stil_ongepland_s": 1_300_000,
    "kpi_actief_s": 13_900_000,
}


def lognorm_minutes(median):
    return median * math.exp(random.gauss(0, 0.6)) * 60.0


def minute_of(t):
    return t.replace(second=0, microsecond=0)


# --------------------------------------------------------------------------
class Buffer:
    """Verzamelt rijen en schrijft ze in één transactie weg."""

    COLS = {
        "machine_state": "time, state, product",
        "cycle": "time, product, cycle_time_s, good, blank_ok",
        "measurement_1m": "time, signal_id, min, avg, max, last, samples",
        "calibration_attempt": "id, calibration_id, attempt_nr, time, product, result, scrap",
        "calibration_value": "attempt_id, param, value",
        "parameter_change": "time, device_id, parameter, iol_index, iol_subindex, old_value, new_value, source",
        "maintenance_log": "time, device_id, asset, action",
    }

    def __init__(self):
        self.rows = {k: [] for k in self.COLS}
        self.new = {"alarm": [], "calibration": [], "device_event": []}
        self.end = {"alarm": [], "calibration": [], "device_event": []}

    def flush(self, conn):
        with conn.cursor() as cur:
            if self.new["calibration"]:
                cur.executemany(
                    "INSERT INTO calibration (id, product, start_time, end_time, reason, attempts, first_time_right, scrap)"
                    " VALUES (%(id)s, %(product)s, %(start)s, %(end)s, %(reason)s, %(attempts)s, %(ftr)s, %(scrap)s)",
                    self.new["calibration"],
                )
            for table, cols in self.COLS.items():
                if self.rows[table]:
                    with cur.copy(f"COPY {table} ({cols}) FROM STDIN") as cp:
                        for r in self.rows[table]:
                            cp.write_row(r)
            if self.end["calibration"]:
                cur.executemany(
                    "UPDATE calibration SET end_time=%(end)s, attempts=%(attempts)s, "
                    "first_time_right=%(ftr)s, scrap=%(scrap)s WHERE id=%(id)s",
                    self.end["calibration"],
                )
            if self.new["alarm"]:
                cur.executemany(
                    "INSERT INTO alarm (id, code, start_time, end_time) VALUES (%(id)s, %(code)s, %(start)s, %(end)s)",
                    self.new["alarm"],
                )
            if self.end["alarm"]:
                cur.executemany("UPDATE alarm SET end_time=%(end)s WHERE id=%(id)s", self.end["alarm"])
            if self.new["device_event"]:
                cur.executemany(
                    "INSERT INTO device_event (id, device_id, code, event_type, start_time, end_time, details)"
                    " VALUES (%(id)s, %(device_id)s, %(code)s, %(type)s, %(start)s, %(end)s, %(details)s)",
                    self.new["device_event"],
                )
            if self.end["device_event"]:
                cur.executemany("UPDATE device_event SET end_time=%(end)s WHERE id=%(id)s", self.end["device_event"])
        conn.commit()
        for k in self.rows:
            self.rows[k].clear()
        for d in (self.new, self.end):
            for k in d:
                d[k].clear()

    def clear(self):
        for k in self.rows:
            self.rows[k].clear()
        for d in (self.new, self.end):
            for k in d:
                d[k].clear()

    def open_record(self, kind, rec):
        self.new[kind].append(rec)

    def close_record(self, kind, rec, t):
        rec["end"] = t
        if not any(r is rec for r in self.new[kind]):
            self.end[kind].append(rec)


# --------------------------------------------------------------------------
class Registry:
    """Apparaten en signalen uit de database (alleen de nu geïnstalleerde)."""

    def __init__(self, conn):
        self.reload(conn)

    def reload(self, conn):
        with conn.cursor() as cur:
            cur.execute("SELECT tag, id, rated_life_cycles FROM device WHERE removed_at IS NULL")
            rows = cur.fetchall()
            self.device = {tag: i for tag, i, _ in rows}
            self.rated = {tag: r for tag, _, r in rows}
            cur.execute(
                "SELECT d.tag, s.key, s.id FROM signal s JOIN device d ON d.id = s.device_id WHERE d.removed_at IS NULL"
            )
            self.signal = {(tag, key): sid for tag, key, sid in cur.fetchall()}


class Aggregator:
    """Minuutaggregatie zoals de koppeling die later doet: min/gem/max/laatste/aantal."""

    def __init__(self, buf):
        self.buf, self.minute, self.acc = buf, None, {}

    def add(self, t, signal_id, value):
        if value is None:
            return
        m = minute_of(t)
        if self.minute is None:
            self.minute = m
        if m != self.minute:
            self.close()
            self.minute = m
        a = self.acc.get(signal_id)
        if a is None:
            self.acc[signal_id] = [value, value, value, value, 1]
        else:
            if value < a[0]:
                a[0] = value
            a[1] += value
            if value > a[2]:
                a[2] = value
            a[3] = value
            a[4] += 1

    def tick(self, t):
        if self.minute is not None and minute_of(t) != self.minute:
            self.close()
            self.minute = minute_of(t)

    def close(self):
        for sid, (mn, s, mx, last, n) in self.acc.items():
            self.buf.rows["measurement_1m"].append(
                (self.minute, sid, round(mn, 4), round(s / n, 4), round(mx, 4), round(last, 4), n)
            )
        self.acc.clear()


# --------------------------------------------------------------------------
class Line:
    def __init__(self, conn, buf, reg, refs, ids, history_end):
        self.conn, self.buf, self.reg, self.refs = conn, buf, reg, refs
        self.alarm_id, self.cal_id, self.att_id, self.event_id = ids
        self.history_end = history_end
        self.agg = Aggregator(buf)
        self.live = False

        self.state, self.product, self.until = None, "VOOR-0", None
        self.alarm = self.cal = None
        self.cal_quality = 0.3
        self.cycle_acc, self.next_ct = 0.0, PRODUCTS["VOOR-0"]["ct"]

        self.refl = 72.0
        self.vfd_drift = 5.0
        self.temp = {"VFD1": 24.0, "VFD2": 23.0}
        self.valves = {
            "EB80-V1": dict(cycles=18_200_000, act=18_200_000 * 1.45, sc=0, oc=1),
            "EB80-V2": dict(cycles=46_900_000, act=46_900_000 * 0.37, sc=0, oc=0),
        }
        self.switch_ons, self.aux_cnt, self.iol_cnt = 412, 3, 0
        self.ogd_hours = 6800.0
        self.ogd_sp = 121.0  # parameter: schakelpunt SP1 (mm)
        self.ev_clean = self.ev_short = self.ev_volt = None
        self.v1_replaced = False
        self.last_fast = self.last_slow = None
        self.kpi = {k: float(v) for k, v in KPI_START.items()}
        self.tools = {tag: dict(strokes=0, wissels=0) for tag in TOOLS}
        self.mo_replaced = False

    # ---------------------------------------------------------------- helpers
    def factor(self):
        return DEMO_EVENT_FACTOR if self.live else 1.0

    def schedule_on(self, t):
        if self.live and LIVE_IGNORE_SCHEDULE:
            return True
        lt = t.astimezone(TZ)
        wd, h = lt.weekday(), lt.hour
        return (wd == 0 and h >= 6) or (1 <= wd <= 3) or (wd == 4 and h < 22)

    def set_state(self, t, state, until=None):
        self.until = until
        if state != self.state:
            self.state = state
            self.buf.rows["machine_state"].append((t, state, self.product))

    def maintenance(self, t, tag, action):
        self.buf.rows["maintenance_log"].append((t, self.reg.device.get(tag), tag, action))

    # --------------------------------------------------------- IO-Link events
    def event_open(self, t, tag, code, etype, details=None):
        self.event_id += 1
        rec = dict(
            id=self.event_id, device_id=self.reg.device[tag], code=code, type=etype, start=t, end=None, details=details
        )
        self.buf.open_record("device_event", rec)
        return rec

    def event_close(self, t, rec):
        if rec:
            self.buf.close_record("device_event", rec, t)

    # ------------------------------------------------------------- alarmen
    def start_alarm(self, t, code, minutes_median):
        self.alarm_id += 1
        self.alarm = dict(id=self.alarm_id, code=code, start=t, end=None)
        self.buf.open_record("alarm", self.alarm)
        self.set_state(t, "STORING", t + timedelta(seconds=lognorm_minutes(minutes_median)))
        if code == "A310":
            self.valves["EB80-V2"]["sc"] += 1
            self.ev_short = self.event_open(t, "EB80", EV_SHORT, "error", "Ventiel V2, stuurventiel 1 (ISDU 70)")
            if self.valves["EB80-V2"]["sc"] == 2:
                self.maintenance(t, "EB80-V2", "Connector gecontroleerd en opnieuw aangedraaid")
        if code == "A320":
            self.aux_cnt += 1
            self.ev_volt = self.event_open(t, "EB80", EV_UNDERVOLT, "warning", "Hulpvoeding ventielen")

    def end_alarm(self, t):
        a = self.alarm
        self.buf.close_record("alarm", a, t)
        self.alarm = None
        if a["code"] == "A310":
            self.event_close(t, self.ev_short)
            self.ev_short = None
        if a["code"] == "A320":
            self.event_close(t, self.ev_volt)
            self.ev_volt = None
        return a["code"]

    # ---------------------------------------------------------- kalibratie
    def start_calibration(self, t, reason):
        self.cal_id += 1
        self.cal = dict(
            id=self.cal_id, product=self.product, start=t, end=None, reason=reason, attempts=0, ftr=None, scrap=0
        )
        self.buf.open_record("calibration", self.cal)
        self.set_state(t, "KALIBRATIE")
        self.until = t + timedelta(minutes=random.uniform(6, 18))

    def finish_attempt(self, t):
        c = self.cal
        c["attempts"] += 1
        n = c["attempts"]
        p = PRODUCTS[self.product]["p_ok"] + 0.12 * (n - 1) + (0.10 if c["reason"] == "Opstart" else 0)
        ok = n >= 6 or random.random() < min(p, 0.95)
        family = "VOOR" if self.product.startswith("VOOR") else "ACHTER"
        failing = set()
        if not ok:
            w = FAIL_WEIGHTS[family]
            k = 2 if random.random() < 0.2 else 1
            while len(failing) < k:
                failing.add(random.choices(list(w), weights=list(w.values()))[0])

        self.att_id += 1
        scrap = random.randint(1, 4) if ok else random.randint(3, 15)
        c["scrap"] += scrap
        # kalibratiestuks gaan door de pers en belanden in de uitvalgoot
        self._stroke(scrap, blank=True, good=False)
        self.buf.rows["calibration_attempt"].append(
            (self.att_id, c["id"], n, t, self.product, "OK" if ok else "NOK", scrap)
        )
        maxdev = 0.0
        for prm in CAL_PARAMS:
            ref, tol = self.refs[(self.product, prm)]
            dev = (
                (random.choice([-1, 1]) * random.uniform(1.15, 2.5))
                if prm in failing
                else max(-0.95, min(0.95, random.gauss(0, 0.38)))
            )
            maxdev = max(maxdev, abs(dev))
            value = round(ref + dev * tol, 3)
            self.buf.rows["calibration_value"].append((self.att_id, prm, value))
            if prm == "ogd_schakelpunt":
                self.set_ogd_switchpoint(t, round(value * 2) / 2)

        if ok:
            c["ftr"] = n == 1
            self.buf.close_record("calibration", c, t)
            self.cal = None
            self.cal_quality = maxdev
            self.set_state(t, "PRODUCTIE")
        else:
            self.until = t + timedelta(minutes=random.uniform(5, 12))

    def abort_calibration(self, t):
        if self.cal:
            self.cal["ftr"] = False
            self.buf.close_record("calibration", self.cal, t)
            self.cal = None

    def set_ogd_switchpoint(self, t, new):
        if abs(new - self.ogd_sp) >= 1.0:
            self.buf.rows["parameter_change"].append(
                (
                    t,
                    self.reg.device["OGD550"],
                    "Schakelpunt SP1 (mm)",
                    None,
                    None,
                    f"{self.ogd_sp:.1f}",
                    f"{new:.1f}",
                    "auto",
                )
            )
            self.ogd_sp = new

    # --------------------------------------------------- apparaatvervanging
    def replace_valve_v1(self, t):
        # de lopende minuut van het oude apparaat wordt gewoon afgesloten (eigen signal_id's)
        self.buf.flush(self.conn)
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT fn_replace_device(%s, %s, NULL, %s, %s)",
                (self.reg.device["EB80-V1"], "SN-V1-0002", t, "Luchtlekkage ventiel"),
            )
        self.conn.commit()
        self.reg.reload(self.conn)
        self.valves["EB80-V1"] = dict(cycles=0, act=0.0, sc=0, oc=0)
        self.v1_replaced = True

    def replace_tool(self, t, tag, reason):
        """Gereedschapswissel: HMI-melding -> wissel_count +1 -> koppeling roept fn_replace_device aan."""
        tool = self.tools[tag]
        tool["wissels"] += 1
        self.buf.flush(self.conn)
        with self.conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM device WHERE tag = %s", (tag,))
            n = cur.fetchone()[0] + 1
            cur.execute(
                "SELECT fn_replace_device(%s, %s, NULL, %s, %s)", (self.reg.device[tag], f"SN-{tag}-{n:04d}", t, reason)
            )
        self.conn.commit()
        self.reg.reload(self.conn)
        tool["strokes"] = 0

    # ---------------------------------------------------------------- stap
    def step(self, t, dt):
        hours = dt / 3600.0
        if not self.live and not self.v1_replaced and t >= self.history_end - timedelta(days=9):
            self.replace_valve_v1(t)
        if not self.live and not self.mo_replaced and t >= self.history_end - timedelta(days=6):
            self.mo_replaced = True
            self.replace_tool(t, "MATRIJS-ONDER", "Beschadiging matrijs")
        for tag, tool in self.tools.items():
            rated = self.reg.rated.get(tag)
            if rated and tool["strokes"] >= rated:
                self.replace_tool(t, tag, "Einde levensduur")

        if not self.schedule_on(t):
            if self.state != "UIT":
                if self.alarm:
                    self.end_alarm(t)
                self.abort_calibration(t)
                self.set_state(t, "UIT")
        else:
            if self.state in (None, "UIT"):
                self.switch_ons += 1
                if self.state == "UIT":
                    self.maintenance(t, "Pers", "Preventief onderhoud: smering en visuele inspectie")
                self.start_calibration(t, "Opstart")
            elif self.state == "PRODUCTIE":
                self._produce(t, dt)
                f = self.factor()
                for code, (rate, med) in ALARMS.items():
                    if code == "A310" and t < self.history_end - timedelta(days=4):
                        continue
                    if code == "A101" and self.refl < 60:
                        rate *= 4
                    if code == "A205" and self.temp["VFD1"] > 68:
                        rate += 0.3
                    if random.random() < rate * f * hours:
                        self.start_alarm(t, code, med)
                        break
                else:
                    if random.random() < STILSTAND_RATE * f * hours:
                        self.set_state(t, "STILSTAND", t + timedelta(seconds=lognorm_minutes(STILSTAND_MED)))
                    elif random.random() < CHANGEOVER_PER_PROD_HOUR * f * hours:
                        self.product = random.choice([p for p in PRODUCTS if p != self.product])
                        self.set_state(t, "OMSTELLEN", t + timedelta(minutes=random.uniform(10, 25)))
                self.refl -= 0.32 * hours
                self.vfd_drift += 0.08 * hours
            elif self.state == "STORING" and t >= self.until:
                code = self.end_alarm(t)
                if code == "A120":
                    self.start_calibration(t, "Na storing")
                else:
                    self.set_state(t, "PRODUCTIE")
            elif self.state == "STILSTAND" and t >= self.until:
                self.set_state(t, "PRODUCTIE")
            elif self.state == "OMSTELLEN" and t >= self.until:
                self.start_calibration(t, "Productwissel")
            elif self.state == "KALIBRATIE" and t >= self.until:
                self.finish_attempt(t)

        # lensvervuiling: IO-Link event bij < 55%, reinigen bij < 50%
        if self.refl < 55 and self.ev_clean is None:
            self.ev_clean = self.event_open(t, "OGD550", EV_CLEAN, "warning", "Signaalkwaliteit laag")
        if self.refl < 50:
            self.refl = random.uniform(90, 94)
            self.maintenance(t, "OGD550", "Lens gereinigd")
            self.event_close(t, self.ev_clean)
            self.ev_clean = None

        self.ogd_hours += hours
        self._kpi_timers(t, dt)
        self._thermal(dt)
        self._sample(t)

    def _kpi_timers(self, t, dt):
        """Bedrijfstijdtimers zoals FB_KPI in de PLC: alleen binnen geplande productietijd."""
        k = self.kpi
        if self.schedule_on(t):
            k["kpi_gepland_s"] += dt
            cat = STATE_CATEGORY.get(self.state)
            if cat == "productie":
                k["kpi_draai_s"] += dt
            elif cat == "gepland":
                k["kpi_stil_gepland_s"] += dt
            else:  # storing, stilstand of uit terwijl gepland
                k["kpi_stil_ongepland_s"] += dt
        if self.state in ACTIVE_STATES:
            k["kpi_actief_s"] += dt

    def _stroke(self, n=1, blank=True, good=True):
        """n persslagen: tellers zoals de PLC ze ziet (flank Pers_Slag + Materiaal_Aanwezig)."""
        k = self.kpi
        if blank:
            k["kpi_slag_automaat_count"] += n
            k["kpi_cilinder_slagen_count"] += n  # klemcilinder beweegt alleen met blank
            k["kpi_goed_count" if good else "kpi_uitval_count"] += n
        else:
            k["kpi_slag_leeg_count"] += n
        k["kpi_ventiel_schakelingen_count"] += n  # uitwerper bij elke slag
        for tool in self.tools.values():
            tool["strokes"] += n

    def _produce(self, t, dt):
        self.cycle_acc += dt
        while self.cycle_acc >= self.next_ct:
            self.cycle_acc -= self.next_ct
            ct = self.next_ct
            tc = t - timedelta(seconds=self.cycle_acc)
            good = random.random() > 0.003 + 0.03 * max(0.0, self.cal_quality - 0.5)
            blank_ok = random.random() > 0.005
            self.buf.rows["cycle"].append((tc, self.product, round(ct, 3), good, blank_ok))
            self._stroke(1, blank=blank_ok, good=good)
            if blank_ok:
                self.valves["EB80-V1"]["cycles"] += 1
                self.valves["EB80-V1"]["act"] += 0.6 * ct
            self.valves["EB80-V2"]["cycles"] += 1
            self.valves["EB80-V2"]["act"] += 0.15 * ct
            if random.random() < 0.008:
                self.next_ct = random.uniform(3.5, 8.0)
            else:
                self.next_ct = (
                    PRODUCTS[self.product]["ct"] + random.gauss(0, 0.035) + 0.004 * max(0, self.temp["VFD1"] - 60)
                )

    def _load(self):
        return {"PRODUCTIE": 1.0, "KALIBRATIE": 0.25}.get(self.state, 0.0)

    def _thermal(self, dt):
        load = self._load()
        for d, target in {"VFD1": 22 + load * (26 + self.vfd_drift), "VFD2": 22 + load * 16}.items():
            tau = 1200.0 if load > 0 else 1800.0
            self.temp[d] += (target - self.temp[d]) * (1 - math.exp(-dt / tau))

    # ----------------------------------------------- uitlezen -> minuutaggregaat
    def _sample(self, t):
        sig, add = self.reg.signal, self.agg.add
        self.agg.tick(t)
        fast_iv = 1 if self.live else 5
        if self.last_fast is None or (t - self.last_fast).total_seconds() >= fast_iv:
            self.last_fast = t
            load = self._load()
            # OGD550 (cyclische procesdata)
            p_present = 0.7 if self.state == "PRODUCTIE" else (0.4 if self.state == "KALIBRATIE" else 0.0)
            present = random.random() < p_present
            if present:
                add(
                    t,
                    sig[("OGD550", "distance_mm")],
                    SENSOR_BASE_MM - PRODUCTS[self.product]["thickness"] + random.gauss(0, 0.15),
                )
                add(t, sig[("OGD550", "reflectivity_pct")], self.refl + random.gauss(0, 1.5))
            add(t, sig[("OGD550", "blank_present")], 1.0 if present else 0.0)
            add(t, sig[("OGD550", "device_status")], 1.0 if self.refl < 55 else 0.0)
            # frequentieregelaars
            alarm = self.alarm["code"] if self.alarm else None
            n = 1 if load > 0 else 0.1
            for d in ("VFD1", "VFD2"):
                if d == "VFD1":
                    freq = 50.0 * load
                    cur = 0.3 + load * (15.5 + 0.08 * self.vfd_drift)
                    torque, power = load * 62, 0.05 + load * 7.2
                    fault = 205 if alarm == "A205" else 0
                else:
                    on = load >= 1
                    freq, cur = (35.0 if on else 0.0), 0.2 + (3.8 if on else 0)
                    torque, power = (48 if on else 0), 0.03 + (1.1 if on else 0)
                    fault = 206 if alarm == "A206" else 0
                add(t, sig[(d, "frequency_hz")], freq)
                add(t, sig[(d, "current_a")], max(0, cur + random.gauss(0, 0.6 * n)))
                add(t, sig[(d, "torque_pct")], max(0, torque + random.gauss(0, 4 * n)))
                add(t, sig[(d, "power_kw")], max(0, power + random.gauss(0, 0.3 * n)))
                add(t, sig[(d, "motor_temp_c")], self.temp[d] + random.gauss(0, 0.4))
                add(t, sig[(d, "fault_code")], float(fault))
            # KPI-tellers en -timers uit de PLC (OPC UA, elke seconde uitgelezen)
            for key, v in self.kpi.items():
                add(t, sig[("PLC", key)], float(int(v)))
            add(t, sig[("PLC", "kpi_gepland")], 1.0 if self.schedule_on(t) else 0.0)
            for tag, tool in self.tools.items():
                add(t, sig[(tag, "wissel_count")], float(tool["wissels"]))

        # acyclische tellers: één keer per minuut uitlezen
        if self.last_slow is None or minute_of(t) != minute_of(self.last_slow):
            self.last_slow = t
            add(t, sig[("OGD550", "operating_hours")], round(self.ogd_hours, 2))
            add(t, sig[("EB80", "switch_on_count")], self.switch_ons)
            add(t, sig[("EB80", "aux_supply_alarm_count")], self.aux_cnt)
            add(t, sig[("EB80", "iol_supply_alarm_count")], self.iol_cnt)
            for tag, v in self.valves.items():
                add(t, sig[(tag, "cycle_count")], v["cycles"])
                add(t, sig[(tag, "activation_time_s")], int(v["act"]))
                add(t, sig[(tag, "short_circuit_count")], v["sc"])
                add(t, sig[(tag, "open_circuit_count")], v["oc"])
                add(t, sig[(tag, "life60_flag")], 1.0 if v["cycles"] > 0.6 * (self.reg.rated.get(tag) or 5e7) else 0.0)


# --------------------------------------------------------------------------
def connect():
    for _ in range(60):
        try:
            return psycopg.connect(DB_URL)
        except psycopg.OperationalError as e:
            print(f"Wachten op database... ({e.__class__.__name__})", flush=True)
            time.sleep(2)
    sys.exit("Database niet bereikbaar")


def main():
    conn = connect()
    with conn.cursor() as cur:
        cur.execute("SELECT product, param, value, tolerance FROM calibration_reference")
        refs = {(p, k): (v, tol) for p, k, v, tol in cur.fetchall()}
        cur.execute("SELECT count(*) FROM machine_state")
        has_data = cur.fetchone()[0] > 0
        ids = []
        for tbl in ("alarm", "calibration", "calibration_attempt", "device_event"):
            cur.execute(f"SELECT coalesce(max(id), 0) FROM {tbl}")
            ids.append(cur.fetchone()[0])

    now = datetime.now(timezone.utc).replace(microsecond=0)
    buf = Buffer()
    reg = Registry(conn)
    line = Line(conn, buf, reg, refs, ids, history_end=now)

    if not has_data:
        start = now - timedelta(days=HISTORY_DAYS)
        print(f"Historie aanmaken: {HISTORY_DAYS:g} dagen vanaf {start:%Y-%m-%d %H:%M} UTC ...", flush=True)
        t, last_flush, t0 = start, start, time.time()
        while t < now:
            line.step(t, 1.0)
            t += timedelta(seconds=1)
            if (t - last_flush) >= timedelta(hours=6):
                buf.flush(conn)
                last_flush = t
        buf.flush(conn)
        print(f"Historie klaar in {time.time() - t0:.0f} s", flush=True)
        with conn.cursor() as cur:
            for tbl in ("alarm", "calibration", "calibration_attempt", "device_event"):
                cur.execute(
                    f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), greatest((SELECT max(id) FROM {tbl}), 1))"
                )
        conn.commit()
        refresh_aggregates()
    else:
        print("Bestaande data gevonden: geen historie aangemaakt, verder met live data.", flush=True)
        resume(conn, line)

    if not LIVE:
        line.agg.close()
        buf.flush(conn)
        return
    print(f"Live simulatie gestart (DEMO_EVENT_FACTOR={DEMO_EVENT_FACTOR:g})", flush=True)
    line.live = True
    last = datetime.now(timezone.utc)
    while True:
        time.sleep(1.0 - (time.time() % 1.0))
        t = datetime.now(timezone.utc)
        line.step(t, (t - last).total_seconds())
        last = t
        try:
            buf.flush(conn)
        except psycopg.Error as e:
            # bijv. dubbele minuutwaarde na een snelle herstart: batch overslaan i.p.v. blijven hangen
            print(f"Schrijffout, batch overgeslagen: {e}", flush=True)
            buf.clear()
            try:
                conn.rollback()
            except psycopg.Error:
                conn = connect()
                line.conn = conn


def resume(conn, line):
    """Herstart: tellers overnemen uit de database en open zaken afsluiten."""
    now = datetime.now(timezone.utc)

    def latest(tag, key, default):
        with conn.cursor() as cur:
            cur.execute("SELECT last FROM v_signal_latest WHERE tag = %s AND key = %s AND is_current", (tag, key))
            r = cur.fetchone()
        return r[0] if r and r[0] is not None else default

    for tag, v in line.valves.items():
        v.update(
            cycles=int(latest(tag, "cycle_count", 0)),
            act=float(latest(tag, "activation_time_s", 0)),
            sc=int(latest(tag, "short_circuit_count", 0)),
            oc=int(latest(tag, "open_circuit_count", 0)),
        )
    line.switch_ons = int(latest("EB80", "switch_on_count", 412))
    line.aux_cnt = int(latest("EB80", "aux_supply_alarm_count", 0))
    line.iol_cnt = int(latest("EB80", "iol_supply_alarm_count", 0))
    line.ogd_hours = float(latest("OGD550", "operating_hours", 6800))
    line.refl = float(latest("OGD550", "reflectivity_pct", 80))
    line.vfd_drift = 20.0
    line.v1_replaced = True
    line.mo_replaced = True
    for key in line.kpi:
        line.kpi[key] = float(latest("PLC", key, line.kpi[key]))
    with conn.cursor() as cur:
        cur.execute("SELECT tag, slagen FROM v_tool_life")
        strokes = dict(cur.fetchall())
    for tag, tool in line.tools.items():
        tool["wissels"] = int(latest(tag, "wissel_count", 0))
        tool["strokes"] = int(strokes.get(tag) or 0)
    with conn.cursor() as cur:
        cur.execute("SELECT product FROM machine_state ORDER BY time DESC LIMIT 1")
        line.product = cur.fetchone()[0] or line.product
        cur.execute(
            "SELECT new_value FROM parameter_change WHERE parameter = 'Schakelpunt SP1 (mm)' ORDER BY time DESC LIMIT 1"
        )
        r = cur.fetchone()
        line.ogd_sp = float(r[0]) if r else 121.0
        cur.execute("UPDATE alarm SET end_time = %s WHERE end_time IS NULL", (now,))
        cur.execute("UPDATE device_event SET end_time = %s WHERE end_time IS NULL", (now,))
        cur.execute("UPDATE calibration SET end_time = %s, first_time_right = false WHERE end_time IS NULL", (now,))
        cur.execute("INSERT INTO machine_state VALUES (%s, 'UIT', %s)", (now, line.product))
    conn.commit()
    line.state = "UIT"
    line.history_end = now


def refresh_aggregates():
    """Continuous aggregates vullen na het aanmaken van historie (alleen TimescaleDB)."""
    try:
        with psycopg.connect(DB_URL, autocommit=True) as c:
            for v in ("measurement_1h", "cycle_1h"):
                c.execute(f"CALL refresh_continuous_aggregate('{v}', NULL, NULL)")
        print("Continuous aggregates bijgewerkt", flush=True)
    except psycopg.Error as e:
        print(f"Geen continuous aggregates bijgewerkt ({e.__class__.__name__}); geen TimescaleDB?", flush=True)


if __name__ == "__main__":
    main()
