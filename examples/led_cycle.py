from machine import Pin
from neopixel import NeoPixel
from time import sleep

# RP2040-Zero 內建 RGB LED（WS2812）連接在 GPIO 16
LED_PIN = 16
NUM_LEDS = 1

led = NeoPixel(Pin(LED_PIN, Pin.OUT), NUM_LEDS)

# 依序顯示紅、綠、藍、白，每色停留半秒
colors = [
    (32, 0, 0),
    (0, 32, 0),
    (0, 0, 32),
    (24, 24, 24),
]

while True:
    for color in colors:
        led[0] = color
        led.write()
        sleep(0.5)
