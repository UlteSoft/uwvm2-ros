/* Check a valid transfer, then cross the selected memory's tag or byte
   boundary by one byte. The runner checks the exact VM fault. */
#include "memory.h"

#if WROS_TEST_WIDTH == 32
__builtin_wasm_memory_define_pages(1, 32, 8, 1, 65536, 65536, "", 0);
WROS_STATE_DEFINE_MEMORY(slot, wasm32_adm8, 1, 0)
#define BASE UINT32_C(0x0f000400)
#elif WROS_TEST_WIDTH == 64
__builtin_wasm_memory_define_pages(1, 64, 16, 1, 65536, 65536, "", 0);
WROS_STATE_DEFINE_MEMORY(slot, wasm64_adm16, 1, 0)
#define BASE UINT64_C(0x0fff000000000400)
#else
#error Invalid secondary memory width
#endif

__attribute__((export_name("_start"))) void exercise(void) {
    uint64_t word = UINT64_C(0xaa55aa5511223344);
#if defined(WROS_TEST_END) || defined(WROS_TEST_EMPTY)
    /* Address 65536 is valid for an empty range. 65537 never is.
       Construct these addresses as integers, without C pointer arithmetic. */
#if defined(WROS_TEST_END)
    const unsigned n = 8;
#else
    const unsigned n = 0;
#endif
    wros_state_memory tail;
    if (slot_bind(&tail, (slot_pointer)65528u, 8) ||
        slot_bind(&tail, (slot_pointer)65529u, 8) != 22) __builtin_trap();
    slot_pointer legal = (slot_pointer)(slot_address)(65536u - n);
    slot_pointer past = (slot_pointer)(slot_address)(65537u - n);
#if WROS_TEST_WRITE
    __builtin_wasm_memory_copy(legal, &word, n);
    __builtin_wasm_memory_copy(past, &word, n);
#else
    __builtin_wasm_memory_copy(&word, legal, n);
    __builtin_wasm_memory_copy(&word, past, n);
#endif
#else
    slot_pointer p = __builtin_wasm_memtag_pointer_insert((slot_pointer)BASE, 0);
    slot_pointer next = __builtin_wasm_memtag_pointer_insert(p + 16, 1);
    wros_state_memory area;
    if (slot_bind(&area, p, 32)) __builtin_trap();
    p[16] = 42;
#if WROS_TEST_WRITE
    __builtin_wasm_memtag_storez(1, next, 16);
    if (*next != 0) __builtin_trap();
#else
    __builtin_wasm_memtag_store(1, next, 16);
    if (*next != 42) __builtin_trap();
#endif
#if defined(WROS_TEST_BULK)
#if WROS_TEST_WRITE
    __builtin_wasm_memory_copy(p + 8, &word, 8);
    __builtin_wasm_memory_copy(p + 9, &word, 8);
#else
    __builtin_wasm_memory_copy(&word, p + 8, 8);
    __builtin_wasm_memory_copy(&word, p + 9, 8);
#endif
#else
    area.copy(area.address + 8, &word, 8, WROS_TEST_WRITE);
    area.copy(area.address + 9, &word, 8, WROS_TEST_WRITE);
#endif
#endif
}
