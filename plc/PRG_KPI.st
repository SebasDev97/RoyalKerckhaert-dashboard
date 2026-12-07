(*
    PRG_KPI – koppelt de echte I/O en machinestatus aan FB_KPI.

    !! Alle namen die met TODO_ beginnen zijn PLACEHOLDERS. Vervang ze door de echte
    !! variabelen uit het machineprogramma. Zolang dat niet gebeurd is compileert dit
    !! programma bewust NIET, zodat er niets ongemerkt op FALSE blijft staan.

    Aanroepen: elke cyclus, in dezelfde taak als de machinebesturing (of een snellere),
    zodat geen enkele puls van de productsensor of Pers_Slag gemist wordt. Een puls moet
    minstens één taakcyclus hoog zijn.
*)
PROGRAM PRG_KPI
VAR
    fbKpi : FB_KPI;
END_VAR

// ---- gereedschapswissel vanaf de HMI (puls); slotnummers zoals in GVL_KPI
fbKpi.axGereedschapGewisseld[1] := TODO_HMI_Wissel_MatrijsBoven;
fbKpi.axGereedschapGewisseld[2] := TODO_HMI_Wissel_MatrijsOnder;
fbKpi.axGereedschapGewisseld[3] := TODO_HMI_Wissel_Stempel;

fbKpi(
    // ---- productie
    xProductSensor     := TODO_Productsensor,           // sensor uitvoer, telt alleen goede stuks
    xAfkeurSensor      := TODO_Afkeursensor,            // sensor uitvalgoot; FALSE als die er niet is
    xAfkeurKnop        := TODO_HMI_Afkeurknop,          // HMI-knop afkeur; FALSE als niet gebruikt
    tSensorFilter      := T#0MS,                        // TODO: ontdendertijd bepalen (bijv. T#20MS)

    // ---- pers
    xPersSlag          := TODO_Pers_Slag,               // pers gaat omlaag
    xMateriaalAanwezig := TODO_Materiaal_Aanwezig,      // hoefijzer/staf in de matrijs

    // ---- cilinder en ventiel
    xCilinderUit       := TODO_Cilinder_Eindstand_Uit,
    xCilinderIn        := TODO_Cilinder_Eindstand_In,
    xDoVentiel         := TODO_DO_Ventiel,              // uitgang naar het ventiel

    // ---- status
    xGeplandProductie  := TODO_Gepland_Productie,       // PLC-signaal geplande productietijd
    xInProductie       := TODO_Machine_Running,         // automatisch bedrijf, NIET tijdens kalibratie
    xGeplandeStop      := TODO_Omstellen OR TODO_Kalibratie OR TODO_Gepland_Onderhoud,
    xMachineActief     := TODO_Machine_Active           // hoofdmotor/hydrauliekpomp aan
);
