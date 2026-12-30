"""
KPI-test: schrijft één uur productie met bekende uitkomsten in een APARTE testdatabase
(lijn_test) en controleert of de SQL-functies én de panels van de dashboards
"Lijn – Productie" en "Lijn – Onderhoud" precies die waarden geven.

Draaien (vanuit de repo, terwijl de stack draait):

    docker compose run --rm -v "$PWD":/repo -w /repo simulator python test/kpi_test.py

Daarna kun je het scenario ook zelf bekijken: kies in de dashboards bovenin
"Database = TimescaleDB (test)" en zet de tijd op het scenario-uur dat het script toont.

Scenario (product VOOR-0, nominale cyclustijd uit de tabel product, alles gepland):
    min  0– 1  KALIBRATIE   geplande stilstand; 3 kalibratiestuks in de uitval (min 1)
    min  2–21  PRODUCTIE    24 slagen/min, elke 4e minuut 1 lege slag, elke 5e minuut 1 uitval
    min 22–31  STORING      ongeplande stilstand
    min 30     STEMPEL gewisseld (fn_replace_device + HMI-teller)
    min 32–51  PRODUCTIE    (min 40: koude start van de PLC, alle tellers opnieuw vanaf 0)
    min 52–56  STILSTAND    ongeplande stilstand
    min 57–59  PRODUCTIE

Omgeving: TEST_ADMIN_URL (standaard DATABASE_URL met database 'postgres'), TEST_DB (lijn_test),
GRAFANA_URL (http://grafana:3000), GRAFANA_USER / GRAFANA_PASSWORD (admin/admin),
GRAFANA_DS (timescale-test). Zet GRAFANA_URL="" om alleen de SQL-functies te testen.
"""

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

REPO = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Europe/Amsterdam")
TEST_DB = os.environ.get("TEST_DB", "lijn_test")
_db_url = os.environ.get("DATABASE_URL", "postgresql://postgres:lijn_admin@localhost:5433/lijn")
ADMIN_URL = os.environ.get("TEST_ADMIN_URL", _db_url.rsplit("/", 1)[0] + "/postgres")
TEST_URL = ADMIN_URL.rsplit("/", 1)[0] + "/" + TEST_DB
GRAFANA_URL = os.environ.get("GRAFANA_URL", "http://grafana:3000")
GRAFANA_LOGIN = f"{os.environ.get('GRAFANA_USER', 'admin')}:{os.environ.get('GRAFANA_PASSWORD', 'admin')}"
GRAFANA_AUTH = "Basic " + base64.b64encode(GRAFANA_LOGIN.encode()).decode()
GRAFANA_DS = os.environ.get("GRAFANA_DS", "timescale-test")
INIT_FILES = ["01_schema.sql", "02_timescale.sql", "03_seed.sql", "05_kpi.sql", "06_koppeling.sql"]

PRODUCT = "VOOR-0"
MINUTES = 60  # lengte van het scenario
SEGMENTS = [
    ("KALIBRATIE", 2),
    ("PRODUCTIE", 20),
    ("STORING", 10),
    ("PRODUCTIE", 20),
    ("STILSTAND", 5),
    ("PRODUCTIE", 3),
]
CATEGORY = {
    "PRODUCTIE": "productie",
    "OMSTELLEN": "gepland",
    "KALIBRATIE": "gepland",
    "STORING": "ongepland",
    "STILSTAND": "ongepland",
    "UIT": "uit",
}
ACTIVE = ("PRODUCTIE", "KALIBRATIE", "STILSTAND")
RESET_MINUTE = 40
TOOL_CHANGE_MINUTE = 30
CHANGED_TOOL = "STEMPEL"
COUNTERS = [
    "kpi_goed_count",
    "kpi_uitval_count",
    "kpi_slag_automaat_count",
    "kpi_slag_leeg_count",
    "kpi_cilinder_slagen_count",
    "kpi_ventiel_schakelingen_count",
    "kpi_gepland_s",
    "kpi_draai_s",
    "kpi_stil_gepland_s",
    "kpi_stil_ongepland_s",
    "kpi_actief_s",
]
START_VALUE = {k: 1_000_000 + 1000 * i for i, k in enumerate(COUNTERS)}  # standen vóór het scenario


