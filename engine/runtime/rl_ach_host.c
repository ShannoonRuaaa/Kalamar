#include "rl_ach_host.h"
#include "third_party/rl_achievements/include/rl_achievements.h"
#include <stdlib.h>

static int g_init_done;
static int g_connected;

static void ensure_init(void) {
    if (__atomic_load_n(&g_init_done, __ATOMIC_ACQUIRE)) return;
    int expected = 0;
    if (!__atomic_compare_exchange_n(&g_init_done, &expected, 1, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return;
    const char *session = getenv("RL_SESSION");
    if (!session || !session[0]) return;
    rl_ach_set_info("kalamar", "0.6.0");
    g_connected = rl_ach_init("", NULL, NULL);
}

void rl_ach_host_frame(void) {
    ensure_init();
    if (g_connected) rl_ach_frame();
}

void rl_ach_host_save_loaded(void) {
    ensure_init();
    if (g_connected) rl_ach_save_loaded();
}

// Stubs for optional RetroAchievements client (not enabled in this build).
void rl__ra_frame(void) {}
void rl__ra_shutdown(void) {}

void rl_ach_host_casual(const char *reason) {
    ensure_init();
    if (g_connected && reason && reason[0]) rl_ach_casual(reason);
}
