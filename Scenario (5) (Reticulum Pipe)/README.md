# Reticulum pipe over LoRa

A bridge that lets an [RNS `PipeInterface`](https://reticulum.network/manual/interfaces.html)
use the RFM95 radios from this repository as its link.

Asked for in issue #1.

## What a PipeInterface expects

`PipeInterface` starts a program and talks to it over stdin/stdout with
simplified HDLC framing (`RNS/Interfaces/PipeInterface.py`, class `HDLC`):

```
0x7E | payload, with 0x7E and 0x7D escaped | 0x7E
0x7E -> 0x7D 0x5E      0x7D -> 0x7D 0x5D
```

No length field, no checksum. `HW_MTU` on the pipe side is 1064 bytes.

## What the sketch does

`Reticulum_Pipe/Reticulum_Pipe.ino` is the other end of that pipe.

- Every HDLC frame that arrives on USB serial is sent as **one** LoRa packet.
- Every received LoRa packet is written back as **one** HDLC frame.
- It does not look inside a payload. Encryption, addressing, announces and
  meshing are Reticulum's job on the host.

Radio settings are the ones the other sketches use: `RH_RF95`, CS 26,
RST 12, INT 25, 433.0 MHz, TX power 18, serial 115200.

## Size limit

RadioHead carries at most `RH_RF95_MAX_MESSAGE_LEN` bytes per packet:
FIFO 255 minus the 4-byte RadioHead header = **251**. The limit applies
to the frame after escaping. A longer frame is dropped whole, not cut.

Reticulum's `MTU` is 500 and `PipeInterface` fixes its own `HW_MTU` at
1064, so the pipe can hand this sketch packets the radio cannot carry.
`fixed_mtu` exists for `TCPInterface` only, not for `PipeInterface`.

Real packets sent through RNS 1.6.2 to a `SINGLE` destination and
captured at a pipe interface, before the sketch:

| App data | RNS packet | On the pipe (HDLC) | Fits 251 |
|---|---|---|---|
| 20 B | 131 B | 133 B | yes |
| 50 B | 163 B | 168 B | yes |
| 100 B | 211 B | 214 B | yes |
| 150 B | 259 B | 264 B | no |
| 200 B | 307 B | 311 B | no |

So the bridge carries roughly 100 bytes of application data per packet
in this configuration and drops larger ones. Packets are dropped whole
by the sketch; Reticulum on the host sees nothing come back for them.

Carrying 500-byte packets needs the two radios to agree on splitting a
frame across several LoRa packets. That is not done here.

## Host configuration

```
[[LoRa Pipe]]
  type = PipeInterface
  enabled = yes
  command = python bridge.py COM6
```

The host program has to move bytes between the PipeInterface's
stdin/stdout and the serial port without changing them. A sketch of
`bridge.py` (not run, treat it as a starting point):

```python
import sys, threading, serial

port = serial.Serial(sys.argv[1], 115200, timeout=None)

def serial_to_stdout():
    while True:
        data = port.read(port.in_waiting or 1)
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()

threading.Thread(target=serial_to_stdout, daemon=True).start()
while True:
    port.write(sys.stdin.buffer.read(1))
```

## Checked

Framing was verified against the `HDLC` class and `readLoop` of the
installed `rns` package (1.6.2), whose HDLC class is byte-identical to
the one in Reticulum's `master`. `check_hdlc.py` holds a Python mirror
of the sketch's state machine and of the way `loop()` calls it, and
runs seven checks on that mirror. It is a check of the framing logic,
not of the firmware on a board.

Output of `python check_hdlc.py`:

| # | Check | Result |
|---|---|---|
| 1 | host-to-device, 12 payloads of 1..600 bytes covering all 256 byte values | decode OK, oversize dropped whole |
| 2 | back-to-back frames with noise and stray flags | 3/3 |
| 3 | clean line, in-range frames, compared with `readLoop` | 300/300 streams, every frame in order |
| 4 | noisy line, 300 streams | 1812 of 1813 sent frames recovered, in order |
| 5 | oversize frames, 300 streams | 884 kept intact, 899 dropped whole |
| 6 | device-to-host, 6 sizes (1..251) | `readLoop` decodes each to the original |
| 7 | serial in random chunks, one frame per `readSerial()` call | 300/300 match |

These numbers are from one run; run the script to get current ones.

Check 7 is the one that matters most: it drives the mirror the way
`loop()` runs the sketch, returning at the first complete frame and
leaving the rest in the UART buffer. The first version of the framing
failed it by emitting an extra 1-byte frame from noise between frames.

Run it with `pip install rns` and `python check_hdlc.py`.

## Not checked

- **It has not been compiled.** No Arduino or PlatformIO toolchain was
  available when this was written. The calls were checked against the
  RadioHead headers (`RH_RF95.h`, `RHGenericDriver.h`) and the
  Arduino-ESP32 3.30312 core headers, which is not the same as a build.
- **It has not been run on a board.** There is no over-the-air test and
  no measurement of throughput or range.

If you build it and it does not compile or does not pass packets, open
an issue with the error and the board you used.