# --------------------------------------------------------------------------- scenario
def minutes(n):
    return timedelta(minutes=n)


def build_states():
    """Machinestatus per minuut."""
    states = [state for state, count in SEGMENTS for _ in range(count)]
    assert len(states) == MINUTES
    return states


def build_increments(states):
    """Toename per teller per minuut."""
    inc = {key: [0] * MINUTES for key in COUNTERS}
    for i, state in enumerate(states):
        for key, value in {**timer_increments(state), **stroke_increments(state, i)}.items():
            inc[key][i] = value
    return inc


def timer_increments(state):
    by_category = {"productie": "kpi_draai_s", "gepland": "kpi_stil_gepland_s", "ongepland": "kpi_stil_ongepland_s"}
    timers = {"kpi_gepland_s": 60, by_category[CATEGORY[state]]: 60}
    if state in ACTIVE:
        timers["kpi_actief_s"] = 60
    return timers


def stroke_increments(state, minute):
    if state == "PRODUCTIE":
        strokes = 24
        empty = 1 if minute % 4 == 0 else 0
        scrap = 1 if minute % 5 == 0 else 0
        with_blank = strokes - empty
        good = with_blank - scrap
    elif state == "KALIBRATIE" and minute == 1:  # kalibratiestuks -> uitvalgoot
        strokes = with_blank = scrap = 3
        empty = good = 0
    else:
        return {}
    return {
        "kpi_slag_automaat_count": with_blank,
        "kpi_slag_leeg_count": empty,
        "kpi_uitval_count": scrap,
        "kpi_goed_count": good,
        "kpi_cilinder_slagen_count": with_blank,
        "kpi_ventiel_schakelingen_count": strokes,
    }


def build_counter_values(inc):
    """Per teller per minuut (laagste stand, eindstand); koude start op RESET_MINUTE: opnieuw vanaf 0."""
    values = {}
    for key in COUNTERS:
        value = START_VALUE[key]
        values[key] = []
        for i in range(MINUTES):
            low = 0 if i == RESET_MINUTE else value
            value = low + inc[key][i]
            values[key].append((low, value))
    return values


# --------------------------------------------------------------------------- database
SQL_TOKEN = re.compile(
    r"""--[^\n]*                    # commentaar
      | '(?:[^']|'')*'              # tekst
      | \$(\w*)\$.*?\$\1\$         # $$ ... $$
      | ;""",
    re.DOTALL | re.VERBOSE,
)


def split_sql(text):
    """Splitst een SQL-bestand in losse statements (houdt rekening met quotes, $$ en commentaar)."""
    ends = [m.start() for m in SQL_TOKEN.finditer(text) if m[0] == ";"]
    starts = [0] + [end + 1 for end in ends]
    statements = [text[start:end].strip() for start, end in zip(starts, ends + [len(text)])]
    return [s for s in statements if not is_comment(s)]


def is_comment(statement):
    return all(line.strip().startswith("--") or not line.strip() for line in statement.splitlines())


def create_test_db():
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        c.execute(f"CREATE DATABASE {TEST_DB}")
    with psycopg.connect(TEST_URL, autocommit=True) as c:
        for f in INIT_FILES:
            for stmt in split_sql((REPO / "db" / "init" / f).read_text(encoding="utf-8")):
                c.execute(stmt)
        c.execute(f"GRANT CONNECT ON DATABASE {TEST_DB} TO grafana_reader")
        c.execute("GRANT USAGE ON SCHEMA public TO grafana_reader")
        c.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO grafana_reader")


def write_scenario(t0, states, values):
    with psycopg.connect(TEST_URL) as c, c.cursor() as cur:
        write_states(cur, t0, states)
        write_counters(cur, t0, values)
        write_tool_change(cur, t0)
        write_first_hour_reset(cur, t0)
    with psycopg.connect(TEST_URL, autocommit=True) as c:  # uurwaarden materialiseren zoals in productie
        c.execute("CALL refresh_continuous_aggregate('measurement_1h', NULL, NULL)")


