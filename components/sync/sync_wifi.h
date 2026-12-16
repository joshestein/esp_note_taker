#ifndef SYNC_WIFI_H
#define SYNC_WIFI_H

#include "sync.h"

// The radio side of a Sync. Private to the sync component, and called only from
// the sync task.

// Scans, joins the strongest saved network in range (wifi_secrets.h), or gives
// up. Bounded: never hangs the sync task. Returns SYNC_OK, or the session-level
// error. The radio can be up after a failure: call sync_wifi_off() in every
// case.
sync_error_t sync_wifi_join(void);

// Radio off.
void sync_wifi_off(void);

#endif
