idf_component_register(
  SRCS "sync.c" "sync_wifi.c"
  PRIV_REQUIRES config rtc app_events esp_wifi wpa_supplicant esp_event esp_netif esp_http_client esp_timer nvs_flash lwip mbedtls
  INCLUDE_DIRS "./")
