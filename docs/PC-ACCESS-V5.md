[Русский](../README.md)　·　[English guide](GUIDE.en.md)　·　[Обновления](UPDATES.md)

# PC Access V5

The power broker on the NanoKVM is responsible for a single authorized attempt.
The Windows observer already paired to this device must be running before sign-in.
The interactive monitor agent starts later and cannot attest a cold-boot console.
V5 uses the pinned read-only `pc-pair verify` utility without starting the V4 daemon.

## Local setup

1. On the KVM open **Устройства → ПК по USB → [ПК] → Вход в Windows**.
2. Select the Windows account on the physical PC. Check that the empty PIN
   prompt belongs to that account. If pre-login identity is ambiguous, sign in
   locally as the intended user, then lock that session with Win+L and open the
   empty PIN prompt again.
3. On the touchscreen save the exact account label and PIN. Swipe to link the
   account to the verified console. Canceling leaves the saved card unlinked.
   To repeat the link, open the card and choose **Привязать к Windows**.
   No conversation, shared code or password transmission to MCP is required.
4. Adding an account carries unchanged bindings forward. Changing or deleting
   a card invalidates that card's binding. A different display layout can
   require a new local review of the empty field.

The panel requests signed console identity tags over the existing local broker
socket. Only a root process in the panel service can request these tags.
The binding combines the USB profile, paired target, Windows SID, encrypted
file revision, account label digest, display geometry and thresholded contours
from the confirmed empty prompt. Keep bindings private. No avatar is stored.
The contour check is visual evidence. It does not expose a Windows focus API.
The card store uses a device-local key with AES-GCM. This does not constitute
TPM attestation. The local observation journal lives under
`/var/lib/timenti-kvm-control/pc-unlock-v5`. Back up software separately from
personal state and keep secrets and bindings out of public packages.

## Operation

Enable `--pc-unlock` with the desktop profile and HID capability. Read
`pc_status` and use the fresh instance, sequence and profile for one
`pc_unlock` operation. The default profile is valid for exactly one USB PC.
An individual PC can have several cards. The broker refuses ambiguous
console identities and unapproved bindings.

V5 checks the signed console, optionally wakes a dark display with a bounded
button-free movement and dismisses a verified clock with Space. It checks
fresh frames, the approved empty sign-in panel and the centered account label.
During a blinking caret it waits for the reviewed phase, with no acceptance
of a changed field. It checks identity and session continuity before local input.
An HDMI frame alone cannot establish console identity or successful sign-in.

The broker records the sequence before input. Use `pc_unlock_result` with
the original instance and sequence for readback. A verified `succeeded` or
`already_unlocked` must be corroborated by the signed console. A failed or
uncertain request must never be resubmitted with a new sequence automatically.
The real-world check covered Windows PIN sign-in on one paired machine. Screen
standby, actual PC sleep, different display layouts and multi-user cold boot
are distinct cases.
