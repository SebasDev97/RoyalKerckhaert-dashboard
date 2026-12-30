"""
Koppelingstest: controleert de hele keten PLC -> OPC UA -> Node-RED -> TimescaleDB, met de
PLC-emulator in plaats van de echte PLC.

Draaien (vanuit de repo, terwijl de lijnmodus met emulator draait):

    docker volume create kerckhaert-emulator_db-data      # eenmalig
    docker compose --env-file test/emulator.env up -d --build
    docker compose --env-file test/emulator.env \\
        run --rm -v "$PWD":/repo -w /repo plc-emulator python test/koppeling_test.py

De test zet de emulator op handmatig, stuurt status, product, alarmen en gereedschapswissels
via OPC UA (zoals de PLC dat zou doen) en controleert wat Node-RED in de database zet. Daarna
gaat de emulator weer op automatisch. Duur: ongeveer 2 minuten (wacht op een volle minuut
meetwaarden).

Schrijft in de database van de emulator (eigen project, los van de echte lijn). Weigert te draaien
als de OPC UA-server geen emulator is, dus nooit tegen de echte PLC.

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
PRODUCTIE, STORING, STILSTAND = 1, 2, 3  # tabel plc_status_code
UNKNOWN_STATUS = 9
N_ALARM = 64  # GVL_Dashboard.cMaxAlarm
TOOL_COUNTER = "GVL_KPI.audGereedschapWissel[3]"  # slot 3 = STEMPEL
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

    def count(self, sql, *args):
        return self.one(sql, *args)[0]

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

    async def set_alarms(self, *indexes):
        """Zet precies deze axAlarm[1..64] aan."""
        await self.write("GVL_Dashboard.axAlarm", [i + 1 in indexes for i in range(N_ALARM)], BOOL)

    async def until_state(self, state, product):
        await self.until(lambda: self.last_state() == (state, product))
        return self.last_state()


async def scenario(ln):
    t_start = ln.now()
    current = await ln.read("GVL_Dashboard.sProduct")
    product = "ACHTER-2" if current != "ACHTER-2" else "VOOR-2"
    await ln.set_alarms()

    await test_state(ln, product)
    t_cycles = await test_cycles(ln, product)
    await test_alarms(ln, since=t_cycles)
    await test_tool_change(ln)
    await test_minute_values(ln)
    print(f"Testdata vanaf {t_start:%H:%M:%S} in de lijndatabase.", flush=True)


async def test_state(ln, product):
    print("1. Machinestatus en product", flush=True)
    await ln.set_state(PRODUCTIE, product)
    last = await ln.until_state("PRODUCTIE", product)
    check("statuswissel -> machine_state", last == ("PRODUCTIE", product), f"laatste rij {last}")

    count_states = "SELECT count(*) FROM machine_state"
    before = ln.count(count_states)
    await ln.set_state(UNKNOWN_STATUS)
    await asyncio.sleep(3)
    check(f"onbekende statuscode {UNKNOWN_STATUS} -> geen rij", ln.count(count_states) == before)

    await ln.set_state(PRODUCTIE)
    await ln.write("GVL_Dashboard.sProduct", "BESTAAT-NIET", STR)
    last = await ln.until_state("PRODUCTIE", None)
    name = "onbekend product -> product leeg (geen foreign-key-fout)"
    check(name, last == ("PRODUCTIE", None), f"laatste rij {last}")
    await ln.write("GVL_Dashboard.sProduct", product, STR)
    await ln.until_state("PRODUCTIE", product)


async def test_cycles(ln, product):
    """Laat de emulator kort produceren; geeft het beginmoment terug."""
    print("2. Cycli uit de ringbuffer", flush=True)
    await ln.set_state(STILSTAND)
    await ln.until_state("STILSTAND", product)
    await asyncio.sleep(2)
    first, t0 = await ln.read("GVL_Dashboard.udCyclusNr"), ln.now()
    await ln.set_state(PRODUCTIE)
    await asyncio.sleep(13)
    await ln.set_state(STILSTAND)
    await ln.until_state("STILSTAND", product)
    strokes = await ln.read("GVL_Dashboard.udCyclusNr") - first
    await asyncio.sleep(2)

    sql = "SELECT time, product, cycle_time_s FROM cycle WHERE time >= %s AND time < %s ORDER BY time"
    rows = ln.db.execute(sql, (t0, ln.now())).fetchall()
    check(
        "aantal cycli = aantal slagen in de PLC",
        len(rows) == strokes and len(rows) >= 3,
        f"database {len(rows)}, PLC {strokes}",
    )
    check("product van de cycli", all(row_product == product for _, row_product, _ in rows))
    check("eerste slag na stilstand: cyclustijd leeg", bool(rows) and rows[0][2] is None)
    gaps = [(b[0] - a[0]).total_seconds() for a, b in zip(rows, rows[1:])]
    check(
        "tijdstippen volgen de cyclustijd (PLC-klok)",
        all(abs(gap - cycle_time) < 0.3 for gap, (_, _, cycle_time) in zip(gaps, rows[1:])),
        "verschil tijdstippen " + ", ".join(f"{gap:.2f}" for gap in gaps),
    )
    return t0


async def test_alarms(ln, since):
    print("3. Alarmen", flush=True)
    await ln.set_alarms(6, 40)  # 6 = A310; 40 heeft geen alarm_def -> alleen een waarschuwing
    await ln.set_state(STORING)
    sql = "SELECT count(*) FROM alarm WHERE code = 'A310' AND end_time IS NULL AND start_time >= %s"
    opened = await ln.until(lambda: ln.count(sql, since))
    check("alarmbit -> open alarm A310", opened == 1)
    others = ln.count("SELECT count(*) FROM alarm WHERE code <> 'A310' AND start_time >= %s", since)
    check("bit zonder alarm_def -> geen alarm", others == 0)
    check("status STORING", await ln.until(lambda: ln.last_state()[0] == "STORING"))
    await asyncio.sleep(2)

    await ln.set_alarms()
    await ln.set_state(PRODUCTIE)
    sql = "SELECT end_time - start_time FROM alarm WHERE code = 'A310' AND start_time >= %s AND end_time IS NOT NULL"
    closed = await ln.until(lambda: ln.one(sql, since))
    duration = closed[0] if closed else None
    check(
        "alarm weg -> end_time ingevuld",
        duration is not None and duration > timedelta(seconds=1),
        f"duur {duration or '-'}",
    )


async def test_tool_change(ln):
    print("4. Gereedschapswissel (HMI-teller audGereedschapWissel[3] = STEMPEL)", flush=True)

    def current_id():
        return ln.one("SELECT id FROM device WHERE tag = 'STEMPEL' AND removed_at IS NULL")[0]

    for n in (1, 2):  # twee keer: de tweede werkt alleen als de configuratie herladen is
        old_id = current_id()
        await ln.write(TOOL_COUNTER, await ln.read(TOOL_COUNTER) + 1, U32)
        replaced = await ln.until(lambda old_id=old_id: current_id() != old_id)
        reason = ln.one("SELECT removal_reason FROM device WHERE id = %s", old_id)[0]
        check(
            f"wissel {n}: nieuw gereedschap, oud afgemeld",
            replaced and reason == "Gereedschapswissel",
            f"device {old_id} -> {current_id()}, reden {reason!r}",
        )
        await asyncio.sleep(3)


async def test_minute_values(ln):
    print("5. Meetwaarden per minuut (wacht op een volle minuut)", flush=True)
    now = ln.now()
    minute = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    await asyncio.sleep((minute - now).total_seconds() - 2)
    good_before = await ln.read("GVL_KPI.udGoed")
    await asyncio.sleep(64)
    good_after = await ln.read("GVL_KPI.udGoed")

    def minute_row(tag, key):
        return ln.one(
            "SELECT m.min, m.max, m.last, m.avg, m.samples FROM measurement_1m m JOIN v_signal v USING (signal_id)"
            " WHERE v.tag = %s AND v.key = %s AND v.is_current AND m.time = %s",
            tag,
            key,
            minute,
        )

    row = await ln.until(lambda: minute_row("PLC", "kpi_goed_count"))
    check("minuutrij kpi_goed_count", bool(row))
    if row:
        low, high, last, _, samples = row
        check("~1 meting per seconde", 55 <= samples <= 61, f"samples {samples}")
        check(
            "tellerstand binnen de minuut",
            good_before <= low <= high == last <= good_after,
            f"PLC {good_before}..{good_after}, rij min {low} max {high} last {last}",
        )
    row = minute_row("PLC", "kpi_gepland")
    check("binair signaal: avg = deel van de minuut", bool(row) and row[3] == 1.0)
    row = minute_row("VFD1", "current_a")
    check("analoge waarde VFD1 motorstroom", bool(row) and row[0] <= row[3] <= row[1])

    written = ln.count("SELECT count(DISTINCT signal_id) FROM measurement_1m WHERE time = %s", minute)
    expected = ln.count(
        "SELECT count(*) FROM signal s JOIN device d ON d.id = s.device_id "
        "WHERE s.source = 'opcua' AND d.removed_at IS NULL"
    )
    check("alle OPC UA-signalen in de minuut", written == expected, f"{written} van {expected}")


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
