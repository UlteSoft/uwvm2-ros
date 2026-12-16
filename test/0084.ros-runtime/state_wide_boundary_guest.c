/* The low 32 bits are in bounds. Truncating a memory64 operand would
   turn the expected fault into a successful transfer on a 32-bit host. */
#include "memory.h"

__builtin_wasm_memory_define(1, 64, 0, 0, 1, 1, "");
WROS_STATE_DEFINE_MEMORY(slot, wasm64, 1, 16)

__attribute__((export_name("_start"))) void exercise(void) {
    uint64_t word = UINT64_C(0xaa55aa5511223344);
    slot_pointer local = (slot_pointer)UINT64_C(1024);
    wros_state_memory area;
    if (slot_bind(&area, local, 32)) __builtin_trap();
#if defined(WROS_TEST_SOURCE) || defined(WROS_TEST_DESTINATION) || defined(WROS_TEST_EMPTY)
    slot_pointer far_address = (slot_pointer)UINT64_C(0x100000400);
#endif
    __builtin_wasm_memory_copy(local, &word, 8);
    word = 0;
    __builtin_wasm_memory_copy(&word, local, 8);
    if (word != UINT64_C(0xaa55aa5511223344)) __builtin_trap();

#if defined(WROS_TEST_SOURCE)
    __builtin_wasm_memory_copy(&word, far_address, 8);
#elif defined(WROS_TEST_DESTINATION)
    __builtin_wasm_memory_copy(far_address, &word, 8);
#elif defined(WROS_TEST_LENGTH)
    /* Both memories must use i64 addresses for an i64 count. */
    __builtin_wasm_memory_copy(local + 16, local, UINT64_C(0x100000008));
#elif defined(WROS_TEST_EMPTY)
    __builtin_wasm_memory_copy(local, (slot_pointer)UINT64_C(65536), 0);
    __builtin_wasm_memory_copy(local, far_address, 0);
#elif defined(WROS_TEST_WRAP)
    __builtin_wasm_memory_copy(local, (slot_pointer)(UINT64_MAX - 3), 8);
#else
#error Missing memory64 boundary case
#endif
}
