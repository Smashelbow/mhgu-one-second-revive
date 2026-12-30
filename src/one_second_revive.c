/*
 * one_second_revive.c - MHGU 1.4.0 Forge plugin, step 1 + step 2
 *
 * Step 1: the game's death routine (main text offset 0x2C3220, runtime
 * 0x4C3220) starts a 600-frame fall timer at player+0x27A0. This detour lets
 * the original routine run and then clamps that timer to 60 frames.
 *
 * Step 2: the respawn routine (main text offset 0x2AD6FC, runtime 0x4AD6FC)
 * in cart mode (player+0x1470 == 3) sets a 600-frame wake timer at
 * player+0x2B40 and starts action 0x200 ("waking up at camp"). After the
 * original respawn returns, the detour clears that timer and the 20-frame
 * input hold at player+0x1464, then asks the game to set the standing action
 * (1:0) through 0x4831E0. The cart count, HP, camp point and every other
 * respawn step are still done by the original game code.
 *
 * Remote or NPC hunters are left alone.
 */
#include <stdbool.h>
#include <stdint.h>

typedef uint32_t u32;
typedef uint16_t u16;

typedef struct {
    uint16_t major, minor, patch;
    char name[64];
} PluginInitParam;

/* Forge 2.0 hook handle (24 bytes on the guest side). */
typedef struct {
    void *target;
    void *detour;
    void *original;
    void *context;
    void **cell;
    bool has_context;
} Hook;

extern u32 forge_mem_getMainTextAddr(void);
extern Hook forge_hook_create(void *target, void *detour, void **original);
extern void forge_log(int level, const char *fmt, ...);

#define EXPORT __attribute__((visibility("default")))

/* main text offset = runtime address 0x4C3220 - 0x200000. */
#define TEXT_OFF_DEATH_ROUTINE 0x2C3220u
#define EXPECT_WORD0 0xE92D4070u /* push {r4, r5, r6, lr} */
#define EXPECT_WORD1 0xE24DD008u /* sub  sp, sp, #8 */

#define PLAYER_LOCAL_FLAG 0x13CCu
#define PLAYER_DEATH_TIMER 0x27A0u
#define PLAYER_ENTRY_MODE 0x1470u
#define PLAYER_WAKE_TIMER 0x2B40u
#define PLAYER_INPUT_HOLD 0x1464u
#define PLAYER_ACT_GROUP 0x2506u
#define PLAYER_ACT_NO 0x250Au

/* Positive IEEE-754 floats compare like their bit patterns. */
#define FLOAT_60 0x42700000u  /* 60.0f frames */
#define FLOAT_POS_INF 0x7F800000u

#define TEXT_OFF_RESPAWN 0x2AD6FCu
#define EXPECT_RESPAWN_WORD0 0xE92D4FF0u /* push {r4-r11, lr} */
#define EXPECT_RESPAWN_WORD1 0xE24DD004u /* sub  sp, sp, #4 */
#define TEXT_OFF_SET_ACTION 0x2831E0u    /* runtime 0x4831E0: set action */

static u32 main_text;
static u32 (*orig_death)(u32 player, u32 kind);
static void (*orig_respawn)(u32 player, u32 pos, u32 yaw, u32 zone, u32 arg5);
static void (*set_action)(u32 player, u32 group, u32 action, u32 param);
static bool installed;
static bool respawn_installed;
static bool logged_clamp;
static bool logged_cart_skip;

static u32 death_timer_detour(u32 player, u32 kind)
{
    u32 result = orig_death(player, kind);

    if (player && (*(volatile u32 *)(uintptr_t)(player + PLAYER_LOCAL_FLAG) & 1u)) {
        volatile u32 *timer = (volatile u32 *)(uintptr_t)(player + PLAYER_DEATH_TIMER);
        u32 bits = *timer;
        if (bits > FLOAT_60 && bits < FLOAT_POS_INF) {
            *timer = FLOAT_60;
            if (!logged_clamp) {
                logged_clamp = true;
                forge_log(1, "[one-second-revive] death timer clamped to 60 frames");
            }
        }
    }
    return result;
}

