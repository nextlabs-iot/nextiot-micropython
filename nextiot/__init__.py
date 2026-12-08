# NextIoT for MicroPython: an ESP32 or a Raspberry Pi Pico W as a NextIoT
# device, with the rules of NextIoT for Arduino, ESP-IDF and Python.
#
#   import nextiot
#   nextiot.wifi("WIFI_NAME", "WIFI_PASSWORD")
#   device = nextiot.Device("https://iot.example.org/api/v1", "pico-001", "SECRET", ca=CA_PEM)
#   device.start()
#   while True:
#       device.add("temperature", 23.5, "C")
#       device.send()
#       device.sleep(30)        # does the library's work while it waits
#
# No thread: the library works whenever the program calls device.sleep(),
# device.poll() or device.flush(). Only MicroPython's own modules are used
# (socket, ssl, json, select, network, machine, ntptime).

import json
import socket
import time

try:
    import ssl
except ImportError:  # a build without TLS: http:// only
    ssl = None

try:
    import machine
except ImportError:  # not on a board (the tests run on CPython)
    machine = None

__version__ = "0.6.0"

LEVELS = ("debug", "info", "warn", "error")
SAMPLES_PER_REQUEST = 20
QUEUE_RETRY_MS = 30000
LOG_FLUSH_MS = 10000
LOG_LINES = 20
ACK_RETRY_MS = 5000
CATALOG_RETRY_MS = 60000
REMEMBERED = 8
HTTP_TIMEOUT_S = 15
MOST_RESPONSE_BYTES = 16 * 1024
CLOCK_SET_AFTER = 1600000000  # 2020-09-13: before this the clock is not set
# MicroPython counts from 2000 on most boards.
EPOCH = 946684800 if time.gmtime(0)[0] == 2000 else 0
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _ticks():
    return time.ticks_ms() if hasattr(time, "ticks_ms") else int(time.monotonic() * 1000)


def _since(start):
    now = _ticks()
    return time.ticks_diff(now, start) if hasattr(time, "ticks_diff") else now - start


def why(exc):
    """An exception as one line (mbedTLS's messages carry newlines)."""
    return " ".join(str(exc).split()) or type(exc).__name__


def _random31():
    try:
        import os
        data = os.urandom(4)
        return ((data[0] << 24) | (data[1] << 16) | (data[2] << 8) | data[3]) & 0x7FFFFFFF
    except (ImportError, AttributeError, NotImplementedError):
        import random
        return random.getrandbits(31)


# ---------------------------------------------------------------------------
# The rules every NextIoT library follows
# ---------------------------------------------------------------------------


def refused_for_good(status):
    """A 4xx that will never be taken; 401, 408 and 429 may pass later."""
    return 400 <= status < 500 and status not in (401, 408, 429)


def log_length(text):
    """At most 1000 bytes, cut between characters (what NextIoT keeps)."""
    data = text.encode("utf-8")
    if len(data) <= 1000:
        return text
    end = 1000
    while end and (data[end] & 0xC0) == 0x80:
        end -= 1
    return data[:end].decode("utf-8")


def read_receipt(body, batch_id):
    """"delivered", "refused" or None (not a receipt for this batch)."""
    if not body or not batch_id:
        return None
    try:
        doc = json.loads(body)
    except (ValueError, TypeError):
        return None
    if not isinstance(doc, dict) or doc.get("external_batch_id") != batch_id:
        return None
    status = doc.get("ingestion_status")
    if not isinstance(status, str) or not status:
        return None
    return "delivered" if status in ("accepted", "accepted_with_warnings") else "refused"


def normalize_pem(pem):
    # Joined by newlines with none at the end: the text NextIoT hashes.
    lines = []
    for line in pem.replace("\r", "\n").split("\n"):
        line = line.strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def pem_fingerprint(pem):
    import hashlib
    import binascii
    return binascii.hexlify(hashlib.sha256(normalize_pem(pem).encode()).digest()).decode()


def pem_to_der(pem):
    import binascii
    body = ""
    inside = False
    for line in normalize_pem(pem).split("\n"):
        if line.startswith("-----BEGIN"):
            inside = True
        elif line.startswith("-----END"):
            break
        elif inside:
            body += line
    if not body:
        raise ValueError("ca is not a PEM certificate")
    return binascii.a2b_base64(body)