def write_states(cur, t0, states):
    previous = None
    for i, state in enumerate(states):
        if state != previous:
            cur.execute("INSERT INTO machine_state VALUES (%s, %s, %s)", (t0 + minutes(i), state, PRODUCT))
            previous = state


def write_counters(cur, t0, values):
    cur.execute("SELECT key, signal_id FROM v_signal WHERE tag = 'PLC'")
    signal = dict(cur.fetchall())
    rows = []
    for key in COUNTERS:
        rows.append(minute_row(t0, -1, signal[key], START_VALUE[key], START_VALUE[key]))
        rows += [minute_row(t0, i, signal[key], low, high) for i, (low, high) in enumerate(values[key])]
    rows += [minute_row(t0, i, signal["kpi_gepland"], 1, 1) for i in range(-1, MINUTES)]
    copy_measurements(cur, rows)


def write_tool_change(cur, t0):
    """HMI-teller wissel_count van elk gereedschap; CHANGED_TOOL wordt op TOOL_CHANGE_MINUTE vervangen."""
    rows = []
    for tag, signal_id in tool_change_signals(cur).items():
        end = TOOL_CHANGE_MINUTE if tag == CHANGED_TOOL else MINUTES
        rows += [minute_row(t0, i, signal_id, 0, 0) for i in range(-1, end)]
    cur.execute(
        "SELECT fn_replace_device((SELECT id FROM device WHERE tag = %s AND removed_at IS NULL),"
        " 'SN-ST-TEST-2', NULL, %s, 'Test: gereedschapswissel')",
        (CHANGED_TOOL, t0 + minutes(TOOL_CHANGE_MINUTE)),
    )
    new_signal_id = tool_change_signals(cur)[CHANGED_TOOL]
    rows += [minute_row(t0, i, new_signal_id, 1, 1) for i in range(TOOL_CHANGE_MINUTE, MINUTES)]
    copy_measurements(cur, rows)


def first_hour(t0):
    """Heel uur ruim vóór het scenario, voor de reset in het allereerste uur met data."""
    return t0.replace(minute=0) - timedelta(days=2)


def write_first_hour_reset(cur, t0):
    """Teller die op 0 begint, tot 10 telt, in hetzelfde uur reset en daarna tot 5 telt."""
    cur.execute("SELECT signal_id FROM v_signal WHERE tag = 'EB80' AND key = 'switch_on_count' AND is_current")
    signal_id = cur.fetchone()[0]
    start = first_hour(t0)
    copy_measurements(cur, [minute_row(start, 10, signal_id, 0, 10), minute_row(start, 11, signal_id, 0, 5)])


def tool_change_signals(cur):
    cur.execute(
        "SELECT tag, signal_id FROM v_signal WHERE device_class = 'tool' AND is_current AND key = 'wissel_count'"
    )
    return dict(cur.fetchall())


def minute_row(t0, minute, signal_id, low, high):
    return (t0 + minutes(minute), signal_id, low, (low + high) / 2, high, high, 60)