static void cart_respawn_detour(u32 player, u32 pos, u32 yaw, u32 zone, u32 arg5)
{
    bool fast_cart = false;
    if (player && (*(volatile u32 *)(uintptr_t)(player + PLAYER_LOCAL_FLAG) & 1u) &&
        *(volatile u32 *)(uintptr_t)(player + PLAYER_ENTRY_MODE) == 3u)
        fast_cart = true;

    orig_respawn(player, pos, yaw, zone, arg5);
    if (!fast_cart)
        return;

    u32 timer_before = *(volatile u32 *)(uintptr_t)(player + PLAYER_WAKE_TIMER);
    u32 hold_before = *(volatile u32 *)(uintptr_t)(player + PLAYER_INPUT_HOLD);

    /* Put the hunter straight into the game's standing action, then clear
       the wake timer and the respawn input hold. */
    set_action(player, 1, 0, 0);
    *(volatile u32 *)(uintptr_t)(player + PLAYER_WAKE_TIMER) = 0;
    *(volatile u32 *)(uintptr_t)(player + PLAYER_INPUT_HOLD) = 0;

    if (!logged_cart_skip) {
        logged_cart_skip = true;
        forge_log(1, "[one-second-revive] cart wake skipped: timer %08x -> 0, hold %08x -> 0, act now %04x:%04x, mode %u",
                  timer_before, hold_before,
                  *(volatile u16 *)(uintptr_t)(player + PLAYER_ACT_GROUP),
                  *(volatile u16 *)(uintptr_t)(player + PLAYER_ACT_NO),
                  *(volatile u32 *)(uintptr_t)(player + PLAYER_ENTRY_MODE));
    }
}

EXPORT void forge_onLoad(PluginInitParam *params)
{
    /* Fill the fields by hand: a struct assignment can add an
       __aeabi_memcpy import, which a Forge plugin does not need. */
    params->major = 2;
    params->minor = 0;
    params->patch = 0;
    volatile char *dst = params->name;
    const char *src = "One Second Revive (step 2: death + cart skip)";
    do {
        *dst++ = *src;
    } while (*src++);
}

EXPORT void forge_onInit(void)
{
    main_text = forge_mem_getMainTextAddr();
    if (!main_text) {
        forge_log(3, "[one-second-revive] main text address is 0: not installed");
        return;
    }

    u32 target = main_text + TEXT_OFF_DEATH_ROUTINE;
    volatile const u32 *entry = (volatile const u32 *)(uintptr_t)target;
    if (entry[0] != EXPECT_WORD0 || entry[1] != EXPECT_WORD1) {
        forge_log(3, "[one-second-revive] unexpected death routine at %08x: %08x %08x: not installed",
                  target, entry[0], entry[1]);
        return;
    }

    Hook hook = forge_hook_create((void *)(uintptr_t)target, (void *)death_timer_detour,
                                  (void **)&orig_death);
    (void)hook;
    if (!orig_death) {
        forge_log(3, "[one-second-revive] forge_hook_create failed for %08x", target);
        return;
    }

    installed = true;
    forge_log(1, "[one-second-revive] installed at %08x: 600-frame death timer -> 60 frames",
              target);

    u32 respawn_target = main_text + TEXT_OFF_RESPAWN;
    volatile const u32 *respawn_entry = (volatile const u32 *)(uintptr_t)respawn_target;
    if (respawn_entry[0] != EXPECT_RESPAWN_WORD0 || respawn_entry[1] != EXPECT_RESPAWN_WORD1) {
        forge_log(3, "[one-second-revive] unexpected respawn routine at %08x: %08x %08x: cart skip not installed",
                  respawn_target, respawn_entry[0], respawn_entry[1]);
        return;
    }

    set_action = (void (*)(u32, u32, u32, u32))(uintptr_t)(main_text + TEXT_OFF_SET_ACTION);
    Hook respawn_hook = forge_hook_create((void *)(uintptr_t)respawn_target, (void *)cart_respawn_detour,
                                          (void **)&orig_respawn);
    (void)respawn_hook;
    if (!orig_respawn) {
        forge_log(3, "[one-second-revive] forge_hook_create failed for respawn %08x", respawn_target);
        return;
    }
    respawn_installed = true;
    forge_log(1, "[one-second-revive] installed respawn hook at %08x: cart wake timer -> 0, action 0x200 -> standing",
              respawn_target);
}
