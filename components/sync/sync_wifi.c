#include "sync_wifi.h"
#include "esp_check.h"
#include "esp_eap_client.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "nvs_flash.h"
#include "wifi_secrets.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static const char *TAG = "sync_wifi";

#define WIFI_CONNECT_TIMEOUT_MS 10000
#define WIFI_MAX_RETRIES 3
// Cap on scan records pulled when picking a network.
#define WIFI_SCAN_MAX_AP 10

// Local to the Wi-Fi bring-up. Distinct from the app event group: these bits are
// an implementation detail of connecting, not something main.c reacts to.
#define WIFI_GOT_IP_BIT (1 << 0)
#define WIFI_FAILED_BIT (1 << 1)

static EventGroupHandle_t wifi_events = NULL;

// Saved networks (wifi_secrets.h). At sync start we scan and join the
// strongest of these actually in range.
// `username` set: 802.1X (PEAP/TTLS), `password` is the account password and
// `ca_cert` (PEM, the RADIUS server's CA) is required. NULL: WPA-PSK/open.
typedef struct {
  const char *ssid;
  const char *password;
  const char *username;
  const char *ca_cert;
} wifi_network_t;
static const wifi_network_t wifi_networks[] = WIFI_NETWORKS;
#define WIFI_NETWORK_COUNT (sizeof(wifi_networks) / sizeof(wifi_networks[0]))

// esp_netif_init() and the default event loop cannot be reliably torn down, so
// the one-time scaffolding is done once and kept. esp_wifi_init/deinit cycles
// per sync.
static bool netif_ready = false;
static int retries = 0;

// Set before tearing the radio down. Without this the handler
// reconnects into the stop we are in the middle of performing.
static volatile bool explicit_stop_requested = false;

static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data) {
  if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
    if (explicit_stop_requested) {
      return; // we asked for this one
    }
    if (retries < WIFI_MAX_RETRIES) {
      retries++;
      ESP_LOGW(TAG, "Disconnected, retry %d/%d", retries, WIFI_MAX_RETRIES);
      esp_wifi_connect();
    } else {
      xEventGroupSetBits(wifi_events, WIFI_FAILED_BIT);
    }
  } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
    ip_event_got_ip_t *event = (ip_event_got_ip_t *)data;
    ESP_LOGI(TAG, "Got IP " IPSTR, IP2STR(&event->ip_info.ip));
    xEventGroupSetBits(wifi_events, WIFI_GOT_IP_BIT);
  }
}

// One-time: event group, NVS, TCP/IP stack, event loop, default STA netif, event
// handlers. Runs on the first sync, not at boot.
static esp_err_t netif_init_once(void) {
  if (netif_ready) {
    return ESP_OK;
  }

  if (wifi_events == NULL) {
    wifi_events = xEventGroupCreate();
    ESP_RETURN_ON_FALSE(wifi_events != NULL, ESP_ERR_NO_MEM, TAG, "event group");
  }

  esp_err_t err = nvs_flash_init();
  if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    ESP_ERROR_CHECK(nvs_flash_erase());
    err = nvs_flash_init();
  }
  ESP_RETURN_ON_ERROR(err, TAG, "nvs init");

  ESP_RETURN_ON_ERROR(esp_netif_init(), TAG, "netif init");
  ESP_RETURN_ON_ERROR(esp_event_loop_create_default(), TAG, "event loop");
  esp_netif_create_default_wifi_sta();

  ESP_RETURN_ON_ERROR(
      esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL, NULL), TAG,
      "wifi handler");
  ESP_RETURN_ON_ERROR(
      esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &wifi_event_handler, NULL, NULL), TAG,
      "ip handler");

  netif_ready = true;
  return ESP_OK;
}

// Scans nearby APs and gives the strongest saved network that is actually in
// range, and that AP's BSSID and channel. Returns SYNC_ERR_NO_KNOWN_WIFI if none
// of ours are present (a distinct, non-transient failure: wrong place, or add
// this network), and SYNC_ERR_WIFI on a scan/radio error. Requires the radio
// already started.
static sync_error_t pick_known_network(const wifi_network_t **chosen, uint8_t bssid[6], uint8_t *channel) {
  wifi_scan_config_t scan_cfg = {}; // active scan, all channels, hidden skipped
  if (esp_wifi_scan_start(&scan_cfg, true) != ESP_OK) {
    ESP_LOGE(TAG, "Wi-Fi scan failed");
    return SYNC_ERR_WIFI;
  }

  uint16_t found = 0;
  esp_wifi_scan_get_ap_num(&found);
  if (found == 0) {
    return SYNC_ERR_NO_KNOWN_WIFI;
  }
  if (found > WIFI_SCAN_MAX_AP) {
    found = WIFI_SCAN_MAX_AP;
  }

  wifi_ap_record_t *records = malloc(found * sizeof(wifi_ap_record_t));
  if (records == NULL) {
    esp_wifi_clear_ap_list();
    return SYNC_ERR_WIFI;
  }
  uint16_t n = found;
  // Frees the driver's internal AP list even when we ask for fewer than found.
  if (esp_wifi_scan_get_ap_records(&n, records) != ESP_OK) {
    free(records);
    return SYNC_ERR_WIFI;
  }

  int best = -1;
  int8_t best_rssi = INT8_MIN;
  uint8_t best_channel = 0;
  for (uint16_t i = 0; i < n; i++) {
    for (size_t k = 0; k < WIFI_NETWORK_COUNT; k++) {
      if (strcmp((const char *)records[i].ssid, wifi_networks[k].ssid) == 0 && records[i].rssi > best_rssi) {
        best_rssi = records[i].rssi;
        best_channel = records[i].primary;
        memcpy(bssid, records[i].bssid, 6);
        best = (int)k;
      }
    }
  }
  free(records);
  if (best < 0) {
    return SYNC_ERR_NO_KNOWN_WIFI;
  }
  *chosen = &wifi_networks[best];
  *channel = best_channel;
  ESP_LOGI(TAG, "Best: %s, RSSI %d dBm, channel %u, bssid " MACSTR, wifi_networks[best].ssid, best_rssi, best_channel,
           MAC2STR(bssid));
  return SYNC_OK;
}

