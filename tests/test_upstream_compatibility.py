"""Functional migration onto upstream 4.4: device floor, policies and consumers."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.kostal_modbus_control import (
    KostalCoordinator, KostalData, _apply_hold_options, _apply_safety_options,
    _apply_grid_control_options, _async_options_update_listener,
)
from custom_components.kostal_modbus_control.const import (
    DOMAIN, REG_BATTERY_SOC, REG_BATTERY_POWER, REG_BATTERY_MGMT_MODE,
    REG_SOFTWARE_VERSION, REG_BATTERY_MIN_SOC, REG_BATTERY_MAX_SOC,
    REG_BATTERY_MAX_DISCHARGE_LIMIT, REG_BATTERY_MAX_DISCHARGE_POWER_W,
)
from custom_components.kostal_modbus_control.number import KostalMinSocLimitNumber, KostalMaxSocLimitNumber
from custom_components.kostal_modbus_control.switch import KostalChargeStartSwitch
from custom_components.kostal_modbus_control.modbus_handler import KostalModbusHandler, CONTROL_WRITE_GUARD, KostalModbusWriteAborted
from custom_components.kostal_modbus_control.config_flow import KostalOptionsFlowHandler, validate_control_options


def healthy(data):
    data.control_values_valid = True
    data.last_control_update = time.monotonic()
    data.coordinator = SimpleNamespace(data={
        REG_BATTERY_SOC: 40, REG_BATTERY_POWER: 0, REG_BATTERY_MGMT_MODE: 2,
        REG_BATTERY_MAX_DISCHARGE_LIMIT: 6000, REG_BATTERY_MAX_DISCHARGE_POWER_W: 6000,
    }, async_add_listener=lambda cb: lambda: None)


@pytest.mark.parametrize('track,expected', [(True, 39), (False, 40)])
async def test_guard_policy_and_device_floor_apply_to_all_writers(data, hass, track, expected):
    healthy(data)
    _apply_hold_options({'residual_guard_track_soc': track}, data)
    data.discharge_hold_min_soc = 40
    data.discharge_limit_guard_soc = 40
    data.inverter_min_soc = 10
    data.coordinator.data[REG_BATTERY_SOC] = 39
    assert data.effective_min_soc() == expected
    minimum = KostalMinSocLimitNumber(data, 'test'); minimum.hass = hass
    minimum._attr_native_value = data.min_soc = 6
    await minimum._async_write_limit()
    assert data.handler.write_float.await_args.args == (1042, expected)
    data.coordinator.data[REG_BATTERY_SOC] = 3
    if track:
        assert data.effective_min_soc() == 10
    data.discharge_hold_min_soc = None
    await minimum._async_write_limit()
    assert data.handler.write_float.await_args.args == (1042, 10)
    await minimum.async_will_remove_from_hass()


async def test_incompatible_device_floor_never_lowered_or_overwritten(data, hass):
    healthy(data)
    minimum = KostalMinSocLimitNumber(data, 'test'); minimum.hass = hass
    maximum = KostalMaxSocLimitNumber(data, 'test'); maximum.hass = hass
    maximum._attr_native_value = data.max_soc = data.applied_max_soc = 20
    data.inverter_min_soc = 30
    await minimum._async_write_limit()
    await maximum._async_write_limit()
    data.handler.write_float.assert_not_awaited()
    for number, value in [(minimum, 25), (maximum, 25)]:
        with pytest.raises(ValueError):
            await number.async_set_native_value(value)
    charge = KostalChargeStartSwitch(data, 'test'); charge._attr_is_on = True
    assert not charge._write_allowed()
    # Raising the maximum repairs the conflict, preserving the device floor.
    await maximum.async_set_native_value(60)
    await minimum._async_write_limit()
    assert [c.args for c in data.handler.write_float.await_args_list] == [(1044, 60), (1042, 30)]
    for entity in (minimum, maximum): await entity.async_will_remove_from_hass()


@pytest.mark.parametrize('order', [(0, 1), (1, 0)])
async def test_old_fork_restore_keeps_user_value_below_device_floor(data, hass, order):
    healthy(data)
    data.inverter_min_soc = 10
    minimum, maximum = KostalMinSocLimitNumber(data, 'test'), KostalMaxSocLimitNumber(data, 'test')
    entities = (minimum, maximum)
    data._soc_limit_entities = entities
    data._soc_restore_pending = {e._key for e in entities}; data.soc_limits_ready = False
    data.last_stop_time = time.time()
    for e, value in zip(entities, [5, 80]):
        e.hass = hass
        e.async_get_last_number_data = AsyncMock(return_value=SimpleNamespace(native_value=value))
    for index in order: await entities[index].async_added_to_hass()
    await asyncio.sleep(0)
    assert data.soc_limits_ready and data.soc_limits_valid
    assert minimum.native_value == 10 and data.min_soc == 5
    assert not minimum._is_active()
    assert maximum.native_value == 80
    data.handler.write_float.assert_not_awaited()
    for e in entities: await e.async_will_remove_from_hass()


async def test_option_form_preserves_fork_policies_and_can_disable_deadline(data, hass):
    flow = KostalOptionsFlowHandler(); flow.hass = hass
    old = {'max_control_power_w': 8500, 'auto_resume_on_recovery': False,
           'charge_max_duration_minutes': 180, 'control_max_data_age': 60,
           'hold_use_discharge_limit': True, 'residual_guard_track_soc': True,
           'allow_http_firmware_fallback': False}
    flow.config_entry = SimpleNamespace(entry_id='test', options=old)
    hass.data[DOMAIN] = {'test': data}
    _apply_safety_options(old, data); _apply_grid_control_options(old, data); _apply_hold_options(old, data)
    assert data.max_control_power_w == 8500 and data.charge_max_duration_minutes == 180
    assert data.residual_guard_track_soc and not data.auto_resume_on_recovery
    form = await flow.async_step_init()
    assert form['data_schema']({})['residual_guard_track_soc'] is True
    result = await flow.async_step_init({**old, 'charge_max_duration_minutes': 0, 'residual_guard_track_soc': False})
    validate_control_options(result['data'])
    _apply_safety_options(result['data'], data); _apply_hold_options(result['data'], data)
    healthy(data)
    charge = KostalChargeStartSwitch(data, 'test'); charge.hass = hass
    charge._schedule_start_loop = Mock()
    await charge.async_turn_on()
    assert charge.is_on and charge._charge_deadline is None and charge._deadline_timer is None
    assert not data.residual_guard_track_soc
    await charge.async_turn_off()


async def test_options_do_not_change_hold_method_while_control_lock_held(data, hass):
    healthy(data); data.hold_use_discharge_limit = False
    hass.data[DOMAIN] = {'test': data}
    entry = SimpleNamespace(entry_id='test', options={'hold_use_discharge_limit': True})
    async with data.control_lock:
        task = asyncio.create_task(_async_options_update_listener(hass, entry))
        await asyncio.sleep(0)
        assert not data.hold_use_discharge_limit
    await task
    assert data.hold_use_discharge_limit


async def test_transport_quiet_time_starts_after_write_and_ignores_revoked_queue(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr('custom_components.kostal_modbus_control.modbus_handler.time.time', lambda: clock[0])
    handler = KostalModbusHandler('unused.invalid', 1502, 71)
    entered, finish = asyncio.Event(), asyncio.Event()
    async def read(address, *, count, device_id): pass
    async def write(address, *, values, device_id):
        entered.set(); await finish.wait()
        return SimpleNamespace(isError=lambda: False)
    handler._client = SimpleNamespace(connected=True, read_holding_registers=read, write_registers=write)
    task = asyncio.create_task(handler.write_float(1042, 10))
    await entered.wait(); clock[0] = 180.0; finish.set(); await task
    assert handler.last_write_time == 180
    clock[0] = 250
    token = CONTROL_WRITE_GUARD.set(lambda: False)
    try:
        with pytest.raises(KostalModbusWriteAborted): await handler.write_float(1042, 10)
    finally: CONTROL_WRITE_GUARD.reset(token)
    assert handler.last_write_time == 180
    data = KostalData(handler=handler)
    assert data.observe_inverter_min_soc(15)
    assert data.min_soc_floor() == 15


def test_upstream_store_fields_survive_round_trip(data):
    data.inverter_min_soc = 12
    data.battery_max_voltage_learned = 420
    stored = data._storage_data()
    assert 'losses' in stored
    restored = KostalData(handler=data.handler)
    restored.load_storage_data(stored)
    assert restored.min_soc_floor() == 12
    assert restored.battery_max_voltage_learned == 420
    assert restored._storage_data()['losses'] == stored['losses']


@pytest.mark.parametrize('expired', [False, True])
async def test_unlimited_new_session_does_not_inherit_previous_deadline(data, hass, expired):
    healthy(data)
    charge = KostalChargeStartSwitch(data, 'test'); charge.hass = hass
    charge._schedule_start_loop = Mock()
    await charge.async_turn_on()
    assert charge._charge_deadline is not None
    await charge.async_turn_off()
    # The next session must not use either a future or already elapsed old deadline.
    charge._charge_deadline = time.monotonic() + (-1 if expired else 600)
    _apply_safety_options({'charge_max_duration_minutes': 0}, data)
    await charge.async_turn_on()
    assert charge.is_on and charge._charge_deadline is None
    assert charge._deadline_timer is None and not charge._deadline_expired()
    await charge.async_turn_off()


async def test_existing_upstream_options_keep_policy_defaults(data, hass):
    old = {'hold_use_discharge_limit': True, 'hold_soc_offset': 2}
    _apply_safety_options(old, data); _apply_hold_options(old, data)
    assert data.auto_resume_on_recovery and data.restore_inverter_control
    assert data.charge_max_duration_minutes == 0
    assert data.control_max_data_age == 0 and not data.residual_guard_track_soc
    healthy(data)
    data.last_control_update -= 3600
    assert data.control_data_fresh()  # age cutoff is opt-in
    charge = KostalChargeStartSwitch(data, 'test'); charge.hass = hass
    charge._schedule_start_loop = Mock()
    await charge.async_turn_on()
    assert charge._charge_deadline is None and charge._should_auto_resume_on_recovery()
    charge.handle_connection_lost()
    assert charge.is_on and charge._resume_pending
    await charge.async_turn_off()
    flow = KostalOptionsFlowHandler(); flow.hass = hass
    flow.config_entry = SimpleNamespace(entry_id='test', options=old)
    hass.data[DOMAIN] = {'test': data}
    defaults = (await flow.async_step_init())['data_schema']({})
    for key in ('auto_resume_on_recovery', 'restore_inverter_control'):
        assert defaults[key] is True
    assert defaults['residual_guard_track_soc'] is False
    assert defaults['charge_max_duration_minutes'] == defaults['control_max_data_age'] == 0


@pytest.mark.parametrize('restore,state,expected', [(True,'on',True),(False,'on',False),(True,'off',False)])
async def test_inverter_control_restart_policy(data, hass, restore, state, expected):
    from custom_components.kostal_modbus_control.switch import KostalInverterControlSwitch
    _apply_safety_options({'restore_inverter_control':restore}, data)
    control = KostalInverterControlSwitch(data, 'test'); control.hass = hass
    control.async_get_last_state = AsyncMock(return_value=SimpleNamespace(state=state))
    control._schedule_start_loop = Mock()
    await control.async_added_to_hass()
    assert control.is_on is expected
    assert control._schedule_start_loop.called is expected


@pytest.mark.parametrize('age_limit,allowed', [(0,True),(60,False)])
async def test_external_grid_age_policy_covers_transport_and_repeat(data, hass, age_limit, allowed):
    from datetime import datetime, timezone, timedelta
    from custom_components.kostal_modbus_control.switch import KostalInverterControlSwitch
    healthy(data); data.control_max_data_age = age_limit
    data.source_grid_power_entity = 'sensor.grid'
    stamp = datetime.now(timezone.utc)-timedelta(hours=1)
    hass.states.get = lambda _: SimpleNamespace(state='200',last_reported=stamp,last_updated=stamp)
    control = KostalInverterControlSwitch(data, 'test'); control.hass = hass; control._attr_is_on = True
    control._last_grid_reading = stamp
    data.last_inverter_control_setpoint_w = 100
    control._write_power_setpoint = AsyncMock()
    assert control._write_allowed() is allowed
    if allowed:
        await control._calculate_and_write()
        control._write_power_setpoint.assert_awaited_once_with(100)
    else:
        with pytest.raises(ValueError): await control._calculate_and_write()
        control._write_power_setpoint.assert_not_awaited()
