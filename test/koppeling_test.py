"""
Koppelingstest: controleert de hele keten PLC -> OPC UA -> Node-RED -> TimescaleDB, met de
PLC-emulator in plaats van de echte PLC.

Draaien (vanuit de repo, terwijl de lijnmodus met emulator draait):

    docker compose -f docker-compose.yml -f docker-compose.lijn.yml --profile emulator up -d --build
    docker compose -f docker-compose.yml -f docker-compose.lijn.yml --profile emulator \\
        run --rm -v "$PWD":/repo -w /repo plc-emulator python test/koppeling_test.py

De test zet de emulator op handmatig, stuurt status, product, alarmen en gereedschapswissels
via OPC UA (zoals de PLC dat zou doen) en controleert wat Node-RED in de database zet. Daarna
gaat de emulator weer op automatisch. Duur: ongeveer 2 minuten (wacht op een volle minuut
meetwaarden).

Schrijft in de database van de lijnmodus. Weigert te draaien als de OPC UA-server geen emulator
is, dus nooit tegen de echte PLC.

Omgeving: EMULATOR_URL (opc.tcp://plc-emulator:4840/), DATABASE_URL (zie docker-compose.lijn.yml).
"""

import asyncio
import os
import sys
import time
from datetime import timedelta

import psycopg
from asyncua import Client, ua

EMULATOR_URL = os.environ.get("EMULATOR_URL", "opc.tcp://plc-emulator:4840/")
DB_URL = os.environ.get("DATABASE_URL", "postgresql://postgres:lijn_admin@timescaledb:5432/lijn")
P = "ns=4;s=|var|HX.Application."
U32, I16, BOOL, STR = ua.VariantType.UInt32, ua.VariantType.Int16, ua.VariantType.Boolean, ua.VariantType.String
PRODUCTIE, STORING, STILSTAND = 1, 2, 3
FAILS = []


def check(name, ok, detail=""):
    print(f"  {'OK  ' if ok else 'FOUT'} {name}" + (f"  ({detail})" if detail else ""), flush=True)
    if not ok:
        FAILS.append(name)


class Line:
    def __init__(self, client, db):
        self.c, self.db = client, db

    async def write(self, name, value, vt):
        await self.c.get_node(P + name).write_value(ua.DataValue(ua.Variant(value, vt)))

    async def read(self, name):
        return await self.c.get_node(P + name).read_value()

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def last_state(self):
        return self.one("SELECT state, product FROM machine_state ORDER BY time DESC LIMIT 1")

    def now(self):
        return self.one("SELECT now()")[0]

    async def until(self, fn, timeout=20.0):
        """Wacht tot fn() iets waars teruggeeft (Node-RED leest elke seconde)."""
        end = time.monotonic() + timeout
        while True:
            r = fn()
            if r or time.monotonic() > end:
                return r
            await asyncio.sleep(0.5)

    async def set_state(self, status, product=None):
        if product is not None:
            await self.write("GVL_Dashboard.sProduct", product, STR)
        await self.write("GVL_Dashboard.iStatus", status, I16)


