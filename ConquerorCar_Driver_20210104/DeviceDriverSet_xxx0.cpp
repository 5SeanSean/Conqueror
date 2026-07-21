/*
 * ELEGOO Conqueror Robot Tank — DeviceDriverSet_xxx0.cpp
 * Modified: smooth non-blocking servo, flash-optimized for Uno R3.
 * Removed: IRrecv (saves ~1.5KB)
 * Kept:    Ultrasonic for N=21 telemetry
 */
#include "DeviceDriverSet_xxx0.h"
#include <avr/wdt.h>

static void delay_xxx(uint16_t _ms)
{
  wdt_reset();
  for (unsigned long i = 0; i < _ms; i++) delay(1);
}

/* ---- RBG LED ---- */
static uint32_t Color(uint8_t r, uint8_t g, uint8_t b)
{ return (((uint32_t)r << 16) | ((uint32_t)g << 8) | b); }

void DeviceDriverSet_RBGLED::DeviceDriverSet_RBGLED_xxx(uint16_t Duration, uint8_t Traversal_Number, CRGB colour)
{
  if (NUM_LEDS < Traversal_Number) Traversal_Number = NUM_LEDS;
  for (int n = 0; n < Traversal_Number; n++) { leds[n] = colour; FastLED.show(); delay_xxx(Duration); }
}
void DeviceDriverSet_RBGLED::DeviceDriverSet_RBGLED_Init(uint8_t set_Brightness)
{ FastLED.addLeds<NEOPIXEL, PIN_RBGLED>(leds, NUM_LEDS); FastLED.setBrightness(set_Brightness); }
void DeviceDriverSet_RBGLED::DeviceDriverSet_RBGLED_Color(uint8_t LED_s, uint8_t r, uint8_t g, uint8_t b)
{
  if (LED_s > NUM_LEDS) return;
  if (LED_s == NUM_LEDS) FastLED.showColor(Color(r, g, b));
  else leds[LED_s] = Color(r, g, b);
  FastLED.show();
}

/* ---- Key ---- */
uint8_t DeviceDriverSet_Key::keyValue = 0;
static void attachPinChangeInterrupt_GetKeyValue(void)
{
  DeviceDriverSet_Key Key;
  static uint32_t t = 0; static uint8_t v = 0;
  if ((millis() - t) > 500) { v++; t = millis(); if (v > keyValue_Max) v = 0; Key.keyValue = v; }
}
void DeviceDriverSet_Key::DeviceDriverSet_Key_Init(void)
{ pinMode(PIN_Key, INPUT_PULLUP); attachInterrupt(0, attachPinChangeInterrupt_GetKeyValue, FALLING); }
void DeviceDriverSet_Key::DeviceDriverSet_key_Get(uint8_t *get_keyValue) { *get_keyValue = keyValue; }

/* ---- ITR20001 ---- */
bool DeviceDriverSet_ITR20001::DeviceDriverSet_ITR20001_Init(void)
{ pinMode(PIN_ITR20001xxxL,INPUT); pinMode(PIN_ITR20001xxxM,INPUT); pinMode(PIN_ITR20001xxxR,INPUT); return false; }
int DeviceDriverSet_ITR20001::DeviceDriverSet_ITR20001_getAnaloguexxx_L(void) { return analogRead(PIN_ITR20001xxxL); }
int DeviceDriverSet_ITR20001::DeviceDriverSet_ITR20001_getAnaloguexxx_M(void) { return analogRead(PIN_ITR20001xxxM); }
int DeviceDriverSet_ITR20001::DeviceDriverSet_ITR20001_getAnaloguexxx_R(void) { return analogRead(PIN_ITR20001xxxR); }

/* ---- Voltage ---- */
void  DeviceDriverSet_Voltage::DeviceDriverSet_Voltage_Init(void) { pinMode(PIN_Voltage, INPUT); }
float DeviceDriverSet_Voltage::DeviceDriverSet_Voltage_getAnalogue(void)
{ float v = analogRead(PIN_Voltage) * 0.0375f; return v + (v * 0.08f); }

/* ---- Motor ---- */
void DeviceDriverSet_Motor::DeviceDriverSet_Motor_Init(void)
{ pinMode(PIN_Motor_PWMA,OUTPUT); pinMode(PIN_Motor_PWMB,OUTPUT);
  pinMode(PIN_Motor_AIN_1,OUTPUT); pinMode(PIN_Motor_BIN_1,OUTPUT); pinMode(PIN_Motor_STBY,OUTPUT); }
