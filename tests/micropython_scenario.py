# Runs NextIoT for MicroPython under a real MicroPython (the unix port) for
# test_micropython_library.RealMicroPython:
#
#   micropython micropython_scenario.py <scenario> <server url> <work dir> [broker port | ca file]
#
# Prints one line "RESULT <json>" for the test to check. Written for
# MicroPython: no f-strings with expressions it lacks, no CPython modules.

import json
import sys

HERE = sys.argv[0].rsplit("/", 1)[0] if "/" in sys.argv[0] else "."
# The library: ../micropython in the NextLabs repository, .. in its own one.
sys.path.insert(0, HERE + "/..")
sys.path.insert(0, HERE + "/../micropython")

import nextiot  # noqa: E402

scenario, url, work = sys.argv[1], sys.argv[2], sys.argv[3]
extra = sys.argv[4] if len(sys.argv) > 4 else ""
result = {}


def make(**options):
    defaults = {"heartbeat_interval": 0, "log_to_console": False, "command_poll_interval": 0.1,
                "settings_file": work + "/settings.json"}
    defaults.update(options)
    return nextiot.Device(url, "pi-test", "s3cret", **defaults)


if scenario == "send":
    device = make().start()
    device.set_unit("humidity", "%")
    device.add("temperature", 23.5, "C")
    device.add("humidity", 41)
    device.add("door", "открыта")
    result["flushed"] = device.flush(5)
    result["status"] = device.status()

elif scenario == "outbox_down":
    device = make(outbox_file=work + "/outbox.json").start()
    device.add_at("temperature", 19.5, 1792231445, "C")
    device.add("temperature", 20)
    result["flushed"] = device.flush(0.5)
    result["status"] = device.status()

elif scenario == "outbox_up":
    device = make(outbox_file=work + "/outbox.json").start()
    result["queued_at_start"] = device.status()["queued"]
    result["flushed"] = device.flush(5)
    result["status"] = device.status()

elif scenario == "commands":
    device = make()
    seen = {"speed": [], "relay": [], "config": {}}
    device.bind_output("relay", lambda on: seen["relay"].append(on))

    @device.on_command("set_speed", description="Fan speed")
    def set_speed(command):
        if not 0 <= command.as_number() <= 100:
            return command.fail("speed is 0-100")
        seen["speed"].append(command.as_number())

    @device.on_command("crash")
    def crash(command):
        raise nextiot.CommandFailed("sensor missing")

    device.on_config(lambda key, value: seen["config"].__setitem__(key, value))
    device.start()
    device.sleep(3)
    result["seen"] = seen
    result["interval"] = device.config("interval")
    result["status"] = device.status()

elif scenario == "logs":
    device = make().start()
    device.info("starting")
    device.log("info", "")
    device.error("ա" * 700)
    device.poll()
    result["left"] = len(device._logs)

elif scenario == "mqtt":
    device = make(mqtt_host="127.0.0.1", mqtt_port=int(extra), mqtt_tls=False)
    device.on_command("ping", lambda command: True)
    device.start()
    for _ in range(50):
        device.poll()
        if device.status()["mqtt_connected"]:
            break
        device.sleep(0.1)
    result["connected"] = device.status()["mqtt_connected"]
    device.add("temperature", 22)
    result["flushed"] = device.flush(5)
    result["transport"] = device.status()["transport"]
    device.sleep(3)  # the test pushes a command meanwhile
    result["status"] = device.status()

elif scenario == "tls":
    with open(extra) as handle:
        ca = handle.read()
    device = make(ca=ca).start()
    device.add("temperature", 20)
    result["flushed"] = device.flush(3)
    device.sleep(0.5)
    result["status"] = device.status()
    result["fingerprint"] = nextiot.pem_fingerprint(ca)

print("RESULT " + json.dumps(result))
