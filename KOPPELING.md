# Koppeling PLC → dashboard (Node-RED)

Node-RED leest de PLC (Hitachi HX, CODESYS) via **OPC UA** en schrijft in TimescaleDB, in precies
dezelfde tabellen als de simulator. De dashboards merken het verschil niet.

```
 PLC (CODESYS)                       Node-RED (nodered/)                          TimescaleDB
 GVL_KPI        tellers/timers ─┐   elke s één OPC UA-leesopdracht                measurement_1m
 GVL_VFD1/2     aandrijvingen  ─┼─► ├ minuutaggregatie ──────────────┐            machine_state
 GVL_Dashboard  status, product,┘   ├ statuswissels                  ├─► schrijf- ─► alarm
                alarmen, cycli      ├ alarmen open/dicht             │   wachtrij    cycle
                (ringbuffer)        ├ cycli uit de ringbuffer        │               device (gereedschapswissel)
                                    └ gereedschapswissel ────────────┘               maintenance_log
                                    ▲
                                    └── configuratie uit de database (fn_koppeling_config, elke 10 min)
```

**Wat er nog niet in zit:** de IO-Link master (AL1306: OGD550, EB80 en IO-Link-events) en de
kalibratiegegevens. Zonder IO-Link master blijven de OGD550/EB80-panelen leeg; de rest werkt.

## 1. Drie modi

| Modus | Starten | Database |
|---|---|---|
| **Demo** (simulator) | `docker compose up -d` | `kerckhaert-dashboard2_db-data` |
| **Lijn** (Node-RED + PLC) | `docker compose -f docker-compose.yml -f docker-compose.lijn.yml up -d --build` | `kerckhaert-lijn_db-data` (eigen, begint leeg) |
| **Lijn met emulator** | `docker compose --env-file test/emulator.env up -d --build` | `kerckhaert-emulator_db-data` (alleen testgegevens) |

- De lijnmodus heeft een eigen projectnaam (`kerckhaert-lijn`): eigen containers en een eigen database.
  De simulator draait daar nooit, dus de twee schrijven nooit door elkaar.
- **Eenmalig, vóór de eerste start:** `docker volume create kerckhaert-lijn_db-data`. De database staat los van
  Compose, zodat `docker compose down -v` hem niet kan wissen. De Grafana-instellingen en het clientcertificaat
  van Node-RED wist `down -v` wel. De database echt wissen: `docker compose down` en daarna
  `docker volume rm kerckhaert-lijn_db-data`.
- Alle modi gebruiken poort 3000 en 5433: **stop eerst de demo** (`docker compose stop`; de data blijft).
- Alleen Grafana (poort 3000) is vanuit het netwerk bereikbaar. De database (`localhost:5433`) en de
  Node-RED-editor (`localhost:1880`) alleen vanaf de server zelf.
- Op de lijnserver: zet in `.env` `COMPOSE_PATH_SEPARATOR=;` en
  `COMPOSE_FILE=docker-compose.yml;docker-compose.lijn.yml`, dan is een gewone `docker compose up -d` de
  lijnmodus (de puntkomma werkt op Windows, macOS en Linux).
- Node-RED-editor: **http://localhost:1880** op de server, gebruiker `admin`, wachtwoord `NODERED_ADMIN_PASSWORD`.
  Vanaf een andere computer via een SSH-tunnel: `ssh -L 1880:localhost:1880 <gebruiker>@<server>`.

## 2. Instellingen (`.env`)

