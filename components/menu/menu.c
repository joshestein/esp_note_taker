#include "menu.h"

#include "display_bsp.h"
#include "esp_log.h"

static const char *TAG = "menu";

static const char *const CARD_LABELS[] = {
    "Sync",
    "Sleep",
    "Power off",
};
#define CARD_COUNT ((int)(sizeof(CARD_LABELS) / sizeof(CARD_LABELS[0])))

static int selection = 0;

void menu_enter(void) {
  selection = 0;
  display_show_menu(CARD_LABELS, CARD_COUNT, selection);
}

void menu_step(void) {
  selection = (selection + 1) % CARD_COUNT;
  display_show_menu(CARD_LABELS, CARD_COUNT, selection);
}

menu_intent_t menu_act(void) {
  switch (selection) {
  case 0:
    return MENU_INTENT_SYNC;
  case 1:
    return MENU_INTENT_SLEEP;
  case 2:
    return MENU_INTENT_POWER_OFF;
  default:
    ESP_LOGE(TAG, "No action for card %d", selection);
    return MENU_INTENT_NONE;
  }
}
