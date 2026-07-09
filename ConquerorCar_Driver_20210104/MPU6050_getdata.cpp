/*
 * @Author: ELEGOO
 * @Date: 2019-10-22 11:59:09
 * @LastEditTime: 2021-01-04 16:36:44
 * @LastEditors: Changhua
 * @Description: conqueror robot tank
 * @FilePath: 
 */

#include "I2Cdev.h"
#include "MPU6050.h"
#include "Wire.h"
#include "MPU6050_getdata.h"
#include "MsTimer2.h"
#include <stdio.h>
#include <math.h>

MPU6050 accelgyro;
MPU6050_getdata MPU6050Getdata;

// static void MsTimer2_MPU6050getdata(void)
// {
//   sei();
//   int16_t ax, ay, az, gx, gy, gz;
//   accelgyro.getMotion6(&ax, &ay, &az, &gx, &gy, &gz); //读取六轴原始数值
//   float gyroz = -(gz - MPU6050Getdata.gzo) / 131 * 0.005f;
//   MPU6050Getdata.yaw += gyroz;
// }

bool MPU6050_getdata::MPU6050_dveInit(void)
{
  Wire.begin();
  uint8_t chip_id = 0x00;
  uint8_t cout;
  do
  {
    chip_id = accelgyro.getDeviceID();
    Serial.print("MPU6050_chip_id: ");
    Serial.println(chip_id);
    delay(10);
    cout += 1;
    if (cout > 10)
    {
      return true;
    }
  } while (chip_id == 0X00 || chip_id == 0XFF); //确保从机设备在线（强行等待 获取 ID ）
  accelgyro.initialize();
  // unsigned short times = 100; //采样次数
  // for (int i = 0; i < times; i++)
  // {
  //   gz = accelgyro.getRotationZ();
  //   gzo += gz;
  // }
  // gzo /= times; //计算陀螺仪偏移
  return false;
}
bool MPU6050_getdata::MPU6050_calibration(void)
{
  unsigned short times = 100; //采样次数
  for (int i = 0; i < times; i++)
  {
    gz = accelgyro.getRotationZ();
    gzo += gz;
  }
  gzo /= times; //计算陀螺仪偏移

  // gzo = accelgyro.getRotationZ();
  return false;
}
/*
 * Continuous gyro-Z integration.
 *
 * Call MPU6050_update() every loop() tick. It self-gates to ~200 Hz and
 * integrates using the REAL elapsed time, so the heading stays accurate no
 * matter how often — or seldom — the host reads it via N=24.
 *
 * This replaces the old on-demand integrator, which had two bugs:
 *   1. `now = millis()*4` scaled time 4x, so yaw read 4x the true angle.
 *   2. dt was the gap between host reads, so irregular/slow polling (or the
 *      first read after a pause) corrupted the heading with a huge dt jump.
 * Both are gone: fixed-cadence integration with a true dt gives 1:1 degrees.
 */
#define IMU_UPDATE_US     5000    // integrate at ~200 Hz
#define IMU_RATE_DEADBAND 0.75f   // |deg/s| below this = sensor noise, ignored

void MPU6050_getdata::MPU6050_update(void)
{
  unsigned long nowUs = micros();
  if (lastMicros == 0) { lastMicros = nowUs; return; }   // prime on first call
  unsigned long elapsed = nowUs - lastMicros;            // unsigned: overflow-safe
  if (elapsed < IMU_UPDATE_US) return;
  lastMicros = nowUs;
  // Cap the step: if something blocked the loop (a slow sensor read, etc.) we
  // must NOT integrate rate over that whole gap — that would jump the heading.
  if (elapsed > 60000UL) elapsed = 60000UL;              // clamp to 60 ms
  float dt = elapsed / 1000000.0f;                       // seconds
  gz = accelgyro.getRotationZ();
  float rate = -(gz - gzo) / 131.0f;                     // deg/s, clockwise-positive
  if (fabs(rate) < IMU_RATE_DEADBAND) rate = 0.0f;       // suppress still-time noise
  agz += rate * dt;                                      // integrate -> degrees
}

bool MPU6050_getdata::MPU6050_dveGetEulerAngles(float *Yaw)
{
  *Yaw = agz;   // continuously-integrated heading, in true degrees
  return false;
}
