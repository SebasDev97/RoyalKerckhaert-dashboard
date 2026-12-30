"""Het model van de lijn: Line.step() zet de lijn een stap verder en leest de signalen uit."""

import math
import random
from datetime import timedelta

import config as cfg
from records import Alarm, Calibration, DeviceEvent, Tool, Valve
from storage import Aggregator, minute_of


def random_duration(median_minutes):
    """Lognormaal verdeelde duur rond de mediaan."""
    return timedelta(seconds=median_minutes * math.exp(random.gauss(0, 0.6)) * 60.0)


class Line:
    def __init__(self, conn, buf, reg, cal_refs, last_ids, history_end):
        self.conn, self.buf, self.reg = conn, buf, reg
        self.cal_refs = cal_refs  # (product, parameter) -> (referentie, tolerantie)
        self.last_ids = last_ids  # tabel -> laatst gebruikte id
        self.history_end = history_end
        self.agg = Aggregator(buf)
        self.live = False

        # proces
        self.state, self.product, self.until = None, cfg.START_PRODUCT, None
        self.alarm = self.cal = None
        self.cal_quality = 0.3  # grootste afwijking van de laatste goede kalibratie (x tolerantie)
        self.cycle_acc, self.next_ct = 0.0, cfg.PRODUCTS[cfg.START_PRODUCT].cycle_time_s

        # apparaten
        self.refl = 72.0
        self.ogd_hours = cfg.OGD_HOURS_START
        self.ogd_sp = cfg.SWITCHPOINT_START
        self.vfd_drift = 5.0
        self.temp = {"VFD1": 24.0, "VFD2": 23.0}
        self.valves = {
            "EB80-V1": Valve(cycles=18_200_000, activation_s=18_200_000 * 1.45, open_circuits=1),
            "EB80-V2": Valve(cycles=46_900_000, activation_s=46_900_000 * 0.37),
        }
        self.switch_ons, self.aux_cnt, self.iol_cnt = cfg.SWITCH_ONS_START, 3, 0
        self.ev_clean = self.ev_short = self.ev_volt = None  # open IO-Link events
        self.kpi = {key: float(start) for key, start in cfg.KPI_START.items()}
        self.tools = {tag: Tool() for tag in cfg.TOOLS}

        # vervangingen die één keer in de historie voorkomen, op volgorde van tijd
        self.planned_replacements = [
            (history_end - cfg.V1_REPLACED_BEFORE_END, self.replace_valve_v1),
            (history_end - cfg.TOOL_DAMAGED_BEFORE_END, self.replace_damaged_tool),
        ]
        self.last_fast = self.last_slow = None

    # ---------------------------------------------------------------- stap
    def step(self, t, dt):
        """Zet de lijn dt seconden verder, tot tijdstip t."""
        hours = dt / 3600.0
        self._replace_devices(t)
        self._advance_state(t, dt, hours)
        self._update_lens(t)
        self.ogd_hours += hours
        self._update_kpi_timers(t, dt)
        self._update_temperatures(dt)
        self._sample(t)

    # ---------------------------------------------------------------- helpers
    def schedule_on(self, t):
        """Productie van maandag 06:00 tot vrijdag 22:00."""
        if self.live and cfg.LIVE_IGNORE_SCHEDULE:
            return True
        local = t.astimezone(cfg.TZ)
        weekday, hour = local.weekday(), local.hour
        return (weekday == 0 and hour >= 6) or (1 <= weekday <= 3) or (weekday == 4 and hour < 22)

    def set_state(self, t, state, until=None):
        self.until = until
        if state != self.state:
            self.state = state
            self.buf.add("machine_state", t, state, self.product)

    def log_maintenance(self, t, tag, action):
        self.buf.add("maintenance_log", t, self.reg.device.get(tag), tag, action)

    def _next_id(self, table):
        self.last_ids[table] += 1
        return self.last_ids[table]

    def _load(self):
        return {"PRODUCTIE": 1.0, "KALIBRATIE": 0.25}.get(self.state, 0.0)

    # ----------------------------------------------------------- statusverloop
    def _advance_state(self, t, dt, hours):
        if not self.schedule_on(t):
            if self.state != "UIT":
                self._shut_down(t)
        elif self.state in (None, "UIT"):
            self._start_up(t)
        elif self.state == "PRODUCTIE":
            self._produce(t, dt)
            self._random_stop(t, hours)
            self.refl -= cfg.REFL_LOSS_PER_HOUR * hours
            self.vfd_drift += cfg.VFD_DRIFT_PER_HOUR * hours
        elif t >= self.until:
            self._finish_stop(t)

    def _shut_down(self, t):
        if self.alarm:
            self.end_alarm(t)
        self.abort_calibration(t)
        self.set_state(t, "UIT")

    def _start_up(self, t):
        self.switch_ons += 1
        if self.state == "UIT":
            self.log_maintenance(t, "Pers", "Preventief onderhoud: smering en visuele inspectie")
        self.start_calibration(t, "Opstart")

    def _finish_stop(self, t):
        """De storing, stilstand, omstelling of kalibratiepoging is klaar."""
        if self.state == "STORING":
            code = self.end_alarm(t)
            if code == "A120":
                self.start_calibration(t, "Na storing")
            else:
                self.set_state(t, "PRODUCTIE")
        elif self.state == "STILSTAND":
            self.set_state(t, "PRODUCTIE")
        elif self.state == "OMSTELLEN":
            self.start_calibration(t, "Productwissel")
        elif self.state == "KALIBRATIE":
            self.finish_attempt(t)

    def _random_stop(self, t, hours):
        """Laat tijdens productie af en toe een storing, stilstand of productwissel ontstaan."""
        factor = cfg.DEMO_EVENT_FACTOR if self.live else 1.0
        for code, (base_rate, median_minutes) in cfg.ALARMS.items():
            if code == "A310" and t < self.history_end - cfg.V2_SHORTS_BEFORE_END:
                continue
            if random.random() < self._alarm_rate(code, base_rate) * factor * hours:
                self.start_alarm(t, code, median_minutes)
                return
        if random.random() < cfg.STILSTAND_RATE * factor * hours:
            self.set_state(t, "STILSTAND", t + random_duration(cfg.STILSTAND_MED))
        elif random.random() < cfg.CHANGEOVER_PER_PROD_HOUR * factor * hours:
            self.product = random.choice([p for p in cfg.PRODUCTS if p != self.product])
            self.set_state(t, "OMSTELLEN", t + timedelta(minutes=random.uniform(10, 25)))

    def _alarm_rate(self, code, base_rate):
        if code == "A101" and self.refl < cfg.REFL_POOR:
            return base_rate * 4
        if code == "A205" and self.temp["VFD1"] > cfg.VFD1_HOT_C:
            return base_rate + 0.3
        return base_rate

    # --------------------------------------------------------------- productie
    def _produce(self, t, dt):
        self.cycle_acc += dt
        while self.cycle_acc >= self.next_ct:
            self.cycle_acc -= self.next_ct
            self._finish_cycle(t - timedelta(seconds=self.cycle_acc), self.next_ct)
            self.next_ct = self._draw_cycle_time()

    def _finish_cycle(self, t, cycle_time):
        good = random.random() > 0.003 + 0.03 * max(0.0, self.cal_quality - 0.5)
        blank_ok = random.random() > 0.005
        self.buf.add("cycle", t, self.product, round(cycle_time, 3), good, blank_ok)
        self._count_strokes(1, blank=blank_ok, good=good)
        clamp, ejector = self.valves["EB80-V1"], self.valves["EB80-V2"]
        if blank_ok:
            clamp.cycles += 1
            clamp.activation_s += 0.6 * cycle_time
        ejector.cycles += 1
        ejector.activation_s += 0.15 * cycle_time

    def _draw_cycle_time(self):
        if random.random() < 0.008:  # micro-stop
            return random.uniform(3.5, 8.0)
        nominal = cfg.PRODUCTS[self.product].cycle_time_s
        return nominal + random.gauss(0, 0.035) + 0.004 * max(0, self.temp["VFD1"] - 60)

    def _count_strokes(self, n, blank, good):
        """n persslagen: tellers zoals de PLC ze ziet (flank Pers_Slag + Materiaal_Aanwezig)."""
        kpi = self.kpi
        if blank:
            kpi["kpi_slag_automaat_count"] += n
            kpi["kpi_cilinder_slagen_count"] += n  # klemcilinder beweegt alleen met blank
            kpi["kpi_goed_count" if good else "kpi_uitval_count"] += n
        else:
            kpi["kpi_slag_leeg_count"] += n
        kpi["kpi_ventiel_schakelingen_count"] += n  # uitwerper bij elke slag
        for tool in self.tools.values():
            tool.strokes += n

    # --------------------------------------------------------- IO-Link events
    def open_event(self, t, tag, code, event_type, details):
        event = DeviceEvent(self._next_id("device_event"), self.reg.device[tag], code, event_type, t, details)
        self.buf.open_record("device_event", event)
        return event

    def close_event(self, t, event):
        if event:
            self.buf.close_record("device_event", event, t)

    # ------------------------------------------------------------- alarmen
    def start_alarm(self, t, code, median_minutes):
        self.alarm = Alarm(self._next_id("alarm"), code, t)
        self.buf.open_record("alarm", self.alarm)
        self.set_state(t, "STORING", t + random_duration(median_minutes))
        if code == "A310":
            valve = self.valves["EB80-V2"]
            valve.short_circuits += 1
            self.ev_short = self.open_event(t, "EB80", cfg.EV_SHORT, "error", "Ventiel V2, stuurventiel 1 (ISDU 70)")
            if valve.short_circuits == 2:
                self.log_maintenance(t, "EB80-V2", "Connector gecontroleerd en opnieuw aangedraaid")
        elif code == "A320":
            self.aux_cnt += 1
            self.ev_volt = self.open_event(t, "EB80", cfg.EV_UNDERVOLT, "warning", "Hulpvoeding ventielen")

    def end_alarm(self, t):
        """Sluit het lopende alarm (en het bijbehorende IO-Link event) en geeft de alarmcode terug."""
        code = self.alarm.code
        self.buf.close_record("alarm", self.alarm, t)
        self.alarm = None
        if code == "A310":
            self.close_event(t, self.ev_short)
            self.ev_short = None
        elif code == "A320":
            self.close_event(t, self.ev_volt)
            self.ev_volt = None
        return code

    # ---------------------------------------------------------- kalibratie
    def start_calibration(self, t, reason):
        self.cal = Calibration(self._next_id("calibration"), self.product, t, reason)
        self.buf.open_record("calibration", self.cal)
        self.set_state(t, "KALIBRATIE", t + timedelta(minutes=random.uniform(6, 18)))

    def finish_attempt(self, t):
        cal = self.cal
        cal.attempts += 1
        ok = self._attempt_succeeds(cal)
        failing = set() if ok else self._draw_failing_params()

        attempt_id = self._next_id("calibration_attempt")
        scrap = random.randint(1, 4) if ok else random.randint(3, 15)
        cal.scrap += scrap
        # kalibratiestuks gaan door de pers en belanden in de uitvalgoot
        self._count_strokes(scrap, blank=True, good=False)
        result = "OK" if ok else "NOK"
        self.buf.add("calibration_attempt", attempt_id, cal.id, cal.attempts, t, self.product, result, scrap)
        max_deviation = self._measure_params(t, attempt_id, failing)

        if ok:
            cal.first_time_right = cal.attempts == 1
            self.buf.close_record("calibration", cal, t)
            self.cal = None
            self.cal_quality = max_deviation
            self.set_state(t, "PRODUCTIE")
        else:
            self.until = t + timedelta(minutes=random.uniform(5, 12))

    def _attempt_succeeds(self, cal):
        """Elke volgende poging heeft meer kans; na het opstarten gaat het iets makkelijker."""
        p = cfg.PRODUCTS[self.product].p_ok + 0.12 * (cal.attempts - 1) + (0.10 if cal.reason == "Opstart" else 0)
        return cal.attempts >= cfg.MAX_CAL_ATTEMPTS or random.random() < min(p, 0.95)

    def _draw_failing_params(self):
        """Eén of twee parameters buiten tolerantie, met kansen per productfamilie."""
        weights = cfg.FAIL_WEIGHTS[self.product.split("-")[0]]
        count = 2 if random.random() < 0.2 else 1
        failing = set()
        while len(failing) < count:
            failing.add(random.choices(list(weights), weights=list(weights.values()))[0])
        return failing

    def _measure_params(self, t, attempt_id, failing):
        """Schrijft de meetwaarde per parameter weg; geeft de grootste afwijking terug (x tolerantie)."""
        max_deviation = 0.0
        for param in cfg.CAL_PARAMS:
            reference, tolerance = self.cal_refs[(self.product, param)]
            if param in failing:
                deviation = random.choice([-1, 1]) * random.uniform(1.15, 2.5)
            else:
                deviation = max(-0.95, min(0.95, random.gauss(0, 0.38)))
            max_deviation = max(max_deviation, abs(deviation))
            value = round(reference + deviation * tolerance, 3)
            self.buf.add("calibration_value", attempt_id, param, value)
            if param == "ogd_schakelpunt":
                self.set_ogd_switchpoint(t, round(value * 2) / 2)
        return max_deviation

    def abort_calibration(self, t):
        if self.cal:
            self.cal.first_time_right = False
            self.buf.close_record("calibration", self.cal, t)
            self.cal = None

    def set_ogd_switchpoint(self, t, new):
        if abs(new - self.ogd_sp) >= 1.0:
            old_value, new_value = f"{self.ogd_sp:.1f}", f"{new:.1f}"
            device_id = self.reg.device["OGD550"]
            self.buf.add(
                "parameter_change", t, device_id, cfg.SWITCHPOINT_PARAM, None, None, old_value, new_value, "auto"
            )
            self.ogd_sp = new

    # --------------------------------------------------- apparaatvervanging
    def _replace_devices(self, t):
        while not self.live and self.planned_replacements and t >= self.planned_replacements[0][0]:
            _, replace = self.planned_replacements.pop(0)
            replace(t)
        for tag, tool in self.tools.items():
            rated = self.reg.rated.get(tag)
            if rated and tool.strokes >= rated:
                self.replace_tool(t, tag, "Einde levensduur")

    def replace_valve_v1(self, t):
        self._replace_device(t, "EB80-V1", "SN-V1-0002", "Luchtlekkage ventiel")
        self.valves["EB80-V1"] = Valve()

    def replace_damaged_tool(self, t):
        self.replace_tool(t, "MATRIJS-ONDER", "Beschadiging matrijs")

    def replace_tool(self, t, tag, reason):
        """Gereedschapswissel: HMI-melding -> wissel_count +1 -> koppeling roept fn_replace_device aan."""
        with self.conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM device WHERE tag = %s", (tag,))
            number = cur.fetchone()[0] + 1
        self._replace_device(t, tag, f"SN-{tag}-{number:04d}", reason)
        self.tools[tag].changes += 1
        self.tools[tag].strokes = 0

    def _replace_device(self, t, tag, serial, reason):
        # De lopende minuut van het oude apparaat wordt gewoon afgesloten (eigen signal_id's).
        self.buf.flush(self.conn)
        with self.conn.cursor() as cur:
            cur.execute("SELECT fn_replace_device(%s, %s, NULL, %s, %s)", (self.reg.device[tag], serial, t, reason))
        self.conn.commit()
        self.reg.reload(self.conn)

    # ------------------------------------------------- lens, timers, temperatuur
    def _update_lens(self, t):
        """Lensvervuiling: eerst een IO-Link event, daarna wordt de lens gereinigd."""
        if self.refl < cfg.REFL_WARN and self.ev_clean is None:
            self.ev_clean = self.open_event(t, "OGD550", cfg.EV_CLEAN, "warning", "Signaalkwaliteit laag")
        if self.refl < cfg.REFL_CLEAN:
            self.refl = random.uniform(90, 94)
            self.log_maintenance(t, "OGD550", "Lens gereinigd")
            self.close_event(t, self.ev_clean)
            self.ev_clean = None

    def _update_kpi_timers(self, t, dt):
        """Bedrijfstijdtimers zoals FB_KPI in de PLC: alleen binnen geplande productietijd."""
        if self.schedule_on(t):
            self.kpi["kpi_gepland_s"] += dt
            category = cfg.STATE_CATEGORY[self.state]
            if category == "productie":
                self.kpi["kpi_draai_s"] += dt
            elif category == "gepland":
                self.kpi["kpi_stil_gepland_s"] += dt
            else:  # storing, stilstand of uit terwijl gepland
                self.kpi["kpi_stil_ongepland_s"] += dt
        if self.state in cfg.ACTIVE_STATES:
            self.kpi["kpi_actief_s"] += dt

    def _update_temperatures(self, dt):
        load = self._load()
        tau = 1200.0 if load > 0 else 1800.0
        targets = {"VFD1": 22 + load * (26 + self.vfd_drift), "VFD2": 22 + load * 16}
        for tag, target in targets.items():
            self.temp[tag] += (target - self.temp[tag]) * (1 - math.exp(-dt / tau))

    # ----------------------------------------------- uitlezen -> minuutaggregaat
    def _sample(self, t):
        self.agg.tick(t)
        interval = 1 if self.live else 5
        if self.last_fast is None or (t - self.last_fast).total_seconds() >= interval:
            self.last_fast = t
            self._sample_ogd()
            self._sample_drives()
            self._sample_plc(t)
        if self.last_slow is None or minute_of(t) != minute_of(self.last_slow):
            self.last_slow = t
            self._sample_slow_counters()

    def _record(self, tag, key, value):
        self.agg.add(self.reg.signal[(tag, key)], value)

    def _sample_ogd(self):
        """OGD550: cyclische procesdata."""
        p_present = {"PRODUCTIE": 0.7, "KALIBRATIE": 0.4}.get(self.state, 0.0)
        present = random.random() < p_present
        if present:
            distance = cfg.SENSOR_BASE_MM - cfg.PRODUCTS[self.product].thickness_mm
            self._record("OGD550", "distance_mm", distance + random.gauss(0, 0.15))
            self._record("OGD550", "reflectivity_pct", self.refl + random.gauss(0, 1.5))
        self._record("OGD550", "blank_present", 1.0 if present else 0.0)
        self._record("OGD550", "device_status", 1.0 if self.refl < cfg.REFL_WARN else 0.0)

    def _sample_drives(self):
        """Frequentieregelaars VFD1 (pers) en VFD2 (toevoer, draait alleen bij volle productie)."""
        load = self._load()
        alarm_code = self.alarm.code if self.alarm else None
        feeding = load >= 1
        self._sample_drive(
            "VFD1",
            frequency=50.0 * load,
            current=0.3 + load * (15.5 + 0.08 * self.vfd_drift),
            torque=load * 62,
            power=0.05 + load * 7.2,
            fault=205 if alarm_code == "A205" else 0,
        )
        self._sample_drive(
            "VFD2",
            frequency=35.0 if feeding else 0.0,
            current=0.2 + (3.8 if feeding else 0),
            torque=48 if feeding else 0,
            power=0.03 + (1.1 if feeding else 0),
            fault=206 if alarm_code == "A206" else 0,
        )

    def _sample_drive(self, tag, *, frequency, current, torque, power, fault):
        noise = 1 if self._load() > 0 else 0.1
        self._record(tag, "frequency_hz", frequency)
        self._record(tag, "current_a", max(0, current + random.gauss(0, 0.6 * noise)))
        self._record(tag, "torque_pct", max(0, torque + random.gauss(0, 4 * noise)))
        self._record(tag, "power_kw", max(0, power + random.gauss(0, 0.3 * noise)))
        self._record(tag, "motor_temp_c", self.temp[tag] + random.gauss(0, 0.4))
        self._record(tag, "fault_code", float(fault))

    def _sample_plc(self, t):
        """KPI-tellers en -timers uit de PLC (OPC UA)."""
        for key, value in self.kpi.items():
            self._record("PLC", key, float(int(value)))
        self._record("PLC", "kpi_gepland", 1.0 if self.schedule_on(t) else 0.0)
        for tag, tool in self.tools.items():
            self._record(tag, "wissel_count", float(tool.changes))

    def _sample_slow_counters(self):
        """Acyclische tellers: één keer per minuut uitlezen."""
        self._record("OGD550", "operating_hours", round(self.ogd_hours, 2))
        self._record("EB80", "switch_on_count", self.switch_ons)
        self._record("EB80", "aux_supply_alarm_count", self.aux_cnt)
        self._record("EB80", "iol_supply_alarm_count", self.iol_cnt)
        for tag, valve in self.valves.items():
            rated = self.reg.rated.get(tag) or cfg.VALVE_RATED_LIFE
            self._record(tag, "cycle_count", valve.cycles)
            self._record(tag, "activation_time_s", int(valve.activation_s))
            self._record(tag, "short_circuit_count", valve.short_circuits)
            self._record(tag, "open_circuit_count", valve.open_circuits)
            self._record(tag, "life60_flag", 1.0 if valve.cycles > 0.6 * rated else 0.0)