def copy_measurements(cur, rows):
    with cur.copy("COPY measurement_1m (time, signal_id, min, avg, max, last, samples) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)


# --------------------------------------------------------------------------- verwachting
class Expect:
    """Verwachte uitkomsten, los van de SQL-functies uitgerekend uit het scenario."""

    def __init__(self, t0, inc, values):
        self.t0, self.inc = t0, inc
        self.t1 = t0 + minutes(MINUTES)
        self.tool_change = t0 + minutes(TOOL_CHANGE_MINUTE)
        self.last = {key: rows[-1][1] for key, rows in values.items()}  # eindstand per teller
        self.total = {key: sum(per_minute) for key, per_minute in inc.items()}
        with psycopg.connect(TEST_URL) as c:
            self.ct = c.execute("SELECT nominal_cycle_s FROM product WHERE code = %s", (PRODUCT,)).fetchone()[0]
            self.rated = dict(
                c.execute(
                    "SELECT tag, rated_life_cycles FROM device WHERE device_class = 'tool' AND removed_at IS NULL"
                ).fetchall()
            )

    def increase(self, key, a, b):
        """Toename in [a, b): minuutrijen met a <= tijd < b (zelfde regel als fn_kpi_increase)."""
        return sum(v for i, v in enumerate(self.inc[key]) if a <= self.t0 + minutes(i) < b)

    def good(self, a, b):
        return self.increase("kpi_goed_count", a, b)

    def scrap(self, a, b):
        return self.increase("kpi_uitval_count", a, b)

    def scrap_pct(self, a, b):
        return percentage(self.scrap(a, b), self.good(a, b))

    def strokes(self, a, b):
        return self.increase("kpi_slag_automaat_count", a, b) + self.increase("kpi_slag_leeg_count", a, b)

    def oee(self, a, b):
        good, scrap = self.good(a, b), self.scrap(a, b)
        planned, running = self.increase("kpi_gepland_s", a, b), self.increase("kpi_draai_s", a, b)
        availability = running / planned if planned else None
        raw_performance = (good + scrap) * self.ct / running if running else None
        performance = min(raw_performance, 1.0) if raw_performance is not None else None
        quality = good / (good + scrap) if good + scrap else None
        complete = None not in (availability, performance, quality)
        return dict(
            goed=good,
            uitval=scrap,
            gepland_s=planned,
            draai_s=running,
            stil_gepland_s=self.increase("kpi_stil_gepland_s", a, b),
            stil_ongepland_s=self.increase("kpi_stil_ongepland_s", a, b),
            beschikbaarheid=availability,
            prestatie_ruw=raw_performance,
            prestatie=performance,
            kwaliteit=quality,
            oee=availability * performance * quality if complete else None,
            oee_controle=good * self.ct / planned if planned else None,
        )


def percentage(part, rest):
    return 100 * part / (part + rest) if part + rest else None


def hour_ago(now):
    return now - timedelta(hours=1)


def day_start(now):
    return now.astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def shift_start(now):
    lt = now.astimezone(TZ)
    base = lt.replace(minute=0, second=0, microsecond=0)
    if 6 <= lt.hour < 14:
        s = base.replace(hour=6)
    elif 14 <= lt.hour < 22:
        s = base.replace(hour=14)
    else:
        s = base.replace(hour=22) - (timedelta(days=1) if lt.hour < 6 else timedelta())
    return s.astimezone(UTC)


# --------------------------------------------------------------------------- controle
results = []


def check(group, name, expected, actual, tol=1e-6):
    if expected is None or actual is None:
        ok = expected is None and actual is None
    elif isinstance(expected, str):
        ok = expected == actual
    else:
        ok = abs(float(actual) - float(expected)) <= tol * max(1.0, abs(float(expected)))
    results.append((group, name, expected, actual, ok))


def grafana_query(sql, start, end, interval_ms):
    query = {
        "refId": "A",
        "datasource": {"type": "grafana-postgresql-datasource", "uid": GRAFANA_DS},
        "rawSql": sql,
        "format": "table",
        "rawQuery": True,
        "intervalMs": interval_ms,
        "maxDataPoints": 1000,
    }
    body = {
        "from": str(int(start.timestamp() * 1000)),
        "to": str(int(end.timestamp() * 1000)),
        "queries": [query],
    }
    request = urllib.request.Request(
        GRAFANA_URL + "/api/ds/query",
        json.dumps(body).encode(),
        {"Content-Type": "application/json", "Authorization": GRAFANA_AUTH},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as e:
        answer = json.load(e)
    result = answer["results"]["A"]
    if "error" in result:
        raise RuntimeError(result["error"])
    rows = []
    for frame in result.get("frames", []):
        names = [field["name"] for field in frame["schema"]["fields"]]
        rows += [dict(zip(names, values)) for values in zip(*frame["data"]["values"])]
    return rows


def test_sql(e):
    with psycopg.connect(TEST_URL) as c:

        def value(sql, *args):
            return c.execute(sql, args).fetchone()[0]

        test_sql_counters(e, value)
        test_sql_first_hour_reset(e, value)
        test_sql_oee(e, c)
        test_sql_run(e, c)
        test_sql_tool_life(e, c, value)


def test_sql_counters(e, value):
    for key in COUNTERS:
        increase = "SELECT fn_kpi_increase(%s, %s, %s)"
        check("SQL", f"fn_kpi_increase {key} (scenario-uur)", e.total[key], value(increase, key, e.t0, e.t1))
        # langer venster met hele uren (uurwaarden + reset binnen een uur)
        start, end = e.t0 - timedelta(hours=3), e.t1 + timedelta(hours=3)
        check("SQL", f"fn_kpi_increase {key} (±3 uur, via uurwaarden)", e.total[key], value(increase, key, start, end))
    series = "SELECT sum(value) FROM fn_kpi_series('kpi_goed_count', %s, %s, %s::interval)"
    start, end = e.t0 - timedelta(hours=2), e.t1 + timedelta(hours=2)
    for bucket in ("5 minutes", "1 hour", "1 day"):
        name = f"fn_kpi_series kpi_goed_count som ({bucket})"
        check("SQL", name, e.total["kpi_goed_count"], value(series, start, end, bucket))


def test_sql_first_hour_reset(e, value):
    start = first_hour(e.t0)
    increase = "SELECT fn_kpi_increase('switch_on_count', %s, %s, 'EB80')"
    for name, end in (("dat uur", start + timedelta(hours=1)), ("langer venster", e.t1)):
        check("SQL", f"reset in het eerste uur met data ({name})", 15, value(increase, start, end))


def test_sql_oee(e, c):
    cur = c.execute("SELECT * FROM fn_kpi_oee(%s, %s)", (e.t0, e.t1))
    actual = dict(zip([column.name for column in cur.description], cur.fetchone()))
    expected = e.oee(e.t0, e.t1)
    for name, value in expected.items():
        check("SQL", f"fn_kpi_oee.{name}", value, actual[name])
    check(
        "SQL",
        "OEE = goed × cyclustijd / gepland (controle uit de opdracht)",
        expected["oee_controle"],
        actual["oee"],
    )
    check(
        "SQL",
        "geplande tijd = draaitijd + stilstand",
        actual["gepland_s"],
        actual["draai_s"] + actual["stil_gepland_s"] + actual["stil_ongepland_s"],
    )
    empty = c.execute(
        "SELECT oee, beschikbaarheid, prestatie, kwaliteit FROM fn_kpi_oee(%s, %s)",
        (e.t0 - timedelta(hours=5), e.t0 - timedelta(hours=4)),
    ).fetchone()
    check(
        "SQL",
        "geen data -> NULL (geen deling door nul)",
        "NULL,NULL,NULL,NULL",
        ",".join("NULL" if v is None else str(v) for v in empty),
    )


def test_sql_run(e, c):
    product, start_time = c.execute("SELECT product, start_time FROM fn_run(0)").fetchone()
    check("SQL", "huidige run: product", PRODUCT, product)
    check("SQL", "huidige run: start", e.t0.isoformat(), start_time.astimezone(UTC).isoformat())


def test_sql_tool_life(e, c, value):
    life = dict(c.execute("SELECT tag, slagen FROM v_tool_life").fetchall())
    now = datetime.now(UTC)
    mounted = e.t0 - timedelta(days=400)
    check("SQL", "slagen MATRIJS-BOVEN sinds montage", e.strokes(mounted, now), life["MATRIJS-BOVEN"])
    check("SQL", "slagen STEMPEL na wissel (reset per gereedschap)", e.strokes(e.tool_change, now), life["STEMPEL"])
    old = value(
        "SELECT fn_kpi_increase('kpi_slag_automaat_count', installed_at, removed_at)"
        " + fn_kpi_increase('kpi_slag_leeg_count', installed_at, removed_at)"
        " FROM device WHERE tag = 'STEMPEL' AND removed_at IS NOT NULL"
    )
    check("SQL", "slagen oude STEMPEL tot de wissel (blijft bewaard)", e.strokes(e.t0, e.tool_change), old)


def test_connection(e):
    """Verbinding weg en opnieuw verstuurde queries (06_koppeling.sql); alles wordt teruggedraaid."""
    with psycopg.connect(TEST_URL) as c:

        def value(sql, *args):
            return c.execute(sql, args).fetchone()[0]

        def write_state(t):
            c.execute("SELECT fn_koppeling_write_state(%s, 'PRODUCTIE', %s)", (t, PRODUCT))

        def write_alarms(t, *codes):
            c.execute("SELECT fn_koppeling_write_alarms(%s, %s::text[])", (t, list(codes)))

        def compare(name, expected, sql, *args):
            check("Verbinding", name, str(expected), str(value(sql, *args)))

        states, alarms = "SELECT count(*) FROM machine_state", "SELECT count(*) FROM alarm"
        before, soon, back = value(states), e.t1 + minutes(1), e.t1 + minutes(61)
        compare("laatste contact = einde laatste minuut", True, "SELECT fn_last_contact() = %s", e.t1)
        for _ in range(2):  # twee keer: opnieuw verstuurd
            write_state(soon)
            write_alarms(soon, "A310")
        compare("zelfde status opnieuw -> geen extra rij", before, states)
        compare("zelfde alarm opnieuw -> één rij", 1, alarms)

        for _ in range(2):
            write_state(back)
            write_alarms(back, "A310")
        gap = "SELECT string_agg(state || ' ' || time, ', ' ORDER BY time) FROM machine_state WHERE time >= %s"
        expected = value("SELECT format('GEEN VERBINDING %%s, PRODUCTIE %%s', %s, %s)", e.t1, back)
        compare("uur zonder gegevens -> GEEN VERBINDING vanaf laatste contact", expected, gap, e.t1)
        ended = "SELECT count(*) FROM alarm WHERE start_time = %s AND end_time = %s"
        compare("open alarm eindigt bij laatste contact", 1, ended, soon, soon)
        compare("alarm nog actief -> nieuwe rij", 1, alarms + " WHERE start_time = %s AND end_time IS NULL", back)
        compare("run loopt door", True, "SELECT start_time = %s FROM fn_run(0)", e.t0)
        write_alarms(back + minutes(1))
        compare("alarm weg -> gesloten", 0, alarms + " WHERE end_time IS NULL")

        times = [back + timedelta(seconds=2.4 * i) for i in range(3)]
        for n in (2, 3):  # tweede keer: twee bekende cycli en één nieuwe
            c.execute(
                "SELECT fn_koppeling_write_cycles(%s, %s, %s::real[], %s, %s)",
                (times[:n], [PRODUCT] * n, [None, 2.4, 2.4][:n], [True] * n, [True] * n),
            )
        compare("zelfde cycli opnieuw -> alleen de nieuwe erbij", 3, "SELECT count(*) FROM cycle")
        c.rollback()


class Dashboard:
    """Voert de queries van de panels van één dashboard uit via Grafana en controleert de uitkomst."""

    def __init__(self, filename, e):
        content = json.loads((REPO / "grafana" / "dashboards" / filename).read_text(encoding="utf-8"))
        self.title = content["title"]
        self.panels = {panel["title"]: panel for panel in content["panels"] if panel.get("targets")}
        self.e = e

    def rows(self, title):
        panel = self.panels[title]
        interval_ms = 3_600_000 if panel.get("interval") == "1h" else 60_000
        sql = panel["targets"][0]["rawSql"].replace("$run", "0")
        return grafana_query(sql, self.e.t0, self.e.t1, interval_ms)

    def check(self, title, name, expected, actual, **kwargs):
        check(f"{self.title} / {title}", name, expected, actual, **kwargs)

    def check_values(self, title, expected_at):
        """Vergelijkt de eerste rij; expected_at(now) geeft de verwachte waarde per veld."""
        now = datetime.now(UTC)
        rows = self.rows(title)
        for field, expected in expected_at(now).items():
            actual = rows[0].get(field) if rows else None
            self.check(title, field, expected, actual, tol=0.005 if "uur" in field else 1e-6)

    def check_sum(self, title, field, expected):
        """Vergelijkt de som van een tijdreeks."""
        self.check(title, f"som {field}", expected, sum((row.get(field) or 0) for row in self.rows(title)))


def test_production_dashboard(e):
    d = Dashboard("04_productie.json", e)

    d.check_values("Goede stuks – afgelopen uur", lambda now: {"Goed": e.good(hour_ago(now), now)})
    d.check_values(
        "Totaal geproduceerd – afgelopen uur",
        lambda now: {"Totaal": e.good(hour_ago(now), now) + e.scrap(hour_ago(now), now)},
    )
    d.check_values(
        "Uitval – afgelopen uur",
        lambda now: {"Aantal": e.scrap(hour_ago(now), now), "Uitval %": e.scrap_pct(hour_ago(now), now)},
    )

    def per_hour(now):
        hours = (now - e.t0).total_seconds() / 3600
        good, scrap = e.good(e.t0, now), e.scrap(e.t0, now)
        return {"Goed/uur": good / hours, "Totaal/uur": (good + scrap) / hours}

    d.check_values("Run", lambda now: {"Product": PRODUCT})
    d.check_values("Gemiddeld per uur over de run", per_hour)
    d.check_values("Uitval over de run", lambda now: {"Aantal": e.scrap(e.t0, now), "Uitval %": e.scrap_pct(e.t0, now)})

    oee = e.oee(e.t0, e.t1)
    for title in ("OEE", "Beschikbaarheid", "Prestatie", "Kwaliteit"):
        d.check_values(title, lambda now, title=title: {title: 100 * oee[title.lower()]})
    d.check_values(
        "Controle",
        lambda now: {
            "Prestatie onbegrensd": 100 * oee["prestatie_ruw"],
            "Goed × cyclustijd / gepland": 100 * oee["oee_controle"],
        },
    )

    def downtime(start, now):
        return {
            "Ongepland": e.increase("kpi_stil_ongepland_s", start, now) / 60,
            "Gepland": e.increase("kpi_stil_gepland_s", start, now) / 60,
        }

    d.check_values("Stilstand vandaag", lambda now: downtime(day_start(now), now))
    d.check_values("Stilstand deze dienst", lambda now: downtime(shift_start(now), now))
    d.check_values("Stilstand in de run", lambda now: downtime(e.t0, now))
    d.check_values("Huidige ongeplande stilstand", lambda now: {"Duur": 0})

    d.check_sum("Stuks per uur", "Goed", e.total["kpi_goed_count"])  # interval 1 uur: stuks/uur × 1 uur
    d.check_sum("Stuks per uur", "Uitval", e.total["kpi_uitval_count"])
    d.check_sum("Uitval per interval", "Uitval", e.total["kpi_uitval_count"])
    d.check_sum("Stilstand per interval", "Ongepland", e.total["kpi_stil_ongepland_s"] / 60)
    d.check_sum("Stilstand per interval", "Gepland", e.total["kpi_stil_gepland_s"] / 60)
    d.check("OEE per interval", "levert rijen", True, len(d.rows("OEE per interval")) > 0)


def test_maintenance_dashboard(e):
    d = Dashboard("05_onderhoud.json", e)
    with_blank, empty = e.total["kpi_slag_automaat_count"], e.total["kpi_slag_leeg_count"]

    for title, key in (
        ("Cilinderslagen", "kpi_cilinder_slagen_count"),
        ("Ventielbewegingen", "kpi_ventiel_schakelingen_count"),
    ):
        d.check_values(title, lambda now, key=key: {"Tellerstand": e.last[key], "In periode": e.total[key]})
    d.check_values(
        "Draaiuren hoofdmotor",
        lambda now: {"Totaal": e.last["kpi_actief_s"] / 3600, "In periode": e.total["kpi_actief_s"] / 3600},
    )
    d.check_values(
        "Persslagen in periode",
        lambda now: {"Automaat": with_blank, "Leeg": empty, "Leeg %": percentage(empty, with_blank)},
    )

    test_tool_panels(d, e)

    d.check_sum("Persslagen: automaat en leeg", "Automaat", with_blank)
    d.check_sum("Persslagen: automaat en leeg", "Leeg", empty)
    title = "Cilinderslagen en ventielbewegingen"
    d.check_sum(title, "Cilinderslagen", e.total["kpi_cilinder_slagen_count"])
    d.check_sum(title, "Ventielbewegingen", e.total["kpi_ventiel_schakelingen_count"])
    d.check_sum("Draaiuren hoofdmotor per interval", "Draaiuren", e.total["kpi_actief_s"] / 3600)


def test_tool_panels(d, e):
    now = datetime.now(UTC)
    strokes = {
        "MATRIJS-BOVEN": e.strokes(e.t0, now),
        "MATRIJS-ONDER": e.strokes(e.t0, now),
        "STEMPEL": e.strokes(e.tool_change, now),
    }
    title = "Resterende levensduur gereedschap"
    remaining = {row["Gereedschap"].split(" – ")[0]: row["Resterend"] for row in d.rows(title)}
    for tag, count in strokes.items():
        d.check(title, tag, 100 - 100 * count / e.rated[tag], remaining.get(tag))

    title = "Gereedschap: slagen en verwachte wissel"
    for row in d.rows(title):
        tag = row["Gereedschap"]
        d.check(title, f"Slagen {tag}", strokes[tag], row["Slagen"])

    title = "Gereedschapshistorie"
    replaced = [r for r in d.rows(title) if r["Gereedschap"] == CHANGED_TOOL and r["Gewisseld"] is not None]
    actual = replaced[0]["Slagen"] if replaced else None
    d.check(title, "Slagen oude STEMPEL", e.strokes(e.t0, e.tool_change), actual)


# --------------------------------------------------------------------------- uitvoer
def print_scenario(e):
    o = e.oee(e.t0, e.t1)
    print(
        f"Scenario: {e.t0.astimezone(TZ):%Y-%m-%d %H:%M} – {e.t1.astimezone(TZ):%H:%M} (Europe/Amsterdam), "
        f"product {PRODUCT}, nominale cyclustijd {e.ct} s"
    )
    print(
        f"Verwacht: goed {o['goed']}, uitval {o['uitval']}, draaitijd {o['draai_s'] / 60:.0f} min, "
        f"stilstand gepland {o['stil_gepland_s'] / 60:.0f} / ongepland {o['stil_ongepland_s'] / 60:.0f} min"
    )
    print(
        f"          B {100 * o['beschikbaarheid']:.2f} %  P {100 * o['prestatie']:.2f} %  "
        f"K {100 * o['kwaliteit']:.2f} %  OEE {100 * o['oee']:.2f} %  "
        f"(controle goed × {e.ct} s / gepland = {100 * o['oee_controle']:.2f} %)\n"
    )


def format_value(value):
    return f"{value:.4f}" if isinstance(value, float) else str(value)


def print_results():
    """Drukt alle controles af en geeft het aantal mislukte terug."""
    width = max(len(f"{group} / {name}") for group, name, *_ in results)
    for group, name, expected, actual, ok in results:
        print(
            f"{'OK  ' if ok else 'FOUT'} {f'{group} / {name}'.ljust(width)}"
            f"  verwacht {format_value(expected):>14}  kreeg {format_value(actual):>14}"
        )
    fails = sum(not ok for *_, ok in results)
    print(f"\n{len(results) - fails} van {len(results)} controles goed.")
    return fails


def main():
    t1 = datetime.now(UTC).replace(second=0, microsecond=0)
    t0 = t1 - minutes(MINUTES)
    print(f"Testdatabase {TEST_DB} opnieuw aanmaken ...", flush=True)
    create_test_db()
    states = build_states()
    inc = build_increments(states)
    values = build_counter_values(inc)
    write_scenario(t0, states, values)
    e = Expect(t0, inc, values)
    print_scenario(e)

    test_sql(e)
    test_connection(e)
    if GRAFANA_URL:
        try:
            test_production_dashboard(e)
            test_maintenance_dashboard(e)
        except OSError as ex:  # ook urllib.error.URLError
            results.append(("Grafana", f"niet bereikbaar op {GRAFANA_URL}: {ex}", None, None, False))

    fails = print_results()
    if GRAFANA_URL and not fails:
        print(
            f"Bekijk het scenario in Grafana: kies 'Database = TimescaleDB (test)' en tijd "
            f"{t0.astimezone(TZ):%Y-%m-%d %H:%M} – {t1.astimezone(TZ):%H:%M}."
        )
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
