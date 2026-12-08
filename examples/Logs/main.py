# Device logs: lines on the device's Logs tab. An error goes at the next
# poll, the rest every 10 seconds; each line is printed on the REPL too.

import gc
import nextiot

nextiot.wifi("WIFI_NAME", "WIFI_PASSWORD")
with open("ca.pem") as handle:
    CA = handle.read()

device = nextiot.Device("https://iot.example.org/api/v1", "pico-001", "DEVICE_SECRET", ca=CA)
device.start()
device.info("started, %d bytes free" % gc.mem_free())

cycle = 0
while True:
    cycle += 1
    device.info("cycle %d" % cycle)
    if cycle % 5 == 0:
        device.warning("pressure low in cycle %d" % cycle)
    if cycle % 20 == 0:
        device.error("pump stalled in cycle %d" % cycle)
    device.sleep(15)
