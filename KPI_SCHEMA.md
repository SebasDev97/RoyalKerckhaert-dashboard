# KPI-schema: productie en onderhoud

Dit document beschrijft hoe de KPI's van de dashboards **Lijn – Productie** (`kh-productie`) en
**Lijn – Onderhoud** (`kh-onderhoud`) tot stand komen: van PLC-teller tot paneel. Het schema is het
contract tussen de PLC, de koppeling (Node-RED in de lijnmodus, de simulator in de demo; zie
[KOPPELING.md](KOPPELING.md)) en de dashboards.

```
 PLC (GVL_KPI)                 koppeling                        TimescaleDB                    Grafana
 cumulatieve tellers  ──OPC UA──► elke s lezen, per minuut ──► measurement_1m (last = stand) ──► fn_kpi_* (toename)
 en timers (persistent)          min/gem/max/laatste            + measurement_1h (uurwaarden)     dashboards + alerts
```

## 1. Principes

- **Tellers en timers staan in de PLC**, cumulatief en `PERSISTENT RETAIN` (`plc/GVL_KPI.st`). Een herstart
  van de koppeling of een netwerkonderbreking kost geen data: na het herstel telt de eerste minuut de hele
  toename over de onderbreking mee.
- **De database bewaart de standen, nooit verschillen.** Elke KPI rekent met de **toename** van een teller
  over een periode (`fn_kpi_increase`). Daalt een teller (koude start, nieuwe PLC, overloop van UDINT), dan
  telt de nieuwe stand als toename vanaf 0.
- **Geen orders.** Er wordt één type hoefijzer geproduceerd tot de machine stopt of omgesteld wordt. Een
  **run** is een aaneengesloten periode met hetzelfde product: een nieuwe run begint bij een productwissel
  of bij opstart na `UIT`. Een storing of een onderbroken verbinding beëindigt een run niet. Runs worden
  afgeleid uit `machine_state` (view `v_run`); de PLC hoeft daarvoor niets te resetten.
- **Eén productielijn**: er is geen machine-dimensie.
- **Grenzen in de database**: alert-drempels in `kpi_setting`, levensduur gereedschap in
  `device.rated_life_cycles`. De kleuren van gauges en stats zijn alleen weergave.
- Alle tijden zijn `timestamptz` (UTC opgeslagen); dashboards en dag-/dienstgrenzen gebruiken Europe/Amsterdam.

## 2. Signalen (apparaat `PLC`, bron `opcua`)

De NodeIds zijn **placeholders** (`ns=4;s=|var|HX.Application.GVL_KPI.<variabele>`); de echte namen volgen
uit de Symbol Configuration van het PLC-project. Alle signalen staan in `db/init/03_seed.sql`.

| PLC-variabele (GVL_KPI) | Signaal-key | Soort | Eenheid | Telt |
|---|---|---|---|---|
| `udGoed` | `kpi_goed_count` | counter | stuks | opgaande flanken productsensor uitvoer (alleen goede stuks) |
| `udUitval` | `kpi_uitval_count` | counter | stuks | afkeursensor uitvalgoot of HMI-knop afkeur |
| `udSlagAutomaat` | `kpi_slag_automaat_count` | counter | slagen | flank `Pers_Slag` met `Materiaal_Aanwezig` = TRUE |
| `udSlagLeeg` | `kpi_slag_leeg_count` | counter | slagen | flank `Pers_Slag` met `Materiaal_Aanwezig` = FALSE |
| `udCilinderSlagen` | `kpi_cilinder_slagen_count` | counter | slagen | volledige cyclus uit → in (statemachine) |
| `udVentielSchakelingen` | `kpi_ventiel_schakelingen_count` | counter | — | opgaande flanken `DO_Ventiel` |
| `udGeplandS` | `kpi_gepland_s` | counter | s | `Gepland_Productie` = TRUE |
| `udDraaiS` | `kpi_draai_s` | counter | s | gepland én in productie (kalibratie telt **niet** mee) |
| `udStilGeplandS` | `kpi_stil_gepland_s` | counter | s | gepland, stil door omstellen, kalibratie of gepland onderhoud |
| `udStilOngeplandS` | `kpi_stil_ongepland_s` | counter | s | gepland, stil door storing of stilstand |
| `udActiefS` | `kpi_actief_s` | counter | s | `Machine_Active` = TRUE (draaiuren hoofdmotor/hydrauliek) |
| `xGeplandProductie` | `kpi_gepland` | binary | — | huidige waarde van `Gepland_Productie` (avg = deel van de minuut) |
| `audGereedschapWissel[i]` | `wissel_count` op het gereedschap | counter | — | HMI-melding "gereedschap gewisseld" |

