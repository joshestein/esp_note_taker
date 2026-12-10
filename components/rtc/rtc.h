#pragma once

#include "esp_err.h"
#include <time.h>

// Add the board RTC to the codec's existing I2C bus. Times are UTC.
esp_err_t pcf85063_init(void);
esp_err_t pcf85063_read(struct tm *utc);
esp_err_t pcf85063_set(const struct tm *utc);
