(*
    GVL_KPI – KPI-tellers en -timers voor het lijndashboard (zie KPI_SCHEMA.md)

    * Alle tellers zijn CUMULATIEF en worden nooit gereset. Het dashboard rekent met de
      toename over een periode; een koude start of overloop van UDINT wordt daar afgehandeld.
    * PERSISTENT RETAIN: de standen overleven een stroomuitval, warme/koude reset en een
      nieuwe download. Controleer na het toevoegen dat de variabelen in de lijst
      'Persistent Variables' staan (CODESYS: rechtsklik PersistentVars > 'Declarations' >
      'Add all instance paths'). Hoe dit precies werkt verschilt per CODESYS-versie en
      PLC-firmware (Hitachi HX): test het één keer met een uit/aan-cyclus.
    * Zet alle variabelen in de Symbol Configuration (lezen), zodat de OPC UA-server ze
      aanbiedt. De koppeling (Node-RED) leest ze elke seconde en schrijft per minuut de
      laatste stand naar measurement_1m. De signaal-keys staan in db/init/03_seed.sql.
*)
VAR_GLOBAL CONSTANT
    cMaxGereedschap : INT := 3;     // 1 = MATRIJS-BOVEN, 2 = MATRIJS-ONDER, 3 = STEMPEL (zie tabel device)
END_VAR

VAR_GLOBAL PERSISTENT RETAIN
    // --- productie ---------------------------------------------------------- signaal-key
    udGoed                : UDINT;   // goede stuks (productsensor uitvoer)         kpi_goed_count
    udUitval              : UDINT;   // uitval (afkeursensor of HMI-knop)           kpi_uitval_count

    // --- persslagen --------------------------------------------------------
    udSlagAutomaat        : UDINT;   // persslag met materiaal in de matrijs        kpi_slag_automaat_count
    udSlagLeeg            : UDINT;   // persslag zonder materiaal                   kpi_slag_leeg_count

    // --- onderhoud ---------------------------------------------------------
    udCilinderSlagen      : UDINT;   // volledige cyclus uit -> in                  kpi_cilinder_slagen_count
    udVentielSchakelingen : UDINT;   // opgaande flanken DO_Ventiel                 kpi_ventiel_schakelingen_count

    // --- bedrijfstijd in seconden -------------------------------------------
    udGeplandS            : UDINT;   // Gepland_Productie = TRUE                    kpi_gepland_s
    udDraaiS              : UDINT;   // gepland én in productie                     kpi_draai_s
    udStilGeplandS        : UDINT;   // gepland, stil: omstellen/kalibratie/onderh. kpi_stil_gepland_s
    udStilOngeplandS      : UDINT;   // gepland, stil: storing/stilstand            kpi_stil_ongepland_s
    udActiefS             : UDINT;   // Machine_Active = TRUE (draaiuren)           kpi_actief_s

    // --- gereedschap -------------------------------------------------------
    audGereedschapWissel  : ARRAY[1..cMaxGereedschap] OF UDINT;  // HMI-meldingen 'gewisseld'   wissel_count (per gereedschap)
    audGereedschapSlagen  : ARRAY[1..cMaxGereedschap] OF UDINT;  // alleen voor de HMI: slagen sinds wissel
                                                                  // (het dashboard rekent zelf vanaf de wissel)
END_VAR

VAR_GLOBAL
    xGeplandProductie     : BOOL;    // kopie van Gepland_Productie voor OPC UA     kpi_gepland
END_VAR
