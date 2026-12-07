(*
    FB_CyclusLog – legt elke persslag in automatisch bedrijf vast in de ringbuffer van
    GVL_Dashboard. De koppeling leest de buffer elke seconde en schrijft per slag één
    rij in de tabel cycle.

    * Waarom een ringbuffer: de koppeling leest één keer per seconde. Met een buffer van
      32 plekken mist ze geen enkele slag, ook niet als ze een halve minuut niets leest.
    * Het tijdstip is TIME() in ms. De koppeling leest ook udNuMs en rekent zo het echte
      tijdstip uit; de klok van de PLC hoeft niet gelijk te lopen.
    * Het volgnummer per plek wordt als LAATSTE geschreven. De koppeling gebruikt een plek
      pas als audCyclusNr klopt, zodat ze nooit een half geschreven plek leest.
    * De cyclustijd is de tijd sinds de vorige slag in automatisch bedrijf. De eerste slag
      na een stilstand krijgt 0 (de koppeling schrijft dan NULL).
*)
FUNCTION_BLOCK FB_CyclusLog
VAR_INPUT
    xPersSlag          : BOOL;      // pers gaat omlaag (zelfde signaal als bij FB_KPI)
    xInProductie       : BOOL;      // automatisch bedrijf; alleen dan wordt een slag gelogd
    xMateriaalAanwezig : BOOL;      // blank in de matrijs bij de slag
    xStukGoed          : BOOL;      // beslissing goed/afkeur voor dit stuk (zie PRG_Dashboard)
END_VAR
VAR
    fbFlank            : R_TRIG;
    xVorigeGeldig      : BOOL;      // er is een vorige slag in hetzelfde productieblok
    udVorigeMs         : UDINT;
    iPlek              : INT;
END_VAR
VAR_TEMP
    udNuMs             : UDINT;
END_VAR

udNuMs := TIME_TO_UDINT(TIME());
GVL_Dashboard.udNuMs := udNuMs;

IF NOT xInProductie THEN
    xVorigeGeldig := FALSE;         // na een stop telt de volgende slag als eerste
END_IF

fbFlank(CLK := xPersSlag);
IF fbFlank.Q AND xInProductie THEN
    iPlek := UDINT_TO_INT((GVL_Dashboard.udCyclusNr + 1) MOD INT_TO_UDINT(GVL_Dashboard.cCyclusBuffer));

    GVL_Dashboard.audCyclusMs[iPlek] := udNuMs;
    IF xVorigeGeldig THEN
        GVL_Dashboard.arCyclustijd[iPlek] := UDINT_TO_REAL(udNuMs - udVorigeMs) / 1000.0;   // unsigned: klopt over de overloop heen
    ELSE
        GVL_Dashboard.arCyclustijd[iPlek] := 0.0;
    END_IF
    GVL_Dashboard.axCyclusGoed[iPlek]  := xStukGoed;
    GVL_Dashboard.axCyclusBlank[iPlek] := xMateriaalAanwezig;

    // volgnummer als laatste: pas nu is de plek compleet
    GVL_Dashboard.audCyclusNr[iPlek] := GVL_Dashboard.udCyclusNr + 1;
    GVL_Dashboard.udCyclusNr         := GVL_Dashboard.udCyclusNr + 1;

    udVorigeMs    := udNuMs;
    xVorigeGeldig := TRUE;
END_IF
