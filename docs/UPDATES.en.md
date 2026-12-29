[TID Guard](../README.en.md)　·　[Русский](UPDATES.md)　·　**English**

# Updating a working KVM

Close files on shared volumes and finish transfers. Leave the KVM powered and connected. Stay near the device for the first upgrade.

![Version check, available release and notes on a phone](../assets/updates.png)

1. Select **Settings → Updates → Check for updates** on the device.
2. Tap the version row to show the QR code. It opens that release on GitHub. Scanning is read-only.
3. Choose **Update**. The browser may disconnect while services restart. Sign in again once checks finish.
4. Verify your existing accounts, displays, volume grants, website and MCP connection.

Automatic updates default to off. With opt-in enabled, the clock screen needs five minutes without a session or a transfer reported by the panel. The manager checks for idle status again before installation. If an external application keeps files open, use manual updates. The panel cannot detect every open document.

## What stays local

The update covers 28 program files on a matching TID layout. Owner identity, certificates, pairing records, network settings, VPN subscriptions and storage permissions stay in their existing locations. The Windows host, USB image, removable card and Sipeed firmware are outside the update. Each device keeps its own recovery copy. Back up personal data separately before hardware replacement or reimaging.

The device checks the detached Ed25519 signature before opening the archive. It checks the source version, local program hashes, file permissions and running services. Unrecognized installations stop without replacing programs. An independent five-minute timer starts before the first write. A write failure initiates recovery immediately. Automatic acceptance requires repeated successful service and channel checks. Without acceptance the timer restores the previous programs. Physical isolation takes priority. The return waits for a local release of USR if necessary.

The timer runs while the device is powered. Inspect an interrupted transaction locally after unexpected power loss. Do not run first-time setup on top of a working installation.

## First transition

Use the 0.9.2 installer for the first transition. An in-panel upgrade from 0.9.0 checks 28 files and changes only the panel version. It retains the installed verifier. After a failed first attempt, verify rollback with the backup’s `status` command before trying again.

An existing ARM64 installation needs a compatible program inventory, systemd, Python with cryptography, a local TID panel and a trusted copy of the release manager. A version number alone cannot establish compatibility.

Get TID-Release.pyz from the [release](https://github.com/timenti/TID-Guard/releases/tag/v0.9.2). Compare its SHA-256 with a trusted independent copy before running any code. The verifier belongs to the installation. A new archive cannot replace its trust root. The command below stages a local plan and checks compatibility. Run it from a private root-owned directory.

```sh
/usr/bin/python3 -IBu TID-Release.pyz preview v0.9.2
```

Only after a successful preview, with a working local recovery option, place the verified manager at `/usr/local/libexec/tid-release.pyz` with root ownership and mode 0755. Never replace an existing verifier without checking its identity. The first transition must run independently of the web terminal. The operator can follow the progress locally.

```sh
systemd-run --collect --unit=tid-release-task --property=RuntimeMaxSec=540s /usr/bin/python3 -IBu /usr/local/libexec/tid-release.pyz first v0.9.2
journalctl -u tid-release-task --no-pager
```

Read the final status before retrying. An unconfirmed transaction must return or be inspected first. Keep generated plans, backups and any logs with device-specific information private. A clean deployment uses the [initial setup guide](GUIDE.en.md) instead.
