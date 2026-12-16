#include "sync.h"
#include "app_events.h"
#include "config.h"
#include "esp_check.h"
#include "esp_crt_bundle.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/netdb.h"
#include "rtc.h"
#include "sync_wifi.h"
#include "wifi_secrets.h"
#include <dirent.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <unistd.h>

static const char *TAG = "sync";

#define HTTP_TIMEOUT_MS 10000
// COMPANION_URL + "/transcripts/" + a name.
#define URL_LEN (sizeof(COMPANION_URL) + 16 + MAX_NAME_LEN)

// Streamed from SD straight to the socket, so RAM stays flat regardless of how
// long the memo is (ADR 0006).
#define UPLOAD_CHUNK_SIZE 4096

#define MAX_NAME_LEN 32
// Captures uploaded per session. Anything beyond this goes on the next sync --
// free, because the protocol is a resumable sequence of per-file commits.
#define MAX_PER_SYNC 64

static sync_result_t result;

// Look up the Companion's host before the first request, so "no companion" is
// a distinct, session-level error and not a failure of every file. A public
// name goes to the network's DNS server; a ".local" name (a Companion on the
// LAN, for development) goes out as an mDNS query, built into lwIP. lwIP caches
// the answer, so the HTTP client's own lookup costs nothing.
static esp_err_t resolve_companion(void) {
  // The host: between "://" and the next ':' or '/'. A substring of the URL,
  // so a buffer the URL's size always holds it.
  char host[sizeof(COMPANION_URL)];
  const char *start = strstr(COMPANION_URL, "://");
  const size_t n = start != NULL ? strcspn(start + 3, ":/") : 0;
  if (n == 0) {
    ESP_LOGE(TAG, "Bad COMPANION_URL: %s", COMPANION_URL);
    return ESP_ERR_INVALID_ARG;
  }
  memcpy(host, start + 3, n);
  host[n] = '\0';

  const struct addrinfo hints = {.ai_family = AF_INET, .ai_socktype = SOCK_STREAM};
  struct addrinfo *res = NULL;
  const int err = getaddrinfo(host, NULL, &hints, &res);
  if (err != 0 || res == NULL) {
    ESP_LOGE(TAG, "Could not resolve %s (error %d)", host, err);
    return ESP_FAIL;
  }
  freeaddrinfo(res);
  ESP_LOGI(TAG, "Companion %s resolved", host);
  return ESP_OK;
}

static void set_phase(sync_phase_t phase) {
  result.phase = phase;
  app_events_set(SYNC_PROGRESS_BIT);
}

// End every request with this, not a bare esp_http_client_close(). Body bytes
// that arrive with the headers wait in the client's buffer, and close() leaves
// them there: the next request would read them as the start of its own body.
// (esp_http_client_flush_response() does not clear them either.)
static void end_request(esp_http_client_handle_t client) {
  esp_http_client_clear_response_buffer(client);
  esp_http_client_close(client);
}

// --- Upload phase ------------------------------------------------------------

// Owned by the sync task: allocated when it starts, freed when it ends. Held for
// the seconds a sync runs rather than for the life of the device, which would
// cost ~6 KB of DRAM permanently for a feature used once in a while. Safe to
// keep as file statics because the sync task is never re-entrant.
//
// The MAX_PER_SYNC cap is free: sync is a resumable sequence of independent
// per-file commits, so anything past it simply goes on the next sync.
typedef char capture_name_t[MAX_NAME_LEN];
static capture_name_t *names; // MAX_PER_SYNC entries
static uint8_t *chunk;        // UPLOAD_CHUNK_SIZE bytes

static bool alloc_buffers(void) {
  names = malloc(sizeof(capture_name_t) * MAX_PER_SYNC);
  chunk = malloc(UPLOAD_CHUNK_SIZE);
  return names != NULL && chunk != NULL;
}

static void free_buffers(void) {
  free(names);
  free(chunk);
  names = NULL;
  chunk = NULL;
}