| Variabele | Standaard | Betekenis |
|---|---|---|
| `OPCUA_ENDPOINT` | `opc.tcp://plc-emulator:4840` | OPC UA-server van de PLC, bijv. `opc.tcp://192.168.1.10:4840` |
| `OPCUA_SECURITY_MODE` | `None` | `None`, `Sign` of `SignAndEncrypt` |
| `OPCUA_SECURITY_POLICY` | `None` | bijv. `Basic256Sha256` (bij `Sign`/`SignAndEncrypt`) |
| `OPCUA_USER` / `OPCUA_PASSWORD` | leeg = anoniem | gebruiker uit het gebruikersbeheer van de PLC |
| `POSTGRES_PASSWORD` | verplicht | wachtwoord van de databasebeheerder |
| `GRAFANA_DB_PASSWORD` | verplicht | wachtwoord van databasegebruiker `grafana_reader` (alleen lezen) |
| `KOPPELING_DB_PASSWORD` | verplicht | wachtwoord van databasegebruiker `koppeling` |
| `GRAFANA_ADMIN_PASSWORD` | verplicht | wachtwoord van `admin` in Grafana |
| `NODERED_ADMIN_PASSWORD` | verplicht | wachtwoord van de Node-RED-editor |
| `NODERED_CREDENTIAL_SECRET` | verplicht | sleutel voor credentials die je eventueel in de editor invult |

Zet alle wachtwoorden in `.env` (zie `.env.example`); ontbreekt er een, dan start de lijnmodus niet. De drie
databasewachtwoorden werken alleen bij het aanmaken van de database; later wijzigen: `ALTER ROLE koppeling PASSWORD '…'`.

## 3. In bedrijf nemen met de echte PLC

### 3.1 PLC (CODESYS)

Naast de KPI-bestanden (zie [KPI_SCHEMA.md](KPI_SCHEMA.md)) komen er drie bij in `plc/`:

| Bestand | Doel |
|---|---|
| `GVL_Dashboard.st` | status, product, alarmbits en de cyclusringbuffer die Node-RED leest |
| `FB_CyclusLog.st` | legt elke persslag in automatisch bedrijf vast in de ringbuffer |
| `PRG_Dashboard.st` | vult `GVL_Dashboard` vanuit het machineprogramma (**`TODO_`-namen vervangen**) |

1. Voeg de bestanden toe en roep `PRG_Dashboard` elke cyclus aan, in dezelfde taak als `PRG_KPI`.
   Het programma compileert bewust niet zolang er nog een `TODO_` in staat.
2. **Symbol Configuration:** vink `GVL_KPI`, `GVL_Dashboard` en de aandrijvingsvariabelen (`GVL_VFD1/2`)
   aan (lezen), en download.
3. **OPC UA-server:** zet in het communicatiemenu van het apparaat de OPC UA-server aan. Kies de beveiliging
   en zet die in `.env` (paragraaf 2). Bij `Sign` of `SignAndEncrypt` maakt Node-RED bij de eerste
   verbinding een clientcertificaat aan; dat moet je in CODESYS **vertrouwen** (View > Security Screen,
   tabblad Devices: het certificaat "KerckhaertKoppeling" van *Quarantined* naar *Trusted* slepen). Het
   certificaat blijft bewaard in het volume `nodered-data` (`/data/pki`). Een lege `OPCUA_SECURITY_MODE`
   met `None` werkt alleen als de PLC onbeveiligde verbindingen toestaat.
4. **NodeIds controleren** met UaExpert of in de Node-RED-debug. CODESYS geeft
   `ns=4;s=|var|<apparaatnaam>.Application.<GVL>.<variabele>`. In de database staat `HX` als apparaatnaam
   (placeholder). Wijkt het af, pas het dan aan in de database (geen herstart nodig, binnen 10 min actief):

```sql
-- meetwaarden (KPI-tellers, aandrijvingen, gereedschapswissels)
UPDATE signal SET address = replace(address, '|var|HX.Application.', '|var|MijnPLC.Application.')
WHERE source = 'opcua';
-- procesvariabelen (status, product, alarmen, cycli)
UPDATE plc_node SET address = replace(address, '|var|HX.Application.', '|var|MijnPLC.Application.');
```

### 3.2 Vertalingen in de database (`db/init/06_koppeling.sql`)

