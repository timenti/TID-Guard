[TID Guard](../README.en.md)　·　[Русский](SUITE.md)　·　[Updating a working KVM](UPDATES.en.md)

# A first session with NanoKVM Pro

> **Initial setup scope.** The installer uses `/opt/tid-suite` and creates the `tid-web`, `tid-storage` and `tid-s3` services. It does not register the USR isolation service, the VPN service or the trusted updater. Files in an archive do not activate these features. Check each on compatible hardware before relying on it for recovery.

Before creating users or writing files, setup checks available space on each volume. Allow more than 2 GiB free on the data volume in addition to the application, Windows installer, databases and personal files. Storage refuses uploads with HTTP 507 when the reserve would be exhausted.

## Console

Connect power and a trusted network. Run an HDMI cable from the computer's output to the KVM input. Connect the HID data port to the computer for keyboard and mouse control. Check that the stock console shows the expected display. Keep a local recovery path while setting up remote access.

| Installation | Use it when | Start with |
| --- | --- | --- |
| Full suite | You want a browser console, local panel, sharing and storage | A clean NanoKVM Pro |
| MCP only | You need a personal connection to ChatGPT | An installation without an existing agent |
| In-place update | A compatible TID installation already works | [The update guide](UPDATES.en.md) |

Download the [0.9.3 source archive](https://github.com/timenti/TID-Guard/releases/download/v0.9.3/tid-guard-0.9.3.tar.gz) and [SHA256SUMS](https://github.com/timenti/TID-Guard/releases/download/v0.9.3/SHA256SUMS) from the same release. From the directory containing both files, check the archive before unpacking it.

```sh
grep '  tid-guard-0.9.3.tar.gz$' SHA256SUMS | sha256sum -c - &&
tar -xzf tid-guard-0.9.3.tar.gz &&
cd TID-Guard-0.9.3 &&
sh install.sh --suite --stage ../tid-preview
```

Inspect the staged services and addresses. On a clean device, run `sh install.sh --suite` for the suite or `sh install.sh` for MCP only. Supply your own addresses and credentials through the local setup interface. Use `sh install.sh --suite --status` to check a suite installation. The public source archive does not include enrolled identities, private certificates or a pre-paired Windows image.

## Access

Configure HTTPS and enroll the first owner using the local display. Complete any number comparison on the device. Start with one guest and grant only the needed actions. Check the live session on the panel, revoke the grant and verify that the guest can no longer operate the console. The session log and physical approval screen serve different purposes.

For Wi-Fi, select a saved network or join a new one in Settings. Site and MCP readiness are separate. A Wi-Fi check mark only confirms the wireless connection. Leave VPN off for initial setup. Network policy and subscriptions are device-local. USR isolation is a software control on supported builds. Verify its local recovery path before using it remotely.

## Storage

Connect TID Host through the USB installation media on the attached Windows PC. Choose the displays and drives this specific KVM may use. A second computer needs its own pairing. Test with one disposable file. Remove its share and verify that access ends. The remote browser can use the file manager, while TID Drive adds a Windows drive letter. Close applications using the volume before changing the host or updating.

Browser clipboard access depends on focus, HTTPS, site permissions and format support. Keep the active tab and the target window in view when testing. See the [clipboard notes](WEB-CLIPBOARD.md) and [Windows volume guide](FILE-ACCESS.md) in Russian.

## MCP

Use a dedicated personal tunnel for the intended workspace. Begin with the health profile. Confirm the board responds to `device_health` and `observe_status`. Add viewing access only if images are required. The desktop profile adds mouse and keyboard actions. Files, Windows integration, monitor selection, media and ATX require the corresponding capabilities. A catalogue entry is not a permission grant.

[All 48 names](mcp-catalogue.json) · [Profile table](TOOLS.md) · [MCP installation guide in Russian](SETUP.md)

## Boundaries

Keep the management interface on a trusted network or your authenticated tunnel. Treat anyone with access to the same agent connection as sharing its granted capabilities. A remote operator may see personal information in the active display. Do not put keys, account information or subscription links into tickets, screenshots or the public repository.

If access stops, check the local panel, both channel indicators and the physical isolation state. Keep the hardware powered during an update. If the signature or installed files do not match, stop and retain the working version. See [the security model](../SECURITY.md) and [architecture](ARCHITECTURE.md) for the detailed Russian reference.

## Development

The build uses an explicit file manifest. Check it with `python3 -IB tools/bundle.py --check`. The update builder reproduces the release archive and verifies the detached signature using the pinned public key. CI cannot sign a replacement archive. Runtime credentials, paired media and locally generated recovery archives stay outside the source tree. [Release engineering notes](BUILD.md).
