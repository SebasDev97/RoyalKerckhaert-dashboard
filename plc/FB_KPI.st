(*
    FB_KPI – alle KPI-tellers en -timers voor het lijndashboard. Eén instantie, elke cyclus
    aanroepen (zie PRG_KPI). Schrijft rechtstreeks in GVL_KPI.

    Bedrijfstijd (alleen binnen geplande productietijd):
        gepland            = xGeplandProductie
        draaitijd          = gepland EN xInProductie
        geplande stilstand = gepland EN NIET xInProductie EN xGeplandeStop
        ongepl. stilstand  = gepland EN NIET xInProductie EN NIET xGeplandeStop
      -> gepland = draaitijd + geplande stilstand + ongeplande stilstand
      xInProductie hoort FALSE te zijn tijdens kalibratie: kalibratie telt als (geplande) stilstand.
      xGeplandeStop = omstellen, kalibratie of gepland onderhoud; zelfde indeling als de
      database-tabel machine_state_category.

    Gereedschapswissel (reset per gereedschap): een HMI-puls op axGereedschapGewisseld[i]
      verhoogt audGereedschapWissel[i] en zet de HMI-teller audGereedschapSlagen[i] op 0.
      De totale tellers blijven staan. De koppeling ziet wissel_count stijgen en registreert
      de wissel in de database (fn_replace_device); het dashboard telt vanaf dat moment.

    Orders: die zijn er niet. Een productierun (zelfde product tot een wissel of stop) wordt
      in de database afgeleid uit machine_state; in de PLC is daarvoor geen reset nodig.
*)
FUNCTION_BLOCK FB_KPI
VAR_INPUT
    // productie
    xProductSensor      : BOOL;     // productsensor uitvoer: alleen goede stuks
    xAfkeurSensor       : BOOL;     // afkeursensor uitvalgoot (FALSE als niet aanwezig)
    xAfkeurKnop         : BOOL;     // HMI-/drukknop 'afkeur' bij handmatig sorteren (FALSE als niet gebruikt)
    tSensorFilter       : TIME := T#0MS;    // ontdendertijd product- en afkeursensor
    // pers
    xPersSlag           : BOOL;
    xMateriaalAanwezig  : BOOL;
    // cilinder en ventiel
    xCilinderUit        : BOOL;
    xCilinderIn         : BOOL;
    xDoVentiel          : BOOL;     // uitgang van de PLC naar het ventiel
    // status
    xGeplandProductie   : BOOL;
    xInProductie        : BOOL;     // Machine_Running in automatisch bedrijf, NIET tijdens kalibratie
    xGeplandeStop       : BOOL;     // stil door omstellen, kalibratie of gepland onderhoud
    xMachineActief      : BOOL;     // Machine_Active: hoofdmotor/hydrauliekpomp aan
    // gereedschap (HMI)
    axGereedschapGewisseld : ARRAY[1..GVL_KPI.cMaxGereedschap] OF BOOL;
END_VAR
VAR_OUTPUT
    xCilinderSensorFout : BOOL;
END_VAR
VAR
    fbGoed       : FB_KpiTeller;
    fbAfkeur     : FB_KpiTeller;
    fbVentiel    : FB_KpiTeller;
    fbPers       : FB_PersSlag;
    fbCilinder   : FB_CilinderSlag;
    fbGepland    : FB_Bedrijfstijd;
    fbDraai      : FB_Bedrijfstijd;
    fbStilGepl   : FB_Bedrijfstijd;
    fbStilOngepl : FB_Bedrijfstijd;
    fbActief     : FB_Bedrijfstijd;
    afbWissel    : ARRAY[1..GVL_KPI.cMaxGereedschap] OF R_TRIG;
    i            : INT;
END_VAR

// ---------------------------------------------------------------- productie
fbGoed(xSignaal := xProductSensor, tFilter := tSensorFilter, udTeller := GVL_KPI.udGoed);
// afkeursensor en HMI-knop samen: één teller (gebruik er één, of beide als ze elkaar niet overlappen)
fbAfkeur(xSignaal := xAfkeurSensor OR xAfkeurKnop, tFilter := tSensorFilter, udTeller := GVL_KPI.udUitval);

// ---------------------------------------------------------------- pers
fbPers(xPersSlag := xPersSlag, xMateriaalAanwezig := xMateriaalAanwezig,
       udAutomaat := GVL_KPI.udSlagAutomaat, udLeeg := GVL_KPI.udSlagLeeg);
IF fbPers.xSlag THEN
    FOR i := 1 TO GVL_KPI.cMaxGereedschap DO
        GVL_KPI.audGereedschapSlagen[i] := GVL_KPI.audGereedschapSlagen[i] + 1;
    END_FOR
END_IF

// ---------------------------------------------------------------- cilinder en ventiel
fbCilinder(xUitgeschoven := xCilinderUit, xIngeschoven := xCilinderIn, udSlagen := GVL_KPI.udCilinderSlagen);
xCilinderSensorFout := fbCilinder.xSensorFout;
fbVentiel(xSignaal := xDoVentiel, udTeller := GVL_KPI.udVentielSchakelingen);

// ---------------------------------------------------------------- bedrijfstijd
GVL_KPI.xGeplandProductie := xGeplandProductie;
fbGepland   (xActief := xGeplandProductie,                                                   udSeconden := GVL_KPI.udGeplandS);
fbDraai     (xActief := xGeplandProductie AND xInProductie,                                  udSeconden := GVL_KPI.udDraaiS);
fbStilGepl  (xActief := xGeplandProductie AND NOT xInProductie AND xGeplandeStop,            udSeconden := GVL_KPI.udStilGeplandS);
fbStilOngepl(xActief := xGeplandProductie AND NOT xInProductie AND NOT xGeplandeStop,        udSeconden := GVL_KPI.udStilOngeplandS);
fbActief    (xActief := xMachineActief,                                                      udSeconden := GVL_KPI.udActiefS);

// ---------------------------------------------------------------- gereedschapswissel (HMI)
FOR i := 1 TO GVL_KPI.cMaxGereedschap DO
    afbWissel[i](CLK := axGereedschapGewisseld[i]);
    IF afbWissel[i].Q THEN
        GVL_KPI.audGereedschapWissel[i] := GVL_KPI.audGereedschapWissel[i] + 1;
        GVL_KPI.audGereedschapSlagen[i] := 0;
    END_IF
END_FOR
