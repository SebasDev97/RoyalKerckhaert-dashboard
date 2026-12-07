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

from asyncua import Server, ua

ENDPOINT = os.environ.get("EMULATOR_ENDPOINT", "opc.tcp://0.0.0.0:4840/")
AUTO = os.environ.get("EMULATOR_AUTO", "1") == "1"
MS_START = int(os.environ.get("EMULATOR_MS_START", str(2**32 - 90_000)))
PREFIX = "|var|HX.Application."
NS_CODESYS = "CODESYSSPV3/3S/IecVarAccess"
DT = 0.1                                 # stapgrootte in s (de PLC-taak is sneller; voor de koppeling maakt dat niet uit)
BUF = 32                                 # GVL_Dashboard.cCyclusBuffer
N_ALARM = 64                             # GVL_Dashboard.cMaxAlarm
PRODUCTS = {"VOOR-0": 2.40, "VOOR-2": 2.50, "ACHTER-0": 2.45, "ACHTER-2": 2.60}   # nominale cyclustijd
UIT, PRODUCTIE, STORING, STILSTAND, OMSTELLEN, KALIBRATIE = range(6)
# alarmindex (alarm_def.plc_index): gewicht bij een willekeurige storing
ALARM_WEIGHTS = {1: 0.30, 2: 0.25, 3: 0.04, 4: 0.03, 5: 0.05, 6: 0.15, 7: 0.02, 8: 0.04, 9: 0.03}
U32, F32, I16, BOOL, STR = (ua.VariantType.UInt32, ua.VariantType.Float, ua.VariantType.Int16,
                            ua.VariantType.Boolean, ua.VariantType.String)

KPI_VARS = ["udGoed", "udUitval", "udSlagAutomaat", "udSlagLeeg", "udCilinderSlagen",
            "udVentielSchakelingen", "udGeplandS", "udDraaiS", "udStilGeplandS",
            "udStilOngeplandS", "udActiefS"]
VFD_VARS = [("rFrequency", F32), ("rCurrent", F32), ("rTorque", F32), ("rPower", F32),
            ("rMotorTemp", F32), ("iFault", I16)]


