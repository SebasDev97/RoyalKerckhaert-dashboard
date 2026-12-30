"""
PLC-emulator: een OPC UA-server met dezelfde variabelen en NodeIds als de PLC
(GVL_KPI, GVL_Dashboard, GVL_VFD1/2, zie plc/). Bedoeld om de Node-RED-koppeling te
testen zonder echte PLC; draait alleen in de lijnmodus met --profile emulator.

  * NodeIds zoals CODESYS ze aanbiedt: ns=4;s=|var|HX.Application.<GVL>.<variabele>
    (dezelfde placeholders als in de database: signal.address en plc_node).
  * De tellers en de cycluslog werken zoals FB_KPI en FB_CyclusLog.
  * Automatisch (EMULATOR_AUTO=1, standaard): status, product, alarmen en gereedschapswissels
    veranderen vanzelf, met korte tijden zodat je snel iets ziet.
  * Handmatig: zet ns=2;s=Emulator.Auto op FALSE en schrijf zelf iStatus, sProduct, axAlarm
    en audGereedschapWissel[i] (bijv. met test/koppeling_test.py of UaExpert). Persslagen en
    timers lopen dan door volgens de status die je zet.
  * udNuMs begint vlak voor de overloop van 32 bit (EMULATOR_MS_START), zodat de koppeling
    meteen laat zien dat ze daar goed mee omgaat.

SIMULATIE: geen echte lijngegevens.
"""

import asyncio
import logging
import math
import os
import random
import time
from dataclasses import dataclass

from asyncua import Server, ua

ENDPOINT = os.environ.get("EMULATOR_ENDPOINT", "opc.tcp://0.0.0.0:4840/")
AUTO = os.environ.get("EMULATOR_AUTO", "1") == "1"
MS_START = int(os.environ.get("EMULATOR_MS_START", str(2**32 - 90_000)))

DT = 0.1  # stapgrootte in s (de PLC-taak is sneller; voor de koppeling maakt dat niet uit)
UDINT_MASK = 0xFFFFFFFF  # tellers lopen over zoals een UDINT in de PLC

# OPC UA
PREFIX = "|var|HX.Application."
NS_CODESYS = "CODESYSSPV3/3S/IecVarAccess"
U32 = ua.VariantType.UInt32
F32 = ua.VariantType.Float
I16 = ua.VariantType.Int16
BOOL = ua.VariantType.Boolean
STR = ua.VariantType.String

# variabelen (zie plc/GVL_KPI.st en plc/GVL_Dashboard.st)
KPI = "GVL_KPI."
DASH = "GVL_Dashboard."
BUF = 32  # GVL_Dashboard.cCyclusBuffer
N_ALARM = 64  # GVL_Dashboard.cMaxAlarm
STROKE_COUNTERS = ("udGoed", "udUitval", "udSlagAutomaat", "udSlagLeeg", "udCilinderSlagen", "udVentielSchakelingen")
TIMERS = ("udGeplandS", "udDraaiS", "udStilGeplandS", "udStilOngeplandS", "udActiefS")
TOOL_SLOTS = (1, 2, 3)

# proces
PRODUCTS = {"VOOR-0": 2.40, "VOOR-2": 2.50, "ACHTER-0": 2.45, "ACHTER-2": 2.60}  # nominale cyclustijd
START_PRODUCT = "VOOR-0"
UIT, PRODUCTIE, STORING, STILSTAND, OMSTELLEN, KALIBRATIE = range(6)  # tabel plc_status_code
# alarmindex (alarm_def.plc_index)
ALARM_ALIGNMENT = 3  # A120: na deze storing volgt een kalibratie
ALARM_PRESS_DRIVE = 4  # A205
ALARM_FEED_DRIVE = 5  # A206
# alarmindex: gewicht bij een willekeurige storing
ALARM_WEIGHTS = {1: 0.30, 2: 0.25, 3: 0.04, 4: 0.03, 5: 0.05, 6: 0.15, 7: 0.02, 8: 0.04, 9: 0.03}
# gebeurtenissen per uur productie (automatisch verloop)
STORINGEN_PER_HOUR = 8
STILSTAND_PER_HOUR = 3
CHANGEOVERS_PER_HOUR = 1.5
TOOL_CHANGES_PER_HOUR = 0.5
CAL_STROKE_INTERVAL_S = 15


