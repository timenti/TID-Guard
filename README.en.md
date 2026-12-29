<p align="center"><a href="README.md">Русский</a>　·　<b>English</b></p>

<p align="center"><img src="assets/login.gif" width="100%" alt="TID Guard sign-in and guest access"></p>

<h1 align="center">TID Guard for NanoKVM Pro</h1>
<p align="center">See the HDMI console, grant a guest access and decide which drives to share from the device in front of you.</p>
<p align="center"><a href="https://github.com/timenti/TID-Guard/releases/tag/v0.9.3"><b>Version 0.9.3</b></a>　·　<a href="docs/GUIDE.en.md">Getting started</a>　·　<a href="docs/UPDATES.en.md">Updating an existing KVM</a>　·　<a href="docs/TOOLS.md">MCP catalogue</a></p>

## Start with the task

| What you want to do | Where to start | What you need |
| --- | --- | --- |
| Find out why a PC stopped during boot | [HDMI console](docs/GUIDE.en.md#console) | Power and HDMI, plus USB HID for control |
| Invite a colleague and end the session | [Guard and the local panel](docs/GUIDE.en.md#access) | An enrolled owner and a local approval |
| Share one Windows volume | [TID Host and Drive](docs/GUIDE.en.md#storage) | The host component and an explicit volume grant |
| Use ChatGPT to check or control the console | [MCP profiles](docs/GUIDE.en.md#mcp) | A personal tunnel and a suitable profile |
| Update without losing local settings | [Release guide](docs/UPDATES.en.md) | A supported baseline and a trusted update manager |

## New in 0.9.3

![Clock sync and the new update display](assets/releases/0.9.3.png)

Open **Settings → Date and time** on the KVM to check the clock and request synchronization, even when you cannot sign in to Guard. The display shows the current update stage. Touching the panel or turning the dial immediately resets the automatic update idle period.

The panel now has a release page on compatible installations. Scan the code with your phone to read the notes for that exact version. Automatic updates start off. The updater verifies the signature, checks the installed code and keeps a local copy before switching versions. An independent five-minute timer starts before the first write.

![The 320 × 172 display showing a version check, available update and release QR code](assets/updates.png)

The 0.9.2 upgrade checks **28 program files** and replaces two panel files. It leaves local identities, access grants, subscriptions, network settings and the Windows host image in place. A failed health check triggers a return to the previous programs. Keep the device powered throughout the update.

## What runs where

<p align="center"><img src="assets/architecture.svg" width="100%" alt="Connections between the browser, NanoKVM, the host computer and MCP"></p>

- **NanoKVM Pro** runs the panel, Guard, MCP and storage services. Local controls show sessions, devices and activity. USR isolation is implemented in software.
- **The connected PC** provides HDMI and accepts USB input. The optional Windows component provides additional displays, clipboard support and selected drives.
- **The remote browser** displays the console and file manager. Clipboard access depends on browser permissions. TID Drive adds a Windows drive letter.
- **The MCP connector** exposes only the enabled profiles. The catalogue contains 48 names, including three internal service operations.

## Downloads and reference

[Source archive](https://github.com/timenti/TID-Guard/releases/download/v0.9.3/tid-guard-0.9.3.tar.gz) · [SHA-256](https://github.com/timenti/TID-Guard/releases/download/v0.9.3/SHA256SUMS) · [Offline architecture viewer · RU](https://github.com/timenti/TID-Guard/releases/download/v0.9.3/TID-Architecture.html) · [Machine-readable catalogue](docs/mcp-catalogue.json)

Read the [operating limits](docs/GUIDE.en.md#boundaries) before enabling remote control. Existing installations must pass the upgrade compatibility check. The first-install wizard is for an empty device. Independent project for NanoKVM Pro hardware.