void DeviceDriverSet_Motor::DeviceDriverSet_Motor_control(
  boolean dA, uint8_t sA, boolean dB, uint8_t sB, boolean en)
{
  if (en != control_enable) { digitalWrite(PIN_Motor_STBY, LOW); return; }
  digitalWrite(PIN_Motor_STBY, HIGH);
  switch (dA) {
    case direction_just: digitalWrite(PIN_Motor_AIN_1,HIGH); analogWrite(PIN_Motor_PWMA,sA); break;
    case direction_back: digitalWrite(PIN_Motor_AIN_1,LOW);  analogWrite(PIN_Motor_PWMA,sA); break;
    default:             analogWrite(PIN_Motor_PWMA,0); digitalWrite(PIN_Motor_STBY,LOW);    break;
  }
  switch (dB) {
    case direction_just: digitalWrite(PIN_Motor_BIN_1,HIGH); analogWrite(PIN_Motor_PWMB,sB); break;
    case direction_back: digitalWrite(PIN_Motor_BIN_1,LOW);  analogWrite(PIN_Motor_PWMB,sB); break;
    default:             analogWrite(PIN_Motor_PWMB,0); digitalWrite(PIN_Motor_STBY,LOW);    break;
  }
}

/* ---- Ultrasonic (kept for N=21 telemetry) ---- */
void DeviceDriverSet_ULTRASONIC::DeviceDriverSet_ULTRASONIC_Init(void)
{ pinMode(ECHO_PIN,INPUT); pinMode(TRIG_PIN,OUTPUT); }
void DeviceDriverSet_ULTRASONIC::DeviceDriverSet_ULTRASONIC_Get(uint16_t *out)
{
  digitalWrite(TRIG_PIN,LOW);  delayMicroseconds(2);
  digitalWrite(TRIG_PIN,HIGH); delayMicroseconds(10);
  digitalWrite(TRIG_PIN,LOW);
  // Bounded timeout — CRITICAL. pulseIn() defaults to a 1-SECOND wait, so a
  // no-echo / out-of-range read would freeze the whole loop for up to 1s
  // (servo glide + gyro integration + heartbeat all stall → head shake and a
  // giant yaw jump). 150 cm ≈ 8.7 ms round-trip, so 12 ms covers full range and
  // returns 0 quickly when there is no echo.
  unsigned long echo = pulseIn(ECHO_PIN, HIGH, 12000UL);
  unsigned int d = (unsigned int)(echo / 58);
  *out = (d > 150) ? 150 : d;   // 0 = no echo → the host filters it out
}

/* ====================================================================
 * SERVO — smooth non-blocking driver
 * ==================================================================== */
float DeviceDriverSet_Servo::_clamp(float v, float lo, float hi)
{ if (v < lo) return lo; if (v > hi) return hi; return v; }

unsigned int DeviceDriverSet_Servo::_angleToUs(float angle)
{ return (unsigned int)(SERVO_US_MIN + (_clamp(angle,0,180)/180.0f)*(SERVO_US_MAX-SERVO_US_MIN)); }

void DeviceDriverSet_Servo::DeviceDriverSet_Servo_Init(unsigned int Position_angle)
{
  float s = _clamp((float)Position_angle, 0, 180);
  _servo_z.attach(PIN_Servo_z, SERVO_US_MIN, SERVO_US_MAX);
  _servo_y.attach(PIN_Servo_y, SERVO_US_MIN, SERVO_US_MAX);
  _cur_z = _tgt_z = _clamp(s + SERVO_PAN_TRIM, SERVO_PAN_MIN, SERVO_PAN_MAX);
  _cur_y = _tgt_y = _clamp(s + SERVO_TILT_TRIM, SERVO_TILT_MIN, SERVO_TILT_MAX);
  _vel_z = _vel_y = 0.0f;
  _servo_z.writeMicroseconds(_angleToUs(_cur_z));
  _servo_y.writeMicroseconds(_angleToUs(_cur_y));
  _lastUpdateMs = millis();
  delay(300);
}

