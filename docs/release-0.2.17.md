# Sigenergy TC 0.2.17 · Public Beta

## Cloud sign-in and email verification

- Ask for attention through Home Assistant's native reauthentication flow when Cloud sign-in is rejected or Sigenergy requests an email code. Automatic sign-in attempts stop, including across HA restarts, until you act.
- Enter Sigenergy's six-digit email code directly in HA during setup, Cloud configuration or reauthentication. An invalid or expired code leaves the form open without automatically requesting another email. **Restart sign-in to request a new code** returns to the password step for an explicit new attempt.
- Save the account's Cloud session privately in HA, use its refresh token when needed, and reuse a successful login after a station-data request fails. An ordinary HA restart does not deliberately start password sign-in again.
- Show one actionable Cloud notification. A temporary provider/network failure is distinguished from a rejected login. Clear the sign-in notification immediately after successful verification, before slower optional data reads finish.
- Keep Modbus independent, preserve the existing entry and dashboards, and retain the plant-identity check when reauthenticating.

No plant control settings, write permissions, command durations or dashboard layout are changed by this update.

## Update and reconnect

1. Install **0.2.17** through Marketplace / HACS, then restart Home Assistant. Keep your existing TC entry and dashboards.
2. If HA shows **Needs attention**, open **Settings → Devices & services → Sigenergy TC → Reconfigure**.
3. Enter your existing account password and region if asked. If **Verify mySigen Cloud sign-in** appears, enter the newest code from Sigenergy's email and submit. This works from the Companion App on a phone.
4. Confirm Cloud reconnects. The sign-in alert should clear; configured Modbus readings continue while Cloud is unavailable.

TC does not send its own verification email: Sigenergy decides whether a code is required. Do not share codes, passwords, tokens or private HA storage in an issue. See [sign-in instructions](installation.md#cloud-sign-in-and-email-verification) and [troubleshooting](troubleshooting.md#repeated-sign-in-emails-or-an-authentication-alert).

Manual installation uses `sigenergy-tc-0.2.17.zip` and `SHA256SUMS.txt` attached to this release. Follow the [installation and update guide](installation.md).

## Verification scope

Automated tests cover the real SDK/request-gate challenge path, explicit code submission, rejected/expired codes, restart persistence, refresh-token use, native setup/options/reauthentication, notification timing and independent Modbus operation. Isolated HA Test loads the native configuration flow with real plant entries disabled.

On an existing EU account, live HA accepted the email code, restored Cloud readings, kept Modbus connected, cleared the stale notification and reconnected using the saved session after a restart. Other account regions retain automated routing coverage; this is not a claim that every account or provider policy was physically tested. No plant control commands were issued for this release's authentication tests.
