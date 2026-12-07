"""RP2040-Zero diagnostics and burn-in test for MicroPython.

This module is loaded and run by rp2040_qc_ui.py over the USB REPL. It does
not overwrite files on the board. Flash is checked with one temporary file
that is removed after read-back.
"""

import gc
import machine
import os
import time
import ubinascii
import ujson
from machine import ADC, Pin
from neopixel import NeoPixel


LED_PIN = 16
LED = NeoPixel(Pin(LED_PIN, Pin.OUT), 1)
TEMP_ABORT_C = 80.0
RAM_BLOCK_SIZE = 2048
_uid = ubinascii.hexlify(machine.unique_id()).decode()
_started = time.ticks_ms()
_ram_checks = 0
_cpu_checksum = 0
_errors = []


def _emit(kind, **values):
    row = {"type": kind, "time_ms": time.ticks_diff(time.ticks_ms(), _started)}
    row.update(values)
    print("QC:" + ujson.dumps(row))


def _temperature_c():
    raw = ADC(ADC.CORE_TEMP).read_u16()
    volts = raw * 3.3 / 65535
    # RP2040 internal sensor is an estimate and varies between chips.
    return 27 - (volts - 0.706) / 0.001721


def snapshot():
    gc.collect()
    stat = os.statvfs("/")
    block_size = stat[0]
    flash_total = block_size * stat[2]
    flash_free = block_size * stat[3]
    allocated = gc.mem_alloc()
    free = gc.mem_free()
    try:
        firmware = os.uname().version
        machine_name = os.uname().machine
    except Exception:
        firmware = "unknown"
        machine_name = "RP2040"
    try:
        cpu_temp = round(_temperature_c(), 1)
    except Exception:
        cpu_temp = None
    # Keep USB CDC rows short; the RP2040 raw REPL has a small output buffer.
    _emit(
        "snapshot",
        board="RP2040-Zero",
        firmware=firmware[:30],
        unique_id=_uid,
        cpu_hz=machine.freq(),
    )
    _emit(
        "metrics",
        cpu_temp_c=cpu_temp,
        temp_is_estimate=True,
        ram_alloc=allocated,
        ram_free=free,
        flash_total=flash_total,
        flash_free=flash_free,
    )


def _flash_readback_test():
    name = "RP2040_QC_{}_{}.tmp".format(_uid, time.ticks_ms())
    payload = bytearray(512)
    for index in range(512):
        payload[index] = (index * 37 + 11) & 255
    payload = bytes(payload)
    try:
        with open(name, "wb") as file:
            file.write(payload)
        with open(name, "rb") as file:
            passed = file.read() == payload
        os.remove(name)
        return passed, "512-byte temporary write/read-back; temp file removed"
    except Exception as exc:
        try:
            os.remove(name)
        except Exception:
            pass
        return False, repr(exc)


def _ram_test():
    block = bytearray(RAM_BLOCK_SIZE)
    for pattern in (0x00, 0xFF, 0x55, 0xAA):
        for index in range(RAM_BLOCK_SIZE):
            block[index] = pattern ^ ((index * 31) & 0xFF)
        for index in range(RAM_BLOCK_SIZE):
            if block[index] != (pattern ^ ((index * 31) & 0xFF)):
                return False
    return True


def run(duration_s=600, report_interval_s=1):
    """Run a non-destructive CPU, RAM, flash, and RGB LED test."""
    global _started, _ram_checks, _cpu_checksum, _errors
    _started = time.ticks_ms()
    _ram_checks = 0
    _cpu_checksum = 0
    _errors = []
    duration_s = max(1, int(duration_s))
    report_ms = max(250, int(report_interval_s * 1000))
    colors = ((24, 0, 0), (0, 20, 0), (0, 0, 24), (16, 16, 16))
    _emit("start", duration_s=duration_s, cpu_hz=machine.freq(), temp_abort_c=TEMP_ABORT_C)

    flash_ok, flash_note = _flash_readback_test()
    _emit("check", name="flash_readback", passed=flash_ok, detail=flash_note)
    if not flash_ok:
        _errors.append("flash_readback")

    try:
        LED[0] = colors[0]
        LED.write()
        _emit("check", name="ws2812_command", passed=True,
              detail="Color data sent to WS2812 on GPIO16; visual output needs operator confirmation")
    except Exception as exc:
        _emit("check", name="ws2812_command", passed=False, detail=repr(exc))
        _errors.append("ws2812_command")

    started = time.ticks_ms()
    next_report = started
    next_ram = started
    led_index = 0
    loop_count = 0
    aborted = False
    try:
        while time.ticks_diff(time.ticks_ms(), started) < duration_s * 1000:
            # Sustained integer workload with a deterministic rolling checksum.
            value = _cpu_checksum or 0x13579BDF
            for _ in range(6000):
                value = (value * 1664525 + 1013904223) & 0xFFFFFFFF
            _cpu_checksum = value
            loop_count += 1

            now = time.ticks_ms()
            if time.ticks_diff(now, next_ram) >= 0:
                if _ram_test():
                    _ram_checks += 1
                else:
                    _errors.append("ram_integrity")
                    _emit("check", name="ram_integrity", passed=False, detail="RAM pattern mismatch")
                    break
                next_ram = time.ticks_add(now, 5000)

            if time.ticks_diff(now, next_report) >= 0:
                LED[0] = colors[led_index]
                LED.write()
                led_index = (led_index + 1) % len(colors)
                gc.collect()
                try:
                    temp = round(_temperature_c(), 1)
                except Exception:
                    temp = None
                _emit(
                    "telemetry",
                    elapsed_s=round(time.ticks_diff(now, started) / 1000, 1),
                    cpu_temp_c=temp,
                    ram_alloc=gc.mem_alloc(),
                    ram_free=gc.mem_free(),
                    ram_checks=_ram_checks,
                    loop_count=loop_count,
                    cpu_checksum=_cpu_checksum,
                    errors=len(_errors),
                )
                if temp is not None and temp >= TEMP_ABORT_C:
                    _errors.append("temperature_limit")
                    _emit("check", name="temperature_limit", passed=False,
                          detail="Core temperature estimate reached {:.1f} C".format(temp))
                    break
                next_report = time.ticks_add(now, report_ms)
            time.sleep_ms(1)
    except KeyboardInterrupt:
        aborted = True
    finally:
        try:
            LED[0] = (0, 0, 0)
            LED.write()
        except Exception:
            pass

    elapsed = round(time.ticks_diff(time.ticks_ms(), started) / 1000, 1)
    gc.collect()
    _emit(
        "result",
        passed=(not _errors and not aborted and elapsed >= duration_s),
        aborted=aborted,
        elapsed_s=elapsed,
        duration_s=duration_s,
        ram_checks=_ram_checks,
        cpu_checksum=_cpu_checksum,
        errors=_errors,
        ram_alloc=gc.mem_alloc(),
        ram_free=gc.mem_free(),
    )


# From a MicroPython REPL you can run: run(600)
