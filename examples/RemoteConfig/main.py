# Settings from the console: change the send interval with set_config, no
# new code. On the device's Commands tab send
#
#     set_config  {"interval": 10}
#
# The value is kept in nextiot_settings.json and holds after a reset.

import nextiot

nextiot.wifi("WIFI_NAME", "WIFI_PASSWORD")
with open("ca.pem") as handle:
    CA = handle.read()

device = nextiot.Device("https://iot.example.org/api/v1", "pico-001", "DEVICE_SECRET", ca=CA)


@device.on_config
def changed(key, value):
    device.info("setting %s is now %r" % (key, value))


device.start()
while True:
    device.add("temperature", 21.5, "C")
    device.send()
    interval = device.config("interval", 30)
    if not isinstance(interval, (int, float)) or not 5 <= interval <= 3600:
        interval = 30
    device.sleep(interval)
