/*
 * ELEGOO Conqueror Robot Tank — ApplicationFunctionSet_xxx0.cpp
 * Modified: smooth servo, flash-optimized for Uno R3.
 *
 * Removed (saves ~3KB total):
 *   - ApplicationFunctionSet_Tracking / Obstacle / Follow / IRrecv
 *   - DeviceDriverSet_IRrecv + IRremote library (~1.5KB)
 *   - All with-argument CMD overloads
 *   - CMD_VoiceControl, CMD_Trajectory, CMD_LEDCustom, CMD_LEDNumber
 *   - N=22 (trace), N=101 tracking/obstacle/follow mode switches
 *
 * Added (custom, not in stock firmware):
 *   - N=24 yaw telemetry — gyro-integrated heading for the PC-side sonar
 *
 * Kept for official app compatibility:
 *   - N=21 ultrasonic telemetry (CMD_UltrasoundModuleStatus_xxx0)
 *   - All motor/car/lighting/servo CMD handlers
 *   - Rocker mode, Standby, Key, RGB
 */
#include <stdio.h>
#include <string.h>
#include "ApplicationFunctionSet_xxx0.h"
#include "DeviceDriverSet_xxx0.h"
#include "ArduinoJson-v6.11.1.h"
#include "MPU6050_getdata.h"

#define _is_print 1

ApplicationFunctionSet Application_FunctionSet;

MPU6050_getdata          AppMPU6050getdata;
DeviceDriverSet_RBGLED   AppRBG_LED;
DeviceDriverSet_Key      AppKey;
DeviceDriverSet_ITR20001 AppITR20001;
DeviceDriverSet_Voltage  AppVoltage;
DeviceDriverSet_Motor    AppMotor;
DeviceDriverSet_ULTRASONIC AppULTRASONIC;
DeviceDriverSet_Servo    AppServo;

static boolean function_xxx(long x, long s, long e) { return (s <= x && x <= e); }

enum ConquerorCarMotionControl {
  Forward, Backward, Left, Right,
  LeftForward, LeftBackward, RightForward, RightBackward, stop_it
};
enum ConquerorCarFunctionalModel {
  Standby_mode, TraceBased_mode, ObstacleAvoidance_mode, Follow_mode, Rocker_mode,
  CMD_inspect,
  CMD_Programming_mode,
  CMD_ClearAllFunctions_Standby_mode,
  CMD_ClearAllFunctions_Programming_mode,
  CMD_MotorControl,
  CMD_CarControl_TimeLimit,
  CMD_CarControl_NoTimeLimit,
  CMD_MotorControl_Speed,
  CMD_ServoControl,
  CMD_LightingControl_TimeLimit,
  CMD_LightingControl_NoTimeLimit,
};
struct Application_xxx {
  ConquerorCarMotionControl   Motion_Control;
  ConquerorCarFunctionalModel Functional_Mode;
  unsigned long CMD_CarControl_Millis;
  unsigned long CMD_LightingControl_Millis;
};
Application_xxx Application_ConquerorCarxxx0;

/* forward declarations */
static bool ApplicationFunctionSet_ConquerorCarLeaveTheGround(void);
static void ApplicationFunctionSet_ConquerorCarLinearMotionControl(ConquerorCarMotionControl, uint8_t, uint8_t, uint8_t, uint8_t);
static void ApplicationFunctionSet_ConquerorCarMotionControl(ConquerorCarMotionControl, uint8_t);

/* ---- Init ---- */
void ApplicationFunctionSet::ApplicationFunctionSet_Init(void)
{
  // Link to the ESP32 bridge (its Serial2). Raised 9600 -> 115200 to cut
  // per-command serial time ~12x. MUST match Serial2.begin() in the ESP32
  // firmware (ESP32_CameraServer_AP) — flash BOTH boards together.
  Serial.begin(115200);
  AppVoltage.DeviceDriverSet_Voltage_Init();
  AppMotor.DeviceDriverSet_Motor_Init();
  AppServo.DeviceDriverSet_Servo_Init(90);
  AppKey.DeviceDriverSet_Key_Init();
  AppRBG_LED.DeviceDriverSet_RBGLED_Init(20);
  AppULTRASONIC.DeviceDriverSet_ULTRASONIC_Init();
  AppITR20001.DeviceDriverSet_ITR20001_Init();
  AppMPU6050getdata.MPU6050_dveInit();
  AppMPU6050getdata.MPU6050_calibration();
  while (Serial.read() >= 0) {}
  Application_ConquerorCarxxx0.Functional_Mode = Standby_mode;
}

