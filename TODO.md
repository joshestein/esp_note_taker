# TODO

Implementation checklist for the voice-memo recording flow. See `CONTEXT.md` for terms and `docs/adr/` for the reasoning behind decisions.

## Recording flow (core)

- [ ] PSRAM ring/double buffer between codec read and SD write (absorbs SD write stalls)

## State machine (replace stub in `main.c`)


## Reliability

- [ ] 2-second minimum Capture: discard whole Capture if shorter (measure in bytes, 64,000 = 2s mono). **Mechanic undecided** -- see Open below
- [ ] Error Indication LED pattern on that failure (currently only logs)
- [ ] No SD card at record start: refuse to start, Error Indication, stay Idle
- [ ] Resource auto-stop: stop cleanly on low battery / near-full card (thresholds TBD)

## Power management

- [ ] **Verify on battery (USB tethering perturbs both):** inline current drops toward the ~1-2mA of ADR 0001; GPIO17 survives (alive + wakes on both buttons); recording round-trips cleanly (playback not pitch-shifted -> I2S rate correct under APB=160). `esp_pm_dump_locks()` shows no lock in Idle. `CONFIG_ESP_SLEEP_DEBUG=y` for sleep/wake transition logs
- [ ] **Dev ergonomics:** reflashing while PM is on can fail auto-reset ("No serial data received") -- a sleeping chip won't take the USB-Serial-JTAG reset. Recover via manual download mode (hold BOOT/Record = GPIO0, tap EN, release). If it gets tedious, delay `esp_pm_configure()` a few seconds after boot so esptool can catch the chip awake
- [ ] **`read_busy` has no timeout** (`epaper_driver_bsp.cpp:123`): any panel stall becomes an infinite loop, as the watchdog above showed. Bound the wait and surface a failure instead of hanging

## Open design decisions

