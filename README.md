# Solar Fortress

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Autonomous energy management, distributed telemetry and predictive solar analytics for Victron power systems.**

Solar Fortress is a working residential energy-management project built around an autonomous Raspberry Pi running Venus OS, extended by supporting Linux server infrastructure called Corona. It integrates a Victron MultiPlus-II inverter/charger, SmartShunt and multiple MPPT charge controllers to monitor electrical conditions, manage battery reserves and provide a unified view of system performance.

The central design goal is resilience: electrical control remains local, while Corona extends Solar Fortress with computationally intensive analysis, Internet data retrieval and historical storage. Corona is part of the expanded system, not a separate energy-management product or a prerequisite for safe local operation.

**Current status:** Operating installation with a publicly available source preview. Production source was reconciled in December 2026. Portable deployment packaging and additional hardware validation are in progress.

**Technology:** Python · Linux · Venus OS · D-Bus · Victron MK3 · Proxmox · InfluxDB · Prometheus · Grafana · HTML/CSS/JavaScript · GitHub Actions

> [!WARNING]
> **Experimental electrical-control software.** Incorrect operation or configuration can damage equipment, cause fire or electric shock, or result in loss of power, serious injury or death. Use at your own risk. Read the [safety and liability disclaimer](#safety-and-liability-disclaimer) before attempting any deployment.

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
    E -->|Telemetry| C["Corona<br/>Solar Fortress supporting infrastructure"]
    C --> D["InfluxDB / Prometheus"]
    W["Weather and utility data"] --> C
    C --> M["Mission Control"]
    C -.->|Authenticated expiring plans| E
```

| System component | Responsibility |
| --- | --- |
| **Solar Fortress** (`edge/`) | Sole electrical control authority, Victron integration, SOC policy, battery maintenance, local operator controls and fallback UI |
| **Corona** (`server/`) | Supporting infrastructure for expanded Solar Fortress: telemetry ingestion, historical analysis, forecasting, weather imagery, economics, notifications and advanced visualization |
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
server/                 Corona supporting infrastructure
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

Do not use the example configuration to control live electrical equipment.

## Safety and liability disclaimer

This project is experimental software released under the [MIT License](LICENSE). It is provided **AS IS**, without warranty, as stated in that license. It has not been certified as a safety-rated control system.

The software can influence equipment connected to hazardous electrical voltages and high-current battery systems. Incorrect installation, settings, software defects, hardware faults or unexpected operating conditions may cause fire, electric shock, equipment damage, battery damage, loss of power, serious injury or death. Do not rely on this software as a substitute for independent electrical protection, manufacturer requirements, BMS protections, applicable electrical codes or qualified professional assessment.

You are responsible for evaluating the software, ensuring compatibility with your equipment, configuring safe limits, obtaining qualified assistance as necessary, and validating all behavior before connecting it to live equipment. Do not deploy untested changes or bypass hardware safety mechanisms.

To the fullest extent permitted by applicable law, the author and contributors disclaim liability for any injury, loss, damage, expense or other claim arising from the use, misuse, modification, deployment or inability to use this software. Use is entirely at your own risk. Nothing in this notice excludes liability that cannot lawfully be excluded. These safety warnings supplement the MIT License without restricting the permissions it grants.

## License

The original project software and documentation, including Solar Fortress, Corona and the shared protocol, are released under the [MIT License](LICENSE). You are free to use, modify, redistribute and commercially use the software under its terms, including in proprietary projects, provided the required copyright and license notices are retained. There is no requirement to publish your modifications.

Third-party code, dependencies, data and assets remain subject to their respective licenses and notices. See [third-party notices](THIRD_PARTY_NOTICES.md). Private installation configuration, credentials and infrastructure are not included in this public release.
