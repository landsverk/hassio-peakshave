"""Tests for persistent storage — verifying device survival across reinstalls.

These tests deliberately bypass ConfigEntry and exercise PeakShaveStorage
directly, then confirm the coordinator's async_initialize_storage restore path.
"""
import asyncio
import sys
import unittest

# ── Bootstrap HA mocks before any integration import ────────────────────────
import ha_mock  # noqa: F401  (side-effect: patches sys.modules)

from unittest.mock import MagicMock, AsyncMock
from ha_mock import _MEMORY_STORAGE

# ── Integration imports (after mock bootstrap) ───────────────────────────────
# Use the same 'custom_components.peak_shave' path as the other test modules so
# that Python's module cache is shared and there are no duplicate class objects.
from custom_components.peak_shave.storage import PeakShaveStorage, STORAGE_KEY
from custom_components.peak_shave.coordinator import PeakShaveCoordinator
from custom_components.peak_shave.const import CONF_DEVICES


# ── Helpers ──────────────────────────────────────────────────────────────────

def _run(coro):
    """Run a coroutine synchronously using a fresh event loop.

    asyncio.get_event_loop() raises RuntimeError on Python 3.12+ when there is
    no running loop in the current thread, so we always create a new one.
    """
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_fake_hass():
    """Return a lightweight mock that satisfies coordinator and storage needs.

    async_update_entry is given a plain no-op MagicMock (side_effect=None) so
    that PeakShaveCoordinator.__init__ → super().__init__() can complete without
    consuming or exhausting any side_effect iterator.  Individual tests may
    re-assign side_effect after construction.
    """
    hass = MagicMock()
    # Explicitly reset side_effect to None to avoid StopIteration during __init__
    hass.config_entries.async_update_entry = MagicMock(side_effect=None)
    hass.states = MagicMock()
    hass.services = MagicMock()
    hass.bus = MagicMock()
    # Coordinator calls hass.async_create_task for fire-and-forget saves
    hass.async_create_task = MagicMock()
    return hass


def _make_fake_entry(devices=None):
    """Return a ConfigEntry mock with an optional pre-loaded device list."""
    entry = MagicMock()
    entry.data = {
        "grid_power_sensor": "sensor.grid_power",
        "target_limit": 5.0,
        CONF_DEVICES: devices or [],
    }
    entry.options = {}
    entry.entry_id = "test-entry-id"
    return entry


SAMPLE_DEVICE = {
    "id": "dev-001",
    "name": "Heat pump",
    "type": "climate",
    "climate_entity": "climate.heat_pump",
    "priority": 1,
    "min_temp": 18.0,
    "max_power_kw": 2.0,
}


# ── Test class ───────────────────────────────────────────────────────────────

