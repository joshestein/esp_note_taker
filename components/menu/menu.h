#ifndef MENU_H
#define MENU_H

// No button press for this long closes the Menu. main.c applies it: it is the
// timeout of its event wait while the Menu is open, so the Menu needs no timer.
#define MENU_TIMEOUT_MS 30000

typedef enum {
  MENU_INTENT_NONE = 0,
  MENU_INTENT_SYNC,
  MENU_INTENT_SLEEP,
  MENU_INTENT_POWER_OFF,
} menu_intent_t;

void menu_enter(void);
menu_intent_t menu_act(void);
void menu_step(void);

#endif
