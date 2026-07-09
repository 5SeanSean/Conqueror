/*
 * ELEGOO Conqueror Robot Tank — ApplicationFunctionSet_xxx0.h
 * Modified: added ServoUpdate, removed IR/obstacle/tracking/follow declarations
 */
#ifndef _ApplicationFunctionSet_xxx0_H_
#define _ApplicationFunctionSet_xxx0_H_

#include <Arduino.h>

class ApplicationFunctionSet
{
public:
  void ApplicationFunctionSet_Init(void);
  void ApplicationFunctionSet_Bootup(void);
  void ApplicationFunctionSet_RGB(void);
  void ApplicationFunctionSet_Rocker(void);
  void ApplicationFunctionSet_Servo(uint8_t Set_Servo);
  void ApplicationFunctionSet_ServoUpdate(void);   // call every loop() tick
  void ApplicationFunctionSet_IMUUpdate(void);     // integrate yaw — every loop() tick
  void ApplicationFunctionSet_Standby(void);
  void ApplicationFunctionSet_KeyCommand(void);
  void ApplicationFunctionSet_SensorDataUpdate(void);
  void ApplicationFunctionSet_SerialPortDataAnalysis(void);

public: /* CMD */
  void CMD_UltrasoundModuleStatus_xxx0(uint8_t is_get);  // N=21 — telemetry for official app
  void CMD_inspect_xxx0(void);
  void CMD_MotorControl_xxx0(void);
  void CMD_CarControlTimeLimit_xxx0(void);
  void CMD_CarControlNoTimeLimit_xxx0(void);
  void CMD_MotorControlSpeed_xxx0(void);
  void CMD_ServoControl_xxx0(void);
  void CMD_LightingControlTimeLimit_xxx0(void);
  void CMD_LightingControlNoTimeLimit_xxx0(void);
  void CMD_ClearAllFunctions_xxx0(void);

private:
  volatile float    VoltageData_V;
  volatile uint16_t UltrasoundData_cm;
  volatile int      TrackingData_L, TrackingData_M, TrackingData_R;
  boolean VoltageDetectionStatus   = false;
  boolean UltrasoundDetectionStatus = false;
  boolean TrackingDetectionStatus_R = false;
  boolean TrackingDetectionStatus_M = false;
  boolean TrackingDetectionStatus_L = false;

public:
  boolean  Car_LeaveTheGround = true;
  const float    VoltageDetection  = 7.00;
  const uint8_t  ObstacleDetection = 20;
  String   CommandSerialNumber;
  uint8_t  Rocker_temp;

public:
  uint8_t  TrackingDetection_S = 250;
  uint16_t TrackingDetection_E = 850;
  uint16_t TrackingDetection_V = 950;

public:
  uint8_t  CMD_is_Servo;
  uint8_t  CMD_is_Servo_angle;
  uint8_t  CMD_is_MotorSelection;
  uint8_t  CMD_is_MotorDirection;
  uint8_t  CMD_is_MotorSpeed;
  uint32_t CMD_is_MotorTimer;
  uint8_t  CMD_is_CarDirection;
  uint8_t  CMD_is_CarSpeed;
  uint32_t CMD_is_CarTimer;
  uint8_t  CMD_is_MotorSpeed_L;
  uint8_t  CMD_is_MotorSpeed_R;
  uint8_t  CMD_is_LightingSequence;
  uint8_t  CMD_is_LightingColorValue_R;
  uint8_t  CMD_is_LightingColorValue_G;
  uint8_t  CMD_is_LightingColorValue_B;
  uint32_t CMD_is_LightingTimer;

private:
  uint8_t CMD_is_FastLED_setBrightness = 20;
};

extern ApplicationFunctionSet Application_FunctionSet;
#endif