// Reticulum pipe bridge for the RFM95 LoRa sketches in this repository.
//
// An RNS PipeInterface starts a program and talks to it over stdin/stdout
// using simplified HDLC framing:
//
//   0x7E | payload with 0x7E and 0x7D escaped | 0x7E
//
// RNS/Interfaces/PipeInterface.py, class HDLC:
//   FLAG = 0x7E, ESC = 0x7D, ESC_MASK = 0x20
//
// This sketch is that program for a board that cannot run a subprocess: it
// reads HDLC frames from USB serial and sends each payload as one LoRa
// packet, and writes every received LoRa packet back as one HDLC frame.
// It never looks inside a payload. Encryption, addressing and meshing are
// Reticulum's job on the host.
//
// Radio setup is the same as Scenario (1): RH_RF95, CS 26, RST 12, INT 25,
// 433.0 MHz. Serial is 115200 like the other sketches.

#include <SPI.h>
#include <RH_RF95.h>

#define RFM95_CS 26
#define RFM95_RST 12
#define RFM95_INT 25

#define RF95_FREQ 433.0

RH_RF95 rf95(RFM95_CS, RFM95_INT);

// PipeInterface.HDLC
const uint8_t HDLC_FLAG = 0x7E;
const uint8_t HDLC_ESC = 0x7D;
const uint8_t HDLC_ESC_MASK = 0x20;

// RH_RF95_MAX_MESSAGE_LEN = FIFO (255) - RadioHead header (4).
// A longer frame is dropped whole, never cut: Reticulum would reject a
// truncated packet anyway.
const uint16_t MAX_FRAME = RH_RF95_MAX_MESSAGE_LEN;

uint8_t frame[MAX_FRAME];
uint16_t frameLen = 0;
bool inFrame = false;
bool escape = false;
bool dropping = false;      // inside a frame that already overflowed

void writeEscaped(uint8_t b) {
  if (b == HDLC_FLAG || b == HDLC_ESC) {
    Serial.write(HDLC_ESC);
    Serial.write(b ^ HDLC_ESC_MASK);
  } else {
    Serial.write(b);
  }
}

void sendFrameToHost(const uint8_t* data, uint8_t len) {
  Serial.write(HDLC_FLAG);
  for (uint8_t i = 0; i < len; i++) writeEscaped(data[i]);
  Serial.write(HDLC_FLAG);
}

// Returns true when a complete payload is waiting in frame[0..frameLen).
// Like PipeInterface.readLoop: a frame ends at its closing flag and
// in_frame goes false, so anything before the next flag is not data.
bool readSerial() {
  while (Serial.available()) {
    uint8_t b = Serial.read();

    if (b == HDLC_FLAG) {
      if (inFrame && !dropping && frameLen > 0) {
        inFrame = false;
        return true;
      }
      // Opening flag, or a closing flag after a dropped/empty frame.
      inFrame = true;
      escape = false;
      dropping = false;
      frameLen = 0;
      continue;
    }
    if (!inFrame) continue;          // line noise between frames

    if (b == HDLC_ESC) {
      escape = true;
      continue;
    }
    if (escape) {
      if (b == (HDLC_FLAG ^ HDLC_ESC_MASK)) b = HDLC_FLAG;
      else if (b == (HDLC_ESC ^ HDLC_ESC_MASK)) b = HDLC_ESC;
      // Any other escaped byte is passed through unchanged.
      escape = false;
    }

    if (dropping) continue;
    if (frameLen >= MAX_FRAME) {
      dropping = true;
      continue;
    }
    frame[frameLen++] = b;
  }
  return false;
}

void setup() {
  pinMode(RFM95_RST, OUTPUT);
  digitalWrite(RFM95_RST, HIGH);

  Serial.begin(115200);
  // No `while (!Serial)`: on an ESP32 that only waits for a host to open
  // the port, and a headless node must keep relaying without one.
  // The host's PipeInterface respawns the command until frames arrive.

  digitalWrite(RFM95_RST, LOW);
  delay(10);
  digitalWrite(RFM95_RST, HIGH);
  delay(10);

  while (!rf95.init()) {
    delay(500);                      // radio not answering: keep trying
  }
  rf95.setFrequency(RF95_FREQ);
  rf95.setTxPower(18);

  rf95.setModeRx();
}

void loop() {
  // Host -> radio
  if (readSerial()) {
    uint16_t len = frameLen;
    frameLen = 0;
    if (len > 0 && len <= MAX_FRAME) {
      rf95.send(frame, (uint8_t)len);
      rf95.waitPacketSent();         // RadioHead puts the radio back in Rx
    }
  }

  // Radio -> host
  if (rf95.available()) {
    uint8_t buf[RH_RF95_MAX_MESSAGE_LEN];
    uint8_t len = sizeof(buf);
    if (rf95.recv(buf, &len) && len > 0) {
      sendFrameToHost(buf, len);
    }
  }
}
