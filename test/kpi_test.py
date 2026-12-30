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
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

REPO = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Europe/Amsterdam")
TEST_DB = os.environ.get("TEST_DB", "lijn_test")
_db_url = os.environ.get("DATABASE_URL", "postgresql://postgres:lijn_admin@localhost:5432/lijn")
ADMIN_URL = os.environ.get("TEST_ADMIN_URL", _db_url.rsplit("/", 1)[0] + "/postgres")
TEST_URL = ADMIN_URL.rsplit("/", 1)[0] + "/" + TEST_DB
GRAFANA_URL = os.environ.get("GRAFANA_URL", "http://grafana:3000")
GRAFANA_AUTH = (
    "Basic "
    + base64.b64encode(
        f"{os.environ.get('GRAFANA_USER', 'admin')}:{os.environ.get('GRAFANA_PASSWORD', 'admin')}".encode()
    ).decode()
)
GRAFANA_DS = os.environ.get("GRAFANA_DS", "timescale-test")
INIT_FILES = ["01_schema.sql", "02_timescale.sql", "03_seed.sql", "05_kpi.sql"]

PRODUCT = "VOOR-0"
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
def build_scenario():
    states = [s for s, n in SEGMENTS for _ in range(n)]
    assert len(states) == 60
    inc = {k: [0] * 60 for k in COUNTERS}
    for i, st in enumerate(states):
        inc["kpi_gepland_s"][i] = 60
        cat = CATEGORY[st]
        key = {"productie": "kpi_draai_s", "gepland": "kpi_stil_gepland_s"}.get(cat, "kpi_stil_ongepland_s")
        inc[key][i] = 60
        if st in ACTIVE:
            inc["kpi_actief_s"][i] = 60
        if st == "PRODUCTIE":
            strokes = 24
            leeg = 1 if i % 4 == 0 else 0
            uitval = 1 if i % 5 == 0 else 0
            auto = strokes - leeg
            inc["kpi_slag_automaat_count"][i] = auto
            inc["kpi_slag_leeg_count"][i] = leeg
            inc["kpi_uitval_count"][i] = uitval
            inc["kpi_goed_count"][i] = auto - uitval
            inc["kpi_cilinder_slagen_count"][i] = auto
            inc["kpi_ventiel_schakelingen_count"][i] = strokes
        if st == "KALIBRATIE" and i == 1:  # kalibratiestuks -> uitvalgoot
            for k in (
                "kpi_slag_automaat_count",
                "kpi_uitval_count",
                "kpi_cilinder_slagen_count",
                "kpi_ventiel_schakelingen_count",
            ):
                inc[k][i] = 3
    # tellerstanden per minuut (koude start op RESET_MINUTE: opnieuw vanaf 0)
    values, mins = {}, {}
    for k in COUNTERS:
        v, vals, mns = START_VALUE[k], [], []
        for i in range(60):
            if i == RESET_MINUTE:
                mns.append(0)
                v = inc[k][i]
            else:
                mns.append(v)
                v += inc[k][i]
            vals.append(v)
        values[k], mins[k] = vals, mns
    return states, inc, values, mins


