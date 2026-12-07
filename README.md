# Dashboard-prototype hoefijzerlijn

Werkend prototype van het lijndashboard met drie schermen: **operator**, **technische dienst** en **R&D**.
Het draait op dezelfde onderdelen als de definitieve oplossing (TimescaleDB + Grafana). Een simulator
vult de database met realistische, samenhangende data zolang de echte koppelingen er nog niet zijn.

```
  Nu (prototype)                         Later (echte lijn)
  ┌──────────────┐                       ┌──────────────────────────┐   ┌───────────────────┐
  │  simulator   │                       │ ifm AL1306 – IoT-poort   │   │ Hitachi HX-CP1S08 │
  │  (Python)    │                       │ OGD550 + EB80 (IO-Link)  │   │ OPC UA (CODESYS)  │
  └──────┬───────┘                       └────────────┬─────────────┘   └─────────┬─────────┘
         │                                            │ MQTT / REST               │ OPC UA
         │                                            └──────────┬────────────────┘
         │                                                ┌──────▼──────┐
         │                                                │  Node-RED   │
         │                                                └──────┬──────┘
         └───────────────────────┬───────────────────────────────┘
                          ┌──────▼──────┐
                          │ TimescaleDB │  opslag + bewaarbeleid
                          └──────┬──────┘
                          ┌──────▼──────┐
                          │   Grafana   │──► Exor eX710 (kiosk) · pc's TD en R&D
                          └─────────────┘
```

## Starten

> Stap-voor-stap uitleg voor niet-technische gebruikers op Windows (Docker installeren, starten, Exor-paneel, lijnmodus, problemen oplossen): zie **[setup.md](setup.md)**.

