#include "rtc.h"
#include "config.h"
#include "driver/i2c_master.h"

static i2c_master_dev_handle_t clock_device;

esp_err_t pcf85063_init(void) {
  i2c_master_bus_handle_t bus;
  esp_err_t err = i2c_master_get_bus_handle(I2C_DEV_NUM, &bus);
  if (err != ESP_OK) {
    return err;
  }
  const i2c_device_config_t cfg = {
      .dev_addr_length = I2C_ADDR_BIT_LEN_7,
      .device_address = 0x51,
      .scl_speed_hz = 100000,
  };
  return i2c_master_bus_add_device(bus, &cfg, &clock_device);
}

static int decimal(uint8_t bcd) {
  return (bcd >> 4) * 10 + (bcd & 15);
}

static uint8_t bcd(int value) {
  return ((value / 10) << 4) | (value % 10);
}

esp_err_t pcf85063_read(struct tm *utc) {
  const uint8_t seconds_register = 0x04;
  uint8_t regs[7];
  esp_err_t err = i2c_master_transmit_receive(clock_device, &seconds_register, 1,
                                             regs, sizeof(regs), 100);
  if (err != ESP_OK) {
    return err;
  }
  if (regs[0] & 0x80) { // PCF85063 oscillator stopped since the last time set
    return ESP_ERR_INVALID_STATE;
  }
  *utc = (struct tm){
      .tm_sec = decimal(regs[0]), .tm_min = decimal(regs[1]),
      .tm_hour = decimal(regs[2]), .tm_mday = decimal(regs[3]),
      .tm_wday = regs[4], .tm_mon = decimal(regs[5]) - 1,
      .tm_year = 100 + decimal(regs[6]),
  };
  if (utc->tm_mon < 0 || utc->tm_mon > 11 || utc->tm_mday < 1 ||
      utc->tm_mday > 31 || utc->tm_hour > 23 || utc->tm_min > 59 ||
      utc->tm_sec > 59) {
    return ESP_ERR_INVALID_STATE;
  }
  return ESP_OK;
}

esp_err_t pcf85063_set(const struct tm *utc) {
  if (utc->tm_year < 100 || utc->tm_year > 199) {
    return ESP_ERR_INVALID_ARG;
  }
  // One burst writes the seven calendar registers and clears oscillator-stop.
  uint8_t data[] = {0x04, bcd(utc->tm_sec), bcd(utc->tm_min), bcd(utc->tm_hour),
                    bcd(utc->tm_mday), utc->tm_wday, bcd(utc->tm_mon + 1),
                    bcd(utc->tm_year - 100)};
  return i2c_master_transmit(clock_device, data, sizeof(data), 100);
}