/* ---- Leave-the-ground detection (uses ITR20001, cheap to keep) ---- */
static bool ApplicationFunctionSet_ConquerorCarLeaveTheGround(void)
{
  if (AppITR20001.DeviceDriverSet_ITR20001_getAnaloguexxx_R() > Application_FunctionSet.TrackingDetection_V &&
      AppITR20001.DeviceDriverSet_ITR20001_getAnaloguexxx_M() > Application_FunctionSet.TrackingDetection_V &&
      AppITR20001.DeviceDriverSet_ITR20001_getAnaloguexxx_L() > Application_FunctionSet.TrackingDetection_V)
  { Application_FunctionSet.Car_LeaveTheGround = false; return false; }
  else
  { Application_FunctionSet.Car_LeaveTheGround = true;  return true;  }
}

/* ---- Linear motion (gyro straight-line correction) ---- */
static void ApplicationFunctionSet_ConquerorCarLinearMotionControl(
  ConquerorCarMotionControl direction, uint8_t directionRecord,
  uint8_t speed, uint8_t Kp, uint8_t UpperLimit)
{
  static float Yaw, yaw_So = 0;
  static uint8_t en = 110;
  static unsigned long is_time;
  if (en != directionRecord || millis() - is_time > 10)
  {
    // Only reads a number that MPU6050_update() keeps up to date, so the motors don't have to be cut for it.
    AppMPU6050getdata.MPU6050_dveGetEulerAngles(&Yaw);
    is_time = millis();
  }
  if (en != directionRecord || !Application_FunctionSet.Car_LeaveTheGround)
  { en = directionRecord; yaw_So = Yaw; }
  int R = constrain((int)((Yaw - yaw_So)*Kp + speed), 10, UpperLimit);
  int L = constrain((int)((yaw_So - Yaw)*Kp + speed), 10, UpperLimit);
  if (direction == Forward)
    AppMotor.DeviceDriverSet_Motor_control(direction_just,R,direction_just,L,control_enable);
  else if (direction == Backward)
    AppMotor.DeviceDriverSet_Motor_control(direction_back,L,direction_back,R,control_enable);
}

/* ---- Motion control ---- */

/* Counter-rotating treads need much more torque than rolling ones: below
 * ~140/255 PWM one track fails to break static friction and the "spin"
 * degrades into a slow one-wheel pivot. Floor in-place turns so BOTH tracks
 * always move, at identical speed in opposite directions. Applies only to
 * Left/Right — flooring everything would break the gyro's small PWM
 * corrections in LinearMotionControl. */
#define SPIN_MIN_PWM 140

