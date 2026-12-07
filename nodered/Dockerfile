FROM nodered/node-red:5.0.10
# Extra modules in de map van Node-RED zelf, zodat ze offline beschikbaar zijn (geen npm op de lijn)
COPY package.json /usr/src/node-red/kerckhaert-package.json
RUN cd /usr/src/node-red \
 && npm install --omit=dev --no-update-notifier --no-fund --no-audit \
        $(node -e "const d=require('./kerckhaert-package.json').dependencies;console.log(Object.entries(d).map(([k,v])=>k+'@'+v).join(' '))")
