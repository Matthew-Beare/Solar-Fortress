# Solar Fortress

**Autonomous energy management, distributed telemetry and predictive solar analytics for Victron power systems.**

Solar Fortress is a working residential energy-management project built around a Raspberry Pi running Venus OS and a separate Linux analytics server. It integrates a Victron MultiPlus-II inverter/charger, SmartShunt and multiple MPPT charge controllers to monitor electrical conditions, manage battery reserves and provide a unified view of system performance.

The central design goal is resilience: electrical control remains local and independent of the server, while computationally intensive analysis, Internet data retrieval and historical storage run off-device.

**Current status:** Operating installation with a publicly available source preview. Production source was reconciled in December 2026. Portable deployment packaging and additional hardware validation are in progress.

**Technology:** Python · Linux · Venus OS · D-Bus · Victron MK3 · Proxmox · InfluxDB · Prometheus · Grafana · HTML/CSS/JavaScript · GitHub Actions

## Mission Control

![Electrical overview and power flow](docs/screenshots/overview.webp)

*Electrical power flow, battery state of charge, inverter status, solar generation and operating mode.*

<details>
<summary>Telemetry, forecasting and historical analytics</summary>

![Recorded telemetry and 48-hour solar outlook](docs/screenshots/forecast.png)

</details>

<details>
<summary>NOAA satellite imagery and electrical diagnostics</summary>

![Regional NOAA satellite imagery](docs/screenshots/satellite.webp)

</details>

<details>
<summary>Equipment and system health</summary>

![Battery, inverter, MPPT and controller diagnostics](docs/screenshots/system-health.webp)

</details>

Screenshots are from the operating installation.

## Implemented capabilities

| Area | Functionality |
| --- | --- |
| Electrical control | Solar-first SOC policy, grid pass-through, emergency grid charging and anti-flapping logic |
| Battery maintenance | SmartShunt-based full-charge detection, maintenance scheduling and charge-hold logic |
| Local operation | Independent controller, local settings and fallback monitoring interface |
| Live telemetry | Battery, inverter, grid, load and individual MPPT measurements; operating-state explanations and equipment diagnostics |
| Historical analytics | Server-side data collection, InfluxDB storage, time-series exploration and operating-mode accounting |
| Production forecasting | Weather-based solar outlook, observed-versus-forecast evidence and forecast performance analysis |
| Weather imagery | NOAA satellite retrieval, geographically centered GeoColor rendering, bounded frame caching and animated imagery |
| Economics | Energy accounting, published utility tariff retrieval and production-cost analysis |
| Storm preparation | Forecast-based reserve planning, authenticated expiring plans, local override logic and commissioning gates |
| Notifications | Telegram preference and alert-management implementation |

Storm and notification functionality is present in the source; this does not assert that every automatic action is enabled or commissioned on the running installation.

## System architecture

```mermaid
flowchart LR
    V["Victron equipment"] <--> E["Solar Fortress<br/>Venus OS / Raspberry Pi"]
    E --> L["Local dashboard and operator controls"]
    E -->|Telemetry| C["Corona<br/>Linux analytics server"]
    C --> D["InfluxDB / Prometheus"]
    W["Weather and utility data"] --> C
    C --> M["Mission Control"]
    C -.->|Authenticated expiring plans| E
```

| Application | Responsibility |
| --- | --- |
| **Solar Fortress** (`edge/`) | Sole electrical control authority, Victron integration, SOC policy, battery maintenance, local operator controls and fallback UI |
| **Corona** (`server/`) | Telemetry ingestion, historical analysis, forecasting, weather imagery, economics, notifications and advanced visualization |
| **Shared protocol** (`protocol/`) | Authenticated storm-plan contract and bounded map-frame format, packaged independently into both components |

The Raspberry Pi requires no public Internet access. Server failure does not transfer electrical authority away from the controller. Expired remote plans return the system to applicable local policy. Electrical safety limits and supervised commissioning remain mandatory.

The current installation serves advanced dashboard content through a compatibility path on the Pi; hosting the complete advanced frontend directly on the server is part of the roadmap.

## Engineering and validation

- Separation of electrical control from Internet-dependent workloads.
- Signed remote exchanges with expiration and replay protection.
- Local operation during server or network failure.
- Bounded caches and materialized server-side analytics.
- Production source reconciliation using SHA-256 and Git blob verification.
- Configurable installation profiles, with private deployment configuration kept outside the public source tree.
- Automated offline source rendering, Python syntax checks, network access-boundary tests, storm-policy tests and shared-protocol parity checks.

[View automated checks](https://github.com/Matthew-Beare/Solar-Fortress/actions)

## Roadmap

- Complete the migration of advanced presentation and analytics to the server.
- Validate MQTT ingestion, durable delivery and telemetry parity before replacing the existing production collector.
- Expand historical forecasting evidence and SmartShunt-confirmed charge-time learning.
- Improve automated tariff refresh, historical recalculation and data-quality monitoring.
- Establish independent, reproducible application builds, dependency locks, immutable release pins and drift detection.
- Expand failure-injection testing, rollback verification and supervised electrical commissioning.
- Further generalize installation configuration, equipment discovery, timezones and utility integrations.

## Source layout

```text
edge/                   Autonomous controller and local UI
server/
  studio/               Analytics API and compatibility UI
  mission-control/      Advanced dashboard
  workers/              Collection, forecasts, weather and economics
protocol/               Shared communications modules
config/                 Example installation configuration
tools/                  Offline source renderer
docs/                   Architecture and screenshots
.github/workflows/      Automated checks
```

Installation-specific source values are represented by typed placeholders in `.in` files. The offline renderer creates a site-configured source tree and packages shared modules into each application. Generated copies are not independent source authorities.

## Offline development

Python 3.10 or newer is required for the source renderer.

```sh
python tools/render_source.py --profile config/site.example.json --output build/example
cd build/example/edge/src
python -m unittest test_site_network
python test_storm_control.py
```

The example profile contains synthetic installation values and is intended only for offline checks. Rendering and testing do not install services, contact electrical equipment or commission storm actuation.

## Deployment notes

This is a source preview, not a turnkey hardware installer. Production deployment requires a private installation profile, approved dependency versions, service definitions, credentials, verified electrical limits and a tested rollback path. The modified MK3 vendor library is withheld pending redistribution-license review. The existing implementation targets US ZIP-based forecasts, Eastern time, four MPPT identifiers and a BrightRidge tariff integration; broader compatibility remains unverified.

Do not use the example configuration to control live electrical equipment. No new application license grant is made by this preview; third-party notices and existing rights apply.