| Tabel | Inhoud |
|---|---|
| `plc_status_code` | `iStatus` → `machine_state.state`: 0 UIT, 1 PRODUCTIE, 2 STORING, 3 STILSTAND, 4 OMSTELLEN, 5 KALIBRATIE |
| `alarm_def.plc_index` | `axAlarm[i]` → alarmcode, bijv. index 6 = A310 |
| `plc_node` | NodeIds van de procesvariabelen |
| `signal.address` | NodeIds van de meetwaarden (`source = 'opcua'`) |

Een alarm toevoegen: een rij in `alarm_def` met een vrije `plc_index`, en in `PRG_Dashboard` de bijbehorende
`axAlarm[i]` vullen. Een meetwaarde toevoegen: een rij in `signal` met `source = 'opcua'` en het NodeId in
`address`. Node-RED pakt het binnen 10 minuten op (of meteen bij een herstart).

### 3.3 Controleren

- Node-RED-editor: onder **OPC UA lezen** staat groen "verbonden – n meetwaarden". Geel = sommige NodeIds
  niet leesbaar; welke staat in het debug-tabblad (rechts).
- Zet de debug-node **PLC-waarden** aan om te zien wat er elke seconde binnenkomt.
- In de database: `SELECT * FROM machine_state ORDER BY time DESC LIMIT 5;` en
  `SELECT * FROM v_signal_latest WHERE tag = 'PLC';`.

## 4. Hoe de koppeling werkt

| Gegeven | PLC | Node-RED | Tabel |
|---|---|---|---|
| Meetwaarden | elke variabele uit `signal` | elke s lezen (of volgens `read_interval_ms`), per minuut min/gem/max/laatste/aantal | `measurement_1m` |
| Machinestatus | `iStatus`, `sProduct` | bij elke wissel en verder elke minuut doorgeven; de database schrijft alleen een rij als er iets veranderd is; onbekend product → leeg (met waarschuwing) | `machine_state` |
| Alarmen | `axAlarm[1..64]` | lijst met actieve alarmen doorgeven, net als de status; bit aan → rij; bit uit → `end_time` | `alarm` |
| Cycli | ringbuffer van 32 slagen | nieuwe plekken sinds de vorige keer; tijdstip uit de PLC-milliseconden | `cycle` |
| Gereedschapswissel | `audGereedschapWissel[i]` stijgt | `fn_replace_device()`, daarna configuratie opnieuw laden | `device`, `maintenance_log` |

- **Configuratie uit de database.** De flows bevatten geen NodeIds of codes. Node-RED leest alles met
  `fn_koppeling_config()`: bij de start, elke 10 minuten en direct na een gereedschapswissel.
- **Schrijfwachtrij.** Alle queries gaan één voor één en in volgorde naar de database. Is de database weg,
  dan wachten ze in het geheugen en worden ze later geschreven (getest: 45 s zonder database, geen cyclus
  of minuut verloren). Een query die zelf fout is, wordt na 3 pogingen overgeslagen en gemeld.
- **Geen dubbele rijen.** Schrijven gaat via databasefuncties (`fn_koppeling_write_…` in `06_koppeling.sql`) die
  bekende rijen overslaan. Een query die na een verbindingsfout opnieuw verstuurd wordt, kan dus geen kwaad.
- **Verbinding weg.** Komen er 2 minuten lang geen gegevens (PLC uit, netwerk of Node-RED weg), dan zet de database
  zelf de status `GEEN VERBINDING`, vanaf het laatste contact. Een taak in TimescaleDB controleert dat elke minuut
  (`fn_connection_job`). Het operatordashboard toont dan een melding, de tijd telt niet mee in de beschikbaarheid en
  open alarmen eindigen bij het laatste contact. Na 5 minuten gaat de alert "Geen gegevens uit de PLC" af. Is er weer
  verbinding, dan komt vanzelf de echte status terug. De grenzen staan in `kpi_setting` (`verbinding_weg_min`,
  `geen_data_alarm_min`).
