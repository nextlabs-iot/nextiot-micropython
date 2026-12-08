# MQTT: data and commands over one MQTT connection; commands arrive at once
# instead of every few seconds. The user name is the device ID, the password
# the device secret.

import nextiot

nextiot.wifi("WIFI_NAME", "WIFI_PASSWORD")
with open("ca.pem") as handle:
    CA = handle.read()

device = nextiot.Device(
    "https://iot.example.org/api/v1",
    "pico-001",
    "DEVICE_SECRET",
    ca=CA,  # the broker is checked against it too (mqtt_ca= for another)
    mqtt_host="iot.example.org",
    mqtt_port=8883,  # TLS; 1883 is not encrypted
    mqtt_http_fallback=True,  # send over HTTPS while the broker is away
)


@device.on_command("blink", description="Blinks the LED")
def blink(command):
    print("blink!")


device.start()
while True:
    device.add("temperature", 21.5, "C")
    device.send()
    status = device.status()
    print("mqtt" if status["mqtt_connected"] else "mqtt down: " + status["last_error"])
    device.sleep(30)
