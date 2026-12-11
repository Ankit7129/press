/*
 * ADP810-500Pa digital differential pressure sensor (Aosong / ASAIR)
 * Datasheet: Datasheet ADP810-Digital.pdf v1.3
 * Protocol verified against Linux kernel driver (drivers/iio/pressure/adp810.c)
 *
 * Interface : I2C, address 0x25, 100 kHz
 * Command   : 0x372D (triggered measurement, ~10 ms)
 * Wiring    : SCL -> A5, SDA -> A4, VDD -> 5V, GND -> GND (Arduino Uno)
 *
 * Output    : pressure in Pa / inH2O, temperature in C, CRC check status
 * Serial    : 115200 baud (~30-50 readings/sec, near sensor limit)
 */

#include <Wire.h>

const uint8_t SENSOR_ADDR = 0x25;
const uint8_t CMD_MSB = 0x37;  // triggered measurement command 0x372D
const uint8_t CMD_LSB = 0x2D;

unsigned long loopDelay = 10;  // sampling interval in ms; change live via "RATE:<ms>" (5..2000)

// CRC-8: poly 0x31 (x^8+x^5+x^4+1), init 0xFF, no reflection, xorout 0x00
// Datasheet check vector: CRC(0xBEEF) = 0x92
uint8_t crc8(const uint8_t *data, uint8_t len) {
  uint8_t crc = 0xFF;
  for (uint8_t i = 0; i < len; i++) {
    crc ^= data[i];
    for (uint8_t b = 0; b < 8; b++) {
      crc = (crc & 0x80) ? (uint8_t)((crc << 1) ^ 0x31) : (uint8_t)(crc << 1);
    }
  }
  return crc;
}

// Big-endian 16-bit, interpreted as signed (two's complement)
int16_t be16(const uint8_t *p) {
  return (int16_t)((uint16_t)p[0] << 8 | p[1]);
}

void setup() {
  Serial.begin(115200);
  Wire.begin();
  Wire.setClock(100000);   // sensor spec: 100 kHz max
  delay(100);              // sensor power-up time ~25 ms
  Serial.println(F("ADP810-500Pa differential pressure sensor ready"));
}

void loop() {
  // 0) Check for incoming RATE:<ms> command (non-blocking, from dashboard)
  while (Serial.available()) {
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();
    if (cmd.startsWith("RATE:")) {
      int v = cmd.substring(5).toInt();
      if (v >= 5 && v <= 2000) loopDelay = (unsigned long)v;
    }
  }

  // 1) Send 16-bit command 0x372D -> starts DP + temperature measurement
  Wire.beginTransmission(SENSOR_ADDR);
  Wire.write(CMD_MSB);
  Wire.write(CMD_LSB);
  uint8_t err = Wire.endTransmission();
  if (err != 0) {
    Serial.println(F("I2C write failed - check wiring / address (0x25)"));
    delay(1000);
    return;
  }

  delay(10);   // measurement time (~10 ms per datasheet)

  // 2) Read 9 bytes: [DP msb, DP lsb, CRC] [Temp msb, Temp lsb, CRC] [Scale msb, Scale lsb, CRC]
  if (Wire.requestFrom((uint8_t)SENSOR_ADDR, (uint8_t)9) != 9) {
    Serial.println(F("I2C read failed - check wiring"));
    delay(1000);
    return;
  }
  uint8_t b[9];
  for (uint8_t i = 0; i < 9; i++) b[i] = Wire.read();

  // 3) Verify CRC of each 16-bit word
  bool crcOk = crc8(&b[0], 2) == b[2] &&
               crc8(&b[3], 2) == b[5] &&
               crc8(&b[6], 2) == b[8];

  int16_t dpRaw  = be16(&b[0]);                 // differential pressure, signed
  int16_t tRaw   = be16(&b[3]);                 // temperature, signed
  uint16_t scale = (uint16_t)be16(&b[6]);       // DP scale factor (60 Pa^-1 for 500Pa variant)

  // 4) Convert to physical values
  float pressurePa    = dpRaw / (float)scale;       // Pa
  float pressureInH2O = pressurePa / 249.0888;      // 1 inH2O = 249.0888 Pa
  float tempC         = tRaw / 200.0;               // temp scale = 200 /degC

  // 5) Print
  Serial.print(F("Pressure: "));
  Serial.print(pressurePa, 2);
  Serial.print(F(" Pa ("));
  Serial.print(pressureInH2O, 3);
  Serial.print(F(" inH2O)   Temp: "));
  Serial.print(tempC, 1);
  Serial.print(F(" C   raw="));
  Serial.print(dpRaw);
  Serial.print(F(" scale="));
  Serial.print(scale);
  Serial.print(F("   CRC: "));
  Serial.println(crcOk ? F("OK") : F("FAIL"));

  delay(loopDelay);   // sampling interval (~10 ms measurement + this delay)
}
