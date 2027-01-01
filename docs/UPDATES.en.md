[TID Guard](../README.en.md)　·　[Русский](UPDATES.md)　·　**English**

# Updating a working KVM

> On-device updates require a compatible managed installation and a previously verified updater. The [first installation](GUIDE.en.md) has a different service layout. If Updates is missing, do not rerun the installer on a configured board.

## 0.9.10 Beta 1

Open the version list in TID Loader and enable **Beta versions**. A fresh NanoKVM Pro Desk requires a compatible Loader with Wi-Fi support. It can also complete an unfinished 0.9.9 installation if Guard has yet to be set up and the original files match. Loader saves the affected blocks on your PC first.

Select **No** for SSH, mDNS and Wi-Fi on first boot and then select **Skip**. Open **User App → TID → Настройки → Wi-Fi** and join your network. Return to Loader to configure the website and email. The panel service is set to start automatically after setup.

An existing KVM with the original 0.9.9 verifier needs a one-time migration. Stay on stable until that migration is verified. Keep the device intact and signature checks enabled.

This release verifies 36 of the 209 approved program files. It backs up changed files and verifies the updater itself. Updates cannot replace the publisher key. Disk images, the bootloader, user settings and the physical isolation service stay outside the package.

## When the clock is wrong and sign-in fails

On the display, open **Settings → Date and time**. In 0.9.9, the panel requests a time sample when the network becomes available if the clock is still unsynchronized. Select **Synchronize** to retry manually. No browser sign-in is required. Leave the page open to see the status refresh automatically. USR isolation blocks these requests.

The panel uses the configured sources of the [NanoKVM Pro time service](https://github.com/sipeed/NanoKVM-Pro/blob/3b45b354118570fbf8257e13237ae1d793c78c39/server/utils/chrony.go). Once synchronized, wait for a fresh code and enter it only in Guard.

Under **Time zone**, choose a region and city or set a fixed UTC offset in 15-minute increments. Moscow is the default. City zones follow seasonal time rules. This affects the TID display only. System time and Guard code verification are unchanged.

### Clock notifications

A red crossed Wi-Fi icon or VPN shield takes priority until connectivity is confirmed. A red clock indicates a time sync error. A red exclamation mark indicates another failure. After recovery, a white circle with an “i” appears for outstanding notices. Tap the icon to locate the relevant settings row. Opening its page clears the white dot for that event. A red exclamation mark stays visible until the fault clears.

With automatic installation disabled, the panel checks GitHub for a new release after one idle minute. It waits a day after a successful check and retries after an hour on failure. This action only fetches metadata. Each new version can notify you once.

## Compatibility with 0.9.9

Version 0.9.9 checks 33 program files. Older verifiers accept only 28 or 29. A network package cannot replace its own verifier. On managed installations running 0.9.3–0.9.8, an administrator must first prepare TID-Release.pyz from this release separately, verify its checksum and the existing publisher key, back up the old verifier and check the complete installed version. Wait for this step before using the panel. Upgrading from 0.9.8 replaces eight program files including panel and routing code. Expect a brief interruption.

Keep power and network connected. Confirm the website and MCP are available, end sessions and finish file transfers first. The update leaves boot partitions and firmware untouched. Do not run first-time setup again.

### Return from a local backup

After a confirmed upgrade from a supported version starting with 0.9.4, open **Settings → Updates**, scroll to **Return to**, check the version and swipe right. Returning to a beta requires beta opt-in. This one-step restore keeps the current settings, pairings and verifier. Returning to 0.9.3 requires local console access.

![Returning to 0.9.8 from the local backup](../assets/releases/0.9.9-rollback.gif)

There is no need to download the package again. Health checks still require a working route, website and MCP. The updater verifies the release signature, backup and live program files before writing. A mismatch stops the operation. The return has its own recovery copy and timer. Automatic installation skips a failed or manually reversed version. You can retry it manually or wait for a newer release. If the option is missing or verification fails, keep the backup and contact the administrator.

## Choosing a channel

Open **Settings → Updates** and scroll down to check for or install a release. Both switches default to off.

| Beta builds | Automatic updates | Result |
| --- | --- | --- |
| Off | Off | Stable notifications, manual installation |
| On | Off | Stable and beta notifications, manual installation |
| Off | On | Automatic stable updates |
| On | On | Automatic stable and beta updates |

Swipe to join the beta channel. Test builds may be unstable. A list entry such as **0.10.0 Beta** opens the exact beta number and QR code for its GitHub release. The final 0.10.0 ranks above all 0.10.0 betas.

Turning betas off keeps the installed version until a newer stable release is available. You may request a manual return to the latest stable build. Before writing, the device verifies both signatures, the installed beta and a complete match to its original stable base. Both packages and signatures must remain available on GitHub. Incompatible returns stop before any changes.

## Updating on the device

Close files on shared volumes and finish transfers. Leave the KVM powered and connected. Stay near the device for the first upgrade.

![Version check, available release and notes on a phone](../assets/updates.png)

1. Select **Settings → Updates → Check for updates** on the device.
2. Tap the version row to show the QR code. It opens that release on GitHub. Scanning is read-only.
3. Choose **Update**, check the exact build and swipe all the way to the right. Taps and partial swipes cannot start an installation. The browser may disconnect while services restart. Sign in again once checks finish.
4. Verify your existing accounts, displays, volume grants, website and MCP connection.

Automatic updates default to off. With opt-in enabled, the clock screen needs five minutes without a session or a transfer reported by the panel. The manager checks for idle status again before installation. If an external application keeps files open, use manual updates. The panel cannot detect every open document.

## What stays local

The bar tracks milestones and fills completely only after confirmation. Owner identity, certificates, pairing records, network settings, VPN subscriptions and storage permissions stay in their existing locations. The Windows host, USB image, removable card and Sipeed firmware are outside the update. Each device keeps its own recovery copy. Back up personal data separately before hardware replacement or reimaging.

The device checks the detached Ed25519 signature before opening the archive. It checks the source version, local program hashes, file permissions and running services. Unrecognized installations stop without replacing programs. An independent five-minute timer starts before the first write. A write failure initiates recovery immediately. Automatic acceptance requires repeated successful service and channel checks. Without acceptance the timer restores the previous programs. Physical isolation takes priority. The return waits for a local release of USR if necessary.

The timer runs while the device is powered. Inspect an interrupted transaction locally after unexpected power loss. Do not run first-time setup on top of a working installation.

## First transition

A version number alone cannot establish compatibility. If the menu is missing or the program inventory does not match, leave the existing installation intact. Do not run first-time setup to repair an existing installation.

## Recovery from the local console

On a managed installation, record the exact path printed after `BACKUP OK` in the task log. If confirmation is missing, automatic rollback starts five minutes after the timer was armed. Wait for the task to finish. Never overlap updates or rollbacks.

If the panel cannot restore the **latest confirmed** update, stop file transfers and use a trusted local console. Verify archive ownership and integrity. Set `tool` to the absolute path of the original on-device `change-…/update.zip`. Before the second command, check the version and confirm that the transaction is accepted and rollback has not started. Stop on a version mismatch, route change or active isolation.

```sh
/usr/bin/python3 -IBu "$tool" status
/usr/bin/python3 -IBu "$tool" rollback
/usr/bin/python3 -IBu "$tool" status
```

Wait for `reverted=True` and a successful `status`. Check the version, display, website, MCP, preferences, device bindings and file access. Retain the local backup through verification. If a check fails, keep the log and archive intact. Leave state flags and safety checks in place.