static void ApplicationFunctionSet_ConquerorCarMotionControl(ConquerorCarMotionControl dir, uint8_t spd)
{
  static uint8_t dr = 0;
  uint8_t Kp=10, UL=255;
  uint8_t spin = (spd > 0 && spd < SPIN_MIN_PWM) ? SPIN_MIN_PWM : spd;
  switch (Application_ConquerorCarxxx0.Functional_Mode) {
    case CMD_CarControl_TimeLimit: case CMD_CarControl_NoTimeLimit:
      Kp=2; break;          // full power allowed; was capped at 180 of 255
    default: break;
  }
  switch (dir) {
  case Forward:
    ApplicationFunctionSet_ConquerorCarLinearMotionControl(Forward,dr,spd,Kp,UL); dr=1; break;
  case Backward:
    ApplicationFunctionSet_ConquerorCarLinearMotionControl(Backward,dr,spd,Kp,UL); dr=2; break;
  case Left:          dr=3; AppMotor.DeviceDriverSet_Motor_control(direction_just,spin,direction_back,spin,control_enable); break;
  case Right:         dr=4; AppMotor.DeviceDriverSet_Motor_control(direction_back,spin,direction_just,spin,control_enable); break;
  case LeftForward:   dr=5; AppMotor.DeviceDriverSet_Motor_control(direction_just,spd,direction_just,spd/2,control_enable); break;
  case LeftBackward:  dr=6; AppMotor.DeviceDriverSet_Motor_control(direction_back,spd,direction_back,spd/2,control_enable); break;
  case RightForward:  dr=7; AppMotor.DeviceDriverSet_Motor_control(direction_just,spd/2,direction_just,spd,control_enable); break;
  case RightBackward: dr=8; AppMotor.DeviceDriverSet_Motor_control(direction_back,spd/2,direction_back,spd,control_enable); break;
  default:            dr=9; AppMotor.DeviceDriverSet_Motor_control(direction_void,0,direction_void,0,control_enable); break;
  }
}

/* ---- Sensor update — rate-limited to avoid blocking the servo loop ---- */
void ApplicationFunctionSet::ApplicationFunctionSet_SensorDataUpdate(void)
{
  static unsigned long sensorTick = 0;
  if (millis() - sensorTick < 50) return;  // run at 20Hz, not every loop tick
  sensorTick = millis();

  static uint8_t vn = 1;
  VoltageData_V = AppVoltage.DeviceDriverSet_Voltage_getAnalogue();
  if (VoltageData_V < VoltageDetection) { if (++vn==250){VoltageDetectionStatus=true;vn=0;} }
  else VoltageDetectionStatus = false;

  TrackingData_R = AppITR20001.DeviceDriverSet_ITR20001_getAnaloguexxx_R();
  TrackingDetectionStatus_R = function_xxx(TrackingData_R,TrackingDetection_S,TrackingDetection_E);
  TrackingData_M = AppITR20001.DeviceDriverSet_ITR20001_getAnaloguexxx_M();
  TrackingDetectionStatus_M = function_xxx(TrackingData_M,TrackingDetection_S,TrackingDetection_E);
  TrackingData_L = AppITR20001.DeviceDriverSet_ITR20001_getAnaloguexxx_L();
  TrackingDetectionStatus_L = function_xxx(TrackingData_L,TrackingDetection_S,TrackingDetection_E);
  ApplicationFunctionSet_ConquerorCarLeaveTheGround();
}

void ApplicationFunctionSet::ApplicationFunctionSet_Bootup(void)
{ Application_ConquerorCarxxx0.Functional_Mode = Standby_mode; }

/* ---- Lighting helper ---- */
static void CMD_Lighting(uint8_t seq, int8_t r, uint8_t g, uint8_t b)
{
  if      (seq==0) AppRBG_LED.DeviceDriverSet_RBGLED_Color(NUM_LEDS,r,g,b);
  else if (seq==1) AppRBG_LED.DeviceDriverSet_RBGLED_Color(3,r,g,b);
  else if (seq==2) AppRBG_LED.DeviceDriverSet_RBGLED_Color(2,r,g,b);
  else if (seq==3) AppRBG_LED.DeviceDriverSet_RBGLED_Color(1,r,g,b);
  else if (seq==4) AppRBG_LED.DeviceDriverSet_RBGLED_Color(0,r,g,b);
  else if (seq==5) AppRBG_LED.DeviceDriverSet_RBGLED_Color(4,r,g,b);
}

/* ---- RGB — disabled (no LED hardware present)
 * FastLED.show() disables interrupts for several ms on AVR, which corrupts
 * the Servo library's software PWM and causes servo twitch. Since there is
 * no LED on this build, all FastLED calls are suppressed entirely. ---- */
void ApplicationFunctionSet::ApplicationFunctionSet_RGB(void)
{
  // No LED hardware — do nothing.
}

