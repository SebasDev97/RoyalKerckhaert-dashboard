(*
    PRG_Dashboard – vult GVL_Dashboard vanuit het machineprogramma.

    !! Alle namen die met TODO_ beginnen zijn PLACEHOLDERS. Vervang ze door de echte
    !! variabelen uit het machineprogramma. Zolang dat niet gebeurd is compileert dit
    !! programma bewust NIET, zodat er niets ongemerkt op FALSE blijft staan.

    Aanroepen: elke cyclus, in dezelfde taak als PRG_KPI, zodat geen persslag gemist wordt.
*)
PROGRAM PRG_Dashboard
VAR
    fbCyclus : FB_CyclusLog;
END_VAR

// ---- machinestatus (codes: tabel plc_status_code). Volgorde = voorrang.
IF NOT TODO_Machine_Aan THEN
    GVL_Dashboard.iStatus := 0;                 // UIT
ELSIF TODO_Storing_Actief THEN
    GVL_Dashboard.iStatus := 2;                 // STORING: een alarm houdt de machine stil
ELSIF TODO_Kalibratie_Actief THEN
    GVL_Dashboard.iStatus := 5;                 // KALIBRATIE (telt als geplande stilstand)
ELSIF TODO_Omstellen_Actief THEN
    GVL_Dashboard.iStatus := 4;                 // OMSTELLEN
ELSIF TODO_Machine_Running THEN
    GVL_Dashboard.iStatus := 1;                 // PRODUCTIE: automatisch bedrijf
ELSE
    GVL_Dashboard.iStatus := 3;                 // STILSTAND: aan, maar staat stil zonder storing
END_IF

// ---- product: code zoals in de database (tabel product). Onbekende code -> product leeg.
GVL_Dashboard.sProduct := TODO_Actief_Product;

// ---- alarmen: index = alarm_def.plc_index (db/init/06_koppeling.sql)
GVL_Dashboard.axAlarm[1] := TODO_Alarm_Geen_Blank;              // A101
GVL_Dashboard.axAlarm[2] := TODO_Alarm_Blank_Positie;           // A102
GVL_Dashboard.axAlarm[3] := TODO_Alarm_Uitlijning_Matrijs;      // A120
GVL_Dashboard.axAlarm[4] := TODO_Alarm_Pers_Overbelast;         // A205
GVL_Dashboard.axAlarm[5] := TODO_Alarm_Aandrijving_Toevoer;     // A206
GVL_Dashboard.axAlarm[6] := TODO_Alarm_Ventiel_V2_Kortsluiting; // A310
GVL_Dashboard.axAlarm[7] := TODO_Alarm_Hulpvoeding_EB80;        // A320
GVL_Dashboard.axAlarm[8] := TODO_Alarm_Noodstop;                // A400
GVL_Dashboard.axAlarm[9] := TODO_Alarm_Persluchtdruk;           // A410

// ---- cycluslog: elke persslag in automatisch bedrijf
fbCyclus(
    xPersSlag          := TODO_Pers_Slag,               // zelfde signaal als in PRG_KPI
    xInProductie       := TODO_Machine_Running,         // automatisch bedrijf, NIET tijdens kalibratie
    xMateriaalAanwezig := TODO_Materiaal_Aanwezig,
    xStukGoed          := NOT TODO_Stuk_Afgekeurd       // afkeurbeslissing van de machine voor dit stuk;
                                                        // bestaat die niet: TRUE (uitval komt dan alleen
                                                        // uit kpi_uitval_count)
);
