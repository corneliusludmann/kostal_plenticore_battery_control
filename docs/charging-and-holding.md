# Charging and holding on upstream 4.4.0

This branch starts at upstream `400a72609f126362bde6c0edc8b40a31bbdc9947`
(4.4.0, latest main when prepared on 2026-12-04). It carries the functional
charging/holding changes from fork snapshot
`495c1314c48b1d0677e8d98c33272744e60d60bf`. The archive branch
`archive/fork-stable-2026-12-04` remains unchanged.

## Purpose and scope

The use case is Home Assistant commanding bounded grid charges at a chosen power,
then returning control to the inverter, and holding a battery without repeatedly
requesting a refill to an old SOC after a small SOC correction. The operator
reports successful operation of the fork since mid-November on a PLENTICORE M G3
and BYD HVS+ battery. That is a field report, not validation of all inverter models.

The prior discussions distinguished useful correctness fixes from operating
preferences: one late command after Stop is not evidence of battery damage, but
a defined stop boundary and coordinated write silence make subsequent modes
predictable. A session deadline and automatic recovery are configurable policies.
No household-specific identifiers, addresses, prices or battery-model rules are
used by the control code.

## Functional changes retained

| Change | Why charging or holding needs it |
| --- | --- |
| Stop/unload revoke writers, serialize mode transitions, drain tasks and recheck permission at the transport lock | A queued command must not restart a stopped charge or renew another mode's watchdog after Stop completes. |
| Whole coordinator polls are cancelled before closing either handler | A removed integration must not reconnect to the inverter/KSEM. Upstream's new static-read cache is retained. |
| Valid, recent battery readings and Modbus control mode required for writes | Old readings or failed communication must not authorize indefinite charging/holding. Poll start, not publication time, determines conservative age. |
| Poll and SOC-write failures revoke sessions through the same recovery policy | A healthy read after a failed limit write must not accidentally restart a session with recovery disabled. |
| Serialized SOC updates, restore barrier, acknowledged maximum and pending releases | Numbers and holds share registers and watchdogs. A hold cannot write a minimum above an unacknowledged maximum; a failed release must be retried. |
| Upstream's own inverter minimum SOC is respected everywhere | Every minimum writer, including the additional guard and release paths, uses the device floor. An incompatible maximum is rejected/deferred instead of lowering that floor. |
| Write-silence timing measured at transport completion | A request waiting for the transport is not an acknowledged device write. Failed/uncertain transmission conservatively starts a fresh quiet interval. |
| Fixed power requests survive a lower current maximum; actual setpoints are clamped | Reboots must not erase a valid charge-rate choice. Nonfinite, negative and otherwise invalid inputs are rejected. |
| Atomic signed scaling of registers 531/532; SunSpec unavailable values rejected before scaling | A raw mantissa or unavailable voltage must not be used as a power limit. The new upstream Inverter Max Power sensor and Predbat generator read the corrected shared value. |
| Optional explicit power override retains directional caps and is never rounded up | An installation with a misleading automatic estimate can retain its deliberate control limit, including after updating this branch. |
| EMS and external-grid input guards; loss of a configured Predbat mode/target stops the session | These existing control paths share charging/writer code. Retaining their functional fixes avoids regressions for configured users; no new planner is introduced. |
| Optional bidirectional SOC tracking for the residual-discharge guard | Prevents a lower measured SOC from leaving an older, higher guard as a refill target. Users can choose upstream's upward-only tracking instead. |

This is not a new charger/planner: target-SOC decisions and price windows remain
in HA automations or the existing upstream planner integration. A maximum SOC
setting can also restrict later PV charging; stop the session and deliberately
release temporary limits when they are no longer wanted.

## Configuration and compatibility

Existing functional option keys, number/switch unique IDs, integration domain
`kostal_modbus_control`, learned voltage data and fixed requested power are kept.
Upstream 4.3/4.4 device-minimum storage, loss tracking, sensors and Predbat button
are retained. No config-entry recreation is necessary for these code changes.