Invariant: `kpi_gepland_s` = `kpi_draai_s` + `kpi_stil_gepland_s` + `kpi_stil_ongepland_s`.

### Gereedschap

Elk gereedschap is een apparaat met `device_class = 'tool'` en een signaal `wissel_count`:

| Slot (PLC) | Tag | Max. slagen (`rated_life_cycles`) |
|---|---|---|
| 1 | `MATRIJS-BOVEN` | 750 000 — **voorbeeldwaarde** |
| 2 | `MATRIJS-ONDER` | 750 000 — **voorbeeldwaarde** |
| 3 | `STEMPEL` | 320 000 — **voorbeeldwaarde** |

Pas de echte waarden aan met `UPDATE device SET rated_life_cycles = … WHERE tag = … AND removed_at IS NULL`.
`NULL` betekent onbekend: dan toont het dashboard geen levensduur en gaat er geen alert af.

## 3. Wat de koppeling moet schrijven

Node-RED doet dit in `nodered/flows/flows.json`; de werking staat in [KOPPELING.md](KOPPELING.md).

1. Elke seconde alle signalen uit tabel 2 lezen via OPC UA.
2. Per minuut per signaal één rij in `measurement_1m`: `min`, `avg`, `max`, `last`, `samples`, met de
   `signal_id` uit `v_signal` (tag + key). Voor tellers is `last` de stand aan het eind van de minuut en
   `min` de laagste stand in de minuut (nodig om resets binnen een uur te herkennen).
3. `machine_state` blijft zoals het is: één rij per statuswissel, met het product. Daar komen de runs en
   de huidige stilstand uit.
4. **Gereedschapswissel:** als `wissel_count` van een gereedschap stijgt, roept de koppeling
   `fn_replace_device(<id huidig gereedschap>, <nieuw serienummer of NULL>, NULL, <tijdstip>, 'Gereedschapswissel')`
   aan. Het oude gereedschap blijft met zijn slagen in de historie; het nieuwe begint bij 0.

## 4. Rekenregels in de database (`db/init/05_kpi.sql`)

| Object | Doel |
|---|---|
| `fn_kpi_deltas(key, t0, t1)` | toename per meetpunt in `[t0, t1)`; hele uren uit `measurement_1h`, randen uit `measurement_1m` |
| `fn_kpi_increase(key, t0, t1)` | totale toename in `[t0, t1)` |
| `fn_kpi_series(key, t0, t1, vak)` | toename per tijdvak (Europe/Amsterdam) voor tijdreeksen |
| `v_run`, `fn_run(start)` | productieruns; `fn_run(0)` = huidige run |
| `fn_kpi_oee(t0, t1)` | geplande tijd, draaitijd, stilstand, goed, uitval, B, P, K, OEE en controle |
| `v_tool_life` | slagen sinds montage en resterende levensduur per gereedschap |
| `fn_current_unplanned_stop()` | huidige aaneengesloten ongeplande stilstand (minuten) |
| `kpi_setting` | alert-drempels en de grens voor `GEEN VERBINDING` |
| `machine_state_category` | indeling van statussen in productie / gepland / ongepland / uit / onbekend (`GEEN VERBINDING`) |

**Toename van een teller.** Voor elk meetpunt: `stand − vorige stand`. Is de stand gedaald (reset), dan
telt de nieuwe stand. Het allereerste meetpunt ooit telt `last − min` (de toename binnen dat meetpunt).
Bevat een heel uur een reset (min van het uur < vorige stand), dan rekent de query met minuutdata, zodat
er ook dan niets verloren gaat. Het eerste uur met data (geen eerdere stand in de 31 dagen ervoor) rekent altijd
met minuutdata, omdat een reset daar niet aan de uurwaarde te zien is. Resolutie: één minuut.

## 5. KPI-formules

