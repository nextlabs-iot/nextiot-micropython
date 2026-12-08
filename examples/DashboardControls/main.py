# Dashboard controls: a switch drives the board's LED, a slider runs a
# command of your own, and the state is reported back.
#
# On the dashboard, add a Switch bound to set_led and a Slider bound to
# set_brightness (0-100).

import machine
import nextiot

nextiot.wifi("WIFI_NAME", "WIFI_PASSWORD")
with open("ca.pem") as handle:
    CA = handle.read()

device = nextiot.Device("https://iot.example.org/api/v1", "pico-001", "DEVICE_SECRET", ca=CA)

# set_led: true, false or "toggle". "LED" is the Pico W's own LED; on an
# ESP32 give the pin number (2 on many boards). The last state comes back
# after a reset (kept in nextiot_settings.json).
device.bind_output("led", machine.Pin("LED", machine.Pin.OUT))

brightness = 0


@device.on_command("set_brightness", description="Brightness, 0-100")
def set_brightness(command):
    global brightness
    value = command.as_number()
    if not 0 <= value <= 100:
        return command.fail("brightness is 0-100")
    brightness = value
    # Your PWM here: machine.PWM(machine.Pin(15)).duty_u16(int(value * 655.35))
    device.add("brightness", brightness, "%")
    device.send()


@device.on_report_state
def report(device):
    device.add("brightness", brightness, "%")


device.start()
while True:
    device.sleep(60)