class TestPeakShaveStorage(unittest.TestCase):
    """Unit tests for PeakShaveStorage save/load round-trip."""

    def setUp(self):
        """Clear shared in-memory store before each test."""
        _MEMORY_STORAGE.clear()
        self.hass = _make_fake_hass()

    # ── save / load round-trip ────────────────────────────────────────────────

    def test_empty_load_returns_empty_device_list(self):
        """Loading from a pristine store returns an empty device list."""
        storage = PeakShaveStorage(self.hass)
        result = _run(storage.async_load())
        self.assertEqual(result, {"devices": []})

    def test_save_and_reload_preserves_devices(self):
        """Devices saved to the store can be reloaded verbatim."""
        storage = PeakShaveStorage(self.hass)
        _run(storage.async_save([SAMPLE_DEVICE]))

        # Create a fresh storage instance (same key) — simulates a new session
        storage2 = PeakShaveStorage(self.hass)
        result = _run(storage2.async_load())

        self.assertEqual(len(result["devices"]), 1)
        self.assertEqual(result["devices"][0]["id"], "dev-001")
        self.assertEqual(result["devices"][0]["name"], "Heat pump")

    def test_save_multiple_devices(self):
        """Multiple devices are all persisted and retrieved."""
        devices = [
            {**SAMPLE_DEVICE, "id": f"dev-{i}", "name": f"Device {i}"}
            for i in range(3)
        ]
        storage = PeakShaveStorage(self.hass)
        _run(storage.async_save(devices))

        result = _run(storage.async_load())
        self.assertEqual(len(result["devices"]), 3)

    def test_overwrite_replaces_previous_data(self):
        """Saving again with a new list overwrites the previous data."""
        storage = PeakShaveStorage(self.hass)
        _run(storage.async_save([SAMPLE_DEVICE]))
        _run(storage.async_save([]))  # wipe

        result = _run(storage.async_load())
        self.assertEqual(result["devices"], [])

    def test_extra_meta_is_stored(self):
        """Optional extra_meta dict is merged into the stored payload."""
        storage = PeakShaveStorage(self.hass)
        _run(
            storage.async_save([SAMPLE_DEVICE], extra_meta={"tariff": "lede_5_10"})
        )
        raw = _MEMORY_STORAGE[STORAGE_KEY]
        self.assertEqual(raw.get("tariff"), "lede_5_10")

    # ── Coordinator restore path ──────────────────────────────────────────────

    def test_coordinator_restores_devices_from_backup_on_empty_config_entry(self):
        """async_initialize_storage restores devices when ConfigEntry is empty.

        Scenario: user deleted the integration and re-added it.  The ConfigEntry
        starts with no devices but the persistent backup still has them.  After
        async_initialize_storage the coordinator's engine must have the device.
        """
        # Pre-populate the storage backup
        _MEMORY_STORAGE[STORAGE_KEY] = {
            "devices": [SAMPLE_DEVICE],
            "version": 1,
        }

        # ConfigEntry has NO devices (fresh reinstall scenario)
        entry = _make_fake_entry(devices=[])
        coordinator = PeakShaveCoordinator(self.hass, entry)

        # Capture options written back via async_update_entry.
        # Assign side_effect AFTER constructor so we don't perturb __init__.
        captured_options: dict = {}

        def capture_update(e, options=None, **kw):
            if options is not None:
                captured_options.update(options)

        self.hass.config_entries.async_update_entry.side_effect = capture_update

        _run(coordinator.async_initialize_storage())

        # Engine must now know about the restored device
        self.assertEqual(len(coordinator.engine.get_devices()), 1)
        self.assertEqual(coordinator.engine.get_devices()[0].name, "Heat pump")

        # ConfigEntry must have been patched with the restored devices
        self.assertIn(CONF_DEVICES, captured_options)
        self.assertEqual(captured_options[CONF_DEVICES][0]["id"], "dev-001")

    def test_coordinator_does_not_overwrite_existing_config_entry_devices(self):
        """When the ConfigEntry already has devices, the backup must NOT override them.

        Scenario: normal startup (no reinstall).  ConfigEntry is authoritative.
        """
        # Backup has an old device
        _MEMORY_STORAGE[STORAGE_KEY] = {
            "devices": [{**SAMPLE_DEVICE, "id": "old-backup-device"}],
            "version": 1,
        }

        # ConfigEntry already has its own fresh device
        fresh_device = {
            **SAMPLE_DEVICE,
            "id": "fresh-entry-device",
            "name": "Fresh pump",
        }
        entry = _make_fake_entry(devices=[fresh_device])

        coordinator = PeakShaveCoordinator(self.hass, entry)
        _run(coordinator.async_initialize_storage())

        # Engine must retain the ConfigEntry device, NOT the backup
        device_ids = [d.device_id for d in coordinator.engine.get_devices()]
        self.assertIn("fresh-entry-device", device_ids)
        self.assertNotIn("old-backup-device", device_ids)

    def test_remove_device_updates_storage(self):
        """async_remove_device_by_id must persist the reduced device list."""
        entry = _make_fake_entry(devices=[SAMPLE_DEVICE])
        coordinator = PeakShaveCoordinator(self.hass, entry)

        # Make async_update_entry write back into entry.options so that
        # update_config() reads the mutated list on the next call.
        # Assign AFTER constructor.
        def fake_update(e, options=None, **kw):
            if options is not None:
                e.options = options

        self.hass.config_entries.async_update_entry.side_effect = fake_update

        coordinator.async_refresh = AsyncMock()
        _run(coordinator.async_remove_device_by_id("dev-001"))

        # Persistent storage must now be empty
        stored = _MEMORY_STORAGE.get(STORAGE_KEY, {})
        self.assertEqual(stored.get("devices", []), [])


if __name__ == "__main__":
    unittest.main()