def unix_from_http_date(value):
    """"Sat, 17 Oct 2026 10:04:05 GMT" -> seconds since 1970; 0 if unreadable."""
    try:
        parts = value.split()
        day, month, year = int(parts[1]), MONTHS.index(parts[2]) + 1, int(parts[3])
        hour, minute, second = [int(x) for x in parts[4].split(":")]
    except (ValueError, IndexError, AttributeError):
        return 0
    if year < 2020:
        return 0
    year -= month <= 2
    era = year // 400
    yoe = year - era * 400
    doy = (153 * (month + (-3 if month > 2 else 9)) + 2) // 5 + day - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return (era * 146097 + doe - 719468) * 86400 + hour * 3600 + minute * 60 + second


def timestamp(unix):
    """RFC 3339 in UTC; "" while the clock is not set."""
    if unix < CLOCK_SET_AFTER:
        return ""
    return "%04d-%02d-%02dT%02d:%02d:%02dZ" % time.gmtime(int(unix) - EPOCH)[:6]


def value_text(value):
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value)


def as_bool(value):
    if value is True or value is False:
        return value
    if value is None:
        return False
    text = value_text(value).strip()
    try:
        return float(text) != 0
    except ValueError:
        return text.lower() in ("on", "true", "yes")


def as_number(value):
    if value is True or value is False:
        return 1.0 if value else 0.0
    try:
        return float(value_text(value).strip())
    except ValueError:
        return 0.0


def check_value(value):
    if isinstance(value, (bool, str)):
        return value
    if isinstance(value, (int, float)):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("a reading cannot be NaN or infinite")
        return value
    raise TypeError("a reading is a number, a bool or a string")


# ---------------------------------------------------------------------------
# Wi-Fi
# ---------------------------------------------------------------------------


def wifi(ssid, password, timeout=20):
    """Joins a Wi-Fi network; True once there is an address."""
    import network
    station = network.WLAN(network.STA_IF)
    station.active(True)
    if not station.isconnected():
        station.connect(ssid, password)
        start = _ticks()
        while not station.isconnected() and _since(start) < timeout * 1000:
            time.sleep_ms(200)
    return station.isconnected()


# ---------------------------------------------------------------------------
# A command
# ---------------------------------------------------------------------------


class CommandFailed(Exception):
    """Raise in a command handler to answer "error" with this message."""


class Command:
    def __init__(self, id, name, value):
        self.id = id
        self.name = name
        self.value = value
        self.failure = ""

    def as_bool(self):
        return as_bool(self.value)

    def as_number(self):
        return as_number(self.value)

    def as_string(self):
        return value_text(self.value)

    def fail(self, reason):
        self.failure = reason
        return False


# ---------------------------------------------------------------------------
# The device
# ---------------------------------------------------------------------------