| Option | Default on this branch | Behavior |
| --- | --- | --- |
| `auto_resume_on_recovery` | `false` | Existing fork setting remains effective. Enable to resume eligible control modes after a fault and settling; never extends a charge deadline. |
| `charge_max_duration_minutes` | `60` | Counts startup waits and outages. **0 disables the deadline**, allowing upstream-style continuous Charge Start. Changes apply to the next session. |
| `control_max_data_age` | `60` seconds | Allowed 10–300 whole seconds. A slow optional KSEM read can intentionally make the battery sample too old to authorize control. |
| `max_control_power_w` | unset | Same optional 100–50000 whole-W override as the fork. Blank restores automatic estimation. Existing fixed requests are retained and clamped at execution. |
| `residual_guard_track_soc` | `true` | New boolean. Default preserves the old fork's downward/upward guard behavior even when its options never contained this key. Set false for upstream's upward-only ratchet. |
| `hold_use_discharge_limit`, `hold_soc_offset` | upstream defaults / saved value | Existing settings retained. A conflicting minimum-SOC hold may still use 1040 until an adequate maximum has been acknowledged. |

The guard policy only changes the **additional residual-discharge guard** while
1040 is blocked. It does not redefine fixed Predbat targets or the explicitly
selected minimum-SOC-only hold mode. Both guard policies respect the inverter's
own minimum, requested minimum and confirmed maximum. The guard remains latched
when battery power becomes zero (the intended outcome), and is cleared by the
owning control's stop/release/fault cleanup. Downward tracking may permit gradual
SOC drift; upward-only tracking may request restoring an older SOC. Neither
policy prevents inverter/BMS maintenance charging.

The power override **replaces the automatic software estimate** and may be higher
than that estimate. It is not a device rating, AC export limit or bypass of BMS
protection. Select it from verified suitable limits, with controls stopped. The
upstream Inverter Max Power sensor still represents the device reading, not this
override. Existing explicit charge/discharge direction limits are not erased by
changing the override.

If the device's newly learned minimum exceeds an old requested maximum, writes
of that maximum and incompatible minimum are deferred; explicit conflicting
settings are rejected. Raise the maximum to a consistent value. Invalid restored
SOC pairs keep control disabled until explicitly corrected. This intentionally
preserves the newer upstream device protection rather than writing the fork's
old assumed 5% floor.

## Deliberately excluded

- Battery-model text remapping (including BYD/HVS capacity guesses): upstream
  labels remain, as these do not control charging.
- The fork-only Discharge Hold Mode sensor and raw-power debug attributes.
  Existing registry entries for that removed diagnostic sensor may become
  unavailable. Automations must not depend on it to operate the charger.
- Historical analysis/review documents and cosmetic sensor changes.
- The `allow_http_firmware_fallback` policy: upstream's existing local firmware
  fallback is used. A leftover saved key is ignored; the option is not offered.
  It was not required for this installation's charging or holding behavior.

Operational state already used to understand a charge session (fault, pending
release, remaining session time) stays with the controlling entities. These are
not new standalone debug sensors.

## Switching from the archived fork

1. Keep the archived snapshot available for rollback and back up the existing HA
   configuration. Keep the same integration/config entry and entity identities.
2. Compare saved options with the table. Existing fork settings retain their
   meaning. New `residual_guard_track_soc` defaults to the old fork behavior;
   use duration 0 only if continuous sessions are actually desired.
3. Install/restart only with battery controls stopped and a single writer for
   the inverter. This code preparation does not install or trigger anything.
4. Check device minimum, configured rates and maximum, then perform a supervised
   bounded charge/stop, hold, timeout/recovery and HA restart test. An already
   transmitted command cannot be recalled; inverter timeout/internal regulation
   still govern the physical response.

## Validation and limits

The regression suite executes production methods with explicit HA/Modbus boundary
doubles. Migration tests cover old option keys, both SOC restore orders, device
floor changes, guard policies, optional deadline, store fields and shared consumers.
The 227 regression tests pass. All three real-HA smoke tools pass on HA 2026.10.4
and 2026.11.1: forms, RestoreNumber removal, poll shutdown, full entry setup,
charge/stop/hold services, reload/restore and unload, using simulated transport.
See `tests/README.md` for commands.

Independent GPT-6 Astra Ultra review found an inherited deadline when a later
session disabled expiry, and stale options text. Both were corrected and reviewed
again; regression tests cover expired and future prior deadlines.

No live inverter or production Home Assistant has been modified. Software tests
are evidence of control sequencing, not proof of physical battery behavior or
support for every G1/G2/G3/BI variant. Existing optional KSEM/predbat/EMS features
have not been redesigned; this is a functional port, not a claim that every
pre-existing edge case has been eliminated.
