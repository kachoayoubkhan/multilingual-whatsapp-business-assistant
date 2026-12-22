# Low-stock review

A read-only Next.js companion to the WhatsApp Business Assistant. The synthetic rows use the field names and inclusive reorder threshold from [the FastAPI inventory route](../src/whatsapp_assistant/api/inventory.py) and [ProductOut](../src/whatsapp_assistant/schemas/business.py). There is no backend connection, chat integration, live business data or write path.

## Local checks

Use Node 24 and npm. From this folder run:

```sh
npm ci
npm test
npm run build
npm start -- -p 49337
```

Open http://127.0.0.1:49337 and filter for out-of-stock items. In a separate terminal, on a fresh process, run:

```sh
curl -i http://127.0.0.1:49337/api/export
curl -i "http://127.0.0.1:49337/api/stock?limit=-1"
curl -i http://127.0.0.1:49337/api/stock
```

The first two calls should return 401 and 400 respectively. Repeat the last command three more times within one minute. The fourth valid request returns 429 with Retry-After. Invalid requests are rejected before the sample quota is counted. The quota is shared within one process and resets on cold starts. Use a distributed counter scoped by authenticated principal for a real service.

The export is disabled unless a server-only STOCK_KEY is present. Only a matching bearer grants access to synthetic SKUs and quantities. This is a single-purpose capability, not a replacement for the backend's tenant-specific permissions. No key is needed for the page or for negative tests. Never reuse a real credential.

To reproduce the browser bundle check, set STOCK_KEY to the harmless string FICTIONAL-STOCK-MARKER in the build shell. Run npm run build and then node scan.cjs. Expect zero matching static JavaScript files. This checks only that marker. The intentionally insecure comparison build is excluded.

The page renders only four fields per row. The response policy denies framing and plugins and limits forms and base URLs. It does not enforce a script nonce policy. Keep deployment limited to this folder, without secrets or any private application configuration.