class Device:
    def __init__(self, server, device_id, device_secret, ca=None, outbox_file=None,
                 settings_file="nextiot_settings.json", heartbeat_interval=60, queue_size=50,
                 command_poll_interval=5, allow_remote_restart=False, log_to_console=True,
                 ntp_server="pool.ntp.org", mqtt_host=None, mqtt_port=8883, mqtt_tls=None,
                 mqtt_ca=None, mqtt_topic_prefix="nextiot/devices", mqtt_http_fallback=False):
        """
        server       "https://iot.example.org/api/v1"
        ca           the PEM of the CA that signed NextIoT's certificate
                     (needed for https: MicroPython has no CA store)
        outbox_file  a file on flash keeping the outbox across resets and
                     deep sleep; None: in RAM only
        settings_file  outputs' state and set_config values; None: RAM
        ntp_server   asked once at start while the clock is not set; None: never
        mqtt_host    a broker host turns MQTT on for data and commands
        mqtt_port    8883 (TLS); 1883 is not encrypted
        """
        if not server or not device_id or not device_secret:
            raise ValueError("server, device_id and device_secret are all needed")
        self.https = server.startswith("https://")
        if not self.https and not server.startswith("http://"):
            raise ValueError("server starts with https:// (or http:// on a trusted network)")
        if self.https and not ca:
            raise ValueError("https needs ca=: the PEM of the CA that signed NextIoT's certificate "
                             "(MicroPython has no CA store to verify it with)")
        self.server = server.rstrip("/")
        rest = self.server.split("://", 1)[1]
        hostport, _, prefix = rest.partition("/")
        self.host, _, port = hostport.partition(":")
        self.port = int(port) if port else (443 if self.https else 80)
        self.prefix = "/" + prefix if prefix else ""
        self.device_id = device_id
        self._secret = device_secret
        self.ca = ca
        self.outbox_file = outbox_file
        self.settings_file = settings_file
        self.heartbeat_interval = heartbeat_interval
        self.queue_size = max(1, queue_size)
        self.command_poll_interval = command_poll_interval or 5
        self.allow_remote_restart = allow_remote_restart
        self.log_to_console = log_to_console
        self.ntp_server = ntp_server
        self.mqtt_host = mqtt_host
        self.mqtt_port = mqtt_port or 8883
        self.mqtt_tls = (self.mqtt_port != 1883) if mqtt_tls is None else mqtt_tls
        self.mqtt_ca = mqtt_ca or ca
        if mqtt_host and self.mqtt_tls and not self.mqtt_ca:
            raise ValueError("MQTT over TLS needs mqtt_ca= (or ca=)")
        self.mqtt_prefix = mqtt_topic_prefix.strip("/")
        self.mqtt_http_fallback = mqtt_http_fallback

        self._started = False
        self._clock_offset = 0
        self._current = {}
        self._current_units = {}
        self._current_at = 0
        self._units = {}
        self._queue = []  # JSON text of each reading
        self._pending_payload = ""
        self._pending_batch = ""
        self._pending_count = 0
        self._pending_sent_at = 0
        self._batch_sequence = 0
        self.dropped = 0
        self._queue_error = ""
        self.last_error = ""
        self.last_status = 0
        self.transport = ""
        self._flush_wanted = False
        self._retry_queue = False
        self._last_queue_retry = 0
        self._last_heartbeat = None
        self._logs = []
        self._last_log_flush = None
        self._handlers = {}
        self._outputs = {}  # key -> [drive, restore, state]
        self._config_handler = None
        self._state_reporter = None
        self._seen = []
        self._pending_acks = []
        self._last_poll = None
        self._last_ack_retry = None
        self._catalog_sent = False
        self._last_catalog_attempt = None
        self._states_reported = False
        self._settings = None
        self._mqtt = None
        self._ssl_context = None

    # -- life ----------------------------------------------------------------

    def start(self):
        """Reads the outbox and settings from flash, sets the clock, drives
        the outputs to their saved state and connects MQTT."""
        if self._started:
            raise RuntimeError("already started")
        self._restore_queue()
        saved = self._stored().get("outputs", {})
        for key, output in self._outputs.items():
            output[2] = bool(output[1] and saved.get(key))
            output[0](output[2])
        self._started = True
        self._set_clock_by_ntp()
        if self.mqtt_host:
            from nextiot.mqtt import Mqtt
            self._mqtt = Mqtt(self)
        return self

    def poll(self):
        """Does what is due: sends, fetches commands, heartbeats, sends logs.
        Call it often (device.sleep() does)."""
        if not self._started:
            return
        if self._mqtt is not None:
            self._mqtt.service()
        self._control_online()
        if self.heartbeat_interval and (self._last_heartbeat is None or
                                        _since(self._last_heartbeat) >= self.heartbeat_interval * 1000):
            self._last_heartbeat = _ticks()
            self.heartbeat()
        wanted, self._flush_wanted = self._flush_wanted, False
        if wanted or (self._retry_queue and _since(self._last_queue_retry) >= QUEUE_RETRY_MS):
            self._last_queue_retry = _ticks()
            self._flush_queue()
        self._flush_logs(False)

    def sleep(self, seconds):
        """Waits `seconds` while doing the library's work."""
        start = _ticks()
        while True:
            self.poll()
            left = seconds * 1000 - _since(start)
            if left <= 0:
                return
            time.sleep(min(left, 100) / 1000)

    def deepsleep(self, seconds):
        """Sends what it can, keeps the rest in outbox_file, sleeps. The board
        starts again from main.py; the outbox waits for it."""
        self.flush(10)
        self._flush_logs(True)
        self._stamp_current()
        if self._queued() and not self.outbox_file:
            raise RuntimeError("unsent readings in a RAM outbox: give outbox_file")
        self._save_queue()
        if self._mqtt is not None:
            self._mqtt.close()
        machine.deepsleep(int(seconds * 1000))

    # -- data ----------------------------------------------------------------

    def add(self, key, value, unit=None):
        """A value (number, bool or string) for the next reading; send()
        puts it in the outbox."""
        if not key:
            raise ValueError("a reading needs a key")
        value = check_value(value)
        if not self._current:
            self._current_at = self.now()
        self._current[key] = value
        if unit:
            self._current_units[key] = unit

    def add_at(self, key, value, measured_at, unit=None):
        """A value measured at `measured_at` (seconds since 1970, UTC);
        goes into the outbox at once."""
        if not key:
            raise ValueError("a reading needs a key")
        value = check_value(value)
        self._queue.append(self._sample(timestamp(measured_at), {key: value}, {key: unit or self._units.get(key, "")}))
        self._trim_queue()
        self._save_queue()

    def set_unit(self, key, unit):
        if unit:
            self._units[key] = unit
        else:
            self._units.pop(key, None)

    def send(self):
        """Puts what was added into the outbox; False when there is nothing."""
        self._stamp_current()
        if not self._queued():
            return False
        self._flush_wanted = True
        return True

    def flush(self, timeout=30):
        """Works until NextIoT confirmed everything (True) or the time is up."""
        self.send()
        start = _ticks()
        while self._queued():
            if _since(start) >= timeout * 1000:
                return False
            self._flush_wanted = True
            self.poll()
            if self._queued():
                time.sleep(0.05)
        return True

    def heartbeat(self):
        self.add("heartbeat", True)
        self.send()

    def discard_queued(self):
        self.dropped += self._queued()
        self._current = {}
        self._current_units = {}
        self._queue = []
        self._clear_pending()
        self._retry_queue = False
        self._save_queue()

    def status(self):
        return {
            "queued": self._queued(),
            "dropped": self.dropped,
            "last_status": self.last_status,
            "last_error": self.last_error,
            "transport": self.transport,
            "mqtt_connected": bool(self._mqtt and self._mqtt.connected),
            "clock_set": self.now() >= CLOCK_SET_AFTER,
        }

    def now(self):
        """Seconds since 1970 (UTC), corrected by NextIoT's clock."""
        return time.time() + EPOCH + self._clock_offset

    # -- logs ----------------------------------------------------------------

    def log(self, level, message):
        """A line on the device's Logs tab: "debug", "info", "warn" or "error"."""
        if level not in LEVELS:
            level = "warn" if level == "warning" else "info"
        message = str(message)
        if self.log_to_console:
            print("[nextiot] %s: %s" % (level, message))
        if not message:
            return  # NextIoT refuses an empty line
        self._logs.append((level, self.now(), log_length(message)))
        while len(self._logs) > LOG_LINES:
            self._logs.pop(0)
        if level == "error":
            self._last_log_flush = None  # sent at the next poll

    def debug(self, message):
        self.log("debug", message)

    def info(self, message):
        self.log("info", message)

    def warning(self, message):
        self.log("warn", message)

    def error(self, message):
        self.log("error", message)

    # -- commands --------------------------------------------------------------

    def on_command(self, name, handler=None, description=""):
        """handler(command) runs for the command `name`; it worked unless it
        returns False (command.fail("why")) or raises. Also a decorator."""
        if not name:
            raise ValueError("a command needs a name")

        def register(function):
            self._handlers[name] = (function, description)
            self._catalog_sent = False
            return function

        return register(handler) if handler is not None else register

    def bind_output(self, key, output, active_low=False, restore=True):
        """An on/off output a dashboard switch drives with set_<key> (true,
        false, "toggle"); the state is reported back as `key`. `output` is a
        pin number, a machine.Pin or a function taking True/False."""
        if not key:
            raise ValueError("an output needs a key")
        if callable(output) and not hasattr(output, "value"):
            drive = output
        else:
            pin = machine.Pin(output, machine.Pin.OUT) if isinstance(output, int) else output

            def drive(on):
                pin.value(1 if on != active_low else 0)
        self._outputs[key] = [drive, restore, False]
        self._catalog_sent = False

    def output_state(self, key):
        output = self._outputs.get(key)
        return bool(output and output[2])

    def set_output(self, key, on):
        self._set_output(key, on)

    def on_config(self, handler):
        """handler(key, value) for every value set_config saves."""
        self._config_handler = handler
        return handler

    def config(self, key, default=None):
        return self._stored().get("config", {}).get(key, default)

    def on_report_state(self, reporter):
        self._state_reporter = reporter
        return reporter

    def report_state(self):
        for key, output in self._outputs.items():
            self.add(key, output[2])
        if self._state_reporter is not None:
            self._state_reporter(self)
        self.send()

    # ------------------------------------------------------------------
    # Inside
    # ------------------------------------------------------------------

    def _set_clock_by_ntp(self):
        if self.now() >= CLOCK_SET_AFTER or not self.ntp_server or machine is None:
            return
        try:
            import ntptime
            ntptime.host = self.ntp_server
            ntptime.settime()
        except Exception as exc:  # no NTP: NextIoT's Date header sets it later
            self.last_error = "Could not set the clock from %s (%s)" % (self.ntp_server, why(exc))

    def _take_server_time(self, date):
        server = unix_from_http_date(date)
        if not server or abs(self.now() - server) < 2:
            return
        if machine is not None and hasattr(machine, "RTC"):
            try:
                t = time.gmtime(server - EPOCH)
                machine.RTC().datetime((t[0], t[1], t[2], t[6], t[3], t[4], t[5], 0))
                self._clock_offset = 0
                if abs(self.now() - server) < 2:
                    return
            except Exception:
                pass
        self._clock_offset = server - time.time() - EPOCH

    def _context(self, pem):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.verify_mode = ssl.CERT_REQUIRED
        if hasattr(context, "check_hostname"):
            context.check_hostname = True
        context.load_verify_locations(cadata=pem_to_der(pem))
        return context

    def _connect(self, host, port, tls_pem, timeout=HTTP_TIMEOUT_S):
        address = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)[0]
        sock = socket.socket(address[0], socket.SOCK_STREAM, address[2])
        sock.settimeout(timeout)
        try:
            sock.connect(address[-1])
            if tls_pem:
                if ssl is None:
                    raise OSError("this MicroPython has no ssl module")
                sock = self._context(tls_pem).wrap_socket(sock, server_hostname=host)
        except Exception:
            sock.close()
            raise
        return sock

    def _http(self, path, body=None):
        """(status, body bytes): -1 when the server could not be reached."""
        method = "GET" if body is None else "POST"
        data = b"" if body is None else body.encode("utf-8")
        head = ("%s %s%s HTTP/1.0\r\nHost: %s\r\nConnection: close\r\nUser-Agent: nextiot-micropython/%s\r\n"
                "X-NextIoT-Device-Id: %s\r\nX-NextIoT-Device-Secret: %s\r\n"
                % (method, self.prefix, path, self.host, __version__, self.device_id, self._secret))
        if body is not None:
            head += "Content-Type: application/json\r\nContent-Length: %d\r\n" % len(data)
        sock = None
        try:
            sock = self._connect(self.host, self.port, self.ca if self.https else None)
            _write(sock, head.encode() + b"\r\n" + data)
            answer = b""
            while len(answer) <= MOST_RESPONSE_BYTES + 4096:
                chunk = _read(sock, 1024)
                if not chunk:
                    break
                answer += chunk
        except Exception as exc:
            self.last_error = "Could not reach the server (%s)" % why(exc)
            return -1, b""
        finally:
            if sock is not None:
                sock.close()
        header, _, content = answer.partition(b"\r\n\r\n")
        lines = header.decode("utf-8", "replace").split("\r\n")
        try:
            status = int(lines[0].split()[1])
        except (IndexError, ValueError):
            self.last_error = "The server's answer is not HTTP"
            return -1, b""
        for line in lines[1:]:
            name, _, value = line.partition(":")
            if name.strip().lower() == "date":
                self._take_server_time(value.strip())
        return status, content

    def _post(self, path, body=None):
        status, content = self._http(path, body)
        self.last_status = status
        if 200 <= status < 300:
            if not self._queue_error:
                self.last_error = ""
        elif status == 401:
            self.last_error = "NextIoT refused the device ID or secret"
        elif status == 429:
            self.last_error = "Sending too often: NextIoT asked to slow down"
        elif status > 0:
            self.last_error = "NextIoT answered %d" % status
        return status, content

    # -- the outbox ----------------------------------------------------------

    @staticmethod
    def _sample(stamp, metrics, units):
        sample = {}
        if stamp:
            sample["measured_at"] = stamp
        sample["metrics"] = metrics
        kept = {}
        for key in units:
            if units[key]:
                kept[key] = units[key]
        if kept:
            sample["units"] = kept
        return json.dumps(sample)

    def _queued(self):
        return len(self._queue) + self._pending_count + (1 if self._current else 0)

    def _stamp_current(self):
        if not self._current:
            return
        units = {}
        for key in self._current:
            units[key] = self._current_units.get(key) or self._units.get(key, "")
        self._queue.append(self._sample(timestamp(self._current_at or self.now()), self._current, units))
        self._current = {}
        self._current_units = {}
        self._current_at = 0
        self._trim_queue()
        self._save_queue()

    def _trim_queue(self):
        while self._queue and len(self._queue) + self._pending_count > self.queue_size:
            self._queue.pop(0)  # never a batch waiting for its receipt
            self.dropped += 1
            self._queue_error = "Outbox full: oldest unsent reading dropped"
            self.last_error = self._queue_error

    def _save_queue(self):
        if not self.outbox_file or not self._started:
            return True
        doc = {"device": self.device_id, "queue": self._queue, "pending": self._pending_payload,
               "count": self._pending_count, "batch": self._pending_batch, "dropped": self.dropped}
        if _write_file(self.outbox_file, json.dumps(doc)):
            if self._queue_error == "Could not save the outbox to flash":
                self._queue_error = ""
            return True
        self._queue_error = self.last_error = "Could not save the outbox to flash"
        return False

    def _restore_queue(self):
        if not self.outbox_file:
            return
        text = _read_file(self.outbox_file)
        if text is None:
            return
        try:
            doc = json.loads(text)
        except ValueError:
            doc = None
        if not isinstance(doc, dict):
            self._queue_error = "Stored outbox is unreadable"
            return
        if doc.get("device") != self.device_id:
            self._queue_error = "Outbox belongs to another device identity"
            return
        self._queue = [entry for entry in doc.get("queue") or [] if isinstance(entry, str)] + self._queue
        pending, batch, count = doc.get("pending"), doc.get("batch"), doc.get("count")
        if isinstance(count, int) and count >= 1 and isinstance(pending, str) and isinstance(batch, str):
            try:
                payload = json.loads(pending)
            except ValueError:
                payload = None
            if isinstance(payload, dict) and payload.get("batch_id") == batch and \
                    isinstance(payload.get("samples"), list) and len(payload["samples"]) == count:
                self._pending_payload, self._pending_batch, self._pending_count = pending, batch, count
            else:
                self._queue_error = "Stored pending batch is unreadable"
        if isinstance(doc.get("dropped"), int):
            self.dropped = doc["dropped"]
        self._retry_queue = self._flush_wanted = self._queued() > 0
        self._trim_queue()

    def _clear_pending(self):
        self._pending_payload = ""
        self._pending_batch = ""
        self._pending_count = 0
        self._pending_sent_at = 0

    def _accept_pending(self, transport):
        self.transport = transport
        self._clear_pending()
        self._retry_queue = bool(self._queue)
        self._queue_error = ""
        self.last_error = ""
        self._save_queue()

    def _refuse_pending(self):
        # Kept under Telemetry > Problems; sent again it would hold back the rest.
        self.dropped += self._pending_count
        self._queue_error = self.last_error = (
            "NextIoT refused batch %s (see Telemetry > Problems); its readings are dropped" % self._pending_batch)
        self._clear_pending()
        self._retry_queue = bool(self._queue)
        self._save_queue()

    def _receipt(self, body, transport):
        verdict = read_receipt(body, self._pending_batch)
        if verdict == "delivered":
            self._accept_pending(transport)
        elif verdict == "refused":
            self._refuse_pending()
        return verdict

    def _flush_queue(self):
        self._stamp_current()
        over_mqtt = bool(self._mqtt and self._mqtt.connected)
        room = self._mqtt.room() if over_mqtt else 0
        if over_mqtt and self._pending_count and len(self._pending_payload.encode()) > room and self.mqtt_http_fallback:
            over_mqtt = False
        if self._mqtt is not None and not over_mqtt and not self.mqtt_http_fallback:
            self.last_error = self._mqtt.error or "MQTT disconnected; the outbox waits for it"
            self._retry_queue = True
            return False
        per_message = 10 if over_mqtt else SAMPLES_PER_REQUEST
        while self._pending_count or self._queue:
            if not self._pending_count:
                self._batch_sequence += 1
                # Kept across retries, so a lost answer cannot store it twice.
                self._pending_batch = "%s-%x-%x-%d" % (self.device_id, _ticks() & 0xFFFFFFFF, _random31(),
                                                       self._batch_sequence)
                head = '{"batch_id": %s, "samples": [' % json.dumps(self._pending_batch)
                size, count = len(head.encode()) + 2, 0
                for text in self._queue[:per_message]:
                    grow = len(text.encode()) + (2 if count else 0)
                    if over_mqtt and size + grow > room:
                        break
                    size += grow
                    count += 1
                if not count:
                    self._queue.pop(0)
                    self.dropped += 1
                    self._pending_batch = ""
                    self._queue_error = self.last_error = "A reading is larger than an MQTT message; dropped"
                    self._save_queue()
                    return False
                self._pending_payload = head + ", ".join(self._queue[:count]) + "]}"
                self._pending_count = count
                self._queue = self._queue[count:]
                if not self._save_queue():
                    return False
            if over_mqtt:
                if self._pending_sent_at and _since(self._pending_sent_at) < QUEUE_RETRY_MS:
                    self.last_error = self._queue_error or "Waiting for NextIoT's MQTT receipt"
                    return False
                batch = self._pending_batch
                if self._mqtt.publish("telemetry", self._pending_payload):
                    self._pending_sent_at = _ticks() or 1
                    if self._mqtt.wait_receipt(batch, 1500):
                        continue
                    self.last_error = self._queue_error or "Waiting for NextIoT's MQTT receipt"
                self._retry_queue = True
                self._last_queue_retry = _ticks()
                return False
            batch = self._pending_batch
            status, body = self._post("/telemetry/ingest/http", self._pending_payload)
            if self._pending_batch != batch:
                continue
            verdict = self._receipt(body, "https" if self.https else "http") if 200 <= status < 300 else None
            if verdict is None:
                self._queue_error = self.last_error = (
                    "NextIoT did not confirm the batch; it is kept" if 200 <= status < 300 else self.last_error)
                self._retry_queue = True
                self._last_queue_retry = _ticks()
                return False
        self._retry_queue = False
        if not self._queue_error:
            self.last_error = ""
        return True

    # -- logs ----------------------------------------------------------------

    def _flush_logs(self, force):
        if not self._logs:
            return
        urgent = self._logs[-1][0] == "error"
        if not force and not urgent and self._last_log_flush is not None and \
                _since(self._last_log_flush) < LOG_FLUSH_MS:
            return
        entries = []
        for level, at, message in self._logs:
            entry = {"level": level, "message": message}
            stamp = timestamp(at)
            if stamp:
                entry["at"] = stamp
            entries.append(entry)
        sent = len(self._logs)
        self._last_log_flush = _ticks()
        status, _ = self._post("/device-logs", json.dumps({"entries": entries}))
        if 200 <= status < 300 or refused_for_good(status):
            # Only what was sent; a batch refused for good goes too.
            self._logs = self._logs[sent:]

    # -- commands --------------------------------------------------------------

    def _control_online(self):
        polling = self._mqtt is None or (self.mqtt_http_fallback and not self._mqtt.connected)
        if polling and (self._last_poll is None or _since(self._last_poll) >= self.command_poll_interval * 1000):
            self._last_poll = _ticks()
            status, body = self._post("/device-commands")
            if status == 200:
                try:
                    commands = json.loads(body).get("commands") or []
                except (ValueError, AttributeError):
                    commands = []
                for command in commands:
                    self._run_command(command)
        self._retry_acks()
        if not self._catalog_sent and (self._last_catalog_attempt is None or
                                       _since(self._last_catalog_attempt) >= CATALOG_RETRY_MS):
            self._last_catalog_attempt = _ticks()
            status, _ = self._post("/device-commands/catalog", json.dumps(self._catalog()))
            self._catalog_sent = 200 <= status < 300
        if not self._states_reported and self._outputs:
            self._states_reported = True  # so a dashboard shows them after a reset
            self.report_state()

    def _catalog(self):
        commands = []
        for name in self._handlers:
            entry = {"name": name, "kind": "custom"}
            if self._handlers[name][1]:
                entry["description"] = self._handlers[name][1]
            commands.append(entry)
        for key in self._outputs:
            commands.append({"name": "set_" + key, "kind": "output", "value": "bool",
                             "description": 'Turns "%s" on or off (true, false, "toggle"); reports it back' % key})
        commands.append({"name": "report_state", "kind": "builtin", "description": "Reports the outputs' state now"})
        commands.append({"name": "set_config", "kind": "builtin",
                         "description": 'Saves settings on the device: {"key": value}'})
        if self.allow_remote_restart:
            commands.append({"name": "restart", "kind": "builtin", "description": "Restarts the device"})
        trust = {"server": pem_fingerprint(self.ca) if self.https else "http"}
        if self._mqtt is not None and self.mqtt_tls:
            trust["mqtt"] = pem_fingerprint(self.mqtt_ca)
        return {"commands": commands, "trust": trust}

    def _remember(self, command_id, ok, message):
        if not [entry for entry in self._seen if entry[0] == command_id]:
            self._seen.append((command_id, ok, message))
            while len(self._seen) > REMEMBERED:
                self._seen.pop(0)
        if [entry for entry in self._pending_acks if entry[0] == command_id]:
            return
        self._pending_acks.append((command_id, ok, message))
        while len(self._pending_acks) > REMEMBERED:
            self._pending_acks.pop(0)
        self._last_ack_retry = None
        self._retry_acks()

    def _retry_acks(self):
        if not self._pending_acks or (self._last_ack_retry is not None and
                                      _since(self._last_ack_retry) < ACK_RETRY_MS):
            return
        self._last_ack_retry = _ticks()
        command_id, ok, message = self._pending_acks[0]
        body = {"id": command_id, "status": "ok" if ok else "error"}
        if message:
            body["message"] = message
        text = json.dumps(body)
        if self._mqtt is not None and self._mqtt.connected:
            self._mqtt.publish("commands/ack", text)
        # A QoS-0 MQTT write cannot prove NextIoT saved it: HTTP says so.
        status, _ = self._post("/device-commands/%s/ack" % command_id, text)
        if (200 <= status < 300 or refused_for_good(status)) and self._pending_acks and \
                self._pending_acks[0][0] == command_id:
            self._pending_acks.pop(0)

    def _run_command(self, raw):
        if isinstance(raw, (bytes, str)):
            try:
                raw = json.loads(raw)
            except ValueError:
                return
        if not isinstance(raw, dict):
            return
        command_id, name = raw.get("id"), raw.get("name")
        if not isinstance(command_id, str) or not isinstance(name, str) or not command_id or not name:
            return
        for entry in self._seen:
            if entry[0] == command_id:  # delivered twice: the same answer, no second run
                self._remember(entry[0], entry[1], entry[2])
                return
        expires = raw.get("expires_at")
        now = self.now()
        if isinstance(expires, (int, float)) and not isinstance(expires, bool) and expires > 0 and \
                now >= CLOCK_SET_AFTER and now > expires:
            self._remember(command_id, False, "Arrived after it expired")
            return
        command = Command(command_id, name, raw.get("value"))
        restart = False
        try:
            if name in self._handlers:
                ok = self._handlers[name][0](command) is not False
            elif self._handle_output(command):
                ok = True
            elif name == "report_state":
                self.report_state()
                ok = True
            elif name == "set_config":
                ok = isinstance(command.value, dict)
                if ok:
                    self._apply_config(command.value)
                else:
                    command.failure = 'set_config needs {"key": value}'
            elif name == "restart":
                ok = self.allow_remote_restart
                if ok:
                    restart = True
                else:
                    command.failure = "Remote restart is off on this device"
            else:
                ok = False
                command.failure = 'This device has no command "%s"' % name
        except Exception as exc:
            ok = False
            command.failure = why(exc)
        self._remember(command_id, ok, "" if ok else command.failure)
        if restart:
            self._flush_logs(True)
            self._stamp_current()
            self._save_queue()
            self._reset()

    def _reset(self):  # replaced in tests
        machine.reset()

    def _handle_output(self, command):
        for key in self._outputs:
            if command.name == key or command.name == "set_" + key:
                toggle = isinstance(command.value, str) and command.value.strip().lower() == "toggle"
                self._set_output(key, (not self._outputs[key][2]) if toggle else command.as_bool())
                return True
        return False

    def _set_output(self, key, on):
        output = self._outputs[key]
        output[2] = bool(on)
        output[0](output[2])
        if output[1]:
            stored = self._stored()
            stored.setdefault("outputs", {})[key] = output[2]
            self._store(stored)
        self.add(key, output[2])
        self.send()

    def _stored(self):
        if self._settings is None:
            text = _read_file(self.settings_file) if self.settings_file else None
            try:
                self._settings = json.loads(text) if text else {}
            except ValueError:
                self._settings = {}
            if not isinstance(self._settings, dict):
                self._settings = {}
        return self._settings

    def _store(self, settings):
        self._settings = settings
        if self.settings_file:
            _write_file(self.settings_file, json.dumps(settings))

    def _apply_config(self, values):
        stored = self._stored()
        config = stored.setdefault("config", {})
        for key in values:
            config[key] = values[key]
        self._store(stored)
        if self._config_handler is not None:
            for key in values:
                self._config_handler(key, values[key])


# ---------------------------------------------------------------------------
# Files and sockets on MicroPython and CPython alike
# ---------------------------------------------------------------------------


def _write_file(path, text):
    # Written beside, then renamed over: a reset leaves the old or the new file.
    import os
    temporary = path + ".tmp"
    try:
        with open(temporary, "w") as handle:
            handle.write(text)
        try:
            os.remove(path)
        except OSError:
            pass
        os.rename(temporary, path)
        return True
    except OSError:
        return False


def _read_file(path):
    try:
        with open(path) as handle:
            return handle.read()
    except OSError:
        try:  # a reset between remove and rename leaves only the new file
            with open(path + ".tmp") as handle:
                return handle.read()
        except OSError:
            return None


def _write(sock, data):
    if hasattr(sock, "write"):
        view = memoryview(data)
        while view:
            count = sock.write(view)
            view = view[count if count else len(view):]
    else:
        sock.sendall(data)


def _read(sock, size):
    return sock.read(size) if hasattr(sock, "read") else sock.recv(size)