- **Na een herstart** gaat Node-RED verder vanaf de laatste stand in de database: geen dubbele statusrij,
  open alarmen die in de PLC niet meer actief zijn worden afgesloten, en een gereedschapswissel die
  gebeurde terwijl Node-RED uit stond wordt alsnog geregistreerd.
- **Tijd.** Statuswissels en alarmen krijgen het moment waarop Node-RED ze ziet (resolutie ±1 s). Cycli
  krijgen het tijdstip van de slag zelf, berekend uit `TIME()` van de PLC; de PLC-klok hoeft dus niet
  gelijk te lopen. Zorg wel dat de **server** de juiste tijd heeft (NTP).
- **Rechten.** Node-RED schrijft als databasegebruiker `koppeling` (`db/init/07_koppeling_user.sh`): alleen
  INSERT/UPDATE op de tabellen die de koppeling vult, nooit DELETE.

### Flows aanpassen

De flows staan in `nodered/flows/flows.json` en zijn in de container gemount. **Deploy** in de editor schrijft
direct naar dat bestand; commit het daarna. Op een Linux-server moet de map `nodered/flows` schrijfbaar zijn
voor gebruiker 1000 (`sudo chown -R 1000:1000 nodered/flows`).

Bij een update horen `flows.json` en `nodered/settings.js` bij elkaar (de flows gebruiken de hulpfunctie
`warnEvery` uit `settings.js`). Herstart daarna Node-RED: `docker compose … restart nodered`.

Extra Node-RED-modules: toevoegen in `nodered/package.json` en `docker compose … up -d --build`. Installeren
via de palette in de editor werkt ook, maar die modules staan alleen in het volume.

## 5. Testen zonder PLC

`plc-emulator/` is een OPC UA-server met dezelfde variabelen en NodeIds als de PLC. Hij produceert vanzelf,
met storingen, stilstand, productwissels en af en toe een gereedschapswissel. Zijn milliseconden-teller
begint vlak voor de overloop van 32 bit, zodat die situatie meteen getest wordt.

```bash
docker compose stop     # demo stoppen (poorten vrij)
docker volume create kerckhaert-emulator_db-data      # eenmalig
docker compose --env-file test/emulator.env up -d --build
docker compose --env-file test/emulator.env \
    run --rm -v "$PWD":/repo -w /repo plc-emulator python test/koppeling_test.py
docker compose --env-file test/emulator.env down      # klaar; daarna kan de demo weer aan
```

`test/emulator.env` bevat testwachtwoorden en een eigen projectnaam (`kerckhaert-emulator`) met een eigen
database, zodat testgegevens nooit bij die van de echte lijn komen.

`test/koppeling_test.py` zet de emulator op handmatig en controleert in ongeveer 2 minuten: statuswissels,
onbekende status- en productcodes, het aantal en de tijdstippen van cycli, alarmen openen en sluiten, twee
gereedschapswissels achter elkaar en de minuutwaarden. De test weigert te draaien tegen iets anders dan de
emulator. Je kunt ook met UaExpert naar `opc.tcp://localhost:4840` en zelf waarden schrijven
(`ns=2;s=Emulator.Auto` = FALSE voor handmatig).

## 6. Bekende beperkingen

- **IO-Link master en kalibratie** zitten nog niet in de koppeling (zie begin).
- Bij een **herstart van Node-RED** ontbreekt het lopende deel van die minuut (minder `samples`). Tellers
  verliezen niets: de volgende minuut bevat de hele toename.
- De **schrijfwachtrij staat in het geheugen**: valt de database weg en wordt Node-RED daarna herstart, dan
  is wat nog in de wachtrij stond weg.
- Zonder verbinding worden er **geen cycli** vastgelegd: de productie van de dienst op het operatordashboard mist die
  stuks. De KPI's op Productie en Onderhoud missen niets, want de PLC telt zelf door.
- Meer dan 32 slagen tussen twee keer lezen (Node-RED meer dan ~75 s geblokkeerd) gaat verloren, met een
  waarschuwing in de debug.