class Plc:
    def __init__(self):
        self.v = {}                      # naam (zonder PREFIX) -> waarde
        self.types = {}
        self.auto = AUTO
        self.t0 = time.monotonic()
        for name in KPI_VARS:
            self.def_(f"GVL_KPI.{name}", U32, 0)
        self.def_("GVL_KPI.xGeplandProductie", BOOL, True)
        for i in (1, 2, 3):
            self.def_(f"GVL_KPI.audGereedschapWissel[{i}]", U32, 0)
        for d in ("GVL_VFD1", "GVL_VFD2"):
            for name, vt in VFD_VARS:
                self.def_(f"{d}.{name}", vt, 0 if vt == I16 else 0.0)
        g = "GVL_Dashboard."
        self.def_(g + "iStatus", I16, KALIBRATIE)
        self.def_(g + "sProduct", STR, "VOOR-0")
        self.def_(g + "axAlarm", BOOL, [False] * N_ALARM)
        self.def_(g + "udNuMs", U32, MS_START)
        self.def_(g + "udCyclusNr", U32, 0)
        self.def_(g + "audCyclusNr", U32, [0] * BUF)
        self.def_(g + "audCyclusMs", U32, [0] * BUF)
        self.def_(g + "arCyclustijd", F32, [0.0] * BUF)
        self.def_(g + "axCyclusGoed", BOOL, [False] * BUF)
        self.def_(g + "axCyclusBlank", BOOL, [False] * BUF)
        # door een client te schrijven (handmatige modus / HMI)
        self.writable = {g + "iStatus", g + "sProduct", g + "axAlarm"} | \
                        {f"GVL_KPI.audGereedschapWissel[{i}]" for i in (1, 2, 3)}
        # interne toestand
        self.until = time.monotonic() + 20          # opstartkalibratie
        self.after_storing = PRODUCTIE
        self.cycle_acc, self.ct = 0.0, PRODUCTS["VOOR-0"]
        self.prev_stroke_ms = None
        self.cal_acc = 0.0
        self.rest = {n: 0.0 for n in ("udGeplandS", "udDraaiS", "udStilGeplandS", "udStilOngeplandS", "udActiefS")}
        self.temp = {"GVL_VFD1": 24.0, "GVL_VFD2": 23.0}

    def def_(self, name, vt, value):
        self.v[name] = value
        self.types[name] = vt

    # ------------------------------------------------------------------ helpers
    def now_ms(self):
        return (MS_START + int((time.monotonic() - self.t0) * 1000)) & 0xFFFFFFFF

    def inc(self, name, n=1):
        self.v["GVL_KPI." + name] = (self.v["GVL_KPI." + name] + n) & 0xFFFFFFFF

    @property
    def status(self):
        return self.v["GVL_Dashboard.iStatus"]

    def set_status(self, s, seconds=None):
        self.v["GVL_Dashboard.iStatus"] = s
        self.until = time.monotonic() + seconds if seconds else None

    def set_alarm(self, index, on):
        a = list(self.v["GVL_Dashboard.axAlarm"])
        a[index - 1] = on
        self.v["GVL_Dashboard.axAlarm"] = a

    # ----------------------------------------------------- automatisch verloop
    def auto_events(self, dt):
        now = time.monotonic()
        s = self.status
        hours = dt / 3600.0
        if s == PRODUCTIE:
            if random.random() < 8 * hours:                         # ~8 storingen per uur
                idx = random.choices(list(ALARM_WEIGHTS), weights=list(ALARM_WEIGHTS.values()))[0]
                self.set_alarm(idx, True)
                self.after_storing = KALIBRATIE if idx == 3 else PRODUCTIE
                self.set_status(STORING, random.uniform(20, 90))
            elif random.random() < 3 * hours:
                self.set_status(STILSTAND, random.uniform(30, 120))
            elif random.random() < 1.5 * hours:                     # productwissel
                cur = self.v["GVL_Dashboard.sProduct"]
                self.v["GVL_Dashboard.sProduct"] = random.choice([p for p in PRODUCTS if p != cur])
                self.set_status(OMSTELLEN, random.uniform(45, 90))
            if random.random() < 0.5 * hours:                       # gereedschapswissel via de HMI
                self.inc(f"audGereedschapWissel[{random.randint(1, 3)}]")
        elif self.until and now >= self.until:
            if s == STORING:
                self.v["GVL_Dashboard.axAlarm"] = [False] * N_ALARM
                self.set_status(self.after_storing, 40 if self.after_storing == KALIBRATIE else None)
            elif s == OMSTELLEN:
                self.set_status(KALIBRATIE, random.uniform(30, 60))
            else:                                                   # STILSTAND, KALIBRATIE
                self.set_status(PRODUCTIE)

    # ------------------------------------------------------------- per stap
    def stroke(self, blank, good, in_production):
        """Eén persslag, zoals FB_PersSlag/FB_KpiTeller en FB_CyclusLog die zien."""
        if blank:
            self.inc("udSlagAutomaat")
            self.inc("udCilinderSlagen")
            self.inc("udGoed" if good else "udUitval")
        else:
            self.inc("udSlagLeeg")
        self.inc("udVentielSchakelingen")
        if not in_production:
            return
        g = "GVL_Dashboard."
        nr = (self.v[g + "udCyclusNr"] + 1) & 0xFFFFFFFF
        i = nr % BUF
        ms = self.now_ms()
        ct = ((ms - self.prev_stroke_ms) & 0xFFFFFFFF) / 1000.0 if self.prev_stroke_ms is not None else 0.0
        for name, val in (("audCyclusMs", ms), ("arCyclustijd", ct), ("axCyclusGoed", good and blank),
                          ("axCyclusBlank", blank), ("audCyclusNr", nr)):          # volgnummer als laatste
            arr = list(self.v[g + name])
            arr[i] = val
            self.v[g + name] = arr
        self.v[g + "udCyclusNr"] = nr
        self.prev_stroke_ms = ms

    def step(self, dt):
        if self.auto:
            self.auto_events(dt)
        s = self.status
        production = s == PRODUCTIE
        product = self.v["GVL_Dashboard.sProduct"]

        if production:
            self.cycle_acc += dt
            if self.cycle_acc >= self.ct:
                self.cycle_acc -= self.ct
                blank = random.random() > 0.005
                self.stroke(blank, random.random() > 0.004, True)
                nominal = PRODUCTS.get(product, 2.5)
                self.ct = random.uniform(3.5, 6.0) if random.random() < 0.008 else nominal + random.gauss(0, 0.035)
        else:
            self.prev_stroke_ms = None                              # eerste slag na stilstand: cyclustijd 0
            self.cycle_acc = 0.0
            if s == KALIBRATIE:                                     # proefstuks gaan naar de uitval
                self.cal_acc += dt
                if self.cal_acc >= 15:
                    self.cal_acc = 0.0
                    self.stroke(True, False, False)

        # bedrijfstijd (FB_Bedrijfstijd), gepland = altijd
        timers = {"udGeplandS": True, "udDraaiS": production,
                  "udStilGeplandS": s in (OMSTELLEN, KALIBRATIE),
                  "udStilOngeplandS": s in (STORING, STILSTAND, UIT),
                  "udActiefS": s in (PRODUCTIE, KALIBRATIE, STILSTAND)}
        for name, on in timers.items():
            if on:
                self.rest[name] += dt
                whole = int(self.rest[name])
                if whole:
                    self.inc(name, whole)
                    self.rest[name] -= whole

        # aandrijvingen
        load = {PRODUCTIE: 1.0, KALIBRATIE: 0.25}.get(s, 0.0)
        alarm = self.v["GVL_Dashboard.axAlarm"]
        for d, target, fault, base in (("GVL_VFD1", 22 + load * 30, 205 if alarm[3] else 0, (50.0, 15.8, 62, 7.2)),
                                       ("GVL_VFD2", 22 + load * 16, 206 if alarm[4] else 0, (35.0, 3.8, 48, 1.1))):
            on = load >= (0.01 if d == "GVL_VFD1" else 1.0)
            f = load if d == "GVL_VFD1" else (1.0 if on else 0.0)
            self.temp[d] += (target - self.temp[d]) * (1 - math.exp(-dt / 600.0))
            self.v[d + ".rFrequency"] = round(base[0] * f, 2)
            self.v[d + ".rCurrent"] = round(max(0.0, 0.3 + base[1] * f + random.gauss(0, 0.4 * (f or 0.1))), 2)
            self.v[d + ".rTorque"] = round(max(0.0, base[2] * f + random.gauss(0, 3 * (f or 0.1))), 1)
            self.v[d + ".rPower"] = round(max(0.0, 0.05 + base[3] * f + random.gauss(0, 0.2 * (f or 0.1))), 2)
            self.v[d + ".rMotorTemp"] = round(self.temp[d] + random.gauss(0, 0.3), 2)
            self.v[d + ".iFault"] = fault

        self.v["GVL_Dashboard.udNuMs"] = self.now_ms()