// EAP credentials are global supplicant state, not part of wifi_config_t, so
// clear them on every join or a later PSK join still tries EAP.
// Cert expiry is not checked (IDF default): the clock is unset at sync time.
static esp_err_t configure_enterprise(const wifi_network_t *net) {
  esp_eap_client_clear_identity();
  esp_eap_client_clear_username();
  esp_eap_client_clear_password();
  esp_eap_client_clear_ca_cert();

  if (net->username == NULL) {
    return esp_wifi_sta_enterprise_disable();
  }
  // Without the CA, any AP with this SSID can harvest the credentials.
  ESP_RETURN_ON_FALSE(net->ca_cert != NULL, ESP_ERR_INVALID_ARG, TAG, "%s: 802.1X network has no CA cert", net->ssid);

  const unsigned char *user = (const unsigned char *)net->username;
  int user_len = (int)strlen(net->username);
  ESP_RETURN_ON_ERROR(esp_eap_client_set_identity(user, user_len), TAG, "eap identity");
  ESP_RETURN_ON_ERROR(esp_eap_client_set_username(user, user_len), TAG, "eap username");
  ESP_RETURN_ON_ERROR(esp_eap_client_set_password((const unsigned char *)net->password, (int)strlen(net->password)),
                      TAG, "eap password");

  // PEM length must include the NUL. The pointer is kept, not copied: fine
  // for a string literal.
  ESP_RETURN_ON_ERROR(esp_eap_client_set_ca_cert((const unsigned char *)net->ca_cert, (int)strlen(net->ca_cert) + 1),
                      TAG, "eap ca cert");

  return esp_wifi_sta_enterprise_enable();
}

sync_error_t sync_wifi_join(void) {
  if (netif_init_once() != ESP_OK) {
    return SYNC_ERR_INTERNAL;
  }

  retries = 0;
  explicit_stop_requested = false;
  xEventGroupClearBits(wifi_events, WIFI_GOT_IP_BIT | WIFI_FAILED_BIT);

  wifi_init_config_t init_cfg = WIFI_INIT_CONFIG_DEFAULT();
  esp_err_t err = esp_wifi_init(&init_cfg);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "wifi init failed: %s", esp_err_to_name(err));
    return SYNC_ERR_WIFI;
  }

  ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));

  // Powers the radio. Started before any network is configured so we can scan
  // first and pick the strongest saved network that is actually in range.
  err = esp_wifi_start();
  if (err != ESP_OK) {
    esp_wifi_deinit();
    ESP_LOGE(TAG, "wifi start failed: %s", esp_err_to_name(err));
    return SYNC_ERR_WIFI;
  }

  // Modem sleep delays TCP ACKs and throttles the upload. The radio is up only
  // for the sync: higher draw for a shorter time.
  esp_wifi_set_ps(WIFI_PS_NONE);

  uint8_t bssid[6] = {};
  uint8_t channel = 0;
  const wifi_network_t *chosen = NULL;
  const sync_error_t pick_err = pick_known_network(&chosen, bssid, &channel);
  if (pick_err != SYNC_OK) {
    ESP_LOGE(TAG, "%s", pick_err == SYNC_ERR_NO_KNOWN_WIFI ? "No saved network in range" : "Wi-Fi scan error");
    return pick_err;
  }

  bool enterprise = chosen->username != NULL;

  wifi_config_t wifi_cfg = {};
  strlcpy((char *)wifi_cfg.sta.ssid, chosen->ssid, sizeof(wifi_cfg.sta.ssid));
  // Pin the AP the scan chose. Unpinned, the driver joins the first AP it
  // hears with this SSID, not the strongest (3x slower uploads measured on a
  // multi-AP network). Retries reuse the same AP.
  memcpy(wifi_cfg.sta.bssid, bssid, sizeof(wifi_cfg.sta.bssid));
  wifi_cfg.sta.bssid_set = true;
  wifi_cfg.sta.channel = channel;
  if (!enterprise) {
    strlcpy((char *)wifi_cfg.sta.password, chosen->password, sizeof(wifi_cfg.sta.password));
  }
  ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi_cfg));

  err = configure_enterprise(chosen);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "802.1X setup failed: %s", esp_err_to_name(err));
    return SYNC_ERR_WIFI;
  }
  ESP_LOGI(TAG, "Joining %s%s", chosen->ssid, enterprise ? " (802.1X)" : "");

  esp_wifi_connect();

  EventBits_t bits = xEventGroupWaitBits(wifi_events, WIFI_GOT_IP_BIT | WIFI_FAILED_BIT, pdTRUE, pdFALSE,
                                         pdMS_TO_TICKS(WIFI_CONNECT_TIMEOUT_MS));

  if ((bits & WIFI_GOT_IP_BIT) == 0) {
    ESP_LOGE(TAG, "Wi-Fi connect failed (%s)", (bits & WIFI_FAILED_BIT) ? "gave up" : "timed out");
    return SYNC_ERR_WIFI;
  }
  return SYNC_OK;
}

// Leaves the netif and event loop standing (see netif_init_once).
// esp_wifi_stop() disconnects on its own, so no explicit disconnect first.
void sync_wifi_off(void) {
  explicit_stop_requested = true;
  esp_wifi_stop();
  esp_wifi_deinit();
  ESP_LOGI(TAG, "Radio off");
}
