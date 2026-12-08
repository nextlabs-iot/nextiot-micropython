# Send data: Wi-Fi and two values every 30 seconds, the smallest NextIoT
# program. Copy the library and this file to the board:
#
#   mpremote cp -r nextiot :
#   mpremote cp ca.pem :            # the CA that signed NextIoT's certificate
#   mpremote cp main.py :
#
# Devices > the device > Credentials gives the device ID and secret.

import nextiot

WIFI_NAME = "WIFI_NAME"
WIFI_PASSWORD = "WIFI_PASSWORD"

if not nextiot.wifi(WIFI_NAME, WIFI_PASSWORD):
    print("No Wi-Fi; the readings wait in the outbox")

with open("ca.pem") as handle:
    CA = handle.read()

device = nextiot.Device(
    "https://iot.example.org/api/v1",
    "pico-001",
    "DEVICE_SECRET",
    ca=CA,
)
device.start()

reading = 0
while True:
    reading += 1
    # Your sensor here.
    device.add("temperature", 20 + (reading % 50) / 10, "C")
    device.add("counter", reading)
    device.send()
    print(device.status())
    device.sleep(30)  # sends, fetches commands and heartbeats while it waits
