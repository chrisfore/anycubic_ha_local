"""Thin paho-mqtt transport for the printer's local broker."""
from __future__ import annotations

import json
import logging
import ssl
import time
import uuid
from collections.abc import Callable, Iterable

import paho.mqtt.client as mqtt

from .const import query_topic, redacted, report_prefix, runtime_identifiers
from .handshake import HandshakeResult
from .models import JobReason, parse_reason

_LOGGER = logging.getLogger(__name__)


def _connack_refused(code) -> bool:
    """Did the broker refuse this CONNACK?

    paho v1 hands the callback an int rc (0 accepted); paho v2 hands it a
    ReasonCode. Anything we can't interpret is treated as accepted — a
    misread here would make a healthy printer look dead, which is worse
    than the stale-data bug this check exists to catch.
    """
    is_failure = getattr(code, "is_failure", None)
    if is_failure is not None:
        return bool(is_failure)
    try:
        return int(code) != 0
    except (TypeError, ValueError):
        return False


def _new_client(factory, client_id: str):
    """Construct the paho client on any paho there is.

    paho 1.x takes no callback API version. 2.0.0 demands one as its first argument, with no
    default, and the transport could not be built on it at all. 2.1 made it optional again,
    defaulting to version 1. So it is named wherever it exists, and it is version 1: the
    callbacks 1.x has and the ones 2.1 has been giving this transport all along, so nothing
    about how they are called changes with this.
    """
    versions = getattr(mqtt, "CallbackAPIVersion", None)
    if versions is None:
        return factory(client_id=client_id)
    return factory(callback_api_version=versions.VERSION1, client_id=client_id)


# Whether a failed TLS setup has been logged in this run (see AnycubicMqtt.__init__).
_tls_failure_logged = False