/* ---- Rocker ---- */
void ApplicationFunctionSet::ApplicationFunctionSet_Rocker(void)
{
  if (Application_ConquerorCarxxx0.Functional_Mode == Rocker_mode)
    ApplicationFunctionSet_ConquerorCarMotionControl(Application_ConquerorCarxxx0.Motion_Control, 255);
}

/* ---- Servo single step ---- */
#define SERVO_STEP_DEG 8
void ApplicationFunctionSet::ApplicationFunctionSet_Servo(uint8_t s)
{
  float z = AppServo.DeviceDriverSet_Servo_getAngle(1);
  float y = AppServo.DeviceDriverSet_Servo_getAngle(2);
  switch (s) {
  case 1: y -= SERVO_STEP_DEG; break;
  case 2: y += SERVO_STEP_DEG; break;
  case 3: z += SERVO_STEP_DEG; break;
  case 4: z -= SERVO_STEP_DEG; break;
  case 5: z=90.0f; y=90.0f;    break;
  default: return;
  }
  AppServo.DeviceDriverSet_Servo_setTarget(1, constrain(z, SERVO_PAN_MIN,  SERVO_PAN_MAX));
  AppServo.DeviceDriverSet_Servo_setTarget(2, constrain(y, SERVO_TILT_MIN, SERVO_TILT_MAX));
}

/* ---- Servo smooth update — call every loop() tick ---- */
void ApplicationFunctionSet::ApplicationFunctionSet_ServoUpdate(void)
{ AppServo.DeviceDriverSet_Servo_update(); }

/* ---- IMU integrate — call every loop() tick (self-gates to ~200Hz) ---- */
void ApplicationFunctionSet::ApplicationFunctionSet_IMUUpdate(void)
{ AppMPU6050getdata.MPU6050_update(); }

/* ---- Standby ---- */
void ApplicationFunctionSet::ApplicationFunctionSet_Standby(void)
{
  if (Application_ConquerorCarxxx0.Functional_Mode != Standby_mode) return;
  ApplicationFunctionSet_ConquerorCarMotionControl(stop_it, 0);
  static bool is_ED=true; static uint8_t cout=0;
  if (is_ED) {
    static unsigned long ts;
    if (millis()-ts>20) {
      ts=millis();
      ApplicationFunctionSet_ConquerorCarLeaveTheGround() ? cout++ : (cout=0);
      if (cout>10) {
        is_ED=false;
        // MPU6050_calibration() blocks for ~1-2s.
        // Park servos at their current position and hold — no twitch.
        AppServo.DeviceDriverSet_Servo_setVelocity(1, 0.0f);
        AppServo.DeviceDriverSet_Servo_setVelocity(2, 0.0f);
        AppMPU6050getdata.MPU6050_calibration();
        // Resync servo timer so update() doesn't fire immediately after the block
        // (handled inside update() via elapsed check — nothing needed here)
      }
    }
  }
}

/* ---- Key ---- */
void ApplicationFunctionSet::ApplicationFunctionSet_KeyCommand(void)
{
  uint8_t kv; static uint8_t prev=keyValue_Max;
  AppKey.DeviceDriverSet_key_Get(&kv);
  if (prev==kv) return; prev=kv;
  if (kv==4) Application_ConquerorCarxxx0.Functional_Mode=Standby_mode;
  // keys 1-3 were tracking/obstacle/follow — now just map to standby
}

/* ================================================================
 * CMD handlers
 * ================================================================ */
void ApplicationFunctionSet::CMD_inspect_xxx0(void)
{ if (Application_ConquerorCarxxx0.Functional_Mode==CMD_inspect){Serial.println(F("CMD_inspect"));delay(100);} }