@dataclass(frozen=True)
class Drive:
    """Frequentieregelaar; frequentie, stroom, koppel en vermogen gelden bij vollast."""

    gvl: str
    alarm_index: int
    fault_code: int
    full_load_only: bool  # draait alleen in productie, niet tijdens kalibratie
    heating_c: float  # opwarming van de motor bij vollast
    frequency_hz: float
    current_a: float
    torque_pct: float
    power_kw: float


DRIVES = (
    Drive("GVL_VFD1.", ALARM_PRESS_DRIVE, 205, False, 30, 50.0, 15.8, 62, 7.2),
    Drive("GVL_VFD2.", ALARM_FEED_DRIVE, 206, True, 16, 35.0, 3.8, 48, 1.1),
)


class Plc:
    def __init__(self):
        self.v = {}  # naam (zonder PREFIX) -> waarde; een lijst wordt altijd vervangen, nooit aangepast
        self.types = {}
        self.auto = AUTO
        self.t0 = time.monotonic()
        self._define_variables()
        # door een client te schrijven (handmatige modus / HMI)
        self.writable = {DASH + "iStatus", DASH + "sProduct", DASH + "axAlarm"} | {
            f"{KPI}audGereedschapWissel[{slot}]" for slot in TOOL_SLOTS
        }
        # interne toestand
        self.until = time.monotonic() + 20  # opstartkalibratie
        self.after_storing = PRODUCTIE
        self.cycle_acc, self.ct = 0.0, PRODUCTS[START_PRODUCT]
        self.prev_stroke_ms = None
        self.cal_acc = 0.0
        self.rest = {name: 0.0 for name in TIMERS}  # nog niet getelde delen van een seconde
        self.temp = {DRIVES[0].gvl: 24.0, DRIVES[1].gvl: 23.0}

    def _define_variables(self):
        for name in STROKE_COUNTERS + TIMERS:
            self._define(KPI + name, U32, 0)
        self._define(KPI + "xGeplandProductie", BOOL, True)
        for slot in TOOL_SLOTS:
            self._define(f"{KPI}audGereedschapWissel[{slot}]", U32, 0)
        for drive in DRIVES:
            for name in ("rFrequency", "rCurrent", "rTorque", "rPower", "rMotorTemp"):
                self._define(drive.gvl + name, F32, 0.0)
            self._define(drive.gvl + "iFault", I16, 0)
        self._define(DASH + "iStatus", I16, KALIBRATIE)
        self._define(DASH + "sProduct", STR, START_PRODUCT)
        self._define(DASH + "axAlarm", BOOL, [False] * N_ALARM)
        self._define(DASH + "udNuMs", U32, MS_START)
        self._define(DASH + "udCyclusNr", U32, 0)
        self._define(DASH + "audCyclusNr", U32, [0] * BUF)
        self._define(DASH + "audCyclusMs", U32, [0] * BUF)
        self._define(DASH + "arCyclustijd", F32, [0.0] * BUF)
        self._define(DASH + "axCyclusGoed", BOOL, [False] * BUF)
        self._define(DASH + "axCyclusBlank", BOOL, [False] * BUF)

    def _define(self, name, variant_type, value):
        self.v[name] = value
        self.types[name] = variant_type

    # ------------------------------------------------------------------ helpers
    def now_ms(self):
        return (MS_START + int((time.monotonic() - self.t0) * 1000)) & UDINT_MASK

    def inc(self, name, n=1):
        self.v[KPI + name] = (self.v[KPI + name] + n) & UDINT_MASK

    def set_element(self, name, index, value):
        values = list(self.v[name])
        values[index] = value
        self.v[name] = values

    def alarm_active(self, index):
        return self.v[DASH + "axAlarm"][index - 1]  # ARRAY[1..64] in de PLC

    @property
    def status(self):
        return self.v[DASH + "iStatus"]

    def set_status(self, status, seconds=None):
        self.v[DASH + "iStatus"] = status
        self.until = time.monotonic() + seconds if seconds else None

    # ------------------------------------------------------------- per stap
    def step(self, dt):
        if self.auto:
            self._auto_events(dt)
        self._update_strokes(dt)
        self._update_timers(dt)
        self._update_drives(dt)
        self.v[DASH + "udNuMs"] = self.now_ms()

    # ----------------------------------------------------- automatisch verloop
    def _auto_events(self, dt):
        if self.status == PRODUCTIE:
            self._random_event(dt / 3600.0)
        elif self.until and time.monotonic() >= self.until:
            self._finish_stop()

    def _random_event(self, hours):
        if random.random() < STORINGEN_PER_HOUR * hours:
            index = random.choices(list(ALARM_WEIGHTS), weights=list(ALARM_WEIGHTS.values()))[0]
            self.set_element(DASH + "axAlarm", index - 1, True)
            self.after_storing = KALIBRATIE if index == ALARM_ALIGNMENT else PRODUCTIE
            self.set_status(STORING, random.uniform(20, 90))
        elif random.random() < STILSTAND_PER_HOUR * hours:
            self.set_status(STILSTAND, random.uniform(30, 120))
        elif random.random() < CHANGEOVERS_PER_HOUR * hours:
            current = self.v[DASH + "sProduct"]
            self.v[DASH + "sProduct"] = random.choice([p for p in PRODUCTS if p != current])
            self.set_status(OMSTELLEN, random.uniform(45, 90))
        if random.random() < TOOL_CHANGES_PER_HOUR * hours:  # gereedschapswissel via de HMI
            self.inc(f"audGereedschapWissel[{random.choice(TOOL_SLOTS)}]")

    def _finish_stop(self):
        if self.status == STORING:
            self.v[DASH + "axAlarm"] = [False] * N_ALARM
            self.set_status(self.after_storing, 40 if self.after_storing == KALIBRATIE else None)
        elif self.status == OMSTELLEN:
            self.set_status(KALIBRATIE, random.uniform(30, 60))
        else:  # STILSTAND, KALIBRATIE
            self.set_status(PRODUCTIE)

    # --------------------------------------------------------------- persslagen
    def _update_strokes(self, dt):
        if self.status == PRODUCTIE:
            self.cycle_acc += dt
            if self.cycle_acc >= self.ct:
                self.cycle_acc -= self.ct
                blank = random.random() > 0.005
                good = random.random() > 0.004
                self._count_stroke(blank, good)
                self._log_cycle(blank, good)
                self.ct = self._draw_cycle_time()
            return
        self.prev_stroke_ms = None  # eerste slag na stilstand: cyclustijd 0
        self.cycle_acc = 0.0
        if self.status == KALIBRATIE:  # proefstuks gaan naar de uitval
            self.cal_acc += dt
            if self.cal_acc >= CAL_STROKE_INTERVAL_S:
                self.cal_acc = 0.0
                self._count_stroke(blank=True, good=False)

    def _draw_cycle_time(self):
        if random.random() < 0.008:  # micro-stop
            return random.uniform(3.5, 6.0)
        return PRODUCTS.get(self.v[DASH + "sProduct"], 2.5) + random.gauss(0, 0.035)

    def _count_stroke(self, blank, good):
        """Tellers zoals FB_PersSlag en FB_KpiTeller ze bijhouden."""
        if blank:
            self.inc("udSlagAutomaat")
            self.inc("udCilinderSlagen")
            self.inc("udGoed" if good else "udUitval")
        else:
            self.inc("udSlagLeeg")
        self.inc("udVentielSchakelingen")

    def _log_cycle(self, blank, good):
        """Slag in de ringbuffer zetten, zoals FB_CyclusLog."""
        number = (self.v[DASH + "udCyclusNr"] + 1) & UDINT_MASK
        slot = number % BUF
        ms = self.now_ms()
        cycle_time = 0.0 if self.prev_stroke_ms is None else ((ms - self.prev_stroke_ms) & UDINT_MASK) / 1000.0
        self.set_element(DASH + "audCyclusMs", slot, ms)
        self.set_element(DASH + "arCyclustijd", slot, cycle_time)
        self.set_element(DASH + "axCyclusGoed", slot, good and blank)
        self.set_element(DASH + "axCyclusBlank", slot, blank)
        self.set_element(DASH + "audCyclusNr", slot, number)  # volgnummer als laatste
        self.v[DASH + "udCyclusNr"] = number
        self.prev_stroke_ms = ms

    # -------------------------------------------------------------- bedrijfstijd
    def _update_timers(self, dt):
        """Zoals FB_Bedrijfstijd; gepland = altijd."""
        status = self.status
        running = {
            "udGeplandS": True,
            "udDraaiS": status == PRODUCTIE,
            "udStilGeplandS": status in (OMSTELLEN, KALIBRATIE),
            "udStilOngeplandS": status in (STORING, STILSTAND, UIT),
            "udActiefS": status in (PRODUCTIE, KALIBRATIE, STILSTAND),
        }
        for name in TIMERS:
            if running[name]:
                self.rest[name] += dt
                whole = int(self.rest[name])
                self.inc(name, whole)
                self.rest[name] -= whole

    # ------------------------------------------------------------ aandrijvingen
    def _update_drives(self, dt):
        load = {PRODUCTIE: 1.0, KALIBRATIE: 0.25}.get(self.status, 0.0)
        for drive in DRIVES:
            self._update_drive(drive, load, dt)

    def _update_drive(self, drive, load, dt):
        factor = (1.0 if load >= 1.0 else 0.0) if drive.full_load_only else load
        noise = factor or 0.1
        target = 22 + load * drive.heating_c
        self.temp[drive.gvl] += (target - self.temp[drive.gvl]) * (1 - math.exp(-dt / 600.0))
        values = {
            "rFrequency": round(drive.frequency_hz * factor, 2),
            "rCurrent": round(max(0.0, 0.3 + drive.current_a * factor + random.gauss(0, 0.4 * noise)), 2),
            "rTorque": round(max(0.0, drive.torque_pct * factor + random.gauss(0, 3 * noise)), 1),
            "rPower": round(max(0.0, 0.05 + drive.power_kw * factor + random.gauss(0, 0.2 * noise)), 2),
            "rMotorTemp": round(self.temp[drive.gvl] + random.gauss(0, 0.3), 2),
            "iFault": drive.fault_code if self.alarm_active(drive.alarm_index) else 0,
        }
        for name, value in values.items():
            self.v[drive.gvl + name] = value


