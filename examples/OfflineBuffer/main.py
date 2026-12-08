# Timestamps and offline buffer: every reading keeps the time it was
# measured (the clock is set by NTP and NextIoT) and waits in a file on flash
# while NextIoT cannot be reached, across resets.

import nextiot

nextiot.wifi("WIFI_NAME", "WIFI_PASSWORD")
with open("ca.pem") as handle:
    CA = handle.read()

device = nextiot.Device(
    "https://iot.example.org/api/v1",
    "pico-001",
    "DEVICE_SECRET",
    ca=CA,
    outbox_file="nextiot_outbox.json",
    queue_size=100,  # readings kept while offline; the oldest go first
)
device.start()

while True:
    # Measured every 10 s, each with its own time...
    for _ in range(6):
        device.add_at("temperature", 21.5, device.now(), "C")  # your sensor here
        device.sleep(10)
    # ...sent once a minute; nothing leaves the outbox before NextIoT's
    # receipt says it was stored.
    device.send()
    status = device.status()
    print("waiting:", status["queued"], "dropped:", status["dropped"], status["last_error"] or "ok")
