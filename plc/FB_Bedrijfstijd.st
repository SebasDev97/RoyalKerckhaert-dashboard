(*
    FB_Bedrijfstijd – telt de seconden dat xActief TRUE is in een persistente teller.

    * Gebruikt de werkelijk verstreken tijd tussen twee aanroepen (TIME()), niet het aantal
      PLC-cycli, zodat een wisselende cyclustijd geen afwijking geeft.
    * Restanten onder 1 s worden onthouden, dus er gaat niets verloren door afronden.
    * Een sprong van meer dan 10 s (breakpoint, taak gestopt) telt niet mee.
*)
FUNCTION_BLOCK FB_Bedrijfstijd
VAR_INPUT
    xActief    : BOOL;
END_VAR
VAR_IN_OUT
    udSeconden : UDINT;         // persistente teller uit GVL_KPI
END_VAR
VAR
    xInit      : BOOL;
    udVorigeMs : UDINT;
    udRestMs   : UDINT;
END_VAR
VAR_TEMP
    udNuMs     : UDINT;
    udDeltaMs  : UDINT;
END_VAR

udNuMs := TIME_TO_UDINT(TIME());       // ms sinds systeemstart; loopt na ~49 dagen over
IF NOT xInit THEN
    udVorigeMs := udNuMs;
    xInit := TRUE;
END_IF
udDeltaMs := udNuMs - udVorigeMs;      // unsigned aftrekken: klopt ook over de overloop heen
udVorigeMs := udNuMs;
IF udDeltaMs > 10000 THEN
    udDeltaMs := 0;
END_IF

IF xActief THEN
    udRestMs := udRestMs + udDeltaMs;
    IF udRestMs >= 1000 THEN
        udSeconden := udSeconden + udRestMs / 1000;
        udRestMs := udRestMs MOD 1000;
    END_IF
END_IF
