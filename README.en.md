<p align="center">
  <img src="assets/logo-mark.svg" width="104" alt="PhoneCtl logo">
</p>

<h1 align="center">PhoneCtl</h1>

<p align="center">
  <b>Open-source multi-device phone automation toolkit</b>
</p>

<p align="center">
  <a href="README.md">简体中文</a> · <b>English</b><br>
  <img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT">
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB.svg" alt="Python 3.11+">
  <a href="https://github.com/VernonWangzzz/PhoneCtl/actions/workflows/ci.yml"><img src="https://github.com/VernonWangzzz/PhoneCtl/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey.svg" alt="Platforms">
</p>

---

**PhoneCtl** is an open-source, Python-centered phone automation toolkit: multi-device drivers (iOS / Android / PC / Web) → multi-channel perception (accessibility tree / OCR / image & color matching / object detection / VLM) → JSON flow engine → natural-language flow generation → MCP / REST APIs. It ships with a web device wall, an Android agent APK, ESP32 HID firmware, and an Electron desktop client.

> User guide: [`docs/guide.md`](docs/guide.md)　Developer guide: [`docs/developer.md`](docs/developer.md)　Full documentation index: [`docs/`](docs/) (Chinese)

## Features

| Module | Description |
|---|---|
| **Device drivers** | iOS (WebDriverAgent / iPhone-use, CoreDevice without Xcode), Android (ADB, scrcpy video stream, accessibility agent), PC (macOS screen / keyboard / mouse), Web (Playwright / Electron CDP) |
| **Perception chain** | Accessibility tree, OCR (macOS Vision / RapidOCR), template & color matching (OpenCV), YOLOX object detection, optional VLM — with ordered fallback |
| **Flow engine** | JSON flows (tap / type / swipe / wait / assert / branch / retry / on_error), recorder, run evidence (run.json / report.md / screenshots / diff) |
| **Scripts & Agent** | Android Rhino JS runtime (with encrypted delivery), standalone agent APK, control-plane WebSocket RPC |
| **AI capabilities** | Natural-language to flow generation (nl2flow), conversational device-operation agent (optional DeepSeek or other LLM providers) |
| **MCP / REST / SDK** | MCP stdio server, FastAPI control plane, Python / TypeScript / Java SDKs |
| **Web device wall** | Real-time multi-device screens, synchronized actions, record & edit, flows / scripts / schedules / AI panels |
| **Cluster & scale** | Multiple control-plane replicas (PostgreSQL + Redis), gateway, subcontrols, task queue, optional audit / billing / licensing services |
| **Desktop & firmware** | Electron desktop client (macOS / Windows packaging scripts), ESP32 BLE / USB HID firmware skeleton, iOS signing wizard |

See [`docs/guide.md`](docs/guide.md) for detailed capabilities and end-to-end walkthroughs.

## Quick start

Requirements: **Python 3.11+** (3.13 recommended). iOS requires full Xcode and [iPhone-use](https://github.com/zhongerxin/iPhone-use); Android requires `adb` (plus the optional bundled `scrcpy-server`). Some capabilities on Linux are not fully verified yet.

```bash
git clone git@github.com:VernonWangzzz/PhoneCtl.git ~/phone-ctl
cd ~/phone-ctl

python3.13 -m venv .venv
.venv/bin/pip install -e ".[dev]"

.venv/bin/python -m pytest -q               # unit tests (no real device required)
.venv/bin/python -m phonectl devices        # list connected devices
.venv/bin/python -m phonectl observe        # observe screen (tree + text + screenshot)
.venv/bin/python -m phonectl find "Settings" # locate element (fallback chain)
.venv/bin/python -m phonectl tap-text "Settings" # locate then tap (never blind-taps)
```

One-command start / stop for the control plane, MCP server and agent page:

```bash
bash scripts/start-all.sh     # control plane :8840 + MCP :8841 + agent page :8830
bash scripts/stop-all.sh
```

First-time environment check and dependency bootstrap: `bash scripts/bootstrap.sh` (add `--check` to only run diagnostics).

Configuration: copy [`.env.example`](.env.example) to `.env` and set your own tokens / keys. Optional AI chat features require `DEEPSEEK_API_KEY`. Generate all tokens and script-encryption keys yourself when deploying; the repository contains no usable credentials or private keys.

## Project layout

```
phonectl/        Python package: CLI, control-plane server, device drivers, perception chain, flow engine, AI, MCP, cluster & database layer
web/             Web device wall and H5 designer frontend
agents/android/  Android agent APK (Kotlin, accessibility service + Rhino JS runtime)
services/        Optional microservices: cloud / billing / audit / licensing / market / vision / network
sdk/             Python / TypeScript / Java SDKs
packaging/       Desktop client (Electron + PyInstaller sidecar) and Android variant build scripts
firmware/        ESP32 BLE/USB HID firmware skeleton and host-side protocol tests
runtime/js/      JS script host and type definitions
profiles/        Built-in flows, config templates and MCP skills
examples/        Example flows and scripts
tools/           Development / verification / signing / activation / smoke-test tools
tests/           Unit and integration tests (pytest)
docs/            User, developer, protocol and design-choice documentation
deploy/          Docker Compose / Helm / Nginx / Caddy deployment examples
third_party/     Third-party sources shipped with the repo (trimmed iPhone-use, scrcpy-server)
```

## Documentation

- User guide: [`docs/guide.md`](docs/guide.md)
- Developer guide: [`docs/developer.md`](docs/developer.md)
- Architecture & protocols: [`docs/protocol/agent-v1.md`](docs/protocol/agent-v1.md), [`docs/flows.md`](docs/flows.md), [`docs/perceive.md`](docs/perceive.md), [`docs/mcp.md`](docs/mcp.md)
- Platforms: [`docs/ios.md`](docs/ios.md), [`docs/ios-hid.md`](docs/ios-hid.md), [`docs/android.md`](docs/android.md), [`docs/pc-driver.md`](docs/pc-driver.md), [`docs/web.md`](docs/web.md)
- Deployment & clients: [`docs/deploy.md`](docs/deploy.md), [`docs/cluster.md`](docs/cluster.md), [`docs/desktop.md`](docs/desktop.md), [`docs/release.md`](docs/release.md)
- Open-source choices & third-party licenses: [`docs/oss-choices.md`](docs/oss-choices.md), [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md)

Most detailed documentation is currently written in Chinese; commands, API names and code are language-neutral.

## Compliance & acceptable use

- Use this project only to automate, test or assist devices and applications that **you own or are explicitly authorized to use**.
- Follow local laws and the target application's terms and privacy policy. Do not use it for unauthorized access, bulk registration, or circumventing risk controls.
- The repository contains no real device identifiers, account credentials, private keys, or personal information.

## Contributing

Issues and PRs are welcome — please read [`CONTRIBUTING.md`](CONTRIBUTING.md) first. Report security issues privately as described in [`SECURITY.md`](SECURITY.md).

## License

Licensed under the [MIT License](LICENSE). See [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md) for third-party components.
