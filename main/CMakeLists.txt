idf_component_register(
    SRCS "main.c"
    REQUIRES app_events audio_bsp battery_bsp button_input config display_bsp menu rtc sdcard_bsp sync wav_writer
    PRIV_REQUIRES esp_driver_gpio esp_timer
    INCLUDE_DIRS ".")
