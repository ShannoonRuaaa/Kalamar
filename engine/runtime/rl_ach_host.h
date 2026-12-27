#ifndef RL_ACH_HOST_H
#define RL_ACH_HOST_H

#ifdef __cplusplus
extern "C" {
#endif

// Initializes Recomp Achievements lazily when RL_SESSION is set, then ticks once per presented frame.
void rl_ach_host_frame(long long world_us);

// Reports a save load so unlocks from loaded progress are marked Casual.
void rl_ach_host_save_loaded(void);

// Marks the current session Casual (for example when a cheat is enabled).
void rl_ach_host_casual(const char *reason);

#ifdef __cplusplus
}
#endif

#endif
