/* Test the SDK session binding and wire codecs with collocated secondary addresses. */
#include "guest.h"

#define CHECK(x) do { if (!(x)) __builtin_trap(); } while (0)
#define RECORD_TYPE UINT32_C(2554271266)

__builtin_wasm_memory_define(1, 32, 0, 0, 1, 1, "");
__builtin_wasm_memory_define(2, 64, 0, 0, 1, 1, "");
__builtin_wasm_memory_define(3, 64, 16, 0, 1, 1, "");
__builtin_wasm_memory_define_pages(4, 64, 16, 3, 65536, 65536, "", 0);
__builtin_wasm_memory_define_pages(5, 64, 16, 1, 65536, 65536, "", 0);
WROS_STATE_DEFINE_MEMORY(narrow, wasm32, 1, 16)
WROS_STATE_DEFINE_MEMORY(wide, wasm64, 2, 16)
WROS_STATE_DEFINE_MEMORY(masked, wasm64_adm16, 3, 16)
WROS_STATE_DEFINE_SHARED_MEMORY(tagged, wasm64_adm16, 4, 0)
WROS_STATE_DEFINE_MEMORY(private_tagged, wasm64_adm16, 5, 0)

/* A byte-at-a-time reference must agree with both directions independently.
   A round trip alone would miss symmetric byte-order and addressing errors. */
#define REFERENCE(name, load, store) \
static void name##_reference(uint64_t address, void *local, size_t n, int write) { \
    name##_pointer p = (name##_pointer)(name##_address)address; \
    uint8_t *bytes = (uint8_t *)local; \
    for (size_t i = 0; i < n; ++i) { \
        if (write) store(p + i, bytes[i]); \
        else bytes[i] = load(p + i); \
    } \
}
REFERENCE(narrow, WROS_STATE_PRIVATE_LOAD, WROS_STATE_PRIVATE_STORE)
REFERENCE(wide, WROS_STATE_PRIVATE_LOAD, WROS_STATE_PRIVATE_STORE)
REFERENCE(masked, WROS_STATE_PRIVATE_LOAD, WROS_STATE_PRIVATE_STORE)
REFERENCE(tagged, WROS_STATE_ATOMIC_LOAD, WROS_STATE_ATOMIC_STORE)
REFERENCE(private_tagged, WROS_STATE_PRIVATE_LOAD, WROS_STATE_PRIVATE_STORE)
#undef REFERENCE

typedef void (*transfer)(uint64_t, void *, size_t, int);

static void check_bytes(const wros_state_memory *area, transfer reference) {
    static const unsigned lengths[] = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 31, 32, 33, 511, 512, 513, 543, 544};
    uint8_t input[560], output[560];
    for (unsigned i = 0; i < sizeof input; ++i) input[i] = (uint8_t)(29 * i + area->index);
    for (unsigned k = 0; k < sizeof lengths / sizeof *lengths; ++k) {
        unsigned n = lengths[k];
        for (unsigned offset = 0; offset <= 8; ++offset) {
            /* The last iteration ends exactly at the memory limit. */
            uint64_t address = area->address + area->bytes - n - offset;
            unsigned start = 1 + offset;
            uint8_t guard = 0x5a, observed = 0;
            reference(address - 1, &guard, 1, 1);
            if (offset) reference(address + n, &guard, 1, 1);
            area->copy(address, input + start, n, 1);
            reference(address - 1, &observed, 1, 0);
            CHECK(observed == guard);
            if (offset) {
                reference(address + n, &observed, 1, 0);
                CHECK(observed == guard);
            }
            reference(address, output, n, 0);
            for (unsigned i = 0; i < n; ++i) CHECK(output[i] == input[start + i]);
            reference(address, input, n, 1);
            output[start - 1] = output[start + n] = guard;
            area->copy(address, output + start, n, 0);
            CHECK(output[start - 1] == guard && output[start + n] == guard);
            for (unsigned i = 0; i < n; ++i) CHECK(output[start + i] == input[i]);
        }
    }
}

#if defined(__wasm_bulk_memory__) && __has_builtin(__builtin_wasm_memory_copy)
/* Check actual immediates in both directions. Reversing the two memory
   indices on both legs of a round trip could otherwise cancel out. */
static void check_bulk_addresses(void) {
    narrow_pointer a = (narrow_pointer)2049;
    wide_pointer b = (wide_pointer)2049;
    masked_pointer c = (masked_pointer)UINT64_C(0xabcd000000000801);
    private_tagged_pointer d = __builtin_wasm_memtag_pointer_insert(
        (private_tagged_pointer)UINT64_C(0xffff000000000800), 1);
    __builtin_wasm_memtag_store(5, d, 576);
    for (unsigned i = 0; i < 545; ++i) {
        a[i] = (uint8_t)(i * 17 + 5);
        b[i] = c[i] = d[i] = 0xee;
    }
    __builtin_wasm_memory_copy(b, a, 543);
    for (unsigned i = 0; i < 543; ++i) CHECK(b[i] == (uint8_t)(i * 17 + 5));
    CHECK(b[543] == 0xee);
    __builtin_wasm_memory_copy(c, b, 543);
    __builtin_wasm_memory_copy(d + 1, c, 543);
    CHECK(d[0] == 0xee && d[544] == 0xee);
    for (unsigned i = 0; i < 543; ++i) CHECK(d[i + 1] == (uint8_t)(i * 17 + 5));
    __builtin_wasm_memory_copy(a, d + 2, 542);
    for (unsigned i = 0; i < 542; ++i) CHECK(a[i] == (uint8_t)((i + 1) * 17 + 5));
    __builtin_wasm_memory_copy(a + 1, a, 542);
    for (unsigned i = 0; i < 542; ++i) CHECK(a[i + 1] == (uint8_t)((i + 1) * 17 + 5));
    __builtin_wasm_memory_copy(b + 1, b, 542);
    for (unsigned i = 0; i < 542; ++i) CHECK(b[i + 1] == (uint8_t)(i * 17 + 5));
    __builtin_wasm_memory_copy((wide_pointer)65536, (narrow_pointer)65536, 0);
    __builtin_wasm_memtag_store(5, __builtin_wasm_memtag_pointer_insert(d, 0), 576);
}
#endif