void ApplicationFunctionSet::CMD_MotorControl_xxx0(void)
{
  static boolean active=false; static uint8_t sA=0,sB=0;
  if (Application_ConquerorCarxxx0.Functional_Mode!=CMD_MotorControl){if(active){active=false;sA=sB=0;}return;}
  active=true;
  if (!CMD_is_MotorDirection){ApplicationFunctionSet_ConquerorCarMotionControl(stop_it,0);return;}
  if (CMD_is_MotorSelection==0||CMD_is_MotorSelection==1) sA=CMD_is_MotorSpeed;
  if (CMD_is_MotorSelection==0||CMD_is_MotorSelection==2) sB=CMD_is_MotorSpeed;
  boolean dA=(CMD_is_MotorDirection==1)?direction_just:direction_back;
  boolean dB=(CMD_is_MotorDirection==1)?direction_just:direction_back;
  AppMotor.DeviceDriverSet_Motor_control(
    (CMD_is_MotorSelection==2)?direction_void:dA, sA,
    (CMD_is_MotorSelection==1)?direction_void:dB, sB, control_enable);
}

static void CMD_CarControl(uint8_t d, uint8_t s) {
  switch(d){
  case 1: ApplicationFunctionSet_ConquerorCarMotionControl(Left,s);     break;
  case 2: ApplicationFunctionSet_ConquerorCarMotionControl(Right,s);    break;
  case 3: ApplicationFunctionSet_ConquerorCarMotionControl(Forward,s);  break;
  case 4: ApplicationFunctionSet_ConquerorCarMotionControl(Backward,s); break;
  }
}

void ApplicationFunctionSet::CMD_CarControlTimeLimit_xxx0(void)
{
  static boolean active=false,TE=false,ret=false;
  if (Application_ConquerorCarxxx0.Functional_Mode!=CMD_CarControl_TimeLimit)
  { if(active){ret=false;active=false;Application_ConquerorCarxxx0.CMD_CarControl_Millis=0;} return; }
  active=true;
  if (CMD_is_CarTimer && millis()-Application_ConquerorCarxxx0.CMD_CarControl_Millis>CMD_is_CarTimer) {
    TE=true; ApplicationFunctionSet_ConquerorCarMotionControl(stop_it,0);
    Application_ConquerorCarxxx0.Functional_Mode=CMD_Programming_mode;
    if (!ret){ Serial.print('{');Serial.print(CommandSerialNumber);Serial.print(F("_ok}"));ret=true; }
  } else { TE=false; ret=false; }
  if (!TE) CMD_CarControl(CMD_is_CarDirection,CMD_is_CarSpeed);
}

void ApplicationFunctionSet::CMD_CarControlNoTimeLimit_xxx0(void)
{
  static boolean active=false;
  if (Application_ConquerorCarxxx0.Functional_Mode!=CMD_CarControl_NoTimeLimit){if(active)active=false;return;}
  active=true; CMD_CarControl(CMD_is_CarDirection,CMD_is_CarSpeed);
}

void ApplicationFunctionSet::CMD_MotorControlSpeed_xxx0(void)
{
  static boolean active=false;
  if (Application_ConquerorCarxxx0.Functional_Mode!=CMD_MotorControl_Speed){if(active)active=false;return;}
  active=true;
  if (!CMD_is_MotorSpeed_L&&!CMD_is_MotorSpeed_R) ApplicationFunctionSet_ConquerorCarMotionControl(stop_it,0);
  else AppMotor.DeviceDriverSet_Motor_control(direction_just,CMD_is_MotorSpeed_L,direction_just,CMD_is_MotorSpeed_R,control_enable);
}

void ApplicationFunctionSet::CMD_ServoControl_xxx0(void)
{
  if (Application_ConquerorCarxxx0.Functional_Mode!=CMD_ServoControl) return;
  AppServo.DeviceDriverSet_Servo_controls(CMD_is_Servo,CMD_is_Servo_angle);
  Application_ConquerorCarxxx0.Functional_Mode=CMD_Programming_mode;
}