async def scenario(ln):
    t_start = ln.now()
    names = {r[0]: r[1] for r in ln.db.execute("SELECT code, state FROM plc_status_code")}
    current = await ln.read("GVL_Dashboard.sProduct")
    prod = "ACHTER-2" if current != "ACHTER-2" else "VOOR-2"
    await ln.write("GVL_Dashboard.axAlarm", [False] * 64, BOOL)

    print("1. Machinestatus en product", flush=True)
    await ln.set_state(PRODUCTIE, prod)
    r = await ln.until(lambda: ln.last_state() == ("PRODUCTIE", prod) and ln.last_state())
    check("statuswissel -> machine_state", r == ("PRODUCTIE", prod), f"laatste rij {ln.last_state()}")

    n0 = ln.one("SELECT count(*) FROM machine_state")[0]
    await ln.write("GVL_Dashboard.iStatus", 9, I16)
    await asyncio.sleep(3)
    check("onbekende statuscode 9 -> geen rij", ln.one("SELECT count(*) FROM machine_state")[0] == n0)
    await ln.write("GVL_Dashboard.iStatus", PRODUCTIE, I16)

    await ln.write("GVL_Dashboard.sProduct", "BESTAAT-NIET", STR)
    r = await ln.until(lambda: ln.last_state() == ("PRODUCTIE", None) and ln.last_state())
    check(
        "onbekend product -> product leeg (geen foreign-key-fout)",
        r == ("PRODUCTIE", None),
        f"laatste rij {ln.last_state()}",
    )
    await ln.write("GVL_Dashboard.sProduct", prod, STR)
    await ln.until(lambda: ln.last_state() == ("PRODUCTIE", prod))

    print("2. Cycli uit de ringbuffer", flush=True)
    await ln.set_state(STILSTAND)
    await ln.until(lambda: ln.last_state()[0] == names[STILSTAND])
    await asyncio.sleep(2)
    nr0, t0 = await ln.read("GVL_Dashboard.udCyclusNr"), ln.now()
    await ln.set_state(PRODUCTIE)
    await asyncio.sleep(13)
    await ln.set_state(STILSTAND)
    await ln.until(lambda: ln.last_state()[0] == names[STILSTAND])
    nr1 = await ln.read("GVL_Dashboard.udCyclusNr")
    await asyncio.sleep(2)
    t1 = ln.now()
    rows = ln.db.execute(
        "SELECT time, product, cycle_time_s FROM cycle WHERE time >= %s AND time < %s ORDER BY time", (t0, t1)
    ).fetchall()
    check(
        "aantal cycli = aantal slagen in de PLC",
        len(rows) == nr1 - nr0 and len(rows) >= 3,
        f"database {len(rows)}, PLC {nr1 - nr0}",
    )
    check("product van de cycli", all(r[1] == prod for r in rows))
    check("eerste slag na stilstand: cyclustijd leeg", bool(rows) and rows[0][2] is None)
    gaps = [(b[0] - a[0]).total_seconds() for a, b in zip(rows, rows[1:])]
    check(
        "tijdstippen volgen de cyclustijd (PLC-klok)",
        all(abs(g - r[2]) < 0.3 for g, r in zip(gaps, rows[1:])),
        "verschil tijdstippen " + ", ".join(f"{g:.2f}" for g in gaps),
    )

    print("3. Alarmen", flush=True)
    bits = [False] * 64
    bits[5] = True  # axAlarm[6] = A310
    bits[39] = True  # axAlarm[40]: geen alarm_def -> alleen een waarschuwing
    await ln.write("GVL_Dashboard.axAlarm", bits, BOOL)
    await ln.set_state(STORING)
    r = await ln.until(
        lambda: ln.one("SELECT count(*) FROM alarm WHERE code = 'A310' AND end_time IS NULL AND start_time >= %s", t0)[
            0
        ]
    )
    check("alarmbit -> open alarm A310", r == 1)
    check(
        "bit zonder alarm_def -> geen alarm",
        ln.one("SELECT count(*) FROM alarm WHERE code <> 'A310' AND start_time >= %s", t0)[0] == 0,
    )
    check("status STORING", (await ln.until(lambda: ln.last_state()[0] == "STORING")) is True)
    await asyncio.sleep(2)
    await ln.write("GVL_Dashboard.axAlarm", [False] * 64, BOOL)
    await ln.set_state(PRODUCTIE)
    r = await ln.until(
        lambda: ln.one(
            "SELECT end_time - start_time FROM alarm WHERE code = 'A310' AND start_time >= %s AND end_time IS NOT NULL",
            t0,
        )
    )
    check("alarm weg -> end_time ingevuld", bool(r) and r[0] > timedelta(seconds=1), f"duur {r[0] if r else '-'}")

    print("4. Gereedschapswissel (HMI-teller audGereedschapWissel[3] = STEMPEL)", flush=True)
    current_id = lambda: ln.one("SELECT id FROM device WHERE tag = 'STEMPEL' AND removed_at IS NULL")[0]
    for n in (1, 2):  # twee keer: de tweede werkt alleen als de configuratie herladen is
        d0 = current_id()
        w = await ln.read("GVL_KPI.audGereedschapWissel[3]")
        await ln.write("GVL_KPI.audGereedschapWissel[3]", w + 1, U32)
        d1 = await ln.until(lambda: current_id() != d0 and current_id())
        old = ln.one("SELECT removal_reason FROM device WHERE id = %s", d0)[0]
        check(
            f"wissel {n}: nieuw gereedschap, oud afgemeld",
            bool(d1) and old == "Gereedschapswissel",
            f"device {d0} -> {d1}, reden {old!r}",
        )
        await asyncio.sleep(3)

    print("5. Meetwaarden per minuut (wacht op een volle minuut)", flush=True)
    now = ln.now()
    minute = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    await asyncio.sleep((minute - now).total_seconds() - 2)
    g_before = await ln.read("GVL_KPI.udGoed")
    await asyncio.sleep(64)
    g_after = await ln.read("GVL_KPI.udGoed")
    sql = """SELECT m.min, m.max, m.last, m.avg, m.samples FROM measurement_1m m JOIN v_signal v USING (signal_id)
             WHERE v.tag = %s AND v.key = %s AND v.is_current AND m.time = %s"""
    r = await ln.until(lambda: ln.one(sql, "PLC", "kpi_goed_count", minute))
    check("minuutrij kpi_goed_count", bool(r))
    if r:
        mn, mx, last, avg, n = r
        check("~1 meting per seconde", 55 <= n <= 61, f"samples {n}")
        check(
            "tellerstand binnen de minuut",
            g_before <= mn <= mx == last <= g_after,
            f"PLC {g_before}..{g_after}, rij min {mn} max {mx} last {last}",
        )
    r = ln.one(sql, "PLC", "kpi_gepland", minute)
    check("binair signaal: avg = deel van de minuut", bool(r) and r[3] == 1.0)
    r = ln.one(sql, "VFD1", "current_a", minute)
    check("analoge waarde VFD1 motorstroom", bool(r) and r[0] <= r[3] <= r[1])
    n = ln.one("SELECT count(DISTINCT signal_id) FROM measurement_1m WHERE time = %s", minute)[0]
    expected = ln.one(
        "SELECT count(*) FROM signal s JOIN device d ON d.id = s.device_id "
        "WHERE s.source = 'opcua' AND d.removed_at IS NULL"
    )[0]
    check("alle OPC UA-signalen in de minuut", n == expected, f"{n} van {expected}")

    print(f"Testdata vanaf {t_start:%H:%M:%S} in de lijndatabase.", flush=True)


async def main():
    db = psycopg.connect(DB_URL, autocommit=True)
    async with Client(EMULATOR_URL) as client:
        auto = client.get_node("ns=2;s=Emulator.Auto")
        try:
            await auto.read_value()
        except Exception:
            sys.exit(f"{EMULATOR_URL} is geen PLC-emulator: deze test draait alleen tegen de emulator.")
        await auto.write_value(ua.DataValue(ua.Variant(False, BOOL)))
        try:
            await scenario(Line(client, db))
        finally:
            await auto.write_value(ua.DataValue(ua.Variant(True, BOOL)))
    print()
    if FAILS:
        print(f"{len(FAILS)} controle(s) mislukt: {', '.join(FAILS)}")
        sys.exit(1)
    print("Alle controles geslaagd.")


if __name__ == "__main__":
    asyncio.run(main())
