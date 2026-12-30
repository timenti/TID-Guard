<p align="center"><a href="README.md">Русский</a>　·　<b>English</b></p>

<p align="center"><img src="assets/login.gif" width="100%" alt="TID Guard sign-in and guest access"></p>

<h1 align="center">TID Guard for NanoKVM Pro</h1>
<p align="center">See the HDMI console, grant a guest access and decide which drives to share from the device in front of you.</p>
<p align="center"><a href="https://github.com/timenti/TID-Guard/releases/tag/v0.9.9"><b>Version 0.9.9</b></a>　·　<a href="docs/GUIDE.en.md">Getting started</a>　·　<a href="docs/UPDATES.en.md">Updating an existing KVM</a>　·　<a href="docs/TOOLS.md">MCP catalogue</a></p>

## Start with the task

| What you want to do | Where to start | What you need |
| --- | --- | --- |
| Find out why a PC stopped during boot | [HDMI console](docs/GUIDE.en.md#console) | Power and HDMI, plus USB HID for control |
| Invite a colleague and end the session | [Guard and the local panel](docs/GUIDE.en.md#access) | An enrolled owner and a local approval |
| Share one Windows volume | [TID Host and Drive](docs/GUIDE.en.md#storage) | The host component and an explicit volume grant |
| Use ChatGPT to check or control the console | [MCP profiles](docs/GUIDE.en.md#mcp) | A personal tunnel and a suitable profile |
| Update without losing local settings | [Release guide](docs/UPDATES.en.md) | A supported baseline and a trusted update manager |

## New in 0.9.9

![Clock with session counters, connected devices and priority alerts](assets/releases/0.9.9-clock.gif)

**Clock.** Tap an alert to open network, VPN or time settings. The clock requests a time sample as the network comes up. Choose your time zone on the device.

Hold the clock or the TID main menu for five seconds to return to the NanoKVM interface. Release early to cancel.

**Updates.** Stable releases are the default. Opt in separately to betas and automatic installation. Swipe to install manually or return to the previous version from a local backup.

[Watch the release demos](https://github.com/timenti/TID-Guard/releases/tag/v0.9.9)　·　[Prepare an upgrade from 0.9.3–0.9.8](docs/UPDATES.en.md)

## What runs where

<p align="center"><img src="assets/architecture.svg" width="100%" alt="Connections between the browser, NanoKVM, the host computer and MCP"></p>

- **NanoKVM Pro** runs the panel, Guard, MCP and storage services. Local controls show sessions, devices and activity. USR isolation is implemented in software.
- **The connected PC** provides HDMI and accepts USB input. The optional Windows component provides additional displays, clipboard support and selected drives.
- **The remote browser** displays the console and file manager. Clipboard access depends on browser permissions. TID Drive adds a Windows drive letter.
- **The MCP connector** exposes only the enabled profiles. The catalogue contains 48 names, including three internal service operations.

## Downloads and reference

[Source archive](https://github.com/timenti/TID-Guard/releases/download/v0.9.9/tid-guard-0.9.9.tar.gz) · [SHA-256](https://github.com/timenti/TID-Guard/releases/download/v0.9.9/SHA256SUMS) · [Offline architecture viewer · RU](https://github.com/timenti/TID-Guard/releases/download/v0.9.9/TID-Architecture.html) · [Machine-readable catalogue](docs/mcp-catalogue.json)

Read the [operating limits](docs/GUIDE.en.md#boundaries) before enabling remote control. Existing installations must pass the upgrade compatibility check. The first-install wizard is for an empty device. Independent project for NanoKVM Pro hardware.