async def main():
    logging.basicConfig(level=logging.WARNING)
    plc = Plc()
    server = Server()
    await server.init()
    server.set_endpoint(ENDPOINT)
    server.set_server_name("Kerckhaert PLC-emulator")
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    ns_emu = await server.register_namespace("urn:kerckhaert:plc-emulator")         # 2
    await server.register_namespace("urn:kerckhaert:gereserveerd")                  # 3
    ns = await server.register_namespace(NS_CODESYS)                                # 4, zoals CODESYS
    assert ns == 4, f"namespace-index {ns} in plaats van 4"

    objects = server.nodes.objects
    nodes, published = {}, {}
    for name, value in plc.v.items():
        node = await objects.add_variable(ua.NodeId(PREFIX + name, ns), f"{ns}:{name}",
                                          ua.Variant(value, plc.types[name]))
        if name in plc.writable:
            await node.set_writable()
        nodes[name] = node
        published[name] = value
    auto_node = await objects.add_variable(ua.NodeId("Emulator.Auto", ns_emu), f"{ns_emu}:Auto", ua.Variant(plc.auto, BOOL))
    await auto_node.set_writable()

    async with server:
        print(f"PLC-emulator op {ENDPOINT} (automatisch={'ja' if plc.auto else 'nee'}, "
              f"{len(nodes)} variabelen, ns={ns})", flush=True)
        next_t = time.monotonic()
        while True:
            # wat een client geschreven heeft overnemen (handmatige modus, HMI-wissel)
            plc.auto = bool(await auto_node.read_value())
            for name in plc.writable:
                val = await nodes[name].read_value()
                if val != published[name]:
                    plc.v[name] = list(val) if isinstance(val, (list, tuple)) else val
                    published[name] = plc.v[name]
            plc.step(DT)
            for name, value in plc.v.items():
                if value != published[name]:
                    await nodes[name].write_value(ua.Variant(value, plc.types[name]))
                    published[name] = list(value) if isinstance(value, list) else value
            next_t += DT
            await asyncio.sleep(max(0.0, next_t - time.monotonic()))


if __name__ == "__main__":
    asyncio.run(main())
