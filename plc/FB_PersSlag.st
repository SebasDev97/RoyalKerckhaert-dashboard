(*
    FB_PersSlag – deelt elke persslag in als automaatslag (met materiaal) of lege slag.

    Materiaal_Aanwezig wordt EENMALIG bemonsterd op de opgaande flank van Pers_Slag
    (pers gaat omlaag), niet continu. Zo telt één slag precies één keer, ook als de
    materiaalsensor tijdens de slag omschakelt.
*)
FUNCTION_BLOCK FB_PersSlag
VAR_INPUT
    xPersSlag          : BOOL;      // pers gaat omlaag (slagdetectie)
    xMateriaalAanwezig : BOOL;      // hoefijzer/staf in de matrijs
END_VAR
VAR_IN_OUT
    udAutomaat         : UDINT;     // persistente tellers uit GVL_KPI
    udLeeg             : UDINT;
END_VAR
VAR_OUTPUT
    xSlag              : BOOL;      // TRUE in de cyclus van een nieuwe slag
END_VAR
VAR
    fbFlank            : R_TRIG;
END_VAR

fbFlank(CLK := xPersSlag);
xSlag := fbFlank.Q;
IF xSlag THEN
    IF xMateriaalAanwezig THEN
        udAutomaat := udAutomaat + 1;
    ELSE
        udLeeg := udLeeg + 1;
    END_IF
END_IF
