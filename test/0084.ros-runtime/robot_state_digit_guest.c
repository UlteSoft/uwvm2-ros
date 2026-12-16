/* Read-only Digit recording test. Bind the single workspace used by this
   application. The SDK's tests/guest.c separately exercises every region,
   negative calls and cross-memory codec combinations on every packet. */
#include "guest.h"

#define REQUIRE(expr) do { if (!(expr)) __builtin_trap(); } while (0)
#define SESSION_CALL(expr) do { int rc; do { rc = (expr); } while (rc == 11); REQUIRE(!rc); } while (0)

static wros_state_session session;
static uint8_t decoded[WROS_STATE_MAX_BYTES], encoded[WROS_STATE_MAX_BYTES];

#ifdef WROS_TEST_SECONDARY
__builtin_wasm_memory_define(1,32,0,0,1,2,"");
__builtin_wasm_memory_define(2,64,0,0,1,2,"");
__builtin_wasm_memory_define(3,64,16,0,1,2,"");
__builtin_wasm_memory_define(4,64,16,1,1,2,"");
#if WROS_TEST_SECONDARY == 1
WROS_STATE_DEFINE_MEMORY(storage, wasm32, 1, 16)
#elif WROS_TEST_SECONDARY == 2
WROS_STATE_DEFINE_MEMORY(storage, wasm64, 2, 16)
#elif WROS_TEST_SECONDARY == 3
WROS_STATE_DEFINE_MEMORY(storage, wasm64_adm16, 3, 16)
#elif WROS_TEST_SECONDARY == 4
WROS_STATE_DEFINE_MEMORY(storage, wasm64_adm16, 4, 16)
#else
#error Unsupported workspace
#endif
#endif

__attribute__((export_name("_start"))) void start(void) {
#ifdef WROS_TEST_SECONDARY
    wros_state_memory region;
#if WROS_TEST_SECONDARY == 4
    storage_pointer base = __builtin_wasm_memtag_pointer_insert(
        (storage_pointer)UINT64_C(0xffff000000000400), 0);
#elif WROS_TEST_SECONDARY == 3
    storage_pointer base = (storage_pointer)UINT64_C(0xbeef000000000400);
#else
    storage_pointer base = (storage_pointer)1024;
#endif
    REQUIRE(!storage_bind(&region, base, 32768));
    REQUIRE(region.index == WROS_TEST_SECONDARY && region.address == (uint64_t)base);
    REQUIRE(!wros_state_bind_memory(&session, &region));
#endif
    SESSION_CALL(wros_state_connect(&session, PROFILE, "joint-state", 11));
    const wros_state_memory *workspace = wros_state_workspace(&session);
    for (unsigned iter = 0; iter < READS; ++iter) {
        wros_ros_joint_state state;
        SESSION_CALL(wros_ros_poll(&session, WROS_STATE_NO_DEADLINE_NS, BUDGET, &state));
        REQUIRE(state.count == COUNT && state.flags == 3);
        for (unsigned i = 0; i < state.count; ++i) {
            double position, velocity;
            REQUIRE(state.name[i].size && wros_ros_value(&state, 1, i, &position));
            REQUIRE(wros_ros_value(&state, 2, i, &velocity));
            REQUIRE(__builtin_isfinite(position) && __builtin_isfinite(velocity));
        }
        const size_t size = session.total - 1;
        uint64_t used;
        REQUIRE(!wros_state_decode_in(workspace, TYPE, session.body, size, decoded, sizeof decoded, &used));
        REQUIRE(used == size);
        REQUIRE(!wros_state_encode_in(workspace, TYPE, decoded, size, encoded, sizeof encoded, &used));
        REQUIRE(used == size);
        uint32_t hash = UINT32_C(2166136261);
        for (size_t j = 0; j < size; ++j) {
            REQUIRE(encoded[j] == session.body[j]);
            hash = (hash ^ encoded[j]) * UINT32_C(16777619);
        }
        REQUIRE(hash == EXPECTED_HASH);
    }
    SESSION_CALL(wros_state_disconnect(&session));
    REQUIRE(!wros_state_bind_memory(&session, NULL));
}