Nodig: [Docker Desktop](https://www.docker.com/products/docker-desktop/) (Windows/Mac) of Docker Engine (Linux).

```bash
docker compose up -d
```

- Eerste start: de simulator maakt 14 dagen historie aan (ongeveer 15–30 seconden) en draait daarna live mee.
- Open **http://localhost:3000**, inloggen met `admin` / `admin`.
- De dashboards staan in de map **Kerckhaert lijn**. Het operatordashboard is de startpagina.
- Alles wissen en opnieuw beginnen: `docker compose down -v` en daarna weer `up -d`.
- Echte lijn in plaats van de simulator: zie [KOPPELING.md](KOPPELING.md) (lijnmodus met Node-RED, editor op poort 1880).

### Op het Exor-paneel (eX710)

Zet in de browser van het paneel deze URL (vervang het IP-adres door dat van de server):

```
http://192.168.x.x:3000/d/kh-operator/lijn-operator?orgId=1&kiosk
```

`kiosk` verbergt menu's. Anonieme toegang met alleen-lezen-rechten staat aan, dus het paneel hoeft niet in te loggen.
Het operatordashboard is ontworpen voor 1280×800. Test de snelheid op het paneel zelf, want het eX710 heeft 1 GB RAM.

## Wat staat er op de dashboards?

| Dashboard | Voor wie | Inhoud |
|---|---|---|
| **Lijn – Operator** | Machine-operator, op de Exor | Machinestatus, product, productie tegenover het doel van de dienst, cyclustijd, afkeur, actieve storing met **"wat te doen"**, **kalibratiecheck** (gemeten tegenover referentie per parameter), onderhoudsmeldingen (automatisch uit de grenswaarden, alarmtellers en actieve IO-Link-events), statusbalk |
| **Lijn – Technische dienst** | TD | Beschikbaarheid, MTBF/MTTR, statusverloop, Pareto van stilstand, storingslogboek, **ventielgezondheid EB80** met vervangprognose, alarmtellers, motortemperatuur en -stroom, **reflectiviteit OGD550** (lensvervuiling), kalibratieduur en -logboek, en **apparaten en diagnose**: actuele waarden met grenzen, IO-Link-events, parameterwijzigingen en het apparatenregister. Onderhoud, kalibraties en IO-Link-events als markeringen in de grafieken |
| **Lijn – Productie** | Productieleiding, operator | Stuks per uur (afgelopen uur en gemiddeld over de run), uitval, **OEE** met beschikbaarheid, prestatie en kwaliteit, stilstand gepland/ongepland (vandaag, dienst, run). Zie [KPI's](#kpis-productie-en-onderhoud) |
| **Lijn – Onderhoud** | TD | Cilinderslagen, ventielbewegingen, draaiuren, automaat- tegenover lege slagen, **resterende levensduur gereedschap** en gereedschapshistorie |
| **Lijn – R&D** | R&D | Kalibratie-analyse: eerste keer goed per product, **welke parameter laat kalibraties mislukken**, afkeur tegenover kalibratiemarge, alle pogingen. Verder productie per dag, cyclustijd(verdeling), energie per 1000 stuks, blankafstand OGD550. Filter op product |

De meeste data in een tabel of grafiek kun je exporteren via het paneelmenu: **Inspect > Data > Download CSV**.

## Datamodel

![Datamodel](docs/datamodel_erd.png)

Het diagram staat ook als `docs/datamodel_erd.svg` (scherp bij elke vergroting). De SQL staat in `db/init/`:

| Bestand | Inhoud |
|---|---|
| `01_schema.sql` | alle tabellen, views en functies |
| `02_timescale.sql` | hypertables, compressie, uurwaarden en bewaartermijnen |
| `03_seed.sql` | **voorbeeld**-apparaten, signalen, IO-Link-eventcodes, producten, alarmteksten en kalibratiereferenties |
| `04_grafana_user.sh` | leesgebruiker voor Grafana |
| `05_kpi.sql` | KPI-laag: tellerberekeningen, runs, OEE, levensduur gereedschap, alert-instellingen (zie [KPI_SCHEMA.md](KPI_SCHEMA.md)) |
| `06_koppeling.sql` | koppeling PLC: vertaling statuscodes en alarmbits, NodeIds van de procesvariabelen, configuratie voor Node-RED (zie [KOPPELING.md](KOPPELING.md)) |
| `07_koppeling_user.sh` | schrijfgebruiker `koppeling` voor Node-RED |

Het model is **hybride**: één generieke registratie van apparaten en signalen met één meetwaardentabel, plus aparte tabellen voor alles wat per gebeurtenis gebeurt.

**A. Sensorregistratie**
- `device`: elk fysiek apparaat (IO-Link master, PLC, OGD550, EB80-ventieleiland, ventielen, frequentieregelaars), met leverancier, model, serienummer, firmware, IODD-versie, IO-Link Vendor/Device ID en installatie- en verwijderdatum. Ventielen verwijzen via `parent_id` naar het ventieleiland.
- `signal`: elke meetwaarde van een apparaat, met eenheid, soort (`analog`, `counter`, `binary`, `state`), bron en adres (IO-Link-procesdata, ISDU index/subindex of OPC UA NodeId) en **grenswaarden** (waarschuwing/alarm, laag/hoog). Bij `notify_on_increase` meldt het dashboard het als een teller stijgt.

**B. Meetwaarden**
- `measurement_1m`: per signaal per minuut `min`, `avg`, `max`, `last` en `samples` (het aantal metingen). De koppeling leest sneller uit (meestal elke seconde) en schrijft één keer per minuut.
  - *analog*: min/gem/max over de minuut.
  - *counter*: `last` = tellerstand.
  - *binary*: `avg` = deel van de minuut dat het signaal 1 was.
  - *state*: `max` = ergste status in die minuut.
- `measurement_1h`: uurwaarden, door TimescaleDB automatisch berekend uit de minuutwaarden.

**C. Apparaatdiagnose**
- `device_event`: IO-Link-diagnosemeldingen (start, eind, soort). De omschrijving komt uit `event_code`.
- `parameter_change`: automatisch gedetecteerde parameterwijzigingen. De koppeling leest de parameters periodiek uit en schrijft alleen een rij als er iets veranderd is.

**D. Procesgebeurtenissen**
- Deze worden per gebeurtenis opgeslagen, niet per minuut: `machine_state`, `cycle` (per stuk), `alarm`, `calibration`, `calibration_attempt`, `calibration_value` en `maintenance_log`.

**Hulpmiddelen**
- `v_signal`: signaal plus apparaat in één view.
- `v_signal_latest`: de laatste minuutwaarde per signaal.
- `fn_replace_device()`: zie hieronder.

### Een apparaat vervangen

Meetwaarden horen bij het fysieke apparaat. Bij vervanging maak je daarom een nieuw apparaat aan, en de historie van het oude blijft bewaard:

```sql
SELECT fn_replace_device(
    (SELECT id FROM device WHERE tag = 'EB80-V2' AND removed_at IS NULL),  -- oud apparaat
    'SN-NIEUW-123',            -- serienummer nieuw apparaat
    NULL,                      -- firmware (NULL = gelijk aan oud)
    now(),                     -- moment van vervanging
    'Preventief vervangen');   -- reden
```

De functie meldt het oude apparaat af, maakt het nieuwe aan, kopieert alle signalen met hun grenswaarden en zet een regel in het onderhoudslogboek. De simulator doet dit één keer in de historie (ventiel V1), zodat je in het apparatenregister en in de grafieken ziet hoe dat eruitziet.

### Grenswaarden aanpassen

De grenswaarden staan in de tabel `signal`, niet in Grafana. Een aanpassing werkt direct door in de onderhoudsmeldingen, de tabel "Actuele waarden en grenzen" en de grenslijnen in de grafieken:

```sql
UPDATE signal SET warn_high = 72
WHERE key = 'motor_temp_c' AND device_id = (SELECT id FROM device WHERE tag = 'VFD1' AND removed_at IS NULL);
```

## Opslagbeleid: wat bewaren we en hoe lang?

Vastgelegd in `db/init/02_timescale.sql`:

| Gegevens | Tabel | Resolutie | Bewaartermijn |
|---|---|---|---|
| Sensorwaarden | `measurement_1m` | 1 min (min/gem/max/laatste) | 2 jaar |
| Sensorwaarden lange termijn | `measurement_1h` | 1 uur | onbeperkt |
| Cycli | `cycle` | per stuk | 2 jaar |
| Productie lange termijn | `cycle_1h` | 1 uur | onbeperkt |
| Registratie, events, alarmen, kalibraties, onderhoud | overige tabellen | per gebeurtenis | onbeperkt |

Minuutwaarden en cycli ouder dan 7 dagen worden automatisch gecomprimeerd. Ter indicatie: 30 signalen × 1440 minuten × 365 dagen is ongeveer 16 miljoen rijen per jaar. Gecomprimeerd is dat klein voor een database.

## Databasekeuze: waarom TimescaleDB?

Sensordata is een **tijdreeks**. Er komen continu nieuwe metingen met een tijdstempel bij, oude metingen veranderen niet meer, en bijna elke vraag gaat over een periode ("gemiddelde motortemperatuur per uur, afgelopen maand").

Een gewone relationele database zoals PostgreSQL of MySQL is gebouwd voor gegevens die vaak veranderen en naar elkaar verwijzen. Bij miljoenen meetwaarden worden tabellen groot en queries over tijdsperiodes traag, en het opruimen van oude data moet je zelf programmeren. Een tijdreeksdatabase lost dat op met indeling op tijd, compressie, automatisch bijgewerkte samenvattingen (zoals uurwaarden) en ingebouwd bewaarbeleid.

Er zijn twee bekende opties:

- **InfluxDB** is gemaakt voor tijdreeksen en werkt goed met Grafana. Het is wel minder geschikt voor gegevens die naar elkaar verwijzen, zoals apparaten, grenswaarden, kalibratiepogingen en alarmteksten. Daarvoor zou een tweede database nodig zijn. Daarnaast kan de nieuwste open-sourceversie (InfluxDB 3 Core) maar ongeveer 72 uur per query terugkijken. InfluxDB 2 heeft die beperking niet, maar gebruikt een eigen querytaal (Flux) die in versie 3 niet meer wordt ondersteund.
- **TimescaleDB** is een uitbreiding op PostgreSQL. Het voegt de tijdreeksfuncties toe (hypertables, compressie, continuous aggregates, bewaartermijnen) en blijft gewone PostgreSQL met standaard-SQL.

Voor dit project is TimescaleDB gekozen, omdat:

1. **één database** zowel de meetwaarden als de samenhangende gegevens (apparaten, signalen, grenswaarden, kalibraties, alarmen) bevat, zodat queries ze direct kunnen combineren;
2. het **standaard-SQL** gebruikt, wat de collega's van TD en R&D kunnen leren en wat ook buiten Grafana bruikbaar is (Excel, Python, Power BI);
3. het bewaarbeleid (2 jaar minuutwaarden, onbeperkt uurwaarden) en de compressie in de database zelf zijn vastgelegd;
4. het open source is, met een grote PostgreSQL-gemeenschap en ondersteuning in Grafana, Node-RED en Telegraf.

## Simulator

De simulator (`simulator/simulator.py`) bevat bewust een paar verbanden, zodat de dashboards iets laten zien:

- de lens van de OGD550 vervuilt langzaam → meer "geen blank"-storingen, totdat hij gereinigd wordt;
- de pers-motor wordt langzaam warmer → vaker overbelasting;
- kalibraties die nét binnen tolerantie vallen → meer afkeur daarna;
- ventiel V2 krijgt in de laatste dagen kortsluitingen (kabelprobleem), met het bijbehorende IO-Link-event 0x7710;
- ventiel V1 is 9 dagen geleden vervangen (nieuw serienummer, tellers op nul);
- bij een kalibratie wordt soms het schakelpunt van de OGD550 aangepast. Dat verschijnt als parameterwijziging.

**Dit zijn simulatie-aannames, geen echte lijngegevens.** Instellingen in `docker-compose.yml`:

| Variabele | Standaard | Betekenis |
|---|---|---|
| `HISTORY_DAYS` | 14 | dagen historie bij eerste start |
| `LIVE_IGNORE_SCHEDULE` | 1 | live ook 's nachts/weekend produceren (handig voor demo's) |
| `DEMO_EVENT_FACTOR` | 4 | live meer storingen en productwissels dan normaal; zet op 1 voor realistisch |

## KPI's (productie en onderhoud)

De dashboards **Lijn – Productie** en **Lijn – Onderhoud** rekenen met cumulatieve tellers en timers uit de PLC.
Het volledige schema (signalen, formules, rekenregels) staat in **[KPI_SCHEMA.md](KPI_SCHEMA.md)**.

### Deployen

- Alles staat als code in de repo: `db/init/05_kpi.sql` (rekenlaag), signalen en gereedschap in `03_seed.sql`,
  dashboards `grafana/dashboards/04_productie.json` en `05_onderhoud.json`, alerts in
  `grafana/provisioning/alerting/kpi_alerts.yml`, PLC-code in `plc/`.
- De init-scripts draaien alleen op een lege database: na het binnenhalen van deze wijziging lokaal
  `docker compose down`, het volume `<project>_db-data` verwijderen (of `down -v`, dat wist ook Grafana-instellingen)
  en weer `docker compose up -d --build`.
- Alerts en datasources laadt Grafana alleen bij een herstart: `docker compose restart grafana`.
- Bovenin beide dashboards kies je de **database**: `TimescaleDB` (de lijn) of `TimescaleDB (test)` (het testscenario).

### PLC (CODESYS, Hitachi HX)

De bestanden in `plc/` zijn Structured Text om te reviewen en zelf in het project te plakken; er wordt niets
automatisch naar de PLC gestuurd. Volgorde: `GVL_KPI` (globale variabelenlijst), `FB_KpiTeller`, `FB_Bedrijfstijd`,
`FB_CilinderSlag`, `FB_PersSlag`, `FB_KPI`, en `PRG_KPI` (elke cyclus aanroepen).

1. Controleer dat de variabelen uit `GVL_KPI` echt persistent zijn (lijst *Persistent Variables*, test met uit/aan).
2. Koppel in `PRG_KPI` alle `TODO_`-namen aan de echte signalen. Het programma compileert bewust niet zolang er
   nog een `TODO_` in staat.

| Ingang `FB_KPI` | Koppelen aan |
|---|---|
| `xProductSensor` | productsensor uitvoer (telt alleen goede stuks) |
| `xAfkeurSensor` / `xAfkeurKnop` | afkeursensor uitvalgoot en/of HMI-knop afkeur (`FALSE` als niet aanwezig) |
| `xPersSlag` | slagdetectie: pers gaat omlaag |
| `xMateriaalAanwezig` | materiaalsensor in de matrijs |
| `xCilinderUit` / `xCilinderIn` | eindstandsensoren cilinder (of `aansturing` / `NOT aansturing`) |
| `xDoVentiel` | uitgang van de PLC naar het ventiel |
| `xGeplandProductie` | PLC-signaal geplande productietijd |
| `xInProductie` | `Machine_Running` in automatisch bedrijf, **niet** tijdens kalibratie |
| `xGeplandeStop` | omstellen, kalibratie of gepland onderhoud |
| `xMachineActief` | `Machine_Active`: hoofdmotor/hydrauliekpomp aan |
| `axGereedschapGewisseld[1..3]` | HMI-puls "gereedschap gewisseld": 1 = bovenmatrijs, 2 = ondermatrijs, 3 = stempel |

3. Zet alle variabelen van `GVL_KPI` in de *Symbol Configuration* en neem de echte NodeIds over in
   `03_seed.sql` (kolom `address`).

### Resets

- **Gereedschapswissel:** de operator meldt de wissel op de HMI (puls op `axGereedschapGewisseld[i]`). De PLC
  verhoogt `audGereedschapWissel[i]` en zet alleen de HMI-teller van dat gereedschap op 0. De totale tellers
  blijven staan. De koppeling registreert de wissel met `fn_replace_device()`; vanaf dat moment telt het
  dashboard de slagen van het nieuwe gereedschap, en de slagen van het oude blijven in de historie.
  Handmatig kan ook:
  `SELECT fn_replace_device((SELECT id FROM device WHERE tag = 'STEMPEL' AND removed_at IS NULL), 'SN-…', NULL, now(), 'Gereedschapswissel');`
- **Run (in plaats van order):** geen reset nodig. Een nieuwe run begint vanzelf bij een productwissel of bij
  opstart na `UIT`. Kies een eerdere run met de variabele **Run** op het productiedashboard.
- **Nooit tellers in de PLC op 0 zetten om iets te "resetten":** het dashboard vangt een reset wel op, maar
  het is niet nodig.

### Testen

`test/kpi_test.py` maakt een aparte database `lijn_test`, schrijft één uur productie met bekende uitkomsten
(storing, kalibratie, uitval, lege slagen, een gereedschapswissel en een koude start van de PLC), rekent de
verwachte waarden uit en vergelijkt ze met de SQL-functies én met de queries van elk paneel via Grafana:

```bash
docker compose run --rm -v "$PWD":/repo -w /repo simulator python test/kpi_test.py
```

Het script laat het scenario-uur zien. Kies daarna in de dashboards `Database = TimescaleDB (test)` en die
tijd om het resultaat met eigen ogen te controleren. De lijndatabase wordt niet aangeraakt.

## Van prototype naar echte lijn

1. **Apparaten en signalen registreren** in `03_seed.sql`: de echte serienummers, firmware, IODD-versies en installatiedata, en de signalen met hun adressen en grenswaarden. Vul ook de echte producten, alarmteksten uit het PLC-programma, kalibratieparameters met referentie en tolerantie, en de levensduur van de ventielen volgens Metal Work in.
2. **PLC (Hitachi HX, CODESYS) via Node-RED: klaar**, zie **[KOPPELING.md](KOPPELING.md)**. Kort:
   - `plc/GVL_Dashboard.st`, `FB_CyclusLog.st` en `PRG_Dashboard.st` toevoegen (naast de KPI-bestanden) en de `TODO_`-namen koppelen;
   - variabelen vrijgeven via *Symbol Configuration* en de OPC UA-server aanzetten;
   - starten in de **lijnmodus**: `docker compose -f docker-compose.yml -f docker-compose.lijn.yml up -d --build`, met `OPCUA_ENDPOINT` in `.env`.
     De lijnmodus draait Node-RED in plaats van de simulator, met een eigen, lege database.
   - Zonder PLC testen kan met de PLC-emulator (`--profile emulator`) en `test/koppeling_test.py`.
3. **IO-Link master AL1306 (nog te doen):** de IoT-poort op het netwerk aansluiten. Cyclische procesdata gaat via MQTT (of REST-polling); de EB80-tellers en de parameters lees je acyclisch uit via de IoT Core REST API. IO-Link-events kunnen via de master worden doorgegeven. Dit komt als extra flow in Node-RED en schrijft naar `measurement_1m`, `device_event` en `parameter_change`.
4. **Kalibratie (nog te doen):** de kalibratiepogingen en -waarden uit de PLC naar `calibration*`.

## Bekende beperkingen van het prototype

- Grafana is alleen-lezen. Invoer door de operator (bijvoorbeeld de reden van een stop) moet via het Exor-paneel of de PLC.
- Dashboards die je in Grafana aanpast, worden in Grafana opgeslagen. Exporteer ze als JSON naar `grafana/dashboards/`
  om ze in versiebeheer te houden.
- Wachtwoorden staan als standaardwaarden in `docker-compose.yml`. Zet voor gebruik op de lijn een `.env`-bestand neer met
  `POSTGRES_PASSWORD`, `GRAFANA_DB_PASSWORD` en `GRAFANA_ADMIN_PASSWORD`.