class AnycubicMqtt:
    def __init__(self, hs: HandshakeResult, on_report: Callable[[str, dict], None],
                 client_factory=mqtt.Client, identifiers: tuple[str, ...] | None = None,
                 job_names: Callable[[], Iterable[str | None]] | None = None,
                 on_reason: Callable[[JobReason], None] | None = None,
                 on_start_reply: Callable[[dict], None] | None = None) -> None:
        self._hs = hs
        self._on_report = on_report
        # Told why a job paused or stopped. The reason is in the report's envelope, which
        # on_report is never handed, so it is read here (see parse_reason).
        self._on_reason = on_reason
        # Told how the printer answered a print start: the answer's envelope, where the
        # code that says yes or no is. Its `data` says nothing about that.
        self._on_start_reply = on_start_reply
        # What must not reach the log from this session (see runtime_identifiers). The
        # coordinator hands over its own list, which adds the address the user entered.
        # Handed nothing, the transport still scrubs everything its own handshake told it.
        self._identifiers = runtime_identifiers(hs) if identifiers is None else tuple(identifiers)
        # What is printing, asked each time a report is logged because it changes with every
        # job. A report that names the job is scrubbed of the name on its own evidence; this
        # is for the ones that do not, and only the coordinator knows it. Handed nothing,
        # there is nothing more to scrub.
        self._job_names = job_names
        # Whether the broker currently has us. Read by the coordinator, which is the
        # only thing able to do anything about a dead session (re-handshake + rebuild).
        self._connected = False
        # Set while a disconnect is one we asked for, so that it is not reported as a loss.
        self._closing = False
        self._c = _new_client(client_factory, f"ha-{uuid.uuid4().hex[:8]}")
        self._c.username_pw_set(hs.username, hs.password)
        # Whether the client was given TLS. The session is TLS, and without it connect()
        # does not open one.
        self._tls_ready = True
        try:
            self._c.tls_set(cert_reqs=ssl.CERT_NONE)
            self._c.tls_insecure_set(True)
        except Exception as err:  # noqa: BLE001
            # Not raised here: connect() is where this transport refuses (see there), and
            # that failure is handled — setup is retried, a recovery reports it. This line
            # is what says the cause was here. The kind of error only — its text can hold
            # a file path or an address — and once, because a transport is built again on
            # every recovery attempt and would fail the same way each time.
            self._tls_ready = False
            global _tls_failure_logged
            if not _tls_failure_logged:
                _tls_failure_logged = True
                _LOGGER.warning(
                    "TLS could not be set up for the printer's broker (%s); "
                    "not connecting", type(err).__name__)
        self._c.on_message = self._handle
        # Sessions are clean, so the broker forgets our subscription on every drop
        # (the printer's broker restarts whenever the printer reboots). Subscribing in
        # on_connect covers the initial CONNACK and every paho auto-reconnect; subscribing
        # only once in connect() leaves publishes working but reports silently dead.
        self._c.on_connect = self._on_connect
        self._c.on_disconnect = self._on_disconnect

    def _on_connect(self, *args) -> None:
        # The CONNACK code was previously discarded, so a REFUSED connection looked
        # identical to an accepted one: paho kept retrying, we kept publishing into
        # nothing, and every entity held its last value while reporting healthy.
        code = args[3] if len(args) > 3 else 0
        if _connack_refused(code):
            self._connected = False
            _LOGGER.warning(
                "printer broker refused the connection (code %s); the session "
                "credentials are probably stale", code)
            return
        self._connected = True
        self._c.subscribe(f"{report_prefix(self._hs.model_id, self._hs.device_id)}/#")
        # Port only. The host is the printer's LAN address, and this line is written on
        # every connect of every debug log a user shares.
        _LOGGER.debug("connected to the printer's broker on port %s, subscribed to reports",
                      self._hs.broker_port)

    def _on_disconnect(self, *args) -> None:
        self._connected = False
        if self._closing:
            # Ours: an entry reload or a recovery closing the session it is replacing. The
            # warning below, on every reload, told users of a fault there was not.
            _LOGGER.debug("disconnected from the printer's broker, as asked")
            return
        _LOGGER.warning("printer broker connection lost; paho will auto-reconnect")

    @property
    def connected(self) -> bool:
        return self._connected

    def connect(self) -> None:
        if not self._tls_ready:
            # The session's credentials are the first thing sent on the connection, and
            # a client that was not given TLS would send them without it. So nothing is
            # opened. An OSError like any other failed connect, which is what setup and
            # recovery already handle; the text is fixed, with nothing of the session in it.
            raise ConnectionError("TLS is not set up for the broker session")
        self._closing = False
        self._c.connect(self._hs.broker_host, self._hs.broker_port, keepalive=60)
        self._c.loop_start()

    def disconnect(self) -> None:
        self._connected = False
        # Before paho is told: its on_disconnect can run on the network thread at once.
        self._closing = True
        try:
            self._c.loop_stop()
            self._c.disconnect()
        except Exception:  # noqa: BLE001
            pass

    def query(self, msg_type: str) -> None:
        # The ACE box only answers a "getInfo" request; everything else uses "query".
        action = "getInfo" if msg_type == "multiColorBox" else "query"
        body = json.dumps({"type": msg_type, "action": action,
                           "timestamp": int(time.time() * 1000),
                           "msgid": uuid.uuid4().hex, "data": None})
        self.publish(query_topic(self._hs.model_id, self._hs.device_id, msg_type), body)

    def publish(self, topic: str, payload: str) -> bool:
        # paho reports a send it could not make in the RETURN VALUE, not by raising.
        # Discarding it is how a poll could keep "succeeding" against nothing (issue #9),
        # and how a publish that never left the client looked identical to one the printer
        # received and ignored (issue #10). Both need the same return code.
        info = self._c.publish(topic, payload)
        rc = getattr(info, "rc", mqtt.MQTT_ERR_SUCCESS)
        if rc != mqtt.MQTT_ERR_SUCCESS:
            _LOGGER.debug("publish to %s returned rc=%s", topic.rsplit("/", 1)[-1], rc)
        if rc == mqtt.MQTT_ERR_NO_CONN:
            self._connected = False
        return rc == mqtt.MQTT_ERR_SUCCESS

    def _handle(self, client, userdata, message) -> None:
        try:
            obj = json.loads(message.payload)
        except Exception:  # noqa: BLE001
            return
        if not isinstance(obj, dict):
            # Valid JSON that is not a report: a list, a number, null. Everything below
            # reads it as an object, and an exception here ends paho's network thread.
            return
        if obj.get("action") == "query" and obj.get("data") is None and "state" not in obj:
            return  # our own echoed query
        msg_type = obj.get("type") or message.topic.rsplit("/", 1)[-1]
        # Which report actually arrived, and what it carried. Without this, a printer
        # answering every poll with frozen values (issue #9) looks identical to one
        # answering properly — the coordinator logs "updated" either way, and a report
        # type that quietly stops arriving leaves no trace at all. Redacted because these
        # lines get pasted into issues verbatim. Both lines below read from ONE redacted
        # copy, so neither can show something the redactor did not see. The level check is
        # there because redacting walks the whole payload; no point when nobody is listening.
        if _LOGGER.isEnabledFor(logging.DEBUG):
            # Nothing in here may cost the report. This runs on paho's network thread, and an
            # exception that leaves this method ends that thread: no report is applied again
            # until the watchdog notices the silence. JSON nested deeper than the redactor
            # can walk did exactly that, and only with debug logging on. So whatever goes
            # wrong while a line is being made, one fixed line is written in its place, with
            # nothing of the payload in it and nothing of the error, whose text can quote
            # the payload.
            try:
                names = self._job_names() if self._job_names is not None else ()
                safe = redacted(obj, self._identifiers, names)
                _LOGGER.debug("report %s: %s", redacted(msg_type, self._identifiers, names), safe)
                if msg_type == "print":
                    # The printer's answer to a control command (code 200 = accepted). Logged
                    # here rather than in the coordinator because an ack carries code/state at
                    # the TOP level with data usually null — the data-is-None drop below would
                    # swallow it. Without this, a command the firmware rejected looked exactly
                    # like one that was never sent (issue #10). `print` is never polled, so
                    # this is not a per-cycle line.
                    #
                    # `msg` only. This line used to fall back to the whole of `data` when `msg`
                    # was empty, and to log it raw: a progress report has an empty msg and the
                    # file name in its data. The report line above already carries `data`.
                    _LOGGER.debug("print ack: action=%s code=%s state=%s msg=%s",
                                  safe.get("action"), safe.get("code"), safe.get("state"),
                                  safe.get("msg"))
            except Exception:  # noqa: BLE001
                _LOGGER.debug("a report could not be logged; it is applied as usual")
        if msg_type == "print" and self._on_reason is not None:
            reason = parse_reason(obj)
            if reason is not None:
                self._on_reason(reason)
        if (msg_type == "print" and obj.get("action") == "start"
                and self._on_start_reply is not None):
            # The envelope only, in a copy: the code, the state and the message say whether
            # the printer took the job. Nothing else of the answer is handed on.
            self._on_start_reply({key: obj.get(key) for key in ("action", "code", "state", "msg")})
        if (msg_type == "light" and obj.get("action") == "control"
                and obj.get("code") not in (None, 200)):
            # The answer to a light command carries the light object, and the coordinator
            # reads that as the state the light took (issue #14). It is handed `data` alone,
            # so it could not see the envelope saying the command failed, and a refused
            # command would have been believed. Not passed on, so the state stays what the
            # last real reading said. Only this one answer is judged by its code: every
            # other report reaches the coordinator as it always did. No failed answer has
            # been captured. 200 is what every answer seen carries, and one with no code at
            # all is passed on as before.
            _LOGGER.debug("the printer says a light command was not accepted; state left as it was")
            return
        if msg_type == "video" and (obj.get("action") == "stopCapture"
                                    or obj.get("state") == "pushStopped"):
            # The capture kick sends stopCapture, pauses, then startCapture, and waits for
            # a video report. A slow printer answers the stop after the start has gone
            # out, and that answer ended the wait before capture was running — and, on
            # firmware that puts the stream URL in the start answer, before there was a
            # URL to hand out (issue #15). The coordinator is handed `data` alone and
            # cannot tell the two answers apart, so the stop answer is held back here,
            # where the envelope is. It says nothing the coordinator uses.
            return
        data = obj.get("data")
        if (msg_type == "print" and obj.get("action") == "update"
                and obj.get("code") not in (None, 200) and isinstance(data, dict)):
            # As with the light: the answer to a settings change repeats the settings, and
            # the coordinator reads the speed mode from it. A refused change is passed on
            # without them, so the speed stays what the printer last said.
            data = {key: value for key, value in data.items() if key != "settings"}
        if data is not None:
            self._on_report(msg_type, data)
        elif msg_type == "video":
            # S1-family video reports answer startCapture with data:null ("initSuccess").
            # They must still reach a capture-kick waiter, or it stalls until timeout.
            self._on_report(msg_type, {})
