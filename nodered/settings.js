/**
 * Node-RED-instellingen voor de koppeling PLC -> TimescaleDB (zie KOPPELING.md).
 *
 * Alle geheimen en adressen komen uit omgevingsvariabelen (docker-compose.lijn.yml / .env),
 * nooit uit de flows. Zo kan nodered/flows/flows.json gewoon in git.
 *
 *   OPCUA_ENDPOINT          opc.tcp://<ip-plc>:4840 (CODESYS: standaard poort 4840)
 *   OPCUA_SECURITY_MODE     None | Sign | SignAndEncrypt
 *   OPCUA_SECURITY_POLICY   None | Basic256Sha256 | Aes128_Sha256_RsaOaep | Aes256_Sha256_RsaPss
 *   OPCUA_USER / OPCUA_PASSWORD   leeg = anoniem
 *   DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD   schrijfgebruiker 'koppeling'
 *   NODERED_ADMIN_PASSWORD  wachtwoord van de editor (gebruiker admin)
 *   NODERED_CREDENTIAL_SECRET  sleutel voor eventuele credentials in de editor
 */
const bcrypt = require('bcryptjs');
const opcua = require('node-opcua-client');
const { OPCUACertificateManager } = require('node-opcua-certificate-manager');

const adminPassword = process.env.NODERED_ADMIN_PASSWORD;

const WARN_INTERVAL_MS = 10 * 60 * 1000;

/**
 * Waarschuwing die zich niet elke seconde herhaalt: per functienode en sleutel hooguit één keer per interval.
 * Gebruik in een functienode:
 *   const warnEvery = global.get('warnEvery')(node, context);
 *   warnEvery('sleutel', 'tekst');
 */
function createWarnEvery(node, context) {
    return (key, text, intervalMs = WARN_INTERVAL_MS) => {
        const now = Date.now();
        const warned = context.get('warned') || {};
        if (!warned[key] || now - warned[key] > intervalMs) {
            warned[key] = now;
            context.set('warned', warned);
            node.warn(text);
        }
    };
}

module.exports = {
    uiPort: 1880,

    // Flows staan in de repo (gemount op /flows): Deploy in de editor schrijft direct naar git.
    flowFile: '/flows/flows.json',
    flowFilePretty: true,
    credentialSecret: process.env.NODERED_CREDENTIAL_SECRET || 'kerckhaert-koppeling',

    // Editor alleen met wachtwoord; zonder NODERED_ADMIN_PASSWORD is de editor uitgeschakeld voor schrijven.
    adminAuth: {
        type: 'credentials',
        users: adminPassword
            ? [{ username: 'admin', password: bcrypt.hashSync(adminPassword, 8), permissions: '*' }]
            : [],
        default: adminPassword ? undefined : { permissions: 'read' },
    },

    // Modules en hulpfuncties voor de functienodes (modules zitten in de image, werkt zonder internet)
    functionGlobalContext: {
        warnEvery: createWarnEvery,
        opcua,
        opcuaCertificateManager: () => new OPCUACertificateManager({
            rootFolder: '/data/pki',                    // clientcertificaat blijft bewaard in het volume
            automaticallyAcceptUnknownCertificate: true, // servercertificaat van de PLC vertrouwen (gesloten lijnnetwerk)
        }),
    },
    exportGlobalContextKeys: false,
    functionExternalModules: false,

    logging: {
        console: { level: 'info', metrics: false, audit: false },
    },

    editorTheme: {
        page: { title: 'Kerckhaert koppeling' },
        header: { title: 'Kerckhaert koppeling (PLC → database)' },
        projects: { enabled: false },
        tours: false,
    },
};