static int compare_names(const void *a, const void *b) { return strcmp((const char *)a, (const char *)b); }

// Unsynced Captures are the *.wav still at the top level: sync moves each one
// into SYNCED_DIR on a 200, so presence at the top level IS the unsynced flag.
// No index, no state file, nothing to corrupt.
static int list_unsynced(void) {
  DIR *dir = opendir(SD_MOUNT_POINT);
  if (dir == NULL) {
    ESP_LOGE(TAG, "Cannot open %s", SD_MOUNT_POINT);
    return 0;
  }

  int count = 0;
  struct dirent *entry;
  while (count < MAX_PER_SYNC && (entry = readdir(dir)) != NULL) {
    if (entry->d_type == DT_DIR) {
      continue; // skips synced/ and transcripts/
    }
    const char *dot = strrchr(entry->d_name, '.');
    if (dot == NULL || strcasecmp(dot, ".wav") != 0) {
      continue;
    }
    strlcpy(names[count], entry->d_name, MAX_NAME_LEN);
    count++;
  }
  closedir(dir);

  qsort(names, count, sizeof(capture_name_t), compare_names);
  return count;
}

// Keep a connection failure distinct from a local read or upload failure.
#define POST_CONNECT_FAILED (-2)

// Returns the HTTP status, or a negative value if the request never completed.
static int post_capture(esp_http_client_handle_t client, const char *path, const char *name) {
  FILE *file = fopen(path, "rb");
  if (file == NULL) {
    ESP_LOGE(TAG, "Cannot open %s", path);
    return -1;
  }
  fseek(file, 0, SEEK_END);
  long size = ftell(file);
  rewind(file);

  char url[URL_LEN];
  snprintf(url, sizeof(url), COMPANION_URL "/captures/%s", name);
  esp_http_client_set_url(client, url);
  esp_http_client_set_method(client, HTTP_METHOD_POST);
  esp_http_client_set_header(client, "Content-Type", "audio/wav");

  int64_t t_start = esp_timer_get_time();

  // Declaring the length up front means no chunked transfer-encoding, and lets
  // the Companion stream straight to disk (ADR 0006).
  esp_err_t err = esp_http_client_open(client, size);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "Connect failed for %s: %s", name, esp_err_to_name(err));
    fclose(file);
    return POST_CONNECT_FAILED;
  }

  int status = -1;
  bool sent_all = true;
  size_t read;
  while ((read = fread(chunk, 1, UPLOAD_CHUNK_SIZE, file)) > 0) {
    if (esp_http_client_write(client, (const char *)chunk, read) != (int)read) {
      ESP_LOGE(TAG, "Write failed for %s", name);
      sent_all = false;
      break;
    }
  }

  // Blocks until the Companion has fsync'd and renamed the file, so a 200
  // genuinely means committed -- which is what makes the local rename safe.
  if (sent_all && esp_http_client_fetch_headers(client) >= 0) {
    status = esp_http_client_get_status_code(client);
  }

  // ~95% of this is the network write (measured), so a slow rate means the
  // link: weak AP or busy channel.
  int64_t ms = (esp_timer_get_time() - t_start) / 1000;
  ESP_LOGI(TAG, "%s: %ld KB in %lld ms (%lld KB/s)", name, size / 1024, ms,
           ms > 0 ? (int64_t)size / ms * 1000 / 1024 : 0);

  fclose(file);
  end_request(client);
  return status;
}

