# Beta v0.1.0-beta.1: test record and instructions

## Build environment

- Windows x64
- Python 3.14.10 (Thonny bundled interpreter)
- Tkinter 9.0
- pyserial 3.5
- PyInstaller 6.22.3

## Smoke-test results

| Check | Result |
| --- | --- |
| PyInstaller one-file Windows x64 build | PASS: executable created; build script installs both app and builder requirements and embeds the board diagnostic script |
| Launch packaged GUI without Python or Thonny | PASS: one-file GUI launched and displayed v0.1.0-beta.1 |
| Bundled board diagnostic script | PASS: packaged app connected on COM3 and completed the board status read |
| Standalone executable, 60-second physical QC | PASS: completed 60.2 seconds; 12 RAM checks, 213 rolling-checksum loops; no errors; peak estimated temperature remained below 80 °C |
| Flash temporary-file write/read | PASS: 512-byte write/read-back succeeded and temporary file was removed |
| LED command path | PASS: WS2812 color commands sent on GPIO16; optical color confirmation remains operator-only and was not checked |
| Previously tested RP2040-Zero 180-second run | PASS: 36 RAM pattern checks, 645 CPU loops, no reported errors, estimated temperature 37.8-40.2 °C |
| Reset/disconnect abort behavior | Not run in this beta build session; follow the manual check below before relying on it for production QC |

## Beta executable

- File: `RP2040-Zero-QC.exe` (Windows x64, one-file build)
- Size: 13,921,172 bytes
- SHA-256: 57736B26E3C7E6BAAE3FBA73907CB57401F706547A7EB29D9C2A502966512163
- Build command: `powershell -ExecutionPolicy Bypass -File .\scripts\build_windows.ps1`

## Hardware smoke test for a downloaded executable

1. On a Windows 10/11 x64 PC, download `RP2040-Zero-QC.exe` from GitHub Releases and run it. Python and Thonny are not required.
2. Connect the RP2040-Zero with MicroPython over USB. Close Thonny's MicroPython shell and any other serial terminal.
3. Select the serial port, click **連線並讀取狀態**, and verify that the board and firmware details appear.
4. Run a 1-minute QC session. Verify RAM checks advance, the rolling checksum changes, and the temporary Flash write/read check reports PASS.
5. Watch the onboard RGB LED. Only mark the operator checkbox after visually confirming the color sequence.
6. Export a JSON report and verify the result, duration, and error list.
7. For the reset safety check, start another short run and press the board's Reset button. The UI should detect the missing heartbeat within about five seconds, stop progress, and show `裝置中斷；QC FAIL`. It must not report PASS.

The beta has been built for Windows x64. The physical-board test above should be repeated on each target board. Temperature is an internal estimate; voltage sensing, external GPIO continuity, connector mechanics, and LED optical output are outside the software's automatic checks.

## GitHub Desktop push verification

- Client: GitHub Desktop 3.7.2 on Windows x64.
- Target: `main` on `liamshi-svg/rp2040-zero-qc`.
- This test record is committed and pushed from GitHub Desktop; the push passes when this commit SHA appears on the remote `main` branch.
