"""Tests of NextIoT for MicroPython (clients/micropython) against a fake NextIoT.

    python -m unittest discover -s services/nextiot/clients/tests -p "test_micropython_library.py"

The library is written for MicroPython and CPython alike (no thread, the
board's modules imported only when there is a board), so it runs here on
CPython against the same fake server and broker as NextIoT for Python
(fakes.py). The library is ../micropython in the NextLabs repository and ..
in its own one.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIBRARY = HERE.parent / "micropython" if (HERE.parent / "micropython" / "nextiot").is_dir() else HERE.parent
sys.path.insert(0, str(HERE))

from fakes import DEVICE, SECRET, FakeBroker, FakeNextIoT, make_test_ca, server_tls  # noqa: E402

if (HERE.parent / "python" / "nextiot").is_dir():
    # The NextLabs repository: NextIoT for Python's tests bind their "nextiot"
    # before the swap below, and Rules compares the two libraries.
    import test_python_library  # noqa: E402,F401

# Imported under its own name: NextIoT for Python is also "nextiot".
_spec = importlib.util.spec_from_file_location(
    "nextiot", LIBRARY / "nextiot" / "__init__.py",
    submodule_search_locations=[str(LIBRARY / "nextiot")],
)


def load_library():
    saved = {name: module for name, module in sys.modules.items() if name == "nextiot" or name.startswith("nextiot.")}
    for name in saved:
        del sys.modules[name]
    module = importlib.util.module_from_spec(_spec)
    sys.modules["nextiot"] = module
    _spec.loader.exec_module(module)
    return module, saved


mp, _python_library = load_library()


def restore_python_library():
    for name in [name for name in sys.modules if name == "nextiot" or name.startswith("nextiot.")]:
        del sys.modules[name]
    sys.modules.update(_python_library)


def run_until(device, condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        device.poll()
        if condition():
            return True
        time.sleep(0.02)
    return condition()


class Rules(unittest.TestCase):
    def test_the_rules_are_those_of_the_other_libraries(self):
        protocol = _python_library.get("nextiot.protocol")  # NextIoT for Python's
        if protocol is None:
            self.skipTest("NextIoT for Python is not next to this library")

        for status in (200, 400, 401, 404, 408, 422, 429, 500, -1):
            self.assertEqual(mp.refused_for_good(status), protocol.refused_for_good(status), status)
        for text in ("short", "a" + "ա" * 600, "€" * 400, ""):
            self.assertEqual(mp.log_length(text), protocol.log_length(text))
        pem = "  -----BEGIN CERTIFICATE-----\r\nAAAA\n\n  BBBB  \n-----END CERTIFICATE-----"
        self.assertEqual(mp.pem_fingerprint(pem), protocol.pem_fingerprint(pem))
        self.assertEqual(mp.pem_fingerprint("-----BEGIN-----\nAAA\n-----END-----\n"), "cf156bea8699715d76feebb0c0813852b189b766ad13c36d946505e8da69524d")
        for value in (True, False, None, 0, 2, "on", "OFF", "yes", "1", "0", "toggle", {"a": 1}):
            self.assertEqual(mp.as_bool(value), protocol.as_bool(value), value)
        receipt = json.dumps({"external_batch_id": "b", "ingestion_status": "rejected"})
        self.assertEqual(mp.read_receipt(receipt, "b"), "refused")
        self.assertIsNone(mp.read_receipt(receipt, "c"))

    def test_http_dates_and_timestamps(self):
        self.assertEqual(mp.unix_from_http_date("Sat, 17 Oct 2026 10:04:05 GMT"), 1792231445)
        self.assertEqual(mp.unix_from_http_date("garbage"), 0)
        self.assertEqual(mp.timestamp(1792231445), "2026-10-17T10:04:05Z")
        self.assertEqual(mp.timestamp(1000), "")

    def test_https_needs_a_ca_because_micropython_has_no_ca_store(self):
        with self.assertRaises(ValueError):
            mp.Device("https://iot.example.org/api/v1", DEVICE, SECRET)
        with self.assertRaises(ValueError):
            mp.Device("http://iot.example.org/api/v1", DEVICE, SECRET, mqtt_host="iot.example.org")
        device = mp.Device("http://iot.example.org:8085/api/v1", DEVICE, SECRET)
        self.assertEqual((device.host, device.port, device.prefix), ("iot.example.org", 8085, "/api/v1"))


class DeviceCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeNextIoT()
        self.addCleanup(self.fake.close)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def device(self, **options):
        options.setdefault("heartbeat_interval", 0)
        options.setdefault("log_to_console", False)
        options.setdefault("command_poll_interval", 0.1)
        options.setdefault("settings_file", None)
        return mp.Device(self.fake.url, options.pop("device_id", DEVICE), SECRET, **options)

    def path(self, name):
        return str(Path(self.dir.name) / name)

    def acks(self):
        return {body["id"]: body for body in self.fake.bodies("/ack")}


class Data(DeviceCase):
    def test_a_reading_goes_with_its_unit_time_and_credentials_and_is_confirmed(self):
        device = self.device().start()
        device.set_unit("humidity", "%")
        device.add("temperature", 23.5, "C")
        device.add("humidity", 41)
        self.assertTrue(device.flush(5))
        (request,) = [r for r in self.fake.requests if r[0].endswith("/telemetry/ingest/http")]
        headers = {key.lower(): value for key, value in request[1].items()}
        self.assertEqual((headers["x-nextiot-device-id"], headers["x-nextiot-device-secret"]), (DEVICE, SECRET))
        (sample,) = json.loads(request[2])["samples"]
        self.assertEqual(sample["metrics"], {"temperature": 23.5, "humidity": 41})
        self.assertEqual(sample["units"], {"temperature": "C", "humidity": "%"})
        self.assertTrue(sample["measured_at"].endswith("Z"))
        self.assertEqual(device.status()["transport"], "http")

    def test_an_unconfirmed_batch_is_kept_and_sent_again_with_the_same_id(self):
        self.fake.receipt = None
        device = self.device().start()
        device.add("temperature", 20)
        self.assertFalse(device.flush(0.5))
        self.fake.receipt = "accepted"
        self.assertTrue(device.flush(5))
        ids = {body["batch_id"] for body in self.fake.bodies("/telemetry/ingest/http")}
        self.assertEqual(len(ids), 1)
        self.assertGreaterEqual(len(self.fake.bodies("/telemetry/ingest/http")), 2)

    def test_a_refused_batch_is_dropped(self):
        self.fake.receipt = "rejected"
        device = self.device().start()
        device.add("temperature", 20)
        self.assertTrue(device.flush(5))
        self.assertEqual(device.status()["dropped"], 1)

    def test_the_outbox_survives_a_reset_in_its_file(self):
        self.fake.status["/api/v1/telemetry"] = 503
        first = self.device(outbox_file=self.path("outbox.json")).start()
        first.add_at("temperature", 19.5, 1792231445, "C")
        first.add("temperature", 20)
        self.assertFalse(first.flush(0.5))
        del self.fake.status["/api/v1/telemetry"]
        second = self.device(outbox_file=self.path("outbox.json")).start()
        self.assertTrue(second.flush(5))
        samples = [s for body in self.fake.bodies("/telemetry/ingest/http") for s in body["samples"]]
        self.assertEqual(samples[-2]["measured_at"], "2026-10-17T10:04:05Z")
        self.assertEqual(samples[-1]["metrics"], {"temperature": 20})
        other = self.device(device_id="someone-else", outbox_file=self.path("outbox.json")).start()
        self.assertEqual(other.status()["queued"], 0)

    def test_a_full_outbox_drops_the_oldest_reading(self):
        device = self.device(queue_size=3).start()
        for value in range(5):
            device.add_at("n", value, 1792231445 + value)
        self.assertEqual((device.status()["queued"], device.status()["dropped"]), (3, 2))

    def test_the_clock_follows_nextiot_when_it_is_off(self):
        device = self.device().start()
        device._clock_offset = -86400 * 400  # a year and more behind
        device.add("temperature", 20)
        device.flush(5)
        self.assertLess(abs(device.now() - time.time()), 5)


class Commands(DeviceCase):
    def test_a_command_runs_once_and_failures_say_why(self):
        device = self.device()
        runs = []
        device.on_command("set_speed", lambda command: runs.append(command.as_number()), "Fan speed")
        device.on_command("refuse", lambda command: command.fail("not now"))

        @device.on_command("crash")
        def crash(command):
            raise mp.CommandFailed("sensor missing")

        self.fake.commands = [
            {"id": "c1", "name": "set_speed", "value": 40},
            {"id": "a", "name": "refuse"},
            {"id": "b", "name": "crash"},
            {"id": "c", "name": "nothing_like_it"},
            {"id": "d", "name": "refuse", "expires_at": time.time() - 60},
            {"id": "e", "name": "restart"},
        ]
        device.start()
        self.assertTrue(run_until(device, lambda: len(self.acks()) == 6))
        self.fake.commands = [{"id": "c1", "name": "set_speed", "value": 40}]
        self.assertTrue(run_until(device, lambda: len(self.fake.bodies("/c1/ack")) >= 2))
        self.assertEqual(runs, [40.0])
        acks = self.acks()
        self.assertEqual(acks["c1"], {"id": "c1", "status": "ok"})
        self.assertEqual(acks["a"]["message"], "not now")
        self.assertEqual(acks["b"]["message"], "sensor missing")
        self.assertEqual(acks["c"]["message"], 'This device has no command "nothing_like_it"')
        self.assertEqual(acks["d"]["message"], "Arrived after it expired")
        self.assertEqual(acks["e"]["message"], "Remote restart is off on this device")
        catalog = self.fake.bodies("/device-commands/catalog")[0]
        self.assertEqual(catalog["trust"], {"server": "http"})
        self.assertIn({"name": "set_speed", "kind": "custom", "description": "Fan speed"}, catalog["commands"])

    def test_an_answer_refused_for_good_is_not_sent_forever(self):
        self.fake.status["/api/v1/device-commands/gone/ack"] = 404
        device = self.device()
        device.on_command("noop", lambda command: True)
        self.fake.commands = [{"id": "gone", "name": "noop"}, {"id": "next", "name": "noop"}]
        device.start()
        self.assertTrue(run_until(device, lambda: "next" in self.acks()))
        self.assertEqual(len(self.fake.bodies("/gone/ack")), 1)

    def test_an_output_follows_the_switch_and_comes_back_after_a_reset(self):
        states = []
        device = self.device(settings_file=self.path("settings.json"))
        device.bind_output("relay", states.append)
        self.fake.commands = [{"id": "o1", "name": "set_relay", "value": True},
                              {"id": "o2", "name": "set_relay", "value": "toggle"},
                              {"id": "o3", "name": "set_relay", "value": "on"}]
        device.start()
        self.assertTrue(run_until(device, lambda: "o3" in self.acks()))
        self.assertEqual(states, [False, True, False, True])
        self.assertTrue(device.flush(5))
        again = []
        restarted = self.device(settings_file=self.path("settings.json"))
        restarted.bind_output("relay", again.append)
        restarted.start()
        self.assertEqual(again, [True])

    def test_set_config_is_saved_and_handed_to_the_program(self):
        seen = {}
        device = self.device(settings_file=self.path("settings.json"))
        device.on_config(lambda key, value: seen.__setitem__(key, value))
        self.fake.commands = [{"id": "s1", "name": "set_config", "value": {"interval": 10}},
                              {"id": "s2", "name": "set_config", "value": 5}]
        device.start()
        self.assertTrue(run_until(device, lambda: "s2" in self.acks()))
        self.assertEqual(seen, {"interval": 10})
        self.assertEqual(self.acks()["s2"]["status"], "error")
        self.assertEqual(self.device(settings_file=self.path("settings.json")).config("interval"), 10)

    def test_a_remote_reset_answers_first(self):
        device = self.device(allow_remote_restart=True)
        resets = []
        device._reset = lambda: resets.append(True)
        self.fake.commands = [{"id": "r1", "name": "restart"}]
        device.start()
        self.assertTrue(run_until(device, lambda: resets))
        self.assertEqual(self.acks()["r1"]["status"], "ok")


class Logs(DeviceCase):
    def test_an_error_goes_at_the_next_poll_and_a_long_line_is_cut(self):
        device = self.device().start()
        device.info("starting")
        device.log("info", "")
        device.error("ա" * 700)
        device.poll()
        entries = self.fake.bodies("/device-logs")[0]["entries"]
        self.assertEqual([entry["level"] for entry in entries], ["info", "error"])
        self.assertEqual(len(entries[1]["message"].encode()), 1000)

    def test_a_batch_refused_for_good_is_dropped(self):
        self.fake.status["/api/v1/device-logs"] = 422
        device = self.device().start()
        device.error("bad")
        device.poll()
        self.assertEqual(device._logs, [])


class Mqtt(DeviceCase):
    def test_data_and_commands_travel_over_mqtt_with_receipts(self):
        broker = FakeBroker()
        self.addCleanup(broker.close)
        device = self.device(mqtt_host="127.0.0.1", mqtt_port=broker.port, mqtt_tls=False)
        device.on_command("ping", lambda command: True)
        device.start()
        self.assertTrue(run_until(device, lambda: device.status()["mqtt_connected"]))
        self.assertEqual(broker.login, [DEVICE, DEVICE, SECRET])
        device.add("temperature", 22)
        self.assertTrue(device.flush(5))
        self.assertEqual(device.status()["transport"], "mqtt")
        self.assertEqual(self.fake.bodies("/telemetry/ingest/http"), [])
        broker.push(f"nextiot/devices/{DEVICE}/commands", json.dumps({"id": "m1", "name": "ping"}))
        self.assertTrue(run_until(device, lambda: self.fake.bodies("/m1/ack")))
        self.assertTrue(run_until(device, lambda: any(topic.endswith("/commands/ack") for topic, _ in broker.published)))
        self.assertNotIn("/api/v1/device-commands", self.fake.paths())

    def test_a_refused_login_is_reported_and_the_outbox_waits(self):
        broker = FakeBroker(refuse_code=5)
        self.addCleanup(broker.close)
        device = self.device(mqtt_host="127.0.0.1", mqtt_port=broker.port, mqtt_tls=False).start()
        device.add("temperature", 22)
        self.assertFalse(device.flush(1))
        self.assertIn("refused the device ID or secret (code 5)", device.status()["last_error"])
        self.assertEqual(self.fake.bodies("/telemetry/ingest/http"), [])


class VerifiedServer(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.files = make_test_ca(self.dir.name)
        if self.files is None:
            self.skipTest("no openssl command to make a test CA")
        self.fake = FakeNextIoT(tls=server_tls(self.files))
        self.addCleanup(self.fake.close)

    def device(self, ca):
        return mp.Device(self.fake.url, DEVICE, SECRET, ca=Path(ca).read_text(), heartbeat_interval=0,
                         log_to_console=False, settings_file=None, command_poll_interval=0.1)

    def test_the_server_is_verified_with_the_given_ca(self):
        device = self.device(self.files["ca"]).start()
        device.add("temperature", 20)
        self.assertTrue(device.flush(5))
        self.assertEqual(device.status()["transport"], "https")
        self.assertTrue(run_until(device, lambda: self.fake.bodies("/device-commands/catalog")))
        expected = mp.pem_fingerprint(Path(self.files["ca"]).read_text())
        self.assertEqual(self.fake.bodies("/device-commands/catalog")[0]["trust"], {"server": expected})

    def test_a_certificate_another_ca_signed_is_refused(self):
        device = self.device(self.files["other"]).start()
        device.add("temperature", 20)
        self.assertFalse(device.flush(0.5))
        self.assertIn("CERTIFICATE_VERIFY_FAILED", device.status()["last_error"])
        self.assertEqual(self.fake.bodies("/telemetry/ingest/http"), [])


@unittest.skipUnless(os.environ.get("MICROPYTHON"), "set MICROPYTHON to a micropython binary (the unix port)")
class RealMicroPython(unittest.TestCase):
    """The same flows under a real MicroPython: its json, socket, ssl and
    select, not CPython's. CI builds the official unix port for this."""

    def setUp(self):
        self.fake = FakeNextIoT()
        self.addCleanup(self.fake.close)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def run_scenario(self, name, extra="", url=None):
        import subprocess

        answer = subprocess.run(
            [os.environ["MICROPYTHON"], str(HERE / "micropython_scenario.py"), name, url or self.fake.url,
             self.dir.name, extra],
            capture_output=True, text=True, timeout=60,
        )
        lines = [line for line in answer.stdout.splitlines() if line.startswith("RESULT ")]
        self.assertTrue(lines, answer.stdout + answer.stderr)
        return json.loads(lines[-1][len("RESULT "):])

    def acks(self):
        return {body["id"]: body for body in self.fake.bodies("/ack")}

    def test_a_reading_is_sent_and_confirmed(self):
        result = self.run_scenario("send")
        self.assertTrue(result["flushed"], result)
        (sample,) = self.fake.bodies("/telemetry/ingest/http")[0]["samples"]
        self.assertEqual(sample["metrics"], {"temperature": 23.5, "humidity": 41, "door": "открыта"})
        self.assertEqual(sample["units"], {"temperature": "C", "humidity": "%"})
        self.assertRegex(sample["measured_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        headers = {key.lower(): value for key, value in self.fake.requests[0][1].items()}
        self.assertEqual(headers["x-nextiot-device-id"], DEVICE)

    def test_the_outbox_file_survives_a_restart(self):
        self.fake.status["/api/v1/telemetry"] = 503
        down = self.run_scenario("outbox_down")
        self.assertFalse(down["flushed"])
        self.assertEqual(down["status"]["queued"], 2)
        del self.fake.status["/api/v1/telemetry"]
        up = self.run_scenario("outbox_up")
        self.assertEqual(up["queued_at_start"], 2)
        self.assertTrue(up["flushed"], up)
        samples = [s for body in self.fake.bodies("/telemetry/ingest/http") for s in body["samples"]]
        self.assertEqual(samples[-2]["measured_at"], "2026-10-17T10:04:05Z")
        ids = {body["batch_id"] for body in self.fake.bodies("/telemetry/ingest/http")}
        self.assertEqual(len(ids), 1)  # the batch kept its ID across the restart

    def test_commands_outputs_and_settings(self):
        self.fake.commands = [
            {"id": "c1", "name": "set_speed", "value": 40},
            {"id": "c2", "name": "set_speed", "value": 400},
            {"id": "c3", "name": "crash"},
            {"id": "c4", "name": "set_relay", "value": "toggle"},
            {"id": "c5", "name": "set_config", "value": {"interval": 10}},
            {"id": "c6", "name": "nothing_like_it"},
            {"id": "c1", "name": "set_speed", "value": 40},
        ]
        result = self.run_scenario("commands")
        acks = self.acks()
        self.assertEqual(result["seen"]["speed"], [40.0])
        self.assertEqual(result["seen"]["relay"], [False, True])
        self.assertEqual(result["seen"]["config"], {"interval": 10})
        self.assertEqual(result["interval"], 10)
        self.assertEqual(acks["c1"]["status"], "ok")
        self.assertEqual(acks["c2"]["message"], "speed is 0-100")
        self.assertEqual(acks["c3"]["message"], "sensor missing")
        self.assertEqual(acks["c6"]["message"], 'This device has no command "nothing_like_it"')
        self.assertEqual(len(self.fake.bodies("/c1/ack")), 2)  # answered twice, run once
        catalog = self.fake.bodies("/device-commands/catalog")[0]
        self.assertEqual(catalog["trust"], {"server": "http"})

    def test_logs(self):
        result = self.run_scenario("logs")
        entries = self.fake.bodies("/device-logs")[0]["entries"]
        self.assertEqual([entry["level"] for entry in entries], ["info", "error"])
        self.assertEqual(len(entries[1]["message"].encode()), 1000)
        self.assertEqual(result["left"], 0)

    def test_mqtt(self):
        import threading

        broker = FakeBroker()
        self.addCleanup(broker.close)

        def push_when_connected():
            for _ in range(100):
                if any(topic.endswith("/telemetry") for topic, _ in broker.published):
                    time.sleep(0.5)
                    broker.push(f"nextiot/devices/{DEVICE}/commands", json.dumps({"id": "m1", "name": "ping"}))
                    return
                time.sleep(0.05)

        threading.Thread(target=push_when_connected, daemon=True).start()
        result = self.run_scenario("mqtt", str(broker.port))
        self.assertTrue(result["connected"], result)
        self.assertEqual(broker.login, [DEVICE, DEVICE, SECRET])
        self.assertTrue(result["flushed"])
        self.assertEqual(result["transport"], "mqtt")
        self.assertEqual(self.fake.bodies("/telemetry/ingest/http"), [])
        self.assertEqual(self.acks()["m1"]["status"], "ok")
        self.assertTrue(any(topic.endswith("/commands/ack") for topic, _ in broker.published))

    def test_tls_is_verified_against_the_given_ca(self):
        files = make_test_ca(self.dir.name)
        if files is None:
            self.skipTest("no openssl command to make a test CA")
        tls = FakeNextIoT(tls=server_tls(files))
        self.addCleanup(tls.close)
        good = self.run_scenario("tls", files["ca"], url=tls.url)
        self.assertTrue(good["flushed"], good)
        self.assertEqual(good["status"]["transport"], "https")
        self.assertEqual(tls.bodies("/device-commands/catalog")[0]["trust"], {"server": good["fingerprint"]})
        before = len(tls.bodies("/telemetry/ingest/http"))
        bad = self.run_scenario("tls", files["other"], url=tls.url)
        self.assertFalse(bad["flushed"])
        self.assertIn("Could not reach the server (The certificate is not correctly signed by the trusted CA)", bad["status"]["last_error"])
        self.assertEqual(len(tls.bodies("/telemetry/ingest/http")), before)


def tearDownModule():
    restore_python_library()


if __name__ == "__main__":
    unittest.main()