// Uploads every unsynced Capture, oldest-first. Returns false only on a
// session-level failure (auth or unavailable service) -- a per-file failure is counted and skipped, so
// that one unsendable Capture cannot become a poison pill that aborts every
// future sync and silently blocks everything behind it (see CONTEXT.md).
static bool upload_captures(esp_http_client_handle_t client) {
  const int count = list_unsynced();

  for (int i = 0; i < count; i++) {
    const char *name = names[i];
    char from[64], to[80];
    snprintf(from, sizeof(from), "%s/%s", SD_MOUNT_POINT, name);
    snprintf(to, sizeof(to), "%s/%s", SYNCED_DIR, name);

    int status = post_capture(client, from, name);
    if (status == 409) {
      // Different audio already owns this stem (or its old transcript predates
      // receipts). Persist a fresh stem before retrying so a reset is harmless.
      // Wi-Fi is on during Sync, providing entropy for esp_random().
      char fresh[MAX_NAME_LEN], fresh_path[64];
      snprintf(fresh, sizeof(fresh), "retry_%08" PRIx32 "%08" PRIx32 ".wav", esp_random(), esp_random());
      snprintf(fresh_path, sizeof(fresh_path), SD_MOUNT_POINT "/%s", fresh);
      snprintf(to, sizeof(to), SYNCED_DIR "/%s", fresh);
      if (access(fresh_path, F_OK) != 0 && access(to, F_OK) != 0 && rename(from, fresh_path) == 0) {
        strlcpy(from, fresh_path, sizeof(from));
        strlcpy(names[i], fresh, MAX_NAME_LEN);
        status = post_capture(client, from, name);
      }
    }

    if (status == POST_CONNECT_FAILED || status == 502 || status == 503) {
      result.error = SYNC_ERR_NO_COMPANION;
      return false;
    }
    if (status == 401) {
      ESP_LOGE(TAG, "Unauthorized: token mismatch");
      result.error = SYNC_ERR_UNAUTHORIZED;
      return false; // permanent until reflash; every other file would 401 too
    }

    // A 200 means the Companion has committed the file, so filing it away
    // locally is safe. If the rename itself fails we re-upload next sync --
    // idempotent by filename, so harmless, but worth counting as a failure.
    if (status == 200 && rename(from, to) == 0) {
      result.uploaded++;
      ESP_LOGI(TAG, "Uploaded %s", name);
    } else {
      ESP_LOGW(TAG, "Upload of %s failed (status %d), leaving unsynced", name, status);
      result.failed++;
    }
  }

  return true;
}

// --- Download phase ----------------------------------------------------------

// A .part is the wreckage of a download interrupted by a dead battery. Cleared
// at sync start so it can never be mistaken for a real Transcript.
static void clean_stray_parts(void) {
  DIR *dir = opendir(TRANSCRIPTS_DIR);
  if (dir == NULL) {
    return;
  }

  struct dirent *entry;
  while ((entry = readdir(dir)) != NULL) {
    const char *dot = strrchr(entry->d_name, '.');
    if (dot != NULL && strcmp(dot, ".part") == 0) {
      // Sized from the types, not guessed
      char path[sizeof(TRANSCRIPTS_DIR) + 1 + sizeof(entry->d_name)];
      snprintf(path, sizeof(path), "%s/%s", TRANSCRIPTS_DIR, entry->d_name);
      ESP_LOGW(TAG, "Removing stray %s", path);
      remove(path);
    }
  }
  closedir(dir);
}

static bool have_transcript(const char *name) {
  char path[sizeof(TRANSCRIPTS_DIR) + 1 + MAX_NAME_LEN];
  snprintf(path, sizeof(path), "%s/%s", TRANSCRIPTS_DIR, name);
  // Existence, not contents: no FILE handle to allocate against the VFS's
  // 5-file budget, and no open/close of a file we never read.
  return access(path, F_OK) == 0;
}

