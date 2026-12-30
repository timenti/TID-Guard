[TID Guard](../README.en.md)　·　[Русский](UPDATES.md)　·　**English**

# Updating a working KVM

> On-device updates require a compatible managed installation and a previously verified updater. The [first installation](GUIDE.en.md) has a different service layout. If Updates is missing, do not rerun the installer on a configured board.

## When the clock is wrong and sign-in fails

On the display, open **Settings → Date and time**. In 0.9.9, the panel requests a time sample when the network becomes available if the clock is still unsynchronized. Select **Synchronize** to retry manually. No browser sign-in is required. Leave the page open to see the status refresh automatically. USR isolation blocks these requests.

The panel uses the configured sources of the [NanoKVM Pro time service](https://github.com/sipeed/NanoKVM-Pro/blob/3b45b354118570fbf8257e13237ae1d793c78c39/server/utils/chrony.go). Once synchronized, wait for a fresh code and enter it only in Guard.

Under **Time zone**, choose a region and city or set a fixed UTC offset in 15-minute increments. Moscow is the default. City zones follow seasonal time rules. This affects the TID display only. System time and Guard code verification are unchanged.

### Clock notifications

A red crossed Wi-Fi icon or VPN shield takes priority until connectivity is confirmed. A red clock indicates a time sync error. A red exclamation mark indicates another failure. After recovery, a white circle with an “i” appears for outstanding notices. Tap the icon to locate the relevant settings row. Opening its page clears the white dot for that event. A red exclamation mark stays visible until the fault clears.

With automatic installation disabled, the panel checks GitHub for a new release after one idle minute. It waits a day after a successful check and retries after an hour on failure. This action only fetches metadata. Each new version can notify you once.

### Compatibility with 0.9.9

An administrator upgrading from 0.9.8 must first update the trusted verifier locally, retaining the publisher key. The 33-file scope adds clock and home notifications and the site registration checks for the panel and route service. The old 29-file verifier rejects this package. The package cannot replace its own verifier. Confirm route readiness and an active panel service before installation.

## Single panel update starting with 0.9.4

For 0.9.4 through 0.9.8 the signed package covers 29 program files. The panel launcher, home loop and settings share one backup, panel restart and rollback timer. The updater waits for the current panel process to report a rendered verification frame and for the normal health checks to pass. Keep power connected. No boot partition is part of this package.

An installation using the original 28-file verifier needs a one-time administrator upgrade to the trusted verifier with the same publisher key. The old verifier rejects the new archive. A network package cannot replace its own verifier. Upgrading the panel to 0.9.3 did not update that verifier. Both supported 0.9.3 launcher variants are checked against complete program inventories.

For an unpublished build, an administrator can stage the normal signed pair in the updater's private incoming directory. The regular Check and Update controls use that pair for a manual installation. Automatic updates follow the selected GitHub channel. Local beta builds also require opt-in. A local candidate has no public release notes until publication.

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

The upgrade from 0.9.2 to 0.9.3 checks 28 program files and replaces only `panel/home_loop.py` and `panel/preferences.py`. On this transition the new screen appears after the panel restarts. The bar tracks milestones and fills completely only after confirmation. Owner identity, certificates, pairing records, network settings, VPN subscriptions and storage permissions stay in their existing locations. The Windows host, USB image, removable card and Sipeed firmware are outside the update. Each device keeps its own recovery copy. Back up personal data separately before hardware replacement or reimaging.

The device checks the detached Ed25519 signature before opening the archive. It checks the source version, local program hashes, file permissions and running services. Unrecognized installations stop without replacing programs. An independent five-minute timer starts before the first write. A write failure initiates recovery immediately. Automatic acceptance requires repeated successful service and channel checks. Without acceptance the timer restores the previous programs. Physical isolation takes priority. The return waits for a local release of USR if necessary.

The timer runs while the device is powered. Inspect an interrupted transaction locally after unexpected power loss. Do not run first-time setup on top of a working installation.

## First transition

The 0.9.3 package targets an existing managed 0.9.2 installation with a verified release manager. The update retains that verifier. Changes to display startup and release tooling in the source archive do not replace these components on a running board. A version number alone cannot establish compatibility. If the menu is missing or the program inventory does not match, leave the existing installation intact. Do not run first-time setup to repair an existing installation.

## Returning to the previous version

On a managed installation, record the exact path printed after `BACKUP OK` in the task log. If confirmation is missing, automatic rollback starts five minutes after the timer was armed. Wait for the task to finish. Never overlap updates or rollbacks.

To undo the **latest confirmed** update, stop file transfers and use a trusted local console. Verify archive ownership and integrity. Set `tool` to the absolute path of the original on-device `change-…/update.zip`. Before the second command, check the version and confirm that the transaction is accepted and rollback has not started. Stop on a version mismatch, route change or active isolation.

```sh
/usr/bin/python3 -IBu "$tool" status
/usr/bin/python3 -IBu "$tool" rollback
/usr/bin/python3 -IBu "$tool" status
```

Wait for `reverted=True` and a successful `status`. Check the version, display, website, MCP, preferences, device bindings and file access. Retain the local backup through verification. If a check fails, keep the log and archive intact. Leave state flags and safety checks in place.
