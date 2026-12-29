/* Test-only layout for the unmodified SDK site reader. The build owns the
   complete scratch region and the module has a single session. */
#pragma once
#include "memory.h"

#ifdef SHARED_WORKSPACE
__builtin_wasm_memory_define_pages(1, 64, 16, 3, 65536, 65536, "", 0);
WROS_STATE_DEFINE_SHARED_MEMORY(site_region, wasm64_adm16, 1, 0)
#else
__builtin_wasm_memory_define_pages(1, 64, 16, 1, 65536, 65536, "", 0);
WROS_STATE_DEFINE_MEMORY(site_region, wasm64_adm16, 1, 0)
#endif

static inline const wros_state_memory *site_workspace(void) {
    static wros_state_memory region;
    site_region_pointer p = __builtin_wasm_memtag_pointer_insert(
        (site_region_pointer)UINT64_C(0x0fff000000000400), 0);
    return site_region_bind(&region, p, 32768) ? NULL : &region;
}
#define WROS_GUEST_WORKSPACE() site_workspace()