// GET one Transcript, streamed to a .part and renamed only after a clean read to
// EOF. That atomicity is what makes the presence-diff safe: a truncated .txt
// would otherwise look like "already have it" forever (ADR 0006).
static bool download_transcript(esp_http_client_handle_t client, const char *name) {
  char url[URL_LEN];
  snprintf(url, sizeof(url), COMPANION_URL "/transcripts/%s", name);
  esp_http_client_set_url(client, url);
  esp_http_client_set_method(client, HTTP_METHOD_GET);

  if (esp_http_client_open(client, 0) != ESP_OK) {
    ESP_LOGE(TAG, "Connect failed for %s", name);
    return false;
  }

  esp_http_client_fetch_headers(client);
  const int status = esp_http_client_get_status_code(client);
  if (status != 200) {
    // 404 just means not transcribed yet: skip, try again next sync.
    ESP_LOGW(TAG, "Transcript %s not ready (status %d)", name, status);
    end_request(client);
    return false;
  }

  char final_path[sizeof(TRANSCRIPTS_DIR) + 1 + MAX_NAME_LEN];
  char part_path[sizeof(final_path) + sizeof(".part")];
  snprintf(final_path, sizeof(final_path), "%s/%s", TRANSCRIPTS_DIR, name);
  snprintf(part_path, sizeof(part_path), "%s.part", final_path);

  FILE *file = fopen(part_path, "wb");
  if (file == NULL) {
    ESP_LOGE(TAG, "Cannot open %s", part_path);
    end_request(client);
    return false;
  }

  bool ok = true;
  int read;
  while ((read = esp_http_client_read(client, (char *)chunk, UPLOAD_CHUNK_SIZE)) > 0) {
    if (fwrite(chunk, 1, read, file) != (size_t)read) {
      ESP_LOGE(TAG, "Write failed for %s", part_path);
      ok = false;
      break;
    }
  }
  if (read < 0) {
    ok = false; // connection died mid-body
  }

  fclose(file);
  end_request(client);

  if (!ok || rename(part_path, final_path) != 0) {
    remove(part_path); // never leave a truncated .txt behind
    return false;
  }
  return true;
}

// Fetch the Companion's list of ready Transcripts and pull the ones we lack.
static void download_transcripts(esp_http_client_handle_t client) {
  esp_http_client_set_url(client, COMPANION_URL "/transcripts");
  esp_http_client_set_method(client, HTTP_METHOD_GET);

  if (esp_http_client_open(client, 0) != ESP_OK) {
    result.error = SYNC_ERR_NO_COMPANION;
    ESP_LOGE(TAG, "Cannot fetch transcript list");
    return;
  }

  const int64_t length = esp_http_client_fetch_headers(client);
  const int status = esp_http_client_get_status_code(client);
  if (length < 0 || status != 200) {
    result.error = status == 401 ? SYNC_ERR_UNAUTHORIZED : SYNC_ERR_NO_COMPANION;
    ESP_LOGW(TAG, "Transcript list unavailable (status %d)", status);
    end_request(client);
    return;
  }

  // The body is ["note_0003.txt",...] and names hold no quotes or escapes, so
  // a name is whatever sits between a quote pair. Scanned as it streams, since
  // the list outgrows any buffer. Only missing names take a slot, so each sync
  // catches up by up to MAX_PER_SYNC however long the list.
  int count = 0;
  char name[MAX_NAME_LEN];
  int len = -1; // -1: outside quotes. MAX_NAME_LEN: too long to keep.
  int read;
  while (count < MAX_PER_SYNC && (read = esp_http_client_read(client, (char *)chunk, UPLOAD_CHUNK_SIZE)) > 0) {
    for (int i = 0; i < read && count < MAX_PER_SYNC; i++) {
      const char c = (char)chunk[i];
      if (c != '"') {
        if (len >= 0 && len < MAX_NAME_LEN) {
          name[len++] = c;
        }
        continue;
      }
      if (len < 0) {
        len = 0;
        continue;
      }
      const bool fits = len < MAX_NAME_LEN;
      if (fits) {
        name[len] = '\0';
      }
      len = -1;

      // A name from the network becomes a path: refuse one that climbs out of
      // TRANSCRIPTS_DIR or that would truncate into another name.
      if (!fits || strchr(name, '/') != NULL || strstr(name, "..") != NULL) {
        ESP_LOGW(TAG, "Refusing suspicious transcript name");
        continue;
      }
      if (!have_transcript(name)) {
        strlcpy(names[count++], name, MAX_NAME_LEN);
      }
    }
  }
  end_request(client);

  // A failed fetch is not a sync failure: the next sync asks again.
  for (int i = 0; i < count; i++) {
    if (download_transcript(client, names[i])) {
      result.downloaded++;
      ESP_LOGI(TAG, "Downloaded %s", names[i]);
    }
  }
}