void DeviceDriverSet_Servo::DeviceDriverSet_Servo_update(void)
{
  unsigned long now = millis();
  unsigned long elapsed = now - _lastUpdateMs;
  if (elapsed < SERVO_UPDATE_MS) return;
  // Cap dt to 50ms — if something blocked the loop (MPU calibration, etc.)
  // we don't want a huge step on the next tick that causes a lurch.
  if (elapsed > 50) elapsed = 50;
  float dt = elapsed / 1000.0f;
  _lastUpdateMs = now;
  float ms = SERVO_MAX_DEG_PER_SEC * dt;

  // ---- pan (z) ----
  if (_vel_z != 0.0f) _tgt_z = _clamp(_tgt_z + _vel_z*dt, SERVO_PAN_MIN,  SERVO_PAN_MAX);
  float ez = _tgt_z - _cur_z;
  if (ez >  ms) ez =  ms; if (ez < -ms) ez = -ms;
  _cur_z = _clamp(_cur_z + ez, SERVO_PAN_MIN, SERVO_PAN_MAX);
  float remZ = _tgt_z - _cur_z; if (remZ < 0) remZ = -remZ;
  bool moveZ = (_vel_z != 0.0f) || (remZ > SERVO_SETTLE_DEG);
  _updateAxis(_servo_z, PIN_Servo_z, _cur_z, moveZ, _att_z, _idleZ, now, SERVO_DETACH_PAN);

  // ---- tilt (y) ----
  if (_vel_y != 0.0f) _tgt_y = _clamp(_tgt_y + _vel_y*dt, SERVO_TILT_MIN, SERVO_TILT_MAX);
  float ey = _tgt_y - _cur_y;
  if (ey >  ms) ey =  ms; if (ey < -ms) ey = -ms;
  _cur_y = _clamp(_cur_y + ey, SERVO_TILT_MIN, SERVO_TILT_MAX);
  float remY = _tgt_y - _cur_y; if (remY < 0) remY = -remY;
  bool moveY = (_vel_y != 0.0f) || (remY > SERVO_SETTLE_DEG);
  _updateAxis(_servo_y, PIN_Servo_y, _cur_y, moveY, _att_y, _idleY, now, SERVO_DETACH_TILT);
}

void DeviceDriverSet_Servo::_updateAxis(Servo &sv, uint8_t pin, float cur,
                                        bool moving, bool &attached,
                                        unsigned long &idleSince,
                                        unsigned long now, uint8_t detachEnable)
{
  if (moving) {
    if (!attached) { sv.attach(pin, SERVO_US_MIN, SERVO_US_MAX); attached = true; }
    sv.writeMicroseconds(_angleToUs(cur));
    idleSince = 0;                    // reset the idle clock while in motion
    return;
  }
  if (!detachEnable) {                // release disabled → hold actively as before
    if (!attached) { sv.attach(pin, SERVO_US_MIN, SERVO_US_MAX); attached = true; }
    sv.writeMicroseconds(_angleToUs(cur));
    return;
  }
  if (idleSince == 0) idleSince = now;                 // arrived — start settle timer
  if (attached && (now - idleSince) >= SERVO_IDLE_DETACH_MS) {
    sv.detach(); attached = false;                     // relax → stop the buzz
  } else if (attached) {
    sv.writeMicroseconds(_angleToUs(cur));             // keep holding until release
  }
  // when detached, send nothing — the servo sits quiet
}

void DeviceDriverSet_Servo::DeviceDriverSet_Servo_setTarget(uint8_t axis, float angle)
{
  if (axis==1) _tgt_z = _clamp(angle, SERVO_PAN_MIN,  SERVO_PAN_MAX);
  if (axis==2) _tgt_y = _clamp(angle, SERVO_TILT_MIN, SERVO_TILT_MAX);
}
float DeviceDriverSet_Servo::DeviceDriverSet_Servo_getAngle(uint8_t axis)
{ if (axis==1) return _cur_z; if (axis==2) return _cur_y; return 0.0f; }

void DeviceDriverSet_Servo::DeviceDriverSet_Servo_setVelocity(uint8_t axis, float deg)
{
  if (axis==1) { _vel_z=deg; if(deg==0.0f) _tgt_z=_cur_z; }
  if (axis==2) { _vel_y=deg; if(deg==0.0f) _tgt_y=_cur_y; }
}
void DeviceDriverSet_Servo::DeviceDriverSet_Servo_controls(uint8_t Servo, unsigned int pos)
{
  if (Servo==1||Servo==3) DeviceDriverSet_Servo_setTarget(1,(float)pos);
  if (Servo==2||Servo==3) DeviceDriverSet_Servo_setTarget(2,(float)pos);
}
void DeviceDriverSet_Servo::DeviceDriverSet_Servo_control(unsigned int pos)
{ DeviceDriverSet_Servo_setTarget(1,(float)pos); }