| KPI | Formule | Paneel |
|---|---|---|
| Goede stuks afgelopen uur | toename `kpi_goed_count` in de laatste 60 min | Productie |
| Totaal geproduceerd afgelopen uur | goed + uitval in de laatste 60 min | Productie |
| Gemiddeld per uur over de run | aantal sinds runstart / verstreken uren (inclusief stilstand) | Productie |
| Uitvalpercentage | uitval / (goed + uitval) | Productie |
| **Beschikbaarheid** | draaitijd / geplande productietijd | Productie |
| **Prestatie** | ideale tijd / draaitijd, met ideale tijd = Σ per run (goed + uitval) × `product.nominal_cycle_s`; begrensd op 100 % | Productie |
| Prestatie onbegrensd | idem zonder grens; boven 100 % klopt de cyclustijd of de telling niet | Productie (paneel Controle) |
| **Kwaliteit** | goed / (goed + uitval) | Productie |
| **OEE** | beschikbaarheid × prestatie × kwaliteit | Productie |
| Controle | Σ goed × `nominal_cycle_s` / geplande tijd; gelijk aan de OEE bij één product (bij meerdere producten in de periode een kleine afwijking) | Productie |
| Stilstand gepland / ongepland | toename `kpi_stil_gepland_s` / `kpi_stil_ongepland_s` ÷ 60 (vandaag, dienst, run) | Productie |
| Cilinderslagen, ventielbewegingen | tellerstand en toename in de periode | Onderhoud |
| Draaiuren | `kpi_actief_s` ÷ 3600 | Onderhoud |
| Lege slagen % | leeg / (automaat + leeg) | Onderhoud |
| Resterende levensduur | 100 % − slagen sinds montage / `rated_life_cycles` × 100 % (slagen = automaat + leeg) | Onderhoud |

**Geen data:** bij een noemer van 0 (geen geplande tijd, geen draaitijd, geen productie) geeft
`fn_kpi_oee` `NULL`, en Grafana toont "geen data" in plaats van 0 % of een fout.

**Ideale cyclustijd** komt per product uit `product.nominal_cycle_s` (nu 2,40–2,60 s). Aanpassen:
`UPDATE product SET nominal_cycle_s = 2.35 WHERE code = 'VOOR-0';`

## 6. Alerts (`grafana/provisioning/alerting/kpi_alerts.yml`)

| Alert | Gaat af als | Instelling |
|---|---|---|
| Gereedschap bijna versleten | resterende levensduur < drempel (één melding per gereedschap) | `gereedschap_alarm_pct` (10) |
| OEE onder drempel | OEE over het venster < drempel, 5 min lang; alleen bij genoeg geplande tijd | `oee_alarm_pct` (60), `oee_venster_min` (60), `oee_min_gepland_min` (30) |
| Ongeplande stilstand te lang | aaneengesloten storing/stilstand tijdens geplande productie > drempel | `stilstand_alarm_min` (15) |
| Geen gegevens uit de PLC | er langer dan 5 min niets is binnengekomen (ook als de database niet antwoordt) | `geen_data_alarm_min` (5) |

Drempel wijzigen: `UPDATE kpi_setting SET value = 65 WHERE key = 'oee_alarm_pct';` (werkt bij de volgende
evaluatie, binnen een minuut). Het contactpunt **Kerckhaert TD (placeholder)** is een webhook naar een
niet-bestaand adres: vul de echte bestemming in voordat dit op de lijn draait.

## 7. PLC koppelen (CODESYS, Hitachi HX)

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
   `db/init/03_seed.sql` (kolom `address`).

## 8. Resets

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

## 9. Bekende beperkingen

- Resolutie één minuut: "afgelopen uur" telt de minuutrijen vanaf `now() − 1 uur`.
- Kalibratiestuks gaan door de pers en tellen als uitval. Ze tellen ook mee in de prestatie, terwijl
  kalibratietijd geen draaitijd is; bij enkele stuks per kalibratie is dat verwaarloosbaar.
- De ideale tijd wordt per run berekend. Een productwissel midden in een minuut wordt aan de run
  toegerekend waarin die minuut begint.
- De simulator vult deze tellers nu met aannames: de klemcilinder (V1) beweegt alleen met blank en
  `DO_Ventiel` is de uitwerper (V2) bij elke slag. Dat zijn geen echte lijngegevens.