void ApplicationFunctionSet::CMD_LightingControlTimeLimit_xxx0(void)
{
  static boolean active=false,TE=false,ret=false;
  if (Application_ConquerorCarxxx0.Functional_Mode!=CMD_LightingControl_TimeLimit)
  { if(active){ret=false;active=false;Application_ConquerorCarxxx0.CMD_LightingControl_Millis=0;}return; }
  active=true;
  if (CMD_is_LightingTimer && millis()-Application_ConquerorCarxxx0.CMD_LightingControl_Millis>CMD_is_LightingTimer) {
    TE=true; FastLED.clear(true);
    Application_ConquerorCarxxx0.Functional_Mode=CMD_Programming_mode;
    if (!ret){ Serial.print('{');Serial.print(CommandSerialNumber);Serial.print(F("_ok}"));ret=true; }
  } else { TE=false; ret=false; }
  if (!TE) CMD_Lighting(CMD_is_LightingSequence,CMD_is_LightingColorValue_R,CMD_is_LightingColorValue_G,CMD_is_LightingColorValue_B);
}

void ApplicationFunctionSet::CMD_LightingControlNoTimeLimit_xxx0(void)
{
  static boolean active=false;
  if (Application_ConquerorCarxxx0.Functional_Mode!=CMD_LightingControl_NoTimeLimit){if(active)active=false;return;}
  active=true; CMD_Lighting(CMD_is_LightingSequence,CMD_is_LightingColorValue_R,CMD_is_LightingColorValue_G,CMD_is_LightingColorValue_B);
}

void ApplicationFunctionSet::CMD_ClearAllFunctions_xxx0(void)
{
  auto doClean = [&](){
    ApplicationFunctionSet_ConquerorCarMotionControl(stop_it,0);
    FastLED.clear(true);
    AppRBG_LED.DeviceDriverSet_RBGLED_xxx(0,NUM_LEDS,CRGB::Black);
    Application_ConquerorCarxxx0.Motion_Control=stop_it;
  };
  if (Application_ConquerorCarxxx0.Functional_Mode==CMD_ClearAllFunctions_Standby_mode)
  { doClean(); Application_ConquerorCarxxx0.Functional_Mode=Standby_mode; }
  if (Application_ConquerorCarxxx0.Functional_Mode==CMD_ClearAllFunctions_Programming_mode)
  { doClean(); Application_ConquerorCarxxx0.Functional_Mode=CMD_Programming_mode; }
}

/* ---- N=21: ultrasonic telemetry — works with official Elegoo app ---- */
void ApplicationFunctionSet::CMD_UltrasoundModuleStatus_xxx0(uint8_t is_get)
{
  // Rate-limit the blocking pulseIn() read to 20Hz. Live sonar mode polls this
  // handler on every loop tick; without this gate each poll blocks up to 12ms,
  // starving the software servo glide loop and causing visible head shake.
  // Between pings we report the cached value so the host still gets a reply.
  static unsigned long pingTick = 0;
  if (millis() - pingTick >= 50) {
    pingTick = millis();
    AppULTRASONIC.DeviceDriverSet_ULTRASONIC_Get(&UltrasoundData_cm);
    UltrasoundDetectionStatus = function_xxx(UltrasoundData_cm,0,ObstacleDetection);
  }
  if (is_get==1) {
    Serial.print('{'); Serial.print(CommandSerialNumber);
    Serial.print(UltrasoundDetectionStatus ? F("_true}") : F("_false}"));
  } else if (is_get==2) {
    char buf[8]; sprintf(buf,"%d",UltrasoundData_cm);
    Serial.print('{'); Serial.print(CommandSerialNumber); Serial.print('_'); Serial.print(buf); Serial.print('}');
  }
}

