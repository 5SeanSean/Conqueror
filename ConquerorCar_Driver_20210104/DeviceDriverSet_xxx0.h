/*
 * ELEGOO Conqueror Robot Tank — DeviceDriverSet_xxx0.h
 * Modified: smooth non-blocking servo, flash-optimized for Uno R3.
 * Removed: IRrecv class (saves ~1.5KB — IRremote library no longer linked)
 * Kept:    ULTRASONIC (for telemetry via N=21 command to official app)
 */
#ifndef _DeviceDriverSet_xxx0_H_
#define _DeviceDriverSet_xxx0_H_

#define _Test_DeviceDriverSet 0

/* ---- RBG LED ---- */
#include "FastLED.h"
class DeviceDriverSet_RBGLED
{
public:
  void DeviceDriverSet_RBGLED_Init(uint8_t set_Brightness);
  void DeviceDriverSet_RBGLED_xxx(uint16_t Duration, uint8_t Traversal_Number, CRGB colour);
  void DeviceDriverSet_RBGLED_Color(uint8_t LED_s, uint8_t r, uint8_t g, uint8_t b);
public:
#define PIN_RBGLED 4
#define NUM_LEDS 1
  CRGB leds[NUM_LEDS];
};

/* ---- Key ---- */
class DeviceDriverSet_Key
{
public:
  void DeviceDriverSet_Key_Init(void);
  void DeviceDriverSet_key_Get(uint8_t *get_keyValue);
public:
#define PIN_Key 2
#define keyValue_Max 4
  static uint8_t keyValue;
};

/* ---- ITR20001 (line tracking sensors — kept for LeaveTheGround detection) ---- */
class DeviceDriverSet_ITR20001
{
public:
  bool DeviceDriverSet_ITR20001_Init(void);
  int  DeviceDriverSet_ITR20001_getAnaloguexxx_L(void);
  int  DeviceDriverSet_ITR20001_getAnaloguexxx_M(void);
  int  DeviceDriverSet_ITR20001_getAnaloguexxx_R(void);
private:
#define PIN_ITR20001xxxL A2
#define PIN_ITR20001xxxM A1
#define PIN_ITR20001xxxR A0
};

/* ---- Voltage ---- */
class DeviceDriverSet_Voltage
{
public:
  void  DeviceDriverSet_Voltage_Init(void);
  float DeviceDriverSet_Voltage_getAnalogue(void);
private:
#define PIN_Voltage A3
};

/* ---- Motor ---- */
class DeviceDriverSet_Motor
{
public:
  void DeviceDriverSet_Motor_Init(void);
  void DeviceDriverSet_Motor_control(boolean direction_A, uint8_t speed_A,
                                     boolean direction_B, uint8_t speed_B,
                                     boolean controlED);
private:
#define PIN_Motor_PWMA  5
#define PIN_Motor_PWMB  6
#define PIN_Motor_BIN_1 8
#define PIN_Motor_AIN_1 7
#define PIN_Motor_STBY  3
public:
#define speed_Max       255
#define direction_just  true
#define direction_back  false
#define direction_void  3
#define control_enable  true
#define control_disable false
};

/* ---- Ultrasonic (kept for telemetry — N=21 command) ---- */
class DeviceDriverSet_ULTRASONIC
{
public:
  void DeviceDriverSet_ULTRASONIC_Init(void);
  void DeviceDriverSet_ULTRASONIC_Get(uint16_t *ULTRASONIC_Get);
private:
#define TRIG_PIN     13
#define ECHO_PIN     12
#define MAX_DISTANCE 200
};

/* ====================================================================
 * Servo — smooth non-blocking pan/tilt driver
 *
 * Servo_z (pin 10) = PAN  (horizontal, 0–180°)
 * Servo_y (pin 11) = TILT (vertical,  30–110°)
 *
 * Both servos stay permanently attached after Init().
 * No delay() in any code path.
 *
 * Call update() every loop() tick — it is non-blocking and fires
 * the hardware write at SERVO_UPDATE_MS (20 ms = 50 Hz).
 *
 * Tuning constants:
 *   SERVO_MAX_DEG_PER_SEC  max slew speed  (raise = snappier, lower = smoother)
 *   SERVO_UPDATE_MS        update interval (keep at 20 for SG90)
 * ==================================================================== */