# --------------------------------------------------------------------------- database
def split_sql(text):
    """Splitst een SQL-bestand in losse statements (houdt rekening met quotes, $$ en commentaar)."""
    out, buf, i, n = [], [], 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith("--", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            buf.append(text[i:j])
            i = j
        elif c == "'":
            j = i + 1
            while j < n:
                if text[j] == "'" and text.startswith("''", j):
                    j += 2
                    continue
                if text[j] == "'":
                    break
                j += 1
            buf.append(text[i : j + 1])
            i = j + 1
        elif c == "$":
            j = text.find("$", i + 1)
            tag = text[i : j + 1] if j > 0 else ""
            if tag and all(ch.isalnum() or ch == "_" for ch in tag[1:-1]):
                k = text.find(tag, j + 1)
                buf.append(text[i : k + len(tag)])
                i = k + len(tag)
            else:
                buf.append(c)
                i += 1
        elif c == ";":
            stmt = "".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf, i = [], i + 1
        else:
            buf.append(c)
            i += 1
    stmt = "".join(buf).strip()
    if stmt and not all(line.strip().startswith("--") or not line.strip() for line in stmt.splitlines()):
        out.append(stmt)
    return out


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


def write_scenario(t0, states, values, mins):
    with psycopg.connect(TEST_URL) as c, c.cursor() as cur:
        cur.execute("SELECT key, signal_id FROM v_signal WHERE tag = 'PLC'")
        sig = dict(cur.fetchall())
        rows = []
        for k in COUNTERS:
            rows.append(
                (t0 - timedelta(minutes=1), sig[k], START_VALUE[k], START_VALUE[k], START_VALUE[k], START_VALUE[k], 60)
            )
            for i in range(60):
                lo, hi = mins[k][i], values[k][i]
                rows.append((t0 + timedelta(minutes=i), sig[k], lo, (lo + hi) / 2, hi, hi, 60))
        for i in range(-1, 60):
            rows.append((t0 + timedelta(minutes=i), sig["kpi_gepland"], 1, 1, 1, 1, 60))
        # machinestatus
        prev = None
        for i, st in enumerate(states):
            if st != prev:
                cur.execute("INSERT INTO machine_state VALUES (%s, %s, %s)", (t0 + timedelta(minutes=i), st, PRODUCT))
                prev = st
        # gereedschap: HMI-teller wissels; STEMPEL wordt op TOOL_CHANGE_MINUTE vervangen
        cur.execute(
            "SELECT d.tag, s.id FROM signal s JOIN device d ON d.id = s.device_id "
            "WHERE d.device_class = 'tool' AND d.removed_at IS NULL AND s.key = 'wissel_count'"
        )
        wsig = dict(cur.fetchall())
        for tag, sid in wsig.items():
            last = TOOL_CHANGE_MINUTE if tag == "STEMPEL" else 60
            rows += [(t0 + timedelta(minutes=i), sid, 0, 0, 0, 0, 60) for i in range(-1, last)]
        with cur.copy("COPY measurement_1m (time, signal_id, min, avg, max, last, samples) FROM STDIN") as cp:
            for r in rows:
                cp.write_row(r)
        cur.execute(
            "SELECT fn_replace_device((SELECT id FROM device WHERE tag = 'STEMPEL' AND removed_at IS NULL),"
            " 'SN-ST-TEST-2', NULL, %s, 'Test: gereedschapswissel')",
            (t0 + timedelta(minutes=TOOL_CHANGE_MINUTE),),
        )
        cur.execute(
            "SELECT s.id FROM signal s JOIN device d ON d.id = s.device_id "
            "WHERE d.tag = 'STEMPEL' AND d.removed_at IS NULL AND s.key = 'wissel_count'"
        )
        new_sid = cur.fetchone()[0]
        with cur.copy("COPY measurement_1m (time, signal_id, min, avg, max, last, samples) FROM STDIN") as cp:
            for i in range(TOOL_CHANGE_MINUTE, 60):
                cp.write_row((t0 + timedelta(minutes=i), new_sid, 1, 1, 1, 1, 60))
        c.commit()
    with psycopg.connect(TEST_URL, autocommit=True) as c:  # uurwaarden materialiseren zoals in productie
        c.execute("CALL refresh_continuous_aggregate('measurement_1h', NULL, NULL)")


# --------------------------------------------------------------------------- verwachting
class Expect:
    def __init__(self, t0, inc, values):
        self.t0, self.inc, self.values = t0, inc, values
        with psycopg.connect(TEST_URL) as c:
            self.ct = c.execute("SELECT nominal_cycle_s FROM product WHERE code = %s", (PRODUCT,)).fetchone()[0]
            self.rated = dict(
                c.execute(
                    "SELECT tag, rated_life_cycles FROM device WHERE device_class = 'tool' AND removed_at IS NULL"
                ).fetchall()
            )

    def w(self, key, a, b):
        """Toename in [a, b): minuutrijen met a <= tijd < b (zelfde regel als fn_kpi_increase)."""
        return sum(v for i, v in enumerate(self.inc[key]) if a <= self.t0 + timedelta(minutes=i) < b)

    def strokes(self, a, b):
        return self.w("kpi_slag_automaat_count", a, b) + self.w("kpi_slag_leeg_count", a, b)

    def oee(self, a, b):
        g, u = self.w("kpi_goed_count", a, b), self.w("kpi_uitval_count", a, b)
        gepl, draai = self.w("kpi_gepland_s", a, b), self.w("kpi_draai_s", a, b)
        b_ = draai / gepl if gepl else None
        p_ruw = (g + u) * self.ct / draai if draai else None
        p = min(p_ruw, 1.0) if p_ruw is not None else None
        q = g / (g + u) if g + u else None
        oee = b_ * p * q if None not in (b_, p, q) else None
        return dict(
            goed=g,
            uitval=u,
            gepland_s=gepl,
            draai_s=draai,
            stil_gepland_s=self.w("kpi_stil_gepland_s", a, b),
            stil_ongepland_s=self.w("kpi_stil_ongepland_s", a, b),
            beschikbaarheid=b_,
            prestatie_ruw=p_ruw,
            prestatie=p,
            kwaliteit=q,
            oee=oee,
            oee_controle=g * self.ct / gepl if gepl else None,
        )


def shift_start(now):
    lt = now.astimezone(TZ)
    base = lt.replace(minute=0, second=0, microsecond=0)
    if 6 <= lt.hour < 14:
        s = base.replace(hour=6)
    elif 14 <= lt.hour < 22:
        s = base.replace(hour=14)
    else:
        s = base.replace(hour=22) - (timedelta(days=1) if lt.hour < 6 else timedelta())
    return s.astimezone(timezone.utc)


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


def grafana_query(sql, frm, to, interval_ms):
    body = {
        "from": str(int(frm.timestamp() * 1000)),
        "to": str(int(to.timestamp() * 1000)),
        "queries": [
            {
                "refId": "A",
                "datasource": {"type": "grafana-postgresql-datasource", "uid": GRAFANA_DS},
                "rawSql": sql,
                "format": "table",
                "rawQuery": True,
                "intervalMs": interval_ms,
                "maxDataPoints": 1000,
            }
        ],
    }
    req = urllib.request.Request(
        GRAFANA_URL + "/api/ds/query",
        json.dumps(body).encode(),
        {"Content-Type": "application/json", "Authorization": GRAFANA_AUTH},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.load(r)
    except urllib.error.HTTPError as e:
        res = json.load(e)
    a = res["results"]["A"]
    if "error" in a:
        raise RuntimeError(a["error"])
    rows = []
    for fr in a.get("frames", []):
        names = [f["name"] for f in fr["schema"]["fields"]]
        vals = fr["data"]["values"]
        rows += [dict(zip(names, (v[i] for v in vals))) for i in range(len(vals[0]) if vals else 0)]
    return rows


def test_sql(e, t0, t1):
    g = "SQL"
    with psycopg.connect(TEST_URL) as c:
        for k in COUNTERS:
            exp = sum(e.inc[k])
            check(
                g,
                f"fn_kpi_increase {k} (scenario-uur)",
                exp,
                c.execute("SELECT fn_kpi_increase(%s, %s, %s)", (k, t0, t1)).fetchone()[0],
            )
            # langer venster met hele uren (uurwaarden + reset binnen een uur)
            check(
                g,
                f"fn_kpi_increase {k} (±3 uur, via uurwaarden)",
                exp,
                c.execute(
                    "SELECT fn_kpi_increase(%s, %s, %s)", (k, t0 - timedelta(hours=3), t1 + timedelta(hours=3))
                ).fetchone()[0],
            )
        for bucket in ("5 minutes", "1 hour", "1 day"):
            check(
                g,
                f"fn_kpi_series kpi_goed_count som ({bucket})",
                sum(e.inc["kpi_goed_count"]),
                c.execute(
                    "SELECT sum(value) FROM fn_kpi_series('kpi_goed_count', %s, %s, %s::interval)",
                    (t0 - timedelta(hours=2), t1 + timedelta(hours=2), bucket),
                ).fetchone()[0],
            )
        cur = c.execute("SELECT * FROM fn_kpi_oee(%s, %s)", (t0, t1))
        got = dict(zip([d.name for d in cur.description], cur.fetchone()))
        exp = e.oee(t0, t1)
        for k, v in exp.items():
            check(g, f"fn_kpi_oee.{k}", v, got[k])
        check(g, "OEE = goed × cyclustijd / gepland (controle uit de opdracht)", exp["oee_controle"], got["oee"])
        check(
            g,
            "geplande tijd = draaitijd + stilstand",
            got["gepland_s"],
            got["draai_s"] + got["stil_gepland_s"] + got["stil_ongepland_s"],
        )
        empty = c.execute(
            "SELECT oee, beschikbaarheid, prestatie, kwaliteit FROM fn_kpi_oee(%s, %s)",
            (t0 - timedelta(hours=5), t0 - timedelta(hours=4)),
        ).fetchone()
        check(
            g,
            "geen data -> NULL (geen deling door nul)",
            "NULL,NULL,NULL,NULL",
            ",".join("NULL" if v is None else str(v) for v in empty),
        )
        run = c.execute("SELECT product, start_time FROM fn_run(0)").fetchone()
        check(g, "huidige run: product", PRODUCT, run[0])
        check(g, "huidige run: start", t0.isoformat(), run[1].astimezone(timezone.utc).isoformat())
        life = dict(c.execute("SELECT tag, slagen FROM v_tool_life").fetchall())
        now = datetime.now(timezone.utc)
        tc = t0 + timedelta(minutes=TOOL_CHANGE_MINUTE)
        check(g, "slagen MATRIJS-BOVEN sinds montage", e.strokes(t0 - timedelta(days=400), now), life["MATRIJS-BOVEN"])
        check(g, "slagen STEMPEL na wissel (reset per gereedschap)", e.strokes(tc, now), life["STEMPEL"])
        old = c.execute(
            "SELECT fn_kpi_increase('kpi_slag_automaat_count', installed_at, removed_at)"
            " + fn_kpi_increase('kpi_slag_leeg_count', installed_at, removed_at)"
            " FROM device WHERE tag = 'STEMPEL' AND removed_at IS NOT NULL"
        ).fetchone()[0]
        check(g, "slagen oude STEMPEL tot de wissel (blijft bewaard)", e.strokes(t0, tc), old)


def test_panels(e, t0, t1):
    dashboards = {
        p.name: json.loads(p.read_text(encoding="utf-8"))
        for p in (REPO / "grafana" / "dashboards").glob("0[45]_*.json")
    }
    panels = {(d["title"], p["title"]): p for d in dashboards.values() for p in d["panels"] if p.get("targets")}

    def run(dash, title):
        p = panels[(dash, title)]
        iv = 3600_000 if p.get("interval") == "1h" else 60_000
        sql = p["targets"][0]["rawSql"].replace("$run", "0")
        now = datetime.now(timezone.utc)
        return grafana_query(sql, t0, t1, iv), now

    P, O = "Lijn – Productie", "Lijn – Onderhoud"

    def one(dash, title, fields):
        rows, now = run(dash, title)
        for f, fn in fields.items():
            exp = fn(now)
            act = rows[0].get(f) if rows else None
            check(f"{dash} / {title}", f, exp, act, tol=0.005 if "uur" in f else 1e-6)

    hour_ago = lambda now: now - timedelta(hours=1)
    today = lambda now: now.astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    pct = lambda a, b: 100 * a / (a + b) if a + b else None
    W = e.w
    one(P, "Goede stuks – afgelopen uur", {"Goed": lambda n: W("kpi_goed_count", hour_ago(n), n)})
    one(
        P,
        "Totaal geproduceerd – afgelopen uur",
        {"Totaal": lambda n: W("kpi_goed_count", hour_ago(n), n) + W("kpi_uitval_count", hour_ago(n), n)},
    )
    one(
        P,
        "Uitval – afgelopen uur",
        {
            "Aantal": lambda n: W("kpi_uitval_count", hour_ago(n), n),
            "Uitval %": lambda n: pct(W("kpi_uitval_count", hour_ago(n), n), W("kpi_goed_count", hour_ago(n), n)),
        },
    )
    one(P, "Run", {"Product": lambda n: PRODUCT})
    one(
        P,
        "Gemiddeld per uur over de run",
        {
            "Goed/uur": lambda n: W("kpi_goed_count", t0, n) / ((n - t0).total_seconds() / 3600),
            "Totaal/uur": lambda n: (
                (W("kpi_goed_count", t0, n) + W("kpi_uitval_count", t0, n)) / ((n - t0).total_seconds() / 3600)
            ),
        },
    )
    one(
        P,
        "Uitval over de run",
        {
            "Aantal": lambda n: W("kpi_uitval_count", t0, n),
            "Uitval %": lambda n: pct(W("kpi_uitval_count", t0, n), W("kpi_goed_count", t0, n)),
        },
    )
    o = e.oee(t0, t1)
    one(P, "OEE", {"OEE": lambda n: 100 * o["oee"]})
    one(P, "Beschikbaarheid", {"Beschikbaarheid": lambda n: 100 * o["beschikbaarheid"]})
    one(P, "Prestatie", {"Prestatie": lambda n: 100 * o["prestatie"]})
    one(P, "Kwaliteit", {"Kwaliteit": lambda n: 100 * o["kwaliteit"]})
    one(
        P,
        "Controle",
        {
            "Prestatie onbegrensd": lambda n: 100 * o["prestatie_ruw"],
            "Goed × cyclustijd / gepland": lambda n: 100 * o["oee_controle"],
        },
    )
    for title, start in (
        ("Stilstand vandaag", today),
        ("Stilstand deze dienst", shift_start),
        ("Stilstand in de run", lambda n: t0),
    ):
        one(
            P,
            title,
            {
                "Ongepland": lambda n, s=start: W("kpi_stil_ongepland_s", s(n), n) / 60,
                "Gepland": lambda n, s=start: W("kpi_stil_gepland_s", s(n), n) / 60,
            },
        )
    one(P, "Huidige ongeplande stilstand", {"Duur": lambda n: 0})

    def series_sum(dash, title, field, expected, scale=1.0):
        rows, _ = run(dash, title)
        check(f"{dash} / {title}", f"som {field}", expected, sum((r.get(field) or 0) for r in rows) * scale)

    series_sum(P, "Stuks per uur", "Goed", sum(e.inc["kpi_goed_count"]))  # interval 1 uur: stuks/uur × 1 uur
    series_sum(P, "Stuks per uur", "Uitval", sum(e.inc["kpi_uitval_count"]))
    series_sum(P, "Uitval per interval", "Uitval", sum(e.inc["kpi_uitval_count"]))
    series_sum(P, "Stilstand per interval", "Ongepland", sum(e.inc["kpi_stil_ongepland_s"]) / 60)
    series_sum(P, "Stilstand per interval", "Gepland", sum(e.inc["kpi_stil_gepland_s"]) / 60)
    rows, _ = run(P, "OEE per interval")
    check(f"{P} / OEE per interval", "levert rijen", True, len(rows) > 0)

    last = lambda k: e.values[k][-1]
    one(
        O,
        "Cilinderslagen",
        {
            "Tellerstand": lambda n: last("kpi_cilinder_slagen_count"),
            "In periode": lambda n: sum(e.inc["kpi_cilinder_slagen_count"]),
        },
    )
    one(
        O,
        "Ventielbewegingen",
        {
            "Tellerstand": lambda n: last("kpi_ventiel_schakelingen_count"),
            "In periode": lambda n: sum(e.inc["kpi_ventiel_schakelingen_count"]),
        },
    )
    one(
        O,
        "Draaiuren hoofdmotor",
        {"Totaal": lambda n: last("kpi_actief_s") / 3600, "In periode": lambda n: sum(e.inc["kpi_actief_s"]) / 3600},
    )
    a, l = sum(e.inc["kpi_slag_automaat_count"]), sum(e.inc["kpi_slag_leeg_count"])
    one(O, "Persslagen in periode", {"Automaat": lambda n: a, "Leeg": lambda n: l, "Leeg %": lambda n: pct(l, a)})

    now = datetime.now(timezone.utc)
    tc = t0 + timedelta(minutes=TOOL_CHANGE_MINUTE)
    tool_strokes = {
        "MATRIJS-BOVEN": e.strokes(t0, now),
        "MATRIJS-ONDER": e.strokes(t0, now),
        "STEMPEL": e.strokes(tc, now),
    }
    rows, _ = run(O, "Resterende levensduur gereedschap")
    got = {r["Gereedschap"].split(" – ")[0]: r["Resterend"] for r in rows}
    for tag, s in tool_strokes.items():
        check(f"{O} / Resterende levensduur gereedschap", tag, 100 - 100 * s / e.rated[tag], got.get(tag))
    rows, _ = run(O, "Gereedschap: slagen en verwachte wissel")
    for r in rows:
        check(
            f"{O} / Gereedschap: slagen en verwachte wissel",
            f"Slagen {r['Gereedschap']}",
            tool_strokes[r["Gereedschap"]],
            r["Slagen"],
        )
    rows, _ = run(O, "Gereedschapshistorie")
    old = [r for r in rows if r["Gereedschap"] == "STEMPEL" and r["Gewisseld"] is not None]
    check(f"{O} / Gereedschapshistorie", "Slagen oude STEMPEL", e.strokes(t0, tc), old[0]["Slagen"] if old else None)
    series_sum(O, "Persslagen: automaat en leeg", "Automaat", a)
    series_sum(O, "Persslagen: automaat en leeg", "Leeg", l)
    series_sum(O, "Cilinderslagen en ventielbewegingen", "Cilinderslagen", sum(e.inc["kpi_cilinder_slagen_count"]))
    series_sum(
        O, "Cilinderslagen en ventielbewegingen", "Ventielbewegingen", sum(e.inc["kpi_ventiel_schakelingen_count"])
    )
    series_sum(O, "Draaiuren hoofdmotor per interval", "Draaiuren", sum(e.inc["kpi_actief_s"]) / 3600)


def main():
    t1 = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    t0 = t1 - timedelta(hours=1)
    print(f"Testdatabase {TEST_DB} opnieuw aanmaken ...", flush=True)
    create_test_db()
    states, inc, values, mins = build_scenario()
    write_scenario(t0, states, values, mins)
    e = Expect(t0, inc, values)
    o = e.oee(t0, t1)
    print(
        f"Scenario: {t0.astimezone(TZ):%Y-%m-%d %H:%M} – {t1.astimezone(TZ):%H:%M} (Europe/Amsterdam), "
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

    test_sql(e, t0, t1)
    if GRAFANA_URL:
        try:
            test_panels(e, t0, t1)
        except (urllib.error.URLError, OSError) as ex:
            results.append(("Grafana", f"niet bereikbaar op {GRAFANA_URL}: {ex}", None, None, False))

    width = max(len(f"{g} / {n}") for g, n, *_ in results)
    fails = 0
    for g, n, exp, act, ok in results:
        fails += not ok
        fmt = lambda v: f"{v:.4f}" if isinstance(v, float) else str(v)
        print(
            f"{'OK  ' if ok else 'FOUT'} {(g + ' / ' + n).ljust(width)}  verwacht {fmt(exp):>14}  kreeg {fmt(act):>14}"
        )
    print(f"\n{len(results) - fails} van {len(results)} controles goed.")
    if GRAFANA_URL and not fails:
        print(
            f"Bekijk het scenario in Grafana: kies 'Database = TimescaleDB (test)' en tijd "
            f"{t0.astimezone(TZ):%Y-%m-%d %H:%M} – {t1.astimezone(TZ):%H:%M}."
        )
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
