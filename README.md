# NextIoT for MicroPython

[![CI](https://github.com/nextlabs-iot/nextiot-micropython/actions/workflows/ci.yml/badge.svg)](https://github.com/nextlabs-iot/nextiot-micropython/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/nextlabs-iot/nextiot-micropython?sort=semver)](https://github.com/nextlabs-iot/nextiot-micropython/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A MicroPython package that connects an ESP32 (ESP32, -S3, -C3, -C6) or a
Raspberry Pi Pico W / Pico 2 W to NextIoT. It sends timestamped values,
lets dashboard switches drive pins, runs commands, sends logs, takes
settings from the console and keeps unsent readings in flash through
resets and deep sleep.

It follows the rules and wire protocol of NextIoT for Arduino, ESP-IDF and
Python: nothing leaves the outbox before NextIoT's receipt says it was
stored, a batch is never stored twice, and a command delivered twice runs
once. It uses only MicroPython's own modules (socket, ssl, json, select,
network, machine, ntptime); MQTT is built in. MicroPython 1.23 or newer.

```python
import machine
import nextiot

nextiot.wifi("my-wifi", "my-password")
device = nextiot.Device(
    "https://iot.example.org/api/v1", "pico-001", "DEVICE-SECRET",
    ca=open("ca.pem").read(),
)
device.bind_output("led", machine.Pin("LED", machine.Pin.OUT))   # a dashboard switch
device.start()
while True:
    device.add("temperature", 23.5, "C")
    device.send()
    device.sleep(30)          # does the library's work while it waits
```

## Contents

1. [How it works](#1-how-it-works)
2. [Install](#2-install)
3. [The CA certificate](#3-the-ca-certificate)
4. [Sending data](#4-sending-data)
5. [Time](#5-time)
6. [Offline: the outbox](#6-offline-the-outbox)
7. [MQTT](#7-mqtt)
8. [Commands and dashboard controls](#8-commands-and-dashboard-controls)
9. [Settings from the console](#9-settings-from-the-console)
10. [Logs](#10-logs)
11. [Deep sleep](#11-deep-sleep)
12. [API reference](#12-api-reference)
13. [Troubleshooting](#13-troubleshooting)
14. [Limits](#14-limits)

## 1. How it works

There is no background thread. The library works whenever your program
calls `device.sleep(seconds)` (a sleep that keeps working), `device.poll()`
(one pass) or `device.flush()`. Each pass sends the outbox, fetches
commands (every 5 seconds over HTTPS, at once over MQTT), runs them and
answers, sends a heartbeat every minute, tells NextIoT which commands the
device has and which CA it verifies with, and sends logs. Replace
`time.sleep()` in your loop with `device.sleep()` and that is all.

## 2. Install

With `mip`, from the public repository (`mpremote` is part of
MicroPython's tools):

```bash
mpremote mip install github:nextlabs-iot/nextiot-micropython@0.6.0
```

or on a board that is on Wi-Fi: `import mip; mip.install("github:nextlabs-iot/nextiot-micropython",
version="0.6.0")`.

Or download the zip from **Libraries > NextIoT for MicroPython** in the console
(or from the [releases](https://github.com/nextlabs-iot/nextiot-micropython/releases)) and copy the
`nextiot` folder to the board, with `mpremote` or Thonny:

```bash
mpremote cp -r nextiot :
mpremote cp ca.pem :
mpremote cp examples/SendData/main.py :
mpremote reset
```

To save RAM on small boards, compile the package to `.mpy` first with
`mpy-cross` (also from MicroPython) and copy the `.mpy` files instead.

## 3. The CA certificate

MicroPython has no store of public CAs, so `https://` needs `ca=`: the PEM
of the CA that signed NextIoT's certificate. It is checked, with the host
name, on every connection; without it the library refuses to start rather
than send the secret to whoever answers.

- A NextIoT with a certificate of its own CA: **Settings > Certificates**
  shows the CA to download.
- A NextIoT with a public certificate: the root CA of its issuer, e.g.
  ISRG Root X1 for Let's Encrypt.

The broker is checked against the same CA unless `mqtt_ca=` gives another.
The device tells NextIoT which CA it verifies with (its SHA-256), so the
Certificates page shows each device's CA. `http://` works on a trusted
network only (a lab): the secret then travels unencrypted.

## 4. Sending data

```python
device.add("temperature", 23.5, "C")   # a number, with its unit (optional)
device.add("door", "open")             # a string
device.add("alarm", False)             # a bool
device.send()                          # one reading of all three
device.add_at("temperature", 19.5, device.now() - 600, "C")   # measured 10 minutes ago
```

`send()` puts the reading in the outbox; the next `poll()` sends it.
`flush(timeout)` works until NextIoT confirmed everything (True) or the
time is up (False: it stays in the outbox). `set_unit(key, unit)` sets the
unit of every reading of a key; a different unit of the same quantity is
converted by NextIoT.

## 5. Time

Readings are stamped in UTC (`2026-12-08T10:05:00Z`). At `start()` the
clock is set by NTP (`ntp_server`, pool.ntp.org) when it is not set yet,
and every answer from NextIoT corrects it when it is off by 2 seconds or
more. `device.now()` gives seconds since 1970 whatever epoch the board
counts from. Before the clock is set a reading carries no time and NextIoT
stamps it when it arrives.

## 6. Offline: the outbox

A batch (up to 20 readings, 10 over MQTT) keeps its ID across retries, so a
batch whose answer was lost is not stored twice. It leaves the outbox when
NextIoT's receipt says **accepted**, or **refused** (bad data, kept under
**Telemetry > Problems**: dropped and counted in `status()["dropped"]`).
Anything else keeps it; it is sent again at the next `send()` or after 30
seconds.

With `outbox_file` the outbox lives in that file on flash (written beside
and renamed over, so a reset leaves the old or the new file); without it,
in RAM. `queue_size` (50) readings are kept; then the oldest unsent reading
is dropped. An outbox saved by another device ID is not sent.

## 7. MQTT

```python
device = nextiot.Device(server, device_id, secret, ca=CA, mqtt_host="iot.example.org")
```

Data and commands then use one MQTT connection (user name: the device ID,
password: the secret); commands arrive at once. Port 8883 is TLS, 1883 is
not encrypted (`mqtt_tls` decides on other ports). While the broker cannot
be reached the outbox waits, unless `mqtt_http_fallback=True`. Command
answers always go over HTTPS too: a QoS 0 message cannot prove NextIoT
saved them.

## 8. Commands and dashboard controls

```python
device.bind_output("led", machine.Pin("LED", machine.Pin.OUT))   # or a pin number, or a function
device.bind_output("relay", 15, active_low=True)

@device.on_command("set_speed", description="Fan speed, 0-100")
def set_speed(command):
    if not 0 <= command.as_number() <= 100:
        return command.fail("speed is 0-100")   # answered "error" with the reason
    fan.duty(command.as_number())              # anything else: "ok"
```

A switch sends `set_<key>` with `true`, `false` or `"toggle"`; the pin
follows, the state is reported back and, with `restore` (on), set again
after a reset. A handler worked unless it returns `False` or raises
(`raise nextiot.CommandFailed("why")`). `command.value` is the value as JSON
gave it; `as_bool()`, `as_number()` and `as_string()` read it the usual
ways. A command past its `expires_at` is not run; one delivered twice gets
its first answer again; an unknown one is answered `This device has no
command "name"`.

Built in: `report_state` (outputs and what `on_report_state` adds),
`set_config` and, with `allow_remote_restart=True`, `restart`
(`machine.reset()` after the answer is sent).

## 9. Settings from the console

`set_config` with `{"interval": 10}` saves the values in `settings_file`
(`nextiot_settings.json`, also where the outputs' state is kept);
`device.config("interval", 30)` reads one; `@device.on_config` is called
with each key and value.

## 10. Logs

`device.info()`, `.warning()`, `.error()`, `.debug()` and `log(level, text)`
send a line to the **Logs** tab: every 10 seconds, an error at the next
poll. The last 20 lines wait while NextIoT cannot be reached; a line is cut
at 1000 bytes (between characters); with `log_to_console` it is printed on
the REPL too.

## 11. Deep sleep

`device.deepsleep(seconds)` sends what it can, keeps the rest in
`outbox_file` and calls `machine.deepsleep`. The board starts `main.py`
again on wake, `start()` reads the outbox back, and the readings go out
with the next ones. See [examples/DeepSleep](examples/DeepSleep/main.py).

## 12. API reference

```python
nextiot.wifi(ssid, password, timeout=20) -> bool
nextiot.Device(server, device_id, device_secret, ca=None, outbox_file=None,
               settings_file="nextiot_settings.json", heartbeat_interval=60,
               queue_size=50, command_poll_interval=5, allow_remote_restart=False,
               log_to_console=True, ntp_server="pool.ntp.org", mqtt_host=None,
               mqtt_port=8883, mqtt_tls=None, mqtt_ca=None,
               mqtt_topic_prefix="nextiot/devices", mqtt_http_fallback=False)
```

| Method | |
|---|---|
| `start()` | outbox and settings from flash, clock, outputs, MQTT |
| `poll()`, `sleep(seconds)` | one pass of the library's work; a sleep that keeps working |
| `add(key, value, unit=None)`, `add_at(key, value, measured_at, unit=None)`, `set_unit(key, unit)` | readings |
| `send()`, `flush(timeout=30)`, `heartbeat()`, `discard_queued()` | the outbox |
| `deepsleep(seconds)` | keep the outbox and sleep |
| `status()` | `queued`, `dropped`, `last_status`, `last_error`, `transport`, `mqtt_connected`, `clock_set` |
| `now()` | seconds since 1970, UTC |
| `log(level, text)`, `debug/info/warning/error(text)` | the Logs tab |
| `on_command(name, handler=None, description="")` | a command (also a decorator) |
| `bind_output(key, output, active_low=False, restore=True)`, `set_output(key, on)`, `output_state(key)` | switches |
| `on_report_state(reporter)`, `report_state()` | what is reported with the outputs |
| `on_config(handler)`, `config(key, default=None)` | settings from the console |

## 13. Troubleshooting

| `status()["last_error"]` | |
|---|---|
| `NextIoT refused the device ID or secret` | a wrong or revoked secret |
| `Could not reach the server (...)` | no Wi-Fi, a wrong server, or a certificate the CA did not sign |
| `Could not set the clock from pool.ntp.org` | no NTP; the clock is set by NextIoT's answers instead (over http://, or once TLS works) |
| `NextIoT refused batch ... (see Telemetry > Problems)` | the readings broke a rule of the device's data model |
| `The broker refused the device ID or secret (code 5)` | MQTT login; the same secret as HTTPS |
| `MemoryError` on import | compile the package with `mpy-cross` |

## 14. Limits

- A TLS connection needs about 40 KB of RAM: an ESP32 or a Pico W has it,
  an ESP8266 does not.
- Over MQTT one message holds at most 4 KB (10 readings).
- No updates over the air: copy new files with `mpremote`.
