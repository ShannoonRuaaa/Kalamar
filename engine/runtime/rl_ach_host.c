#include "rl_ach_host.h"
#include "third_party/rl_achievements/include/rl_achievements.h"
#include <stdlib.h>
#include <string.h>

// Save and cheat callbacks can run on guest threads. Only the presentation
// thread drives the SDK, including initialization and reconnect attempts.
enum { SAVE_LOADED = 1, CHEATS = 2 };
static unsigned pending;
static int initialized, enabled, played_minute;

void rl_ach_host_frame(long long world_us) {
    if (!initialized) {
        initialized = 1;
        const char *session = getenv("RL_SESSION");
        const char *launcher = getenv("RECOMPLAUNCHER");
        if (!launcher || strcmp(launcher, "1") || !session || !*session) return;
        // Local launcher IPC only. Never accept a TCP session or remote pipe.
#ifdef _WIN32
        if (strchr(session, ':') || strchr(session, '/') || strchr(session, '\\')) return;
#else
        if (session[0] != '/') return;
#endif
        rl_ach_set_info("kalamar", "0.6.0");
        // The SDK queues events when the listener is still starting.
        rl_ach_init("", NULL, NULL);
        enabled = 1;
    }
    if (!enabled) return;
    unsigned flags = __atomic_exchange_n(&pending, 0, __ATOMIC_ACQUIRE);
    if (flags & CHEATS) rl_ach_casual("cheats");
    if (flags & SAVE_LOADED) rl_ach_save_loaded();
    rl_ach_frame();
    if (!played_minute && world_us >= 60000000LL) {
        played_minute = 1;
        rl_ach_event("first_minute");
    }
}
void rl_ach_host_save_loaded(void) { __atomic_fetch_or(&pending, SAVE_LOADED, __ATOMIC_RELEASE); }
void rl_ach_host_casual(const char *reason) {
    if (reason && *reason) __atomic_fetch_or(&pending, CHEATS, __ATOMIC_RELEASE);
}

// Optional RetroAchievements client is disabled.
void rl__ra_frame(void) {}
void rl__ra_shutdown(void) {}
