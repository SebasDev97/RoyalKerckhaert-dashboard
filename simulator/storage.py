"""Opslag: rijen bufferen en wegschrijven, apparaten opzoeken en meetwaarden per minuut samenvatten."""

from dataclasses import fields

from records import Alarm, Calibration, DeviceEvent


def insert_sql(table, record_type):
    cols = [f.name for f in fields(record_type)]
    return f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(f'%({c})s' for c in cols)})"


class Buffer:
    """Verzamelt rijen en schrijft ze in één transactie weg."""

    # rijen die na het schrijven nooit meer veranderen
    ROW_COLUMNS = {
        "machine_state": "time, state, product",
        "cycle": "time, product, cycle_time_s, good, blank_ok",
        "measurement_1m": "time, signal_id, min, avg, max, last, samples",
        "calibration_attempt": "id, calibration_id, attempt_nr, time, product, result, scrap",
        "calibration_value": "attempt_id, param, value",
        "parameter_change": "time, device_id, parameter, iol_index, iol_subindex, old_value, new_value, source",
        "maintenance_log": "time, device_id, asset, action",
    }
    # records met een begin en een einde: INSERT bij het openen, UPDATE bij het sluiten
    INSERTS = {
        "calibration": insert_sql("calibration", Calibration),
        "alarm": insert_sql("alarm", Alarm),
        "device_event": insert_sql("device_event", DeviceEvent),
    }
    UPDATES = {
        "calibration": "UPDATE calibration SET end_time = %(end_time)s, attempts = %(attempts)s,"
        " first_time_right = %(first_time_right)s, scrap = %(scrap)s WHERE id = %(id)s",
        "alarm": "UPDATE alarm SET end_time = %(end_time)s WHERE id = %(id)s",
        "device_event": "UPDATE device_event SET end_time = %(end_time)s WHERE id = %(id)s",
    }

    def __init__(self):
        self.rows = {table: [] for table in self.ROW_COLUMNS}
        self.opened = {table: [] for table in self.INSERTS}
        self.closed = {table: [] for table in self.UPDATES}

    def add(self, table, *values):
        self.rows[table].append(values)

    def open_record(self, table, record):
        self.opened[table].append(record)

    def close_record(self, table, record, t):
        record.end_time = t
        if record not in self.opened[table]:  # anders gaat het einde al mee met de INSERT
            self.closed[table].append(record)

    def flush(self, conn):
        with conn.cursor() as cur:
            # eerst de records: calibration_attempt verwijst naar calibration
            self._write_records(cur, self.INSERTS, self.opened)
            for table, columns in self.ROW_COLUMNS.items():
                if self.rows[table]:
                    with cur.copy(f"COPY {table} ({columns}) FROM STDIN") as copy:
                        for row in self.rows[table]:
                            copy.write_row(row)
            self._write_records(cur, self.UPDATES, self.closed)
        conn.commit()
        self.clear()

    @staticmethod
    def _write_records(cur, statements, records):
        for table, sql in statements.items():
            if records[table]:
                cur.executemany(sql, [vars(r) for r in records[table]])

    def clear(self):
        for group in (self.rows, self.opened, self.closed):
            for items in group.values():
                items.clear()


class Registry:
    """Apparaten en signalen uit de database (alleen de nu geïnstalleerde)."""

    def __init__(self, conn):
        self.reload(conn)

    def reload(self, conn):
        with conn.cursor() as cur:
            cur.execute("SELECT tag, id, rated_life_cycles FROM device WHERE removed_at IS NULL")
            rows = cur.fetchall()
            self.device = {tag: device_id for tag, device_id, _ in rows}
            self.rated = {tag: rated for tag, _, rated in rows}
            cur.execute(
                "SELECT d.tag, s.key, s.id FROM signal s JOIN device d ON d.id = s.device_id WHERE d.removed_at IS NULL"
            )
            self.signal = {(tag, key): signal_id for tag, key, signal_id in cur.fetchall()}


def minute_of(t):
    return t.replace(second=0, microsecond=0)


class Aggregator:
    """Minuutaggregatie zoals de koppeling die doet: min/gem/max/laatste/aantal."""

    def __init__(self, buf):
        self.buf = buf
        self.minute = None
        self.acc = {}  # signal_id -> [min, som, max, laatste, aantal]

    def tick(self, t):
        """Sluit de lopende minuut af zodra t in een nieuwe minuut valt."""
        minute = minute_of(t)
        if minute != self.minute:
            self.close()
            self.minute = minute

    def add(self, signal_id, value):
        a = self.acc.get(signal_id)
        if a is None:
            self.acc[signal_id] = [value, value, value, value, 1]
            return
        if value < a[0]:
            a[0] = value
        a[1] += value
        if value > a[2]:
            a[2] = value
        a[3] = value
        a[4] += 1

    def close(self):
        for signal_id, (low, total, high, last, n) in self.acc.items():
            self.buf.add(
                "measurement_1m",
                self.minute,
                signal_id,
                round(low, 4),
                round(total / n, 4),
                round(high, 4),
                round(last, 4),
                n,
            )
        self.acc.clear()
