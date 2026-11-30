"""Exercise the actual MQTT callbacks and commands without a running HA instance.

Run from repository root: python -m unittest discover -s tests -p 'test_puh_8802.py'
Only the entity methods are loaded; full HA integration tests remain necessary.
"""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "polaris"


def load_methods(filename, classname, names, mqtt):
    tree = ast.parse((ROOT / filename).read_text())
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == classname)
    methods = [node for node in cls.body
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
               and node.name in names]
    assert len(methods) == len(names)
    isolated = ast.Module(body=methods, type_ignores=[])
    namespace = {"mqtt": mqtt, "callback": lambda fn: fn,
                 "STATE_UNAVAILABLE": "unavailable"}
    exec(compile(isolated, str(ROOT / filename), "exec"), namespace)
    return type("TestEntity", (), {name: namespace[name] for name in names})


class MQTT:
    def __init__(self):
        self.publish = Mock()
        self.callbacks = {}

    async def async_subscribe(self, hass, topic, callback, qos):
        self.callbacks[topic] = callback

    def receive(self, topic, value):
        self.callbacks[topic](SimpleNamespace(payload=str(value)))


class HumidifierTests(unittest.TestCase):
    def setUp(self):
        self.mqtt = MQTT()
        entity = load_methods("humidifier.py", "PolarisHumidifier",
                              ["async_added_to_hass", "set_humidity",
                               "set_mode", "turn_on", "turn_off",
                               "publishToMQTT"], self.mqtt)
        self.e = entity()
        self.e.hass = object()
        self.e.mqtt_root = "polaris"
        self.e._is_puh_8802 = True
        self.e._attr_min_humidity = 30
        self.e._attr_target_humidity = None
        self.e._attr_is_on = False
        self.e._attr_mode = "auto"
        self.e.payload_on = "1"
        self.e.payload_off = "0"
        self.e.my_operation_list = {"auto": "1", "sleep": "4",
                                    "boost": "5", "home": "6", "eco": "7"}
        self.e.async_write_ha_state = Mock()
        self.e.entity_description = SimpleNamespace(
            mqttTopicCurrentHumidity="state/sensor/humidity",
            mqttTopicCurrentTargetHumidity="state/humidity",
            mqttTopicCurrentState="state/mode",
            mqttTopicCommandState="control/mode",
            mqttTopicCommandMode="control/mode",
            mqttTopicCommandTargetHumidity="control/humidity",
            name="Humidifier", device_prefix_topic="test")
        asyncio.run(self.e.async_added_to_hass())

    def test_auto_and_manual_humidity(self):
        self.mqtt.receive("state/humidity", 55)
        self.assertEqual(self.e._attr_target_humidity, 55)
        self.mqtt.receive("state/humidity", 0)
        self.assertIsNone(self.e._attr_target_humidity)

    def test_humidity_waits_for_confirmation(self):
        self.e.set_humidity(65)
        self.mqtt.publish.assert_called_once_with(
            self.e.hass, "control/humidity", "65")
        self.assertIsNone(self.e._attr_target_humidity)
        self.mqtt.receive("state/humidity", 65)
        self.assertEqual(self.e._attr_target_humidity, 65)

    def test_modes_wait_for_confirmation(self):
        for mode, code in self.e.my_operation_list.items():
            previous = self.e._attr_mode
            self.e.set_mode(mode)
            self.mqtt.publish.assert_called_with(
                self.e.hass, "control/mode", code)
            self.assertEqual(self.e._attr_mode, previous)
            self.mqtt.receive("state/mode", code)
            self.assertEqual(self.e._attr_mode, mode)

    def test_unknown_mode(self):
        self.mqtt.receive("state/mode", 99)
        self.assertEqual(self.e._attr_mode, "auto")
        self.mqtt.receive("state/mode", "invalid")
        self.assertEqual(self.e._attr_mode, "auto")

    def test_power_waits_for_confirmation(self):
        self.e.turn_on()
        self.mqtt.publish.assert_called_with(self.e.hass, "control/mode", "1")
        self.assertFalse(self.e._attr_is_on)
        self.mqtt.receive("state/mode", 1)
        self.assertTrue(self.e._attr_is_on)
        self.e.turn_off()
        self.mqtt.publish.assert_called_with(self.e.hass, "control/mode", "0")
        self.assertTrue(self.e._attr_is_on)
        self.mqtt.receive("state/mode", 0)
        self.assertFalse(self.e._attr_is_on)

    def test_other_models_keep_legacy_humidity(self):
        self.e._is_puh_8802 = False
        self.mqtt.receive("state/humidity", 0)
        self.assertEqual(self.e._attr_target_humidity, 30)
        self.e.set_humidity(60)
        self.assertEqual(self.e._attr_target_humidity, 60)


class IntensityTests(unittest.TestCase):
    def setUp(self):
        self.mqtt = MQTT()
        tree = ast.parse((ROOT / "number.py").read_text())
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                   and any(isinstance(m, ast.FunctionDef)
                           and m.name == "set_native_value" for m in node.body))
        entity = load_methods("number.py", cls.name,
                              ["set_native_value", "async_added_to_hass"], self.mqtt)
        self.e = entity()
        self.e.hass = object()
        self.e.mqtt_root = "polaris"
        self.e.device_type = "155"
        self.e._attr_native_value = 1
        self.e.async_write_ha_state = Mock()
        self.e.entity_description = SimpleNamespace(
            key="intensity", name="intensity", translation_key="intensity",
            mqttTopicCommand="control/intensity", mqttTopicCurrent="state/intensity",
            native_min_value=0, device_prefix_topic="test")
        asyncio.run(self.e.async_added_to_hass())

    def test_intensity_waits_for_confirmation(self):
        for value in (0, 1, 2, 3):
            previous = self.e._attr_native_value
            self.e.set_native_value(value)
            self.mqtt.publish.assert_called_with(
                self.e.hass, "control/intensity", value)
            self.assertEqual(self.e._attr_native_value, previous)
            self.mqtt.receive("state/intensity", value)
            self.assertEqual(self.e._attr_native_value, value)

    def test_out_of_range(self):
        for value in (-1, 4, 1.5):
            with self.assertRaises(ValueError):
                self.e.set_native_value(value)
        self.mqtt.publish.assert_not_called()
        self.mqtt.receive("state/intensity", 4)
        self.assertIsNone(self.e._attr_native_value)
        self.mqtt.receive("state/intensity", 3)
        self.assertEqual(self.e._attr_native_value, 3)

    def test_invalid_payload(self):
        self.mqtt.receive("state/intensity", "invalid")
        self.assertEqual(self.e._attr_native_value, 1)
