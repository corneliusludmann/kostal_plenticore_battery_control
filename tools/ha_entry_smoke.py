"""Full config-entry setup/reload/unload in real HA, with simulated transport.

Run in the separate real-HA venv, not under tests/conftest.py.
No external HA service or inverter is contacted.
"""
import asyncio
import logging
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from homeassistant import loader
from homeassistant.config_entries import ConfigEntries, ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry, device_registry, entity_registry, floor_registry, label_registry, restore_state, frame

import custom_components.kostal_modbus_control as integration
from custom_components.kostal_modbus_control.const import *


class Transport:
    instances = []

    def __init__(self, *args):
        self.last_write_time = time.time()
        self.reads = 0
        self.writes = []
        self.closed = False
        self.values = {REG_BATTERY_SOC: 40, REG_BATTERY_POWER: 0,
                       REG_BATTERY_MIN_SOC: 10, REG_BATTERY_MAX_SOC: 100,
                       REG_BATTERY_VOLTAGE: 400}
        self.instances.append(self)

    async def connect(self): self.closed = False
    async def close(self): self.closed = True
    def set_modbus_byte_order(self, value): pass
    async def read_float(self, address):
        await self.connect()  # production transport reconnects lazily after Stop
        self.reads += 1
        return self.values.get(address, 1000.0)
    async def read_int16(self, address): return self.values.get(address, 0)
    async def read_uint8(self, address): return 2 if address == REG_BATTERY_MGMT_MODE else SENSOR_TYPE_KSEM
    async def read_uint16(self, address): return 4 if address == REG_BATTERY_TYPE else 0
    async def read_uint32(self, address): return 6
    async def read_uint32_big_endian(self, address): return 0
    async def read_int32(self, address): return 0
    async def read_int64(self, address): return 0
    async def read_string(self, address, length):
        return '3.07.10.27989' if address == REG_SOFTWARE_VERSION else 'Smoke inverter'
    async def read_uint16_scale_pair(self, address): return 100, 2
    async def write_float(self, address, value):
        await self.connect()
        self.last_write_time = time.time()
        self.writes.append((address, value))
        self.values[address] = value


async def smoke(config_dir, upstream_profile=False):
    Path(config_dir, 'custom_components').symlink_to(ROOT / 'custom_components', target_is_directory=True)
    hass = HomeAssistant(config_dir)
    frame.async_setup(hass)
    loader.async_setup(hass)
    hass.config_entries = ConfigEntries(hass, {})
    hass.config_entries._store.set_load_empty()
    await hass.config_entries.async_initialize()
    for registry in (floor_registry, area_registry, label_registry):
        await registry.async_load(hass, load_empty=True)
    device_registry.async_setup(hass)
    await device_registry.async_load(hass, load_empty=True)
    await entity_registry.async_load(hass, load_empty=True)
    await restore_state.async_load(hass, load_empty=True)
    entry = ConfigEntry(version=1, minor_version=1, domain=DOMAIN, title='Smoke',
                        source='user', unique_id='smoke', discovery_keys={}, subentries_data=[],
                        data={'host':'unused.invalid','modbus_timeout':30},
                        options={} if upstream_profile else {'max_control_power_w':8500, 'auto_resume_on_recovery':False,
                                 'charge_max_duration_minutes':180, 'control_max_data_age':60,
                                 'hold_use_discharge_limit':True, 'residual_guard_track_soc':True, 'restore_inverter_control':False})
    with patch.object(integration, 'KostalModbusHandler', Transport):
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED, entry.state
        registry = entity_registry.async_get(hass)
        def entity(domain, key):
            value = registry.async_get_entity_id(domain, DOMAIN, f'{entry.entry_id}_{key}')
            assert value, (domain, key)
            return value
        data = hass.data[DOMAIN][entry.entry_id]
        await data.coordinator.async_refresh()
        assert data.soc_limits_ready
        assert data.max_control_power_w == (None if upstream_profile else 8500)
        assert data.residual_guard_track_soc is (not upstream_profile)
        assert data.restore_inverter_control is upstream_profile
        assert data.auto_resume_on_recovery is upstream_profile
        assert data.charge_max_duration_minutes == (0 if upstream_profile else 180)
        assert not data.handler.writes  # initial restore/setup quiet period
        data.last_stop_time = 0
        data.handler.last_write_time = 0
        await data.coordinator.async_refresh()
        assert data.min_soc_floor() == 10
        for key, value in [(NUMBER_CHARGE_RATE, 2000), (NUMBER_MAX_SOC_LIMIT, 80)]:
            await hass.services.async_call('number', 'set_value',
                {'entity_id': entity('number', key), 'value':value}, blocking=True)
        await hass.services.async_call('switch','turn_on',
            {'entity_id':entity('switch', SWITCH_CHARGE_START)}, blocking=True)
        await hass.async_block_till_done()
        assert (REG_BATTERY_DC_POWER_SETPOINT_W, -2000) in data.handler.writes, data.handler.writes
        await hass.services.async_call('switch','turn_off',
            {'entity_id':entity('switch', SWITCH_CHARGE_START)}, blocking=True)
        assert not data.runtime_switches[SWITCH_CHARGE_START].is_on
        # Simulate the end of settling and the guard's detection interval.
        data.last_stop_time = 0
        data.handler.values[REG_BATTERY_POWER] = 200
        await data.coordinator.async_refresh()
        await hass.services.async_call('switch', 'turn_on',
            {'entity_id': entity('switch', SWITCH_BLOCK_DISCHARGE)}, blocking=True)
        await hass.async_block_till_done()
        hold = data.runtime_switches[SWITCH_BLOCK_DISCHARGE]
        data.discharge_limit_delivering_since = time.monotonic() - 31
        await hold._async_handle_loop_tick()
        assert data.handler.writes[-2:] == [(1040, 0), (1042, 40)]
        data.handler.values[REG_BATTERY_SOC] = 39
        data.handler.values[REG_BATTERY_POWER] = 0
        await data.coordinator.async_refresh()
        await hold._async_handle_loop_tick()
        assert data.handler.writes[-2:] == [(1040, 0), (1042, 40 if upstream_profile else 39)]
        await hass.services.async_call('switch', 'turn_off',
            {'entity_id': entity('switch', SWITCH_BLOCK_DISCHARGE)}, blocking=True)
        before_reload = data.handler
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert before_reload.closed
        current = hass.data[DOMAIN][entry.entry_id]
        assert current.handler is not before_reload and not current.handler.writes
        assert not current.runtime_switches[SWITCH_CHARGE_START].is_on
        assert current.charge_power_fixed_w == 2000
        assert current.max_soc == 80
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert current.handler.closed and not current.coordinator._poll_tasks
        assert entry.entry_id not in hass.data[DOMAIN]
    print(('upstream defaults: ' if upstream_profile else 'explicit fork profile: ') + 'PASS: full real-HA setup, service charge/stop/hold, reload/restore and unload; simulated transport')
    await hass.async_stop(force=True)


if __name__ == '__main__':
    logging.basicConfig(level=logging.WARNING)
    with tempfile.TemporaryDirectory(prefix='kostal-entry-smoke-') as config_dir:
        asyncio.run(asyncio.wait_for(smoke(config_dir, upstream_profile="--upstream" in sys.argv), timeout=60))
