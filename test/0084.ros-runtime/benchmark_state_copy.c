/* Both engines execute this same trapping, self-checking transfer loop.
   PRIMARY is chosen by the toolchain. WIDTH describes memory 1 only. */
#include "memory.h"

#if WIDTH == 32
#define POINTER wasm32
#elif WIDTH == 64
#define POINTER wasm64
#else
#error Select a 32-bit or 64-bit secondary memory.
#endif

#if defined(PAGE1)
__builtin_wasm_memory_define_pages(1, WIDTH, 0, 0, 65536, 65536, "", 0);
WROS_STATE_DEFINE_MEMORY(slot, POINTER, 1, 0)
#elif defined(SHARED)
__builtin_wasm_memory_define(1, WIDTH, 0, 2, 1, 1, "");
WROS_STATE_DEFINE_SHARED_MEMORY(slot, POINTER, 1, 16)
#else
__builtin_wasm_memory_define(1, WIDTH, 0, 0, 1, 1, "");
WROS_STATE_DEFINE_MEMORY(slot, POINTER, 1, 16)
#endif

#define BASE 1025u
#define LENGTH 543u
static volatile unsigned count = ROUNDS;
static volatile unsigned length = LENGTH;
static unsigned char input[LENGTH+16], output[LENGTH+16];
__attribute__((export_name("_start"))) void exercise(void) {
    wros_state_memory area;
    if (slot_bind(&area, (slot_pointer)BASE, 8192)) __builtin_trap();
    unsigned n = length;
    if (n != LENGTH) __builtin_trap();
    for (unsigned i = 0; i < n; ++i) input[i+1] = (unsigned char)(37 * i);
    for (unsigned k = 0; k < count; ++k) {
        unsigned j = k % n;
        input[1+j] ^= (unsigned char)k;
        area.copy(area.address, input+1, n, 1);
        area.copy(area.address, output+3, n, 0);
        if (output[3+j] != input[1+j]) __builtin_trap();
    }
    for (unsigned i = 0; i < n; ++i)
        if (output[i+3] != input[i+1]) __builtin_trap();
}
