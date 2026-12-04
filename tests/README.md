# Regression checks

Run `python -m pip install -r requirements-test.txt` and `python -m pytest --cov`.
Unit tests import production integration modules with explicit HA framework and
Modbus doubles in `conftest.py`. Race tests use events. No live service is accessed.
CI runs Python 3.13 and 3.14; local checks also run on Python 3.15.

- `test_control.py`, `test_review_regressions.py`, `test_validation.py`: control
  ownership, stop/unload, transport guards, SOC ordering and input validation.
- `test_restart_measurements.py`: hypothetical startup/reconnect sample sequences;
  these are not device captures or a universal SOC-jump detector.
- `test_restore_and_poll_shutdown.py`: fixed requests survive learned maximum/BMS
  fallback changes; complete polls stop before transport close.
- `test_soc_write_recovery.py`, `test_safety_options.py`: failure and recovery policy.
- `test_power_scaling.py`: 531/532, unavailable SunSpec values, automatic estimates,
  explicit power override and preservation of directional limits.
- `test_discharge_limit_guard.py`: actual hold/number register sequences, residual
  discharge detection, lifecycle and maximum acknowledgement.
- `test_upstream_compatibility.py`: old fork options and restored requests, upstream
  device minimum and store fields, both guard policies, disabled deadline,
  atomic option transitions and transport-completion quiet time.

## Real Home Assistant

Use a separate CPython 3.14 environment (outside these tests so conftest is not
loaded), install `homeassistant==2026.11.1 pymodbus`, then run:

```bash
python tools/ha_smoke.py
python tools/ha_poll_shutdown_smoke.py
python tools/ha_entry_smoke.py
python tools/ha_entry_smoke.py --upstream
```

The first uses real form serialization, entity platforms and RestoreNumber hooks;
the second real coordinator refresh/shutdown and Modbus locking. The third sets
up the full integration, charges/stops/holds through HA services, checks downward
guard tracking, reloads with restored number values, and unloads all platforms.
The full-entry tool runs both the explicit fork profile and unconfigured upstream
defaults (including upward-only tracking). Transport is simulated; the dedicated poll shutdown tool mocks successful platform
unload, while the full-entry tool performs the actual HA unload.

All three passed separately with HA 2026.10.4 and 2026.11.1. The unit suite passed
235 tests. No live instance or hardware is exercised; physical inverter timeout
behavior and other HA versions are not certified by these checks.
