"""Instellingen (omgevingsvariabelen) en lijnparameters van de simulator."""

import os
from dataclasses import dataclass
from datetime import timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Amsterdam")
DB_URL = os.environ.get("DATABASE_URL", "postgresql://postgres:lijn_admin@localhost:5433/lijn")
HISTORY_DAYS = float(os.environ.get("HISTORY_DAYS", "14"))
LIVE = os.environ.get("LIVE", "1") == "1"
LIVE_IGNORE_SCHEDULE = os.environ.get("LIVE_IGNORE_SCHEDULE", "1") == "1"
DEMO_EVENT_FACTOR = float(os.environ.get("DEMO_EVENT_FACTOR", "4"))
SEED = os.environ.get("SEED")

# --------------------------------------------------------------------------
# Lijnparameters (aannames voor de simulatie)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Product:
    cycle_time_s: float  # nominale cyclustijd
    thickness_mm: float  # dikte van de blank
    p_ok: float  # kans dat de eerste kalibratiepoging goed is


PRODUCTS = {
    "VOOR-0": Product(cycle_time_s=2.40, thickness_mm=8.0, p_ok=0.60),
    "VOOR-2": Product(cycle_time_s=2.50, thickness_mm=8.0, p_ok=0.50),
    "ACHTER-0": Product(cycle_time_s=2.45, thickness_mm=10.0, p_ok=0.45),
    "ACHTER-2": Product(cycle_time_s=2.60, thickness_mm=10.0, p_ok=0.35),
}
START_PRODUCT = "VOOR-0"
SENSOR_BASE_MM = 125.0  # OGD550: afstand tot de lege aanvoer
MAX_CAL_ATTEMPTS = 6  # daarna lukt een kalibratie altijd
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
STILSTAND_RATE, STILSTAND_MED = 0.12, 8.0  # idem voor een stilstand zonder alarm
CHANGEOVER_PER_PROD_HOUR = 2.0 / 24.0

# OGD550: reflectiviteit (%) daalt door lensvervuiling
REFL_LOSS_PER_HOUR = 0.32
REFL_POOR = 60  # vaker "geen blank" (A101)
REFL_WARN = 55  # apparaatstatus 1 + IO-Link event EV_CLEAN
REFL_CLEAN = 50  # lens wordt gereinigd
SWITCHPOINT_PARAM = "Schakelpunt SP1 (mm)"
SWITCHPOINT_START = 121.0
OGD_HOURS_START = 6800.0
SWITCH_ONS_START = 412

# aandrijvingen
VFD_DRIFT_PER_HOUR = 0.08
VFD1_HOT_C = 68  # vaker "overbelast" (A205)

# IO-Link EventCodes (zie tabel event_code)
EV_CLEAN, EV_SHORT, EV_UNDERVOLT = 0x8C40, 0x7710, 0x5111

# gebeurtenissen in de historie: zoveel voor het einde ervan
V1_REPLACED_BEFORE_END = timedelta(days=9)
TOOL_DAMAGED_BEFORE_END = timedelta(days=6)
V2_SHORTS_BEFORE_END = timedelta(days=4)  # vanaf dan kortsluitingen (A310)
VALVE_RATED_LIFE = 5e7  # als rated_life_cycles niet is ingevuld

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