// Correct the board clock once per Sync, using the first valid HTTP Date.
static esp_err_t handle_http_header(esp_http_client_event_t *event) {
  bool *clock_set = event->user_data;
  if (event->event_id == HTTP_EVENT_ON_HEADER && !*clock_set && strcasecmp(event->header_key, "Date") == 0) {
    struct tm utc = {};
    const char *end = strptime(event->header_value, "%a, %d %b %Y %H:%M:%S GMT", &utc);
    if (end != NULL && *end == '\0') {
      *clock_set = pcf85063_set(&utc) == ESP_OK;
    }
  }
  return ESP_OK;
}

static void sync_task(void *arg) {
  result = (sync_result_t){};
  esp_http_client_handle_t client = NULL;

  if (!alloc_buffers()) {
    ESP_LOGE(TAG, "Cannot allocate sync buffers");
    result.error = SYNC_ERR_INTERNAL;
    goto done;
  }

  set_phase(SYNC_PHASE_CONNECTING);
  result.error = sync_wifi_join();
  if (result.error != SYNC_OK) {
    goto done; // session-level
  }

  set_phase(SYNC_PHASE_RESOLVING);
  if (resolve_companion() != ESP_OK) {
    result.error = SYNC_ERR_NO_COMPANION;
    goto done; // session-level: no point retrying files
  }

  // One client handle for the whole session: the bearer token is set once here
  // and rides every request, since the Companion 401s anything without it.
  //
  // The socket is not held open between requests: esp_http_client_open()
  // always makes a new connection (IDF v6.0). With https that is a TLS
  // handshake per request, so the handle keeps the TLS session ticket from the
  // first one: each later handshake resumes it and skips the key exchange and
  // the certificate check.
  //
  // The certificate is checked against the IDF root bundle. Its dates are not
  // checked (CONFIG_MBEDTLS_HAVE_TIME_DATE is off): the clock may be unset
  // before the first Sync, and the Sync is what sets it.
  bool clock_set = false;
  esp_http_client_config_t http_cfg = {
      .event_handler = handle_http_header,
      .user_data = &clock_set,
      .url = COMPANION_URL,
      .timeout_ms = HTTP_TIMEOUT_MS,
      .crt_bundle_attach = esp_crt_bundle_attach,
#if CONFIG_ESP_TLS_CLIENT_SESSION_TICKETS
      .save_client_session = strncmp(COMPANION_URL, "https://", 8) == 0,
#endif
  };
  client = esp_http_client_init(&http_cfg);
  if (client == NULL) {
    result.error = SYNC_ERR_INTERNAL;
    goto done;
  }

  char auth[96];
  snprintf(auth, sizeof(auth), "Bearer %s", COMPANION_TOKEN);
  esp_http_client_set_header(client, "Authorization", auth);

  clean_stray_parts();

  set_phase(SYNC_PHASE_UPLOADING);
  if (!upload_captures(client)) {
    goto done; // upload_captures set the session-level error
  }

  set_phase(SYNC_PHASE_DOWNLOADING);
  download_transcripts(client);

done:
  if (client != NULL) {
    esp_http_client_cleanup(client);
  }
  sync_wifi_off();
  free_buffers();

  result.phase = SYNC_PHASE_DONE;
  app_events_set(SYNC_ENDED_BIT);
  vTaskDelete(NULL);
}

esp_err_t sync_start(void) {
  // 12 KB, not 8: the TLS handshake (ECDHE and certificate checks) runs on
  // this stack. Held only while a Sync runs.
  BaseType_t err = xTaskCreate(sync_task, "sync_task", 12288, NULL, 5, NULL);
  return (err == pdPASS) ? ESP_OK : ESP_FAIL;
}

sync_result_t sync_get_result(void) { return result; }
