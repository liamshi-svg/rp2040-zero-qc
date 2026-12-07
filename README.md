# RP2040-Zero QC and Burn-in Monitor

Traditional Chinese desktop QC tool for a Waveshare RP2040-Zero running MicroPython. It reads board telemetry, runs a timed burn-in, checks RAM and a temporary flash file, and sends color commands to the onboard WS2812 LED.

本專案提供 Windows 桌面 QC 介面與 RP2040-Zero MicroPython 燒機程式。程式會讀取裝置資訊、執行定時運算與 RAM 檢查、驗證一次 Flash 暫存檔，並向板載 WS2812 RGB LED 傳送顏色命令。

Current beta: **v0.1.0-beta.1**. Download `RP2040-Zero-QC.exe` from the [GitHub Releases page](https://github.com/liamshi-svg/rp2040-zero-qc/releases). The Windows x64 executable includes Python, Tkinter, and pyserial; the target PC does not need Python or Thonny installed.

## Features

- Detects serial ports and lets the operator select the board.
- Reads board model, firmware, unique ID, CPU frequency, estimated chip temperature, heap, and filesystem capacity.
- Runs repeated integer work with a rolling checksum and 2 KiB RAM write/read checks.
- Performs one 512-byte temporary filesystem write/read check and removes the test file afterward.
- Sends color data to the onboard WS2812 at GPIO16. An operator must visually confirm the LED.
- Aborts the run and marks QC failed if valid board telemetry stops for more than five seconds, including after reset or USB disconnect.
- Exports a JSON report.

## Requirements

- RP2040-Zero with MicroPython installed and connected by USB.
- Python 3.9 or later on the host computer.
- Tkinter (included with standard Windows Python; Linux users may need their distribution's `python3-tk` package).
- `pyserial` from `requirements.txt`.

## Quick start

### Windows

```powershell
py -m pip install -r requirements.txt
py desktop\rp2040_qc_ui.py
```

You can also run the UI from Thonny's bundled Python if your regular Python installation does not include Tkinter or serial-port support.

### macOS / Linux

```sh
python3 -m pip install -r requirements.txt
python3 desktop/rp2040_qc_ui.py
```

On Linux, add your user to the appropriate serial-port group (commonly `dialout`) if access is denied, then sign out and back in.

## Run a QC session

1. Connect the RP2040-Zero over USB and close any other program using its serial port, including Thonny's MicroPython shell.
2. Start the desktop UI, select the device's serial port, and click **連線並讀取狀態**.
3. Set the burn-in duration and click **開始 QC 燒機**.
4. Watch the board's RGB LED. Check the operator confirmation box only after you see the expected color changes.
5. Export the JSON report when the run completes.

The host UI uploads `desktop/rp2040_qc_burnin.py` into the board's RAM through MicroPython raw REPL. It does not replace `main.py`, install firmware, or erase the board's filesystem. The single Flash check uses a temporary 512-byte file and removes it after read-back.

## Standalone LED example

`examples/led_cycle.py` continuously cycles the onboard WS2812 through red, green, blue, and white. Open it in Thonny with the MicroPython interpreter selected and run it on the board. Stop the script from Thonny to return to the REPL.

## Test scope and limitations

- RP2040 internal temperature is an estimate, not a calibrated external measurement.
- The RP2040-Zero board does not provide the voltage divider needed by this tool to measure VSYS/USB voltage.
- The tool avoids scanning external GPIO pins so it will not disturb attached circuits.
- It cannot assess USB connector mechanics, external GPIO continuity, or LED optical output without an operator.
- The software QC result is not a complete production electrical qualification.

## Repository layout

```text
desktop/                 Host UI and board-side burn-in script
examples/led_cycle.py    Standalone MicroPython RGB LED example
requirements.txt         Host Python dependency
requirements-build.txt   Windows executable builder dependency
scripts/build_windows.ps1 Reproducible Windows x64 build script
TESTING.md               Beta test record and test instructions
```

## Build the Windows executable

On Windows, install Python 3.14 x64 or use Thonny's bundled Python, then run:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build_windows.ps1
```

The script creates a local `.venv`, installs the pinned PyInstaller builder, and writes `build\dist\RP2040-Zero-QC.exe`. See [TESTING.md](TESTING.md) for beta results and a hardware smoke-test checklist.

## License

MIT. See [LICENSE](LICENSE).
