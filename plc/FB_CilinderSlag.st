(*
    FB_CilinderSlag – telt een cilinderslag pas na een VOLLEDIGE cyclus: uit -> weer in.

    Ingangen: de twee eindstandsensoren (reedcontact/magnetisch).
    Alleen het aanstuursignaal beschikbaar? Koppel dan xUitgeschoven := xAansturing en
    xIngeschoven := NOT xAansturing (een slag = aansturing aan en weer uit).

    Toestanden:
      ONBEKEND  na opstart; wacht tot de cilinder 'in' meldt (een slag die al bezig was telt niet)
      IN        cilinder ingeschoven, wacht op uit
      UIT       cilinder uitgeschoven, wacht op in -> slag +1
    Een halve beweging (uit, terug zonder de eindstand te halen) telt niet.
*)
FUNCTION_BLOCK FB_CilinderSlag
VAR_INPUT
    xUitgeschoven : BOOL;       // eindstand uit
    xIngeschoven  : BOOL;       // eindstand in
END_VAR
VAR_IN_OUT
    udSlagen      : UDINT;      // persistente teller uit GVL_KPI
END_VAR
VAR_OUTPUT
    xSensorFout   : BOOL;       // beide eindstanden tegelijk: sensor of afstelling controleren
END_VAR
VAR
    iToestand     : INT := 0;   // 0 = ONBEKEND, 1 = IN, 2 = UIT
END_VAR

xSensorFout := xUitgeschoven AND xIngeschoven;

IF NOT xSensorFout THEN
    CASE iToestand OF
        0:  // ONBEKEND: pas tellen na een volledig geziene cyclus, dus eerst 'in' afwachten
            IF xIngeschoven THEN
                iToestand := 1;
            END_IF

        1:  // IN: wacht op uit
            IF xUitgeschoven THEN
                iToestand := 2;
            END_IF

        2:  // UIT: wacht op in
            IF xIngeschoven THEN
                udSlagen := udSlagen + 1;
                iToestand := 1;
            END_IF
    END_CASE
END_IF