class OpcUaServer:
    """Biedt de variabelen van de Plc aan via OPC UA en houdt beide kanten gelijk."""

    def __init__(self, plc):
        self.plc = plc
        self.server = Server()
        self.nodes = {}
        self.published = {}  # laatst gepubliceerde (of door een client geschreven) waarde per variabele
        self.auto_node = None

    async def init(self):
        server = self.server
        await server.init()
        server.set_endpoint(ENDPOINT)
        server.set_server_name("Kerckhaert PLC-emulator")
        server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        ns_emulator = await server.register_namespace("urn:kerckhaert:plc-emulator")  # 2
        await server.register_namespace("urn:kerckhaert:gereserveerd")  # 3
        ns = await server.register_namespace(NS_CODESYS)  # 4, zoals CODESYS
        assert ns == 4, f"namespace-index {ns} in plaats van 4"

        for name, value in self.plc.v.items():
            node = await self._add_variable(ns, PREFIX + name, name, value, self.plc.types[name])
            if name in self.plc.writable:
                await node.set_writable()
            self.nodes[name] = node
            self.published[name] = value
        self.auto_node = await self._add_variable(ns_emulator, "Emulator.Auto", "Auto", self.plc.auto, BOOL)
        await self.auto_node.set_writable()

    async def _add_variable(self, ns, node_id, browse_name, value, variant_type):
        return await self.server.nodes.objects.add_variable(
            ua.NodeId(node_id, ns), f"{ns}:{browse_name}", ua.Variant(value, variant_type)
        )

    async def read_client_writes(self):
        """Overnemen wat een client geschreven heeft (handmatige modus, HMI-wissel)."""
        self.plc.auto = bool(await self.auto_node.read_value())
        for name in self.plc.writable:
            value = await self.nodes[name].read_value()
            if value != self.published[name]:
                self.plc.v[name] = self.published[name] = value

    async def publish(self):
        for name, value in self.plc.v.items():
            if value != self.published[name]:
                await self.nodes[name].write_value(ua.Variant(value, self.plc.types[name]))
                self.published[name] = value


async def main():
    logging.basicConfig(level=logging.WARNING)
    plc = Plc()
    opcua = OpcUaServer(plc)
    await opcua.init()
    async with opcua.server:
        print(
            f"PLC-emulator op {ENDPOINT} (automatisch={'ja' if plc.auto else 'nee'}, {len(plc.v)} variabelen, ns=4)",
            flush=True,
        )
        next_t = time.monotonic()
        while True:
            await opcua.read_client_writes()
            plc.step(DT)
            await opcua.publish()
            next_t += DT
            await asyncio.sleep(max(0.0, next_t - time.monotonic()))


if __name__ == "__main__":
    asyncio.run(main())