static wros_state_session session;
static wros_state_memory areas[4];

__attribute__((export_name("_start"))) void exercise(void) {
#if defined(__wasm_bulk_memory__) && __has_builtin(__builtin_wasm_memory_copy)
    check_bulk_addresses();
#endif
    /* WRJ1 and the tesla-optimus-site-full profile, one timestamp and an empty record. */
    uint64_t src[] = {UINT64_C(17116018324103909975), 0, 0};
    uint64_t encoded[3], decoded[3], used = 0;
    CHECK(!narrow_bind(areas, (narrow_pointer)1024, 16384));
    CHECK(!wide_bind(areas + 1, (wide_pointer)1024, 16384));
    CHECK(!masked_bind(areas + 2, (masked_pointer)UINT64_C(0xbeef000000000400), 16384));
    tagged_pointer p = __builtin_wasm_memtag_pointer_insert((tagged_pointer)UINT64_C(0xffff000000000400), 0);
    CHECK(!tagged_bind(areas + 3, p, 16384));
    CHECK(areas[2].address == UINT64_C(0xbeef000000000400));
    CHECK(areas[3].address == (uint64_t)p && areas[3].address > UINT32_MAX);
    for (unsigned i = 0; i != 4; ++i) {
        uint64_t marker = 100 + i;
        areas[i].copy(areas[i].address, &marker, sizeof marker, 1);
    }
    for (unsigned i = 0; i != 4; ++i) {
        wros_state_memory local = areas[i];
        CHECK(!wros_state_bind_memory(&session, &local));
        local.index = 0;
        const wros_state_memory *m = wros_state_workspace(&session);
        CHECK(m && m->index == i + 1 && m->address == areas[i].address);
        /* Binding is a snapshot. An active session cannot switch addresses. */
        session.pending = 1;
        CHECK(wros_state_bind_memory(&session, NULL) == 22);
        session.pending = 0;
        src[1] = 10 + i;
        CHECK(wros_state_encode_in(m, RECORD_TYPE, src, sizeof src, NULL, 0, &used) == 90);
        CHECK(used == sizeof src);
        CHECK(!wros_state_encode_in(m, RECORD_TYPE, src, sizeof src, encoded, sizeof encoded, &used));
        CHECK(used == sizeof src);
        CHECK(!wros_state_decode_in(m, RECORD_TYPE, encoded, sizeof encoded, decoded, sizeof decoded, &used));
        CHECK(used == sizeof src);
        for (unsigned j = 0; j != 3; ++j) CHECK(decoded[j] == src[j]);
        for (unsigned j = 0; j != 4; ++j) {
            uint64_t value = 0;
            areas[j].copy(areas[j].address, &value, sizeof value, 0);
            CHECK(value == (j <= i ? sizeof src : 100 + j));
        }
        CHECK(!wros_state_bind_memory(&session, NULL));
        CHECK(!wros_state_workspace(&session));
        CHECK(wros_state_bind_memory(&session, &local) == 22);
    }
    wros_state_memory edge;
    CHECK(narrow_bind(&edge, (narrow_pointer)1024, 64513) == 22);
    CHECK(!narrow_bind(&edge, (narrow_pointer)1024, 64512));
    check_bytes(&edge, narrow_reference);
    CHECK(!wide_bind(&edge, (wide_pointer)1024, 64512));
    check_bytes(&edge, wide_reference);
    CHECK(!masked_bind(&edge, (masked_pointer)areas[2].address, 64512));
    check_bytes(&edge, masked_reference);
    CHECK(tagged_bind(&edge, p, 64513) == 22);
    CHECK(!tagged_bind(&edge, p, 64512));
    check_bytes(&edge, tagged_reference);
    private_tagged_pointer q = __builtin_wasm_memtag_pointer_insert(
        (private_tagged_pointer)UINT64_C(0xffff000000000400), 0);
    CHECK(private_tagged_bind(&edge, q, 64513) == 22);
    CHECK(!private_tagged_bind(&edge, q, 64512));
    check_bytes(&edge, private_tagged_reference);
    wros_state_record bad = {6, 1032, 24, 1056, 24, 1024};
    CHECK(wros_state_wire_encode_at(RECORD_TYPE, bad) == 22);
    CHECK(!wros_state_encode(RECORD_TYPE, src, sizeof src, encoded, sizeof encoded, &used));
    CHECK(used == sizeof src && encoded[1] == src[1]);
}
