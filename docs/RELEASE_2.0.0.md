# Wheel: v2.0.0

[Download the Mac terminal DMG (private GitHub release)](https://github.com/WahBun/Pro-Paper-Terminal/releases/tag/v2.0.0). The Apple Silicon build requires macOS 26 or later and includes its native runtime libraries. It is ad-hoc signed, not notarized. Sign in to GitHub with access to the private repository to download the DMG and its checksum. No Mac binary or private source is attached to the public release.

Web **2.0.0** · iPhone and Apple Watch **2.0.0 (10)** · Mac terminal **2.0.0 (10)**

## Charts and recovery

- Web Supercharts can subscribe to eligible U.S. stock trades while initial chart history loads. Reopening a pane preserves already-paged candles. The hourly stock chart and recent futures history also receive recovery fixes. [Early stock ticks](https://github.com/WahBun/AllYouNeedIsWheel/commit/e172383) · [#256](https://github.com/WahBun/AllYouNeedIsWheel/pull/256) · [#257](https://github.com/WahBun/AllYouNeedIsWheel/pull/257) · [#262](https://github.com/WahBun/AllYouNeedIsWheel/pull/262)
- The iPhone daily Superchart improves instrument selection and keeps chart order management tied to the appropriate entry and account context. [#265](https://github.com/WahBun/AllYouNeedIsWheel/pull/265)
- Futures portfolio marks reuse held-contract streams. Trade history can recover futures execution records after the backend reconnects. [#270](https://github.com/WahBun/AllYouNeedIsWheel/pull/270) · [#272](https://github.com/WahBun/AllYouNeedIsWheel/pull/272)

## Updating

The Wheel 2.0 Python backend stays on `ib_async` 2.x. A fresh install must not pull in 3.x automatically; its protobuf transport requires a compatible Gateway and a separate backend migration.

- **Mac:** use the private release above. Review its compatibility and signing notes before replacing your existing app.
- **Web/backend:** deploy only when ready, using the normal backend update and restart workflow. Publishing this tag does not update the running service.
- **iPhone/Watch:** build and sign from this source to install on your own devices. The 2.0.0 device packages were compiled without signing for release verification; this release does not install them.

[Full changes since v1.9.3](https://github.com/WahBun/AllYouNeedIsWheel/compare/v1.9.3...v2.0.0)