#include <Servo.h>

#define PIN_Servo_z  10
#define PIN_Servo_y  11

// Pan angle: lower = head aims LEFT, higher = head aims RIGHT (SERVO_CENTER=forward).
// Tilt angle: lower = head aims UP, higher = head aims DOWN.
#define SERVO_PAN_MIN          0
#define SERVO_PAN_MAX        150   // was 180 — cap RIGHT travel so it no longer
                                   //           swings further right than it can left
#define SERVO_TILT_MIN        0
#define SERVO_TILT_MAX       135   // was 110 — raise DOWN limit so the head tilts lower
#define SERVO_CENTER          90
// Boot/neutral pan = SERVO_CENTER + this. Higher = aims RIGHT, lower = aims LEFT.
// Lowered from 34 so the default pose is further LEFT.
#define SERVO_PAN_TRIM        34
// Boot/neutral tilt = SERVO_CENTER + this, clamped to SERVO_TILT_MAX. Higher =
// aims DOWN. With MAX now 135 the neutral (90+40=130) also sits lower (was 110).
#define SERVO_TILT_TRIM       40


#define SERVO_MAX_DEG_PER_SEC 120.0f
#define SERVO_UPDATE_MS        20
#define SERVO_US_MIN          500
#define SERVO_US_MAX         2400

// Idle-detach: once an axis has held still for this long, stop pulsing it so a
// hunting analog servo relaxes and goes quiet (this is the fix for the buzz that
// creeps in during live mode and clears when you move the head). It re-attaches
// instantly on the next move command. Tilt holds the head against gravity, so if
// the head droops while idle set SERVO_DETACH_TILT to 0 to keep tilt driven.
#define SERVO_IDLE_DETACH_MS  600     // stillness before a servo is released
#define SERVO_SETTLE_DEG      0.5f    // within this of target = "arrived"
#define SERVO_DETACH_PAN      1       // 1 = release pan when idle (always safe)
#define SERVO_DETACH_TILT     1       // 1 = release tilt when idle (may droop)

class DeviceDriverSet_Servo
{
public:
  void DeviceDriverSet_Servo_Init(unsigned int Position_angle);

  // Call every loop() tick — non-blocking
  void  DeviceDriverSet_Servo_update(void);

  // Set absolute target; servo glides there smoothly
  // axis: 1 = pan (z), 2 = tilt (y)
  void  DeviceDriverSet_Servo_setTarget(uint8_t axis, float angle);

  // Read current real angle (for YOLO error feedback)
  float DeviceDriverSet_Servo_getAngle(uint8_t axis);

  // Continuous slew while button held; call with 0 to stop
  // axis: 1 = pan (z), 2 = tilt (y)
  void  DeviceDriverSet_Servo_setVelocity(uint8_t axis, float degPerSec);

  // Legacy wrapper — non-blocking, backwards compatible
  // Servo: 1/3 = pan(z), 2/3 = tilt(y)
  void  DeviceDriverSet_Servo_controls(uint8_t Servo, unsigned int Position_angle);
  void  DeviceDriverSet_Servo_control(unsigned int Position_angle);

private:
  Servo _servo_z;
  Servo _servo_y;
  float _cur_z = SERVO_CENTER;
  float _cur_y = SERVO_CENTER;
  float _tgt_z = SERVO_CENTER;
  float _tgt_y = SERVO_CENTER;
  float _vel_z = 0.0f;
  float _vel_y = 0.0f;
  unsigned long _lastUpdateMs = 0;
  bool          _att_z = true, _att_y = true;   // is each servo pulsing right now?
  unsigned long _idleZ = 0, _idleY = 0;         // millis() when the axis went still (0 = moving)
  unsigned int  _angleToUs(float angle);
  float         _clamp(float v, float lo, float hi);
  // Drive one axis: writes the pulse while moving, releases it once idle.
  void _updateAxis(Servo &sv, uint8_t pin, float cur, bool moving,
                   bool &attached, unsigned long &idleSince,
                   unsigned long now, uint8_t detachEnable);
};

#endif