/* ---- Serial parser ---- */
void ApplicationFunctionSet::ApplicationFunctionSet_SerialPortDataAnalysis(void)
{
  static String buf = "";
  uint8_t c = 0;
  if (Serial.available()>0)
    while (c!='}' && Serial.available()>0) { c=Serial.read(); buf+=(char)c; }
  if (c!='}') return;

  StaticJsonDocument<200> doc;
  if (deserializeJson(doc,buf)) { buf=""; return; }
  buf="";

  int N=doc["N"]; char *h=doc["H"]; CommandSerialNumber=h;

  switch(N) {
  case 1:
    Application_ConquerorCarxxx0.Functional_Mode=CMD_MotorControl;
    CMD_is_MotorSelection=doc["D1"]; CMD_is_MotorSpeed=doc["D2"]; CMD_is_MotorDirection=doc["D3"];
    Serial.print('{');Serial.print(CommandSerialNumber);Serial.print(F("_ok}")); break;

  case 2:
    Application_ConquerorCarxxx0.Functional_Mode=CMD_CarControl_TimeLimit;
    CMD_is_CarDirection=doc["D1"]; CMD_is_CarSpeed=doc["D2"]; CMD_is_CarTimer=doc["T"];
    Application_ConquerorCarxxx0.CMD_CarControl_Millis=millis(); break;

  case 3:
    Application_ConquerorCarxxx0.Functional_Mode=CMD_CarControl_NoTimeLimit;
    CMD_is_CarDirection=doc["D1"]; CMD_is_CarSpeed=doc["D2"];
    Serial.print('{');Serial.print(CommandSerialNumber);Serial.print(F("_ok}")); break;

  case 4:
    Application_ConquerorCarxxx0.Functional_Mode=CMD_MotorControl_Speed;
    CMD_is_MotorSpeed_L=doc["D1"]; CMD_is_MotorSpeed_R=doc["D2"];
    Serial.print('{');Serial.print(CommandSerialNumber);Serial.print(F("_ok}")); break;

  case 5:
    Application_ConquerorCarxxx0.Functional_Mode=CMD_ServoControl;
    CMD_is_Servo=doc["D1"]; CMD_is_Servo_angle=doc["D2"];
    Serial.print('{');Serial.print(CommandSerialNumber);Serial.print(F("_ok}")); break;

  case 7:
    Application_ConquerorCarxxx0.Functional_Mode=CMD_LightingControl_TimeLimit;
    CMD_is_LightingSequence=doc["D1"]; CMD_is_LightingColorValue_R=doc["D2"];
    CMD_is_LightingColorValue_G=doc["D3"]; CMD_is_LightingColorValue_B=doc["D4"]; CMD_is_LightingTimer=doc["T"];
    Application_ConquerorCarxxx0.CMD_LightingControl_Millis=millis(); break;

  case 8:
    Application_ConquerorCarxxx0.Functional_Mode=CMD_LightingControl_NoTimeLimit;
    CMD_is_LightingSequence=doc["D1"]; CMD_is_LightingColorValue_R=doc["D2"];
    CMD_is_LightingColorValue_G=doc["D3"]; CMD_is_LightingColorValue_B=doc["D4"];
    Serial.print('{');Serial.print(CommandSerialNumber);Serial.print(F("_ok}")); break;

  /* N=21: ultrasonic telemetry — official app compatible */
  case 21: CMD_UltrasoundModuleStatus_xxx0(doc["D1"]); break;

  case 23:
    Serial.print('{');Serial.print(CommandSerialNumber);
    Serial.print(Car_LeaveTheGround ? F("_false}") : F("_true}")); break;

  /* N=24: yaw telemetry — TRUE degrees, gyro-integrated in the main loop at
   * ~200Hz (see MPU6050_update). Unbounded accumulator, no wrap, so the host
   * can difference successive reads directly regardless of poll rate.
   * Sign: firmware negates gyro-z, so clockwise spin = increasing yaw.
   * NOTE: 1:1 degrees now — set the host ROBOT_YAW_SCALE=1 (old firmware used
   * 0.25 to undo a millis*4 bug that is fixed here). */
  case 24: {
    float yaw_now = 0;
    AppMPU6050getdata.MPU6050_dveGetEulerAngles(&yaw_now);
    Serial.print('{'); Serial.print(CommandSerialNumber); Serial.print('_');
    Serial.print(yaw_now, 2); Serial.print('}');
  } break;

  /* N=25: combined telemetry — distance AND yaw in ONE reply, `{_<cm>:<yaw>}`.
   * Halves the round-trips for the host's live radar (was N:21 then N:24). */
  case 25: {
    AppULTRASONIC.DeviceDriverSet_ULTRASONIC_Get(&UltrasoundData_cm);
    float yaw_now = 0;
    AppMPU6050getdata.MPU6050_dveGetEulerAngles(&yaw_now);
    Serial.print('{'); Serial.print(CommandSerialNumber); Serial.print('_');
    Serial.print(UltrasoundData_cm); Serial.print(':');
    Serial.print(yaw_now, 2); Serial.print('}');
  } break;

  /* N=26: battery voltage, `{H_7.62}` */
  case 26:
    Serial.print('{'); Serial.print(CommandSerialNumber); Serial.print('_');
    Serial.print(VoltageData_V, 2); Serial.print('}'); break;

  case 100:
    Application_ConquerorCarxxx0.Functional_Mode=CMD_ClearAllFunctions_Standby_mode;
    Serial.print(F("{ok}")); break;

  case 102:
    Application_ConquerorCarxxx0.Functional_Mode=Rocker_mode;
    Rocker_temp=doc["D1"];
    switch(Rocker_temp){
    case 1: Application_ConquerorCarxxx0.Motion_Control=Forward;       break;
    case 2: Application_ConquerorCarxxx0.Motion_Control=Backward;      break;
    case 3: Application_ConquerorCarxxx0.Motion_Control=Left;          break;
    case 4: Application_ConquerorCarxxx0.Motion_Control=Right;         break;
    case 5: Application_ConquerorCarxxx0.Motion_Control=LeftForward;   break;
    case 6: Application_ConquerorCarxxx0.Motion_Control=LeftBackward;  break;
    case 7: Application_ConquerorCarxxx0.Motion_Control=RightForward;  break;
    case 8: Application_ConquerorCarxxx0.Motion_Control=RightBackward; break;
    default:Application_ConquerorCarxxx0.Motion_Control=stop_it;       break;
    } break;

  case 105:
    if      (doc["D1"]==1&&CMD_is_FastLED_setBrightness<250) CMD_is_FastLED_setBrightness+=5;
    else if (doc["D1"]==2&&CMD_is_FastLED_setBrightness>0)   CMD_is_FastLED_setBrightness-=5;
    FastLED.setBrightness(CMD_is_FastLED_setBrightness); break;

  /* N=106: single tap step */
  case 106: { uint8_t sv=doc["D1"]; if(sv>=1&&sv<=5) ApplicationFunctionSet_Servo(sv); } break;

  /* N=107: continuous slew — held button
   *   D1: axis 1=pan 2=tilt | D2: 1=+ 2=- 0=stop | D3: deg/sec */
  case 107: {
    uint8_t axis=doc["D1"], act=doc["D2"]; float spd=doc["D3"]; if(spd<1.0f)spd=80.0f;
    if(axis<1||axis>2) break;
    if      (act==0) AppServo.DeviceDriverSet_Servo_setVelocity(axis,0.0f);
    else if (act==1) AppServo.DeviceDriverSet_Servo_setVelocity(axis, spd);
    else if (act==2) AppServo.DeviceDriverSet_Servo_setVelocity(axis,-spd);
  } break;

  /* N=108: absolute angle — YOLO tracking
   *   D1: pan×10  D2: tilt×10  (e.g. 923=92.3°) */
  case 108: {
    int d1=doc["D1"],d2=doc["D2"];
    AppServo.DeviceDriverSet_Servo_setVelocity(1,0.0f); AppServo.DeviceDriverSet_Servo_setVelocity(2,0.0f);
    AppServo.DeviceDriverSet_Servo_setTarget(1,d1/10.0f); AppServo.DeviceDriverSet_Servo_setTarget(2,d2/10.0f);
  } break;

  case 110:
    Application_ConquerorCarxxx0.Functional_Mode=CMD_ClearAllFunctions_Programming_mode;
    Serial.print('{');Serial.print(CommandSerialNumber);Serial.print(F("_ok}")); break;
  }
}