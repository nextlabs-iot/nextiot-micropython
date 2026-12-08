# MQTT 3.1.1 for NextIoT for MicroPython, on socket and ssl: connect with the
# device's ID and secret, subscribe to its commands and receipts, publish at
# QoS 0, keep alive. Loaded only when the device has an mqtt_host. No thread:
# Device.poll() calls service().

import struct

try:
    import select
except ImportError:
    select = None

from nextiot import _ticks, _since, _write, _read, why

CONNECT, CONNACK, PUBLISH, PUBACK, SUBSCRIBE, SUBACK, PINGREQ, DISCONNECT = 1, 2, 3, 4, 8, 9, 12, 14
MAX_PACKET = 4096  # what NextIoT's broker takes in one message
KEEPALIVE = 30
RECONNECT_MS = 5000


def _text(value):
    data = value.encode("utf-8")
    return struct.pack("!H", len(data)) + data


def _packet(kind, flags, body):
    head = bytearray([(kind << 4) | flags])
    length = len(body)
    while True:
        byte = length % 128
        length //= 128
        head.append(byte | (0x80 if length else 0))
        if not length:
            return bytes(head) + body


class Mqtt:
    def __init__(self, device):
        self.device = device
        self.connected = False
        self.error = ""
        self.sock = None
        self.poller = None
        self.last_attempt = None
        self.last_sent = 0
        self.awaiting_suback = False
        self.commands = self.topic("commands")
        self.receipts = self.topic("telemetry/ack")

    def topic(self, suffix):
        return "%s/%s/%s" % (self.device.mqtt_prefix, self.device.device_id, suffix)

    def room(self):
        return MAX_PACKET - len(self.topic("telemetry")) - 7

    # -- connection --------------------------------------------------------

    def service(self):
        """Connects when due, takes what arrived, keeps the connection alive."""
        if self.sock is None:
            if self.last_attempt is None or _since(self.last_attempt) >= RECONNECT_MS:
                self.last_attempt = _ticks()
                self._open()
            return
        try:
            while self._readable():
                self._handle(*self._read_packet())
            if self.connected and _since(self.last_sent) >= KEEPALIVE * 500:
                self._send(_packet(PINGREQ, 0, b""))
        except Exception as exc:
            self._fail("MQTT connection lost (%s)" % why(exc))

    def _open(self):
        device = self.device
        try:
            self.sock = device._connect(device.mqtt_host, device.mqtt_port,
                                        device.mqtt_ca if device.mqtt_tls else None, timeout=10)
            body = _text("MQTT") + bytes([4, 0xC2]) + struct.pack("!H", KEEPALIVE)
            body += _text(device.device_id) + _text(device.device_id) + _text(device._secret)
            self._send(_packet(CONNECT, 0, body))
            kind, _, answer = self._read_packet()
            if kind != CONNACK or len(answer) < 2:
                raise OSError("the broker did not answer CONNECT")
            if answer[1]:
                self._fail("The broker refused the device ID or secret (code %d)" % answer[1])
                return
            body = struct.pack("!H", 1) + _text(self.commands) + b"\x01" + _text(self.receipts) + b"\x01"
            self._send(_packet(SUBSCRIBE, 2, body))
            self.awaiting_suback = True
            if select is not None and hasattr(select, "poll"):
                self.poller = select.poll()
                self.poller.register(self.sock, select.POLLIN)
            # The SUBACK says whether the topics were granted.
            kind, flags, answer = self._read_packet()
            self._handle(kind, flags, answer)
        except Exception as exc:
            self._fail("MQTT connection failed (%s)" % why(exc))

    def _fail(self, text):
        self.error = text
        self.device.last_error = text
        self.close(polite=False)

    def close(self, polite=True):
        if self.sock is not None:
            if polite and self.connected:
                try:
                    _write(self.sock, _packet(DISCONNECT, 0, b""))
                except Exception:
                    pass
            try:
                self.sock.close()
            except Exception:
                pass
        self.sock = None
        self.poller = None
        self.connected = False

    # -- packets -----------------------------------------------------------

    def _send(self, data):
        _write(self.sock, data)
        self.last_sent = _ticks()

    def _readable(self):
        if self.sock is None:
            return False
        if hasattr(self.sock, "pending") and self.sock.pending():
            return True
        if self.poller is not None:
            return bool(self.poller.poll(0))
        ready, _, _ = select.select([self.sock], [], [], 0)
        return bool(ready)

    def _exactly(self, count):
        data = b""
        while len(data) < count:
            chunk = _read(self.sock, count - len(data))
            if not chunk:
                raise OSError("the broker closed the connection")
            data += chunk
        return data

    def _read_packet(self):
        head = self._exactly(1)[0]
        length, shift = 0, 0
        while True:
            byte = self._exactly(1)[0]
            length += (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
            if shift > 21:
                raise OSError("malformed MQTT packet")
        if length > MAX_PACKET * 2:
            raise OSError("the broker sent a message larger than 8 KB")
        return head >> 4, head & 0x0F, self._exactly(length) if length else b""

    def _handle(self, kind, flags, body):
        if kind == SUBACK:
            self.awaiting_suback = False
            if b"\x80" in body[2:]:
                self._fail("The broker refused this device's topics (check its MQTT access)")
                return
            self.connected = True
            self.error = ""
            # A batch waiting for its receipt goes again.
            self.device._pending_sent_at = 0
            self.device._flush_wanted = self.device._queued() > 0
        elif kind == PUBLISH:
            size = (body[0] << 8) | body[1]
            topic = body[2:2 + size].decode()
            rest = body[2 + size:]
            if (flags >> 1) & 3:
                self._send(_packet(PUBACK, 0, rest[:2]))
                rest = rest[2:]
            if topic == self.receipts:
                if self.device._pending_count:
                    self.device._receipt(rest, "mqtt")
            elif topic == self.commands:
                self.device._run_command(rest)

    def publish(self, suffix, payload):
        if not self.connected:
            return False
        data = payload.encode("utf-8")
        topic = self.topic(suffix)
        if len(data) > MAX_PACKET - len(topic) - 7:
            return False
        try:
            self._send(_packet(PUBLISH, 0, _text(topic) + data))
            return True
        except Exception as exc:
            self._fail("MQTT publish failed (%s)" % why(exc))
            return False

    def wait_receipt(self, batch, timeout_ms):
        """True once the receipt of `batch` arrived (or settled it)."""
        start = _ticks()
        while self.connected and self.device._pending_batch == batch and _since(start) < timeout_ms:
            try:
                if self._readable():
                    self._handle(*self._read_packet())
                else:
                    import time
                    time.sleep(0.01)
            except Exception as exc:
                self._fail("MQTT connection lost (%s)" % why(exc))
        return self.device._pending_batch != batch
