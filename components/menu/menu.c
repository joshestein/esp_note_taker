#include "menu.h"

#include "display_bsp.h"

// One row per card, in display order. To add a card, add a row here and handle
// its intent in main.c.
static const struct {
  const char *label;
  menu_intent_t intent;
} CARDS[] = {
    {"Sync", MENU_INTENT_SYNC},
    {"Sleep", MENU_INTENT_SLEEP},
    {"Power off", MENU_INTENT_POWER_OFF},
};
#define CARD_COUNT ((int)(sizeof(CARDS) / sizeof(CARDS[0])))

static int selection = 0;

static void paint(void) {
  const char *labels[CARD_COUNT];
  for (int i = 0; i < CARD_COUNT; i++) {
    labels[i] = CARDS[i].label;
  }
  display_show_menu(labels, CARD_COUNT, selection);
}

void menu_enter(void) {
  selection = 0;
  paint();
}

void menu_step(void) {
  selection = (selection + 1) % CARD_COUNT;
  paint();
}

menu_intent_t menu_act(void) { return CARDS[selection].intent; }
