# Changelog

The library is pre-1.0: the API can still change between minor versions.

## 0.6.0

- **MIT license, public repositories.** The library is MIT licensed and has a
  public repository under https://github.com/nextlabs-iot; `mip` can
  install it from there (`package.json`).
- **First release of NextIoT for MicroPython**, with the rules of NextIoT
  for Arduino, ESP-IDF and Python 0.6.0: timestamped values in an outbox
  kept in a file on flash that leaves only on NextIoT's receipt, a batch ID
  kept across retries, refused batches dropped, HTTPS (always verified
  against the CA given) or MQTT 3.1.1 built in, dashboard switches on pins
  (`bind_output`) and commands, a command delivered twice run once,
  settings from the console, device logs, the clock from NTP and NextIoT,
  and deep sleep.
- No thread: `device.sleep()` and `device.poll()` do the library's work.
- Only MicroPython's own modules, MicroPython 1.23 or newer; ESP32 and
  Raspberry Pi Pico W.
