# Battery and deep sleep: wake, measure, send, sleep. Readings that could
# not be sent wait in the outbox file until the next wake. On an ESP32 the
# clock keeps running in deep sleep; the board starts main.py again on wake.

import nextiot

online = nextiot.wifi("WIFI_NAME", "WIFI_PASSWORD", timeout=15)

device = nextiot.Device(
    "https://iot.example.org/api/v1",
    "esp32-001",
    "DEVICE_SECRET",
    ca=open("ca.pem").read(),
    outbox_file="nextiot_outbox.json",  # needed: RAM is lost in deep sleep
    heartbeat_interval=0,  # every wake sends a reading; no heartbeat needed
)
device.start()  # reads the outbox; sets the clock by NTP the first time
device.add("battery", 3.92, "V")  # your measurement here
device.send()

if online:
    device.flush(15)  # waits for NextIoT's receipt, at most 15 s
device.deepsleep(15 * 60)  # keeps what was not confirmed, sleeps 15 minutes
