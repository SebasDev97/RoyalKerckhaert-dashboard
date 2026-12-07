(*
    GVL_Dashboard – procesvariabelen die de koppeling (Node-RED) via OPC UA leest
    en wegschrijft naar machine_state, alarm en cycle. Zie KOPPELING.md.

    * Geen persistente variabelen nodig: na een herstart begint de cycluslog opnieuw en
      neemt de koppeling de nieuwe stand als beginpunt.
    * Zet alle variabelen in de Symbol Configuration (lezen). De NodeIds staan in de
      database (tabel plc_node, db/init/06_koppeling.sql); pas ze daar aan als de echte
      namen anders zijn.
    * Wordt gevuld door PRG_Dashboard (elke cyclus aanroepen).
*)
VAR_GLOBAL CONSTANT
    cMaxAlarm      : INT := 64;     // axAlarm[1..64]; betekenis per index in alarm_def.plc_index
    cCyclusBuffer  : INT := 32;     // plekken in de ringbuffer (32 x ~2,5 s = ruim een minuut marge)
END_VAR

VAR_GLOBAL
    // --- status ------------------------------------------------------------- plc_node-key
    iStatus        : INT;           // 0 UIT, 1 PRODUCTIE, 2 STORING, 3 STILSTAND,        status
                                    // 4 OMSTELLEN, 5 KALIBRATIE (tabel plc_status_code)
    sProduct       : STRING(20);    // productcode zoals in tabel product, bijv. 'VOOR-0'  product
    axAlarm        : ARRAY[1..cMaxAlarm] OF BOOL;   // TRUE = alarm actief                   alarm

    // --- cycluslog (ringbuffer, gevuld door FB_CyclusLog) ---------------------
    udNuMs         : UDINT;         // TIME() in ms, elke cyclus bijgewerkt               nu_ms
    udCyclusNr     : UDINT;         // volgnummer laatst gelogde cyclus                   cyclus_nr
    audCyclusNr    : ARRAY[0..cCyclusBuffer - 1] OF UDINT;   // volgnummer per plek          cyclus_buf_nr
    audCyclusMs    : ARRAY[0..cCyclusBuffer - 1] OF UDINT;   // TIME() in ms van de slag     cyclus_buf_ms
    arCyclustijd   : ARRAY[0..cCyclusBuffer - 1] OF REAL;    // s; 0 = eerste na stilstand   cyclus_buf_tijd
    axCyclusGoed   : ARRAY[0..cCyclusBuffer - 1] OF BOOL;    // TRUE = goed stuk             cyclus_buf_goed
    axCyclusBlank  : ARRAY[0..cCyclusBuffer - 1] OF BOOL;    // TRUE = blank aanwezig        cyclus_buf_blank
END_VAR
