# Solar Fortress

A distributed Python energy-management system for Victron MultiPlus-II, SmartShunt and MPPT equipment.

**Source preview — December 2026.** Derived from a running installation, with site information removed. This is not a commissioned or reproducible hardware release. Do not overwrite a working controller with this tree.

## Architecture

| Component | Responsibilities | Runtime |
| --- | --- | --- |
| Edge | Sole electrical writer, local SOC and battery maintenance policy, Victron adapter, local operator controls, telemetry and fallback UI | Raspberry Pi / Venus OS |
| Server | Telemetry ingestion and history, forecast evidence, tariff accounting, NOAA GeoColor, storm planning, advanced Mission Control | Linux server with InfluxDB, Grafana and Prometheus |
| Protocol | Shared authenticated storm-plan contract and bounded map-frame format | Packaged independently into both components |

The edge is autonomous and does not require public Internet access. Server failure or expiry of remote plans must return control to local policy. Hardware commissioning and physical electrical safety limits remain mandatory. The advanced UI currently has a compatibility path through the edge; a fully server-hosted frontend is a target, not a claim of deployed migration. MQTT is experimental, not the production ingestion path.

## Source layout

- `edge/`: controller, Venus integration, existing local dashboard and startup scripts.
- `server/studio/`: read-only analytics server and its compatibility UI.
- `server/mission-control/`: current advanced dashboard source and archive page.
- `server/workers/`: collection, NOAA imagery, forecast, economics and storm workers.
- `protocol/`: canonical shared modules.
- `tools/`: offline source renderer.

Files ending in `.in` contain typed installation placeholders instead of real addresses, coordinates, equipment IDs and labels. This preserves the recovered implementation without publishing the installation profile. The renderer packages the shared protocol and map modules into both components and the common accounting code into its scheduled worker. Never edit generated copies as independent source.

## Offline source preview

Use Python 3.10+ in an isolated development directory:

```sh
python tools/render_source.py --profile config/site.example.json --output build/example
cd build/example/edge/src
python -m unittest test_site_network
python test_storm_control.py
```

The example has synthetic addresses, an intentionally non-operational ZIP, and example equipment parameters. It is for offline checks only. The renderer syntax-checks source but does not contact equipment, install packages, start services or commission storm actuation.

For a real installation, supply a private profile and inject the generated edge network environment into the edge services. Use separate private deployment configuration, credentials, service definitions, and pinned dependency and container versions. The operator origin, trusted subnet and server peer must be explicitly configured; missing or invalid configuration denies network-dependent operations.

## Limitations

- Source reconciliation is complete only for the selected application snapshot. Service definitions, package locks, executable startup integration, actual loaded code and hardware transition validation still require separate verification.
- The existing implementation is designed for US ZIP-based storm forecasting, Eastern time, four MPPT identifiers and a BrightRidge tariff adapter; generic support beyond these constraints is not asserted.
- The modified MK3 vendor library is withheld pending redistribution-license review. Obtain an approved matching dependency before hardware testing. Third-party pySerial asyncio code retains its original BSD notice.
- There is no new application license grant in this preview. Existing rights and third-party notices apply.
- No claim is made that sanitized source has already been deployed. Do not use sample settings to control electrical hardware.

## Release strategy

Edge and Server are independent artifacts from a single source repository. A private site deployment repository owns release pins, profiles, secrets references, service configuration and rollback. Public source never contains deployment credentials, live telemetry or private installation profiles.
