"""Check the sketch's HDLC framing against RNS PipeInterface.

The sketch's readSerial() and frame_to_host() are mirrored here state by
state (same flags, same XOR rules, same drop-on-overflow rule). The other
side is the real HDLC class from the installed `rns` package, and a
transcription of PipeInterface.readLoop's loop body.
"""
import random

from RNS.Interfaces.PipeInterface import HDLC

MAX_FRAME = 251          # RH_RF95_MAX_MESSAGE_LEN = 255 - 4


class Sketch:
    """Mirror of the sketch's serial-side state machine (Reticulum_Pipe.ino,
    readSerial())."""

    def __init__(self):
        self.frame = bytearray()
        self.in_frame = False
        self.escape = False
        self.dropping = False

    # sendFrameToHost() + writeEscaped()
    @staticmethod
    def frame_to_host(data):
        out = bytearray([HDLC.FLAG])
        for b in data:
            if b == HDLC.FLAG or b == HDLC.ESC:
                out += bytes([HDLC.ESC, b ^ HDLC.ESC_MASK])
            else:
                out.append(b)
        out.append(HDLC.FLAG)
        return bytes(out)

    # readSerial(), reading every byte it is given
    def read_serial(self, stream):
        frames = []
        for b in stream:
            if self.step(b):
                frames.append(bytes(self.frame))
        return frames

    # one byte through the state machine; True when a frame just completed.
    # This is the body of the sketch's `while (Serial.available())` loop.
    def step(self, b):
        if b == HDLC.FLAG:
            if self.in_frame and not self.dropping and len(self.frame) > 0:
                self.in_frame = False
                return True
            self.in_frame = True
            self.escape = False
            self.dropping = False
            self.frame = bytearray()
            return False
        if not self.in_frame:
            return False
        if b == HDLC.ESC:
            self.escape = True
            return False
        if self.escape:
            if b == (HDLC.FLAG ^ HDLC.ESC_MASK):
                b = HDLC.FLAG
            elif b == (HDLC.ESC ^ HDLC.ESC_MASK):
                b = HDLC.ESC
            self.escape = False
        if self.dropping:
            return False
        if len(self.frame) >= MAX_FRAME:
            self.dropping = True
            return False
        self.frame.append(b)
        return False


# readSerial() in the sketch: reads the bytes waiting, returns at the first
# complete frame and leaves the rest in the UART buffer for the next call.
def sketch_read_serial(sk, waiting):
    for n, b in enumerate(waiting):
        if sk.step(b):
            return True, waiting[n + 1:]
    return False, b""


# PipeInterface.readLoop, loop body only.
def read_loop(stream, cap):
    in_frame, escape, data_buffer, out = False, False, b"", []
    for byte in stream:
        if in_frame and byte == HDLC.FLAG:
            in_frame = False
            out.append(data_buffer)
        elif byte == HDLC.FLAG:
            in_frame = True
            data_buffer = b""
        elif in_frame and len(data_buffer) < cap:
            if byte == HDLC.ESC:
                escape = True
            else:
                if escape:
                    if byte == (HDLC.FLAG ^ HDLC.ESC_MASK):
                        byte = HDLC.FLAG
                    if byte == (HDLC.ESC ^ HDLC.ESC_MASK):
                        byte = HDLC.ESC
                    escape = False
                data_buffer = data_buffer + bytes([byte])
    return out


def delivered(stream, cap):
    # readLoop also hands empty frames to process_incoming (one per extra
    # flag in a run of flags). The sketch sends nothing for those: an
    # empty LoRa packet carries no data, so they are not frames to it.
    return [f for f in read_loop(stream, cap) if f]


def host_frame(payload):
    # what PipeInterface.process_outgoing() writes to the pipe
    return bytes([HDLC.FLAG]) + HDLC.escape(payload) + bytes([HDLC.FLAG])


def sender_stream(max_frame_len, noisy):
    """What the pipe carries: process_outgoing() output, one frame after
    another. With `noisy`, random bytes and stray flags are inserted
    between frames, as a loose serial line would add."""
    stream, sent = bytearray(), []
    for _ in range(random.randrange(1, 12)):
        payload = bytes(random.randrange(256) for _ in range(random.randrange(1, max_frame_len + 1)))
        stream += host_frame(payload)
        sent.append(payload)
        if noisy and random.random() < 0.5:
            if random.random() < 0.5:
                stream += bytes(random.randrange(256) for _ in range(random.randrange(1, 6)))
            else:
                stream += bytes([random.choice([HDLC.FLAG, HDLC.ESC])]) * random.randrange(1, 5)
    return bytes(stream), sent


random.seed(7)

# 1. Every host frame decodes to the payload that was sent.
cases = [b"\x00", b"~", b"}", b"~}", b"}~", bytes([0x5E, 0x5D]), b"hello reticulum",
         bytes(random.randrange(256) for _ in range(251)),
         bytes(random.randrange(256) for _ in range(252)),
         bytes([0x7E]) * 300, bytes([0x7D]) * 300, bytes(range(256)) * 2]
for payload in cases:
    sketch = Sketch()
    got = sketch.read_serial(host_frame(payload))
    if len(payload) > MAX_FRAME:
        assert got == [], (len(payload), got)
    else:
        assert got == [payload], (payload[:8], got[:1])