- [ ] **2s-discard mechanic (Q7):** buffer-first (don't open file until 2s buffered) vs write-then-delete (`remove()` on short stop)
- [ ] Auto-stop thresholds: battery %, free-space margin
- [ ] Error Indication LED pattern (blink cadence, distinct from steady Recording Indicator)

## Menu + UI

- [ ] Deferred: **Storage card** -- free space + # Captures, read-only. Needs new `sdcard_bsp` surface (`esp_vfs_fat_info` for free bytes; a real file count -- `sdcard_scan_max()` is the highest `note_NNNN`, not a count, and drifts on every discarded short Capture). Then `main.c` gathers the values and passes them into `menu_enter()`, so `menu` never depends on `sdcard_bsp`. **Decide first:** does the count mean *all* Captures (snapshot stays valid across a sync) or *unsynced* ones (sync mutates it, so Storage needs a re-render path)?
- [ ] Deferred: **Recordings card** -- blocked on the playback path. First card needing a second level (its action drills into the Capture list, where Menu btn steps Captures and long-press pops a level instead of exiting)
- [ ] Rejected: a Record card. Record btn from Idle already captures in one press
- [ ] Playback path: `esp_codec_dev_write` via `audio_bsp`. Power the speaker amp on first: `Audio_PWR_PIN` (GPIO42) LOW; the codec driver drives PA_CTRL (GPIO46) enable itself. Amp back off after playback
- [ ] Storage card: free space, # Captures, erase-synced action

## Companion (`companion/` -- Python + Flask, see ADR 0008)

- [ ] Deferred: native-app packaging (Briefcase) for mixed-OS friends -- not Docker (breaks LAN mDNS, ADR 0008). `parakeet-mlx` is Apple Silicon only; try `onnx-asr` first
- [ ] With the Recordings card: tell the device which Captures are Broken

## Sync (device side; companion lives in `companion/`)

Implements the client side of `docs/sync-protocol.md` (reasoning in ADR 0003 / 0006). The wire behavior *is* the contract; tasks below are device plumbing, not a restatement of it.

- [ ] Recordings card: show one-line transcript preview if present (hold only, no reader)
- [ ] Allow companion to take ?since=note_0042 as param, device can supply cursor
- [ ] Deferred (Tier 2): TLS -- encrypt body + pinned-cert Companion verify. Additive over the token
- [ ] Deferred: throttled live counter (`7/20`) instead of phase-level
- [ ] Deferred: between-file cancel (Menu sets a flag; current file finishes its commit, then bail clean to Menu, never mid-`POST`)

## Refactors

- [ ] **`sdcard_bsp` owns the card layout; `sync` becomes protocol-only.** Today `sync.c` opens `SD_MOUNT_POINT` itself, hand-builds `/synced/` and `/transcripts/` paths at five sites (with five different buffer sizes), and performs the `rename()` that *is* the domain move "file this Capture into the Synced folder" -- while `sdcard_bsp` separately enumerates the same directories. Neither component owns the layout; they agree by convention through `config.h` macros, and they have already broken each other once (the counter collapsed after a sync, because `sync` moves the files `sdcard_bsp` counts -- the comment now in `sdcard_scan_max()` is the scar). Steps:
  1. Move `SD_MOUNT_POINT` / `SYNCED_DIR` / `TRANSCRIPTS_DIR` / `NOTE_FILENAME_FMT` out of `config.h` (which goes back to being the board pin map) and into `sdcard_bsp.h`
  2. Give `sdcard_bsp` the domain surface: `sdcard_list_unsynced(names, max)`, `sdcard_mark_synced(name)`, `sdcard_has_transcript(name)`, `sdcard_open_transcript_part(name)` / `sdcard_commit_transcript(name)` / `sdcard_discard_transcript_part(name)`, `sdcard_clean_stray_parts()`. Path-building and the `.part` atomicity dance live behind these, once
  3. One owner of the Capture-name grammar, there too: `capture_name_valid(name)` as a **positive** match on `note_NNNN.{wav,txt}`, replacing the `strlen`/`strchr('/')`/`strstr("..")` blacklist `sync.c` uses on names arriving over the wire. The grammar is currently spelled three ways (`NOTE_FILENAME_FMT`, a literal `sscanf` in `sdcard_bsp.c`, the blacklist in `sync.c`) -- and the deferred RTC rename to `note_YYYYMMDD_HHMMSS.wav` has to touch all three
  4. `sync.c` then calls those and builds no path; `components/sync/CMakeLists.txt` gains `REQUIRES sdcard_bsp`. That it has no such dependency today, while doing all this file work, is the tell
  5. Fold `clean_stray_parts()`'s walk and `have_transcript()`'s per-name lookup into a single `readdir` pass at download start (today: one directory traversal per listed Transcript, on top of the one already done)
- [ ] **Initialise the Capture counter on demand** (ADR 0009). Keep counter state inside filename selection. Call `sdcard_scan_max()` only on the first numeric fallback after boot and reuse the result in memory. Verify that a timestamped Capture skips the scan and that consecutive fallbacks advance past existing files in both folders.
- [ ] Reconcile **Finalizing** (CONTEXT.md) with the code: the `FINALISING` enum member was never assigned, so it is gone. The work still happens (inline in the `CAPTURE_ENDED_BIT` branch) and the drop-presses rule is enforced by the `arrived_in` guard. Either say that in CONTEXT.md, or make it a real state.
- [ ] `display_bsp`: extract `swap_screen(slot, fresh, full_refresh)` -- `display_show_message` and `display_show_menu` repeat the same build/load/free dance, and the load-before-free ordering constraint is commented in only one of them. Same file, the "create a black label" idiom is copy-pasted six times (`set_white_background` is the pattern to follow)
- [ ] `menu.c`: one table, `struct { const char *label; menu_intent_t intent; } CARDS[]`, replacing `CARD_LABELS[]` + the index-aligned `switch (selection)`. Adding the Storage card otherwise means editing two lists that must stay in step. `MENU_INTENT_NONE` and its dead `default:` go with it
- [ ] `companion/app.py`: `create_app()` factory -- the Whisper model load, the worker thread, and `enqueue_pending()` are import-time side effects today, so the Flask reloader does them twice and the module cannot be imported by a test. Also `capture_path()`/`transcript_path()`/`part_path()` helpers: the `.part`-then-`replace` commit, which is the protocol invariant the design rests on, is currently spelled two different ways

## Deferred

- [ ] WiFi provisioning: USB-serial pairing via companion, or SoftAP (replaces hardcoded creds)
- [ ] Automatic/background sync (pending power budget)
- [ ] Bonus: device-hosted LAN download page (no transcription)
- [ ] Manual time-set UI -- likely unnecessary once sync time-set (Companion `Date` header) works
- [ ] There is a brief pop at the start of all recordings - can we remove it?
- [ ] Make font text larger
- [ ] Playback recordings
- [ ] Fix not waking from deep sleep to record
