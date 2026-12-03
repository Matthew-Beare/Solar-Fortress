# Component naming

- **Solar Fortress** is the autonomous Venus OS application: electrical control, SOC and maintenance, local operator controls, fallback dashboard and telemetry.
- **Corona** is the companion Linux server application: telemetry ingestion, history, analytics, forecasts, NOAA imagery, economics, alerts, storm planning and advanced Mission Control.
- The repository remains `Solar-Fortress`, with technical source directories `edge/` and `server/`. Shared contracts remain in `protocol/`.
- Use separate release tags `solar-fortress-vX.Y.Z` and `corona-vX.Y.Z` once release gates pass. Do not rename existing live service identifiers, API routes, data keys, or installation paths merely for branding.
- Corona may offer authenticated, expiring plans. Solar Fortress retains autonomous electrical authority and must not depend on Corona for local control or safety.
- Source preview branding does not establish that a new version is deployed.
