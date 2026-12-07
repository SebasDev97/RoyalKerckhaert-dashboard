(*
    FB_KpiTeller – telt opgaande flanken (0 -> 1) van een signaal in een persistente teller.

    * Flankdetectie met R_TRIG: een signaal dat lang hoog blijft telt één keer.
    * tFilter: het signaal moet minstens zo lang hoog zijn voordat het telt
      (tegen denderen van een sensor). T#0MS = geen filter.
    * UDINT loopt na 4.294.967.295 over naar 0; het dashboard vangt dat op.
*)
FUNCTION_BLOCK FB_KpiTeller
VAR_INPUT
    xSignaal : BOOL;
    tFilter  : TIME := T#0MS;
END_VAR
VAR_IN_OUT
    udTeller : UDINT;           // persistente teller uit GVL_KPI
END_VAR
VAR_OUTPUT
    xPuls    : BOOL;            // TRUE in de cyclus waarin geteld wordt
END_VAR
VAR
    fbFilter : TON;
    fbFlank  : R_TRIG;
END_VAR

fbFilter(IN := xSignaal, PT := tFilter);
fbFlank(CLK := fbFilter.Q);
xPuls := fbFlank.Q;
IF xPuls THEN
    udTeller := udTeller + 1;
END_IF