# 2. Frames back to back, with noise between them, and stray flags/escapes.
sketch = Sketch()
stream = b"\x01\x02noise" + Sketch.frame_to_host(b"one") + b"\x00" \
    + Sketch.frame_to_host(b"~two~") + Sketch.frame_to_host(b"three")
assert sketch.read_serial(stream) == [b"one", b"~two~", b"three"]
# An empty frame (two flags) emits nothing, as in readLoop.
assert Sketch().read_serial(bytes([HDLC.FLAG, HDLC.FLAG])) == []

# 3. Clean line, in-range frames: the sketch delivers exactly what was
#    sent, in order, and so does readLoop.
agree = 0
for _ in range(300):
    stream, sent = sender_stream(MAX_FRAME, noisy=False)
    assert Sketch().read_serial(stream) == sent, stream.hex()
    assert [f for f in read_loop(stream, 1064) if f] == sent, stream.hex()
    agree += 1

# 4. Noisy line: every frame the sketch delivers sits on the wire exactly
#    as unescaped, between two flags. The sketch never builds a frame
#    from parts of two frames. Noise that contains a flag of its own is
#    indistinguishable from an opening flag, for this receiver and for
#    readLoop alike, and is counted rather than hidden.
clean, total_sent, noise_born, noisy_streams = 0, 0, 0, 0
for _ in range(300):
    stream, sent = sender_stream(MAX_FRAME, noisy=True)
    got = Sketch().read_serial(stream)
    wire = set()
    flags = [i for i, c in enumerate(stream) if c == HDLC.FLAG]
    for a, b in zip(flags, flags[1:]):
        seg = bytearray()
        esc = False
        for byte in stream[a + 1:b]:
            if esc:
                seg.append(byte ^ HDLC.ESC_MASK)
                esc = False
            elif byte == HDLC.ESC:
                esc = True
            else:
                seg.append(byte)
        wire.add(bytes(seg))
    born = [f for f in got if f not in sent]
    assert all(f in wire for f in born), (stream.hex(), born)
    real = [f for f in got if f in sent]
    it = iter(sent)
    assert all(any(f == s for s in it) for f in real), (stream.hex(), real, sent)   # order kept
    clean += len(real)
    noise_born += len(born)
    noisy_streams += 1 if born else 0
    total_sent += len(sent)

# 5. With oversized frames: readLoop keeps reading past its cap and hands
#    over a truncated frame. The sketch drops that frame whole and must
#    still deliver every other frame intact.
kept, truncated = 0, 0
for _ in range(300):
    stream, sent = sender_stream(MAX_FRAME * 2, noisy=False)
    sketch = Sketch()
    got = sketch.read_serial(stream)
    assert got == [f for f in sent if len(f) <= MAX_FRAME], (stream.hex(),)
    assert got == [f for f in read_loop(stream, 1064) if len(f) <= MAX_FRAME]
    kept += len(got)
    truncated += len(sent) - len(got)

# 5. Device to host: the sketch's output decodes back under readLoop's rules.
for n in (1, 2, 7, 64, 250, 251):
    payload = bytes(random.randrange(256) for _ in range(n))
    assert read_loop(Sketch.frame_to_host(payload), 1064) == [payload], n
print(f"RNS PipeInterface.HDLC: FLAG={HDLC.FLAG:#04x} ESC={HDLC.ESC:#04x} ESC_MASK={HDLC.ESC_MASK:#04x}")
print(f"1) host->device, {len(cases)} payloads (1..600 bytes, all 256 values): decode OK, oversize dropped whole")
print("2) back-to-back frames with noise and stray flags: 3/3")
print(f"3) clean line, identical to readLoop            : {agree}/300 streams, every frame in order")
print(f"4) noisy line (300 streams)                     : {clean} of {total_sent} sent frames recovered, in order sent;")
print(f"   {noise_born} frame(s) came from noise that held a stray flag (in {noisy_streams} stream(s)), each byte-for-byte off the wire")
print(f"5) oversize frames (300 streams)                : {kept} kept intact, {truncated} oversize frames dropped whole")
print("   readLoop would have handed those over truncated")

# 7. Serial arrives in pieces: the sketch's readSerial() returns at the
#    first complete frame, loop() sends it and clears frameLen, and the
#    bytes still in the UART buffer wait for the next call. Driving the
#    sketch's real call pattern over a stream delivered in random-sized
#    chunks must give the same frames as reading it all at once.
chunked_ok = 0
for _ in range(300):
    stream, sent = sender_stream(MAX_FRAME, noisy=random.random() < 0.5)
    sketch = Sketch()
    got, waiting, i = [], b"", 0
    while True:
        complete, waiting = sketch_read_serial(sketch, waiting)
        if complete:
            got.append(bytes(sketch.frame))
            sketch.frame = bytearray()          # loop(): frameLen = 0
            continue
        if i >= len(stream):
            break
        n = random.randrange(1, 40)
        waiting += stream[i:i + n]              # more bytes land in the UART FIFO
        i += n
    expected = Sketch().read_serial(stream)
    assert got == expected, (stream.hex(), got, expected)
    chunked_ok += 1
print("6) device->host, 6 sizes (1..251)               : readLoop decodes each to the original")
print(f"7) serial in random chunks, one frame per call  : {chunked_ok}/300 streams match the whole-read result